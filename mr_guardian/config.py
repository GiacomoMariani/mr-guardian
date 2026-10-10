"""Runtime configuration loaded from environment variables."""

import logging
import math
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

ENV_FILE = Path(".env")
# The current directory is often the repository under review. Its .env may set this tool's own
# options, never variables that Git or the OpenAI client read.
ENV_FILE_PREFIXES = ("MR_GUARDIAN_", "GITLAB_")
TRUE_WORDS = frozenset({"1", "true", "yes", "y", "on"})
FALSE_WORDS = frozenset({"0", "false", "no", "n", "off"})

logger = logging.getLogger(__name__)


class SettingsFileError(ValueError):
    """Raised when the settings file is there but cannot be read."""


def _env[T](
    key: str,
    default: T,
    parse: Callable[[str], T],
    *,
    secret: bool = False,
    keep_blank: bool = False,
) -> T:
    """Declare a field that reads ``key`` each time a ``Settings`` object is created.

    A blank variable counts as unset, unless ``keep_blank``. An unusable value is reported by
    name and replaced by the default, so a typo in one option is visible but never stops the
    service.
    """

    def read() -> T:
        raw = os.environ.get(key, "")
        if not (raw.isspace() and keep_blank):
            raw = raw.strip()
        if not raw:
            return default
        try:
            return parse(raw)
        except ValueError as exc:
            logger.warning("Ignoring %s: %s. Using the default, %r.", key, exc, default)
            return default

    return field(default_factory=read, repr=not secret)


def _number[N: (int, float)](convert: Callable[[str], N], *, minimum: float) -> Callable[[str], N]:
    def parse(raw: str) -> N:
        value = convert(raw)
        if not minimum <= value < math.inf:  # also refuses NaN
            msg = f"{raw!r} is not a finite number of at least {minimum}"
            raise ValueError(msg)
        return value

    return parse


def _flag(raw: str) -> bool:
    word = raw.lower()
    if word in TRUE_WORDS:
        return True
    if word in FALSE_WORDS:
        return False
    msg = f"{raw!r} is not a yes/no value"
    raise ValueError(msg)


@dataclass(frozen=True, slots=True, kw_only=True)
class Settings:
    """Resolved MR Guardian runtime settings."""

    repo_path: Path = _env("MR_GUARDIAN_REPO_PATH", Path(), Path)
    policy_dir: Path = _env("MR_GUARDIAN_POLICY_DIR", Path("sources/yaml"), Path)
    history_db_path: Path = _env(
        "MR_GUARDIAN_HISTORY_DB_PATH", Path(".mr-guardian/history.sqlite"), Path
    )
    admin_token: str = _env("MR_GUARDIAN_ADMIN_TOKEN", "", str, secret=True)
    llm_provider: str = _env("MR_GUARDIAN_LLM_PROVIDER", "disabled", str)
    openai_api_key: str = _env("MR_GUARDIAN_OPENAI_API_KEY", "", str, secret=True)
    openai_model: str = _env("MR_GUARDIAN_OPENAI_MODEL", "gpt-6-luna", str)
    openai_timeout_seconds: float = _env(
        "MR_GUARDIAN_OPENAI_TIMEOUT_SECONDS", 30.0, _number(float, minimum=0.1)
    )
    openai_max_retries: int = _env("MR_GUARDIAN_OPENAI_MAX_RETRIES", 2, _number(int, minimum=0))
    llm_summary_enabled: bool = _env("MR_GUARDIAN_LLM_SUMMARY_ENABLED", False, _flag)
    llm_summary_max_chars: int = _env(
        "MR_GUARDIAN_LLM_SUMMARY_MAX_CHARS", 700, _number(int, minimum=0)
    )
    # Unset means that the webhook is open to everybody. A blank value is a mistake, not that.
    gitlab_webhook_secret: str = _env(
        "GITLAB_WEBHOOK_SECRET", "", str, secret=True, keep_blank=True
    )
    gitlab_token: str = _env("GITLAB_TOKEN", "", str, secret=True)
    gitlab_base_url: str = _env("GITLAB_BASE_URL", "https://gitlab.com", str)
    gitlab_project_id: str = _env("GITLAB_PROJECT_ID", "", str)
    gitlab_remote_name: str = _env("GITLAB_REMOTE_NAME", "origin", str)
    gitlab_worktree_dir: Path = _env("GITLAB_WORKTREE_DIR", Path(".mr-guardian/worktrees"), Path)
    gitlab_post_review_comments: bool = _env("GITLAB_POST_REVIEW_COMMENTS", False, _flag)
    gitlab_api_timeout_seconds: float = _env(
        "GITLAB_API_TIMEOUT_SECONDS", 10.0, _number(float, minimum=0.1)
    )


def get_settings() -> Settings:
    """Return current runtime settings, reading a local .env file first."""
    load_env_file()
    return Settings()


def load_env_file(path: Path = ENV_FILE) -> None:
    """Load MR Guardian's own KEY=VALUE pairs from a local .env file; real env vars win."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return
    except (OSError, UnicodeDecodeError) as exc:
        if path.is_dir():  # Docker makes one when it mounts a file that is not there
            logger.warning("Ignoring the settings file %s: it is a folder.", path)
            return
        # The defaults would open the webhook to everybody and write to another history file.
        msg = f"The settings file '{path}' could not be read as UTF-8 text: {exc}"
        raise SettingsFileError(msg) from exc

    values: dict[str, str] = {}
    for raw_line in text.replace("\0", "").splitlines():  # os.environ refuses NUL characters
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue

        key, value = line.removeprefix("export ").split("=", 1)
        if (key := key.strip()).startswith(ENV_FILE_PREFIXES):
            values[key] = _clean_value(value)  # the last line counts, as in Docker Compose
    for key, value in values.items():
        os.environ.setdefault(key, value)


def _clean_value(value: str) -> str:
    """Drop quotes and a trailing ``# comment``, the way Docker Compose reads the same file."""
    if quoted := re.fullmatch(r"""\s*(["'])(.*?)\1\s*(?:\s#.*)?""", value):
        return quoted[2]
    return re.split(r"\s#", value, maxsplit=1)[0].strip()
