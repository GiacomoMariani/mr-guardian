"""Run git with predictable, non-interactive defaults."""

import os
import signal
import subprocess
import sys
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryFile


class GitProviderError(Exception):
    """Base error for Git provider failures."""


class GitUnavailableError(GitProviderError):
    """Raised when the Git executable is unavailable."""


class GitRepositoryError(GitProviderError):
    """Raised when Git cannot complete a command in the repository."""


@dataclass(frozen=True)
class GitClient:
    """Run git commands against one repository."""

    repo_path: Path
    timeout_seconds: float = 120.0

    def run(self, *args: str) -> str:
        """Run one git command and return its output, decoded without losing lines."""
        command = args[2] if args[0] == "-c" else args[0]  # "-c name=value" is no command
        described = f"git {command}"  # without the options: they can hold a login
        safe_directory = f"safe.directory={self.repo_path.resolve().as_posix()}"
        # Files, not pipes: a helper that git started keeps a pipe open after git has gone,
        # and on Windows reading it would then outlast the time limit.
        with TemporaryFile() as out, TemporaryFile() as err:
            try:
                process = subprocess.Popen(
                    ["git", "-c", safe_directory, "-C", str(self.repo_path), *args],
                    stdin=subprocess.DEVNULL,
                    stdout=out,
                    stderr=err,
                    env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
                    start_new_session=True,  # so that _stop() reaches the helpers as well
                )
            except FileNotFoundError as exc:
                msg = "Git executable is not available on PATH."
                raise GitUnavailableError(msg) from exc
            try:
                process.wait(self.timeout_seconds)
            except subprocess.TimeoutExpired as exc:
                msg = f"Git command timed out after {self.timeout_seconds:g} seconds: {described}"
                raise GitRepositoryError(msg) from exc
            finally:
                if process.poll() is None:  # timed out, or Ctrl+C
                    _stop(process)
            out.seek(0)
            err.seek(0)
            # Bytes, not text mode: text mode turns a lone "\r" into a line break and
            # rejects a diff that contains a single file in a legacy encoding.
            stdout = out.read().decode("utf-8", errors="replace")
            stderr = err.read().decode("utf-8", errors="replace")
        if process.returncode != 0:
            error = stderr.strip() or stdout.strip() or "unknown Git error"
            msg = f"Git command failed: {described}: {error}"
            raise GitRepositoryError(msg)
        return stdout


def _stop(process: subprocess.Popen[bytes]) -> None:
    """End git and the helpers it started, which would go on downloading or writing files."""
    if sys.platform == "win32":
        tree = ["taskkill", "/F", "/T", "/PID", str(process.pid)]
        subprocess.run(tree, capture_output=True, check=False)
    else:
        os.killpg(process.pid, signal.SIGTERM)  # git removes its lock files first
        with suppress(subprocess.TimeoutExpired):
            process.wait(5)
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)  # helpers that did not end with git
    process.wait()
