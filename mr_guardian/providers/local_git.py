"""Local Git review input provider."""

import logging
from collections.abc import Sequence
from pathlib import Path

from mr_guardian.models.review_input import CODE_SUFFIXES, ChangedFile, ReviewInput, is_code
from mr_guardian.providers.git_client import (
    GitClient,
    GitProviderError,
    GitRepositoryError,
    GitUnavailableError,
)
from mr_guardian.providers.git_diff import (
    is_text,
    parse_binary_files,
    parse_name_status,
    parse_patch,
)

__all__ = ["GitProviderError", "GitRepositoryError", "GitUnavailableError", "LocalGitProvider"]

logger = logging.getLogger(__name__)

# Enough of the code around a change to see which method it is in. Rules judge added lines only.
_CONTEXT = "--unified=10"
_ALL_CODE = tuple(f":(top,icase)*{suffix}" for suffix in sorted(CODE_SUFFIXES))

# Personal git settings (colours, mnemonic prefixes, external diff tools) must not
# change what the parser reads.
_STABLE_DIFF_OPTIONS = (
    "--find-renames",
    "--no-color",
    "--no-ext-diff",
    "--no-textconv",
    "--no-relative",  # "diff.relative" hides every change outside the current folder
    "--submodule=short",
    "--ignore-submodules=untracked",
    "--src-prefix=a/",
    "--dst-prefix=b/",
)


class LocalGitProvider:
    """Collect review input from a local Git repository."""

    def __init__(self, repo_path: str | Path = ".") -> None:
        self.repo_path = Path(repo_path)
        self._git = GitClient(self.repo_path)

    def collect(self, base_ref: str) -> ReviewInput:
        """Collect what the current branch and working tree changed since the base ref."""
        repo_root = self._ensure_repository()
        fork_point = self._fork_point(base_ref)
        start = fork_point or base_ref
        changed_files = parse_name_status(self._diff(start, "--name-status", "-z"))
        return ReviewInput(
            base_ref=base_ref,
            repo_root=repo_root,
            branch_point_found=fork_point is not None,
            changed_files=self._with_lines(changed_files, start) if changed_files else [],
            not_added=self._code_not_added(),
        )

    def developer_id(self) -> str:
        """Return the developer identity configured for the local repository."""
        self._ensure_repository()
        for config_key in ("user.name", "user.email"):
            try:
                value = self._git.run("config", "--local", "--get", config_key).strip()
            except GitRepositoryError:
                continue
            if value:
                return value
        return "unknown"

    def _with_lines(self, files: list[ChangedFile], start: str) -> list[ChangedFile]:
        """Add its changed lines to every file, or mark it as binary."""
        hunks_by_path = parse_patch(self._diff(start, _CONTEXT))
        binary = parse_binary_files(self._diff(start, "--numstat", "-z"))
        code = {file.path for file in files if file.status != "deleted" and is_code(file.path)}
        if code & binary:
            # Git calls code binary as soon as its old version was, or if .gitattributes says so.
            as_text = parse_patch(self._diff(start, "--text", _CONTEXT, paths=_ALL_CODE))
            for name in map(Path.as_posix, code & binary):
                hunks_by_path[name] = as_text.get(name, [])

        def with_lines(file: ChangedFile) -> ChangedFile:
            hunks = hunks_by_path.get(file.path.as_posix(), [])
            # For code its new lines decide: .gitattributes can also make Git show UTF-16 as text.
            is_binary = not is_text(hunks) if file.path in code else file.path in binary
            shown = [] if is_binary else hunks
            return file.model_copy(update={"hunks": shown, "is_binary": is_binary})

        return [with_lines(file) for file in files]

    def _code_not_added(self) -> tuple[Path, ...]:
        """Return new code files before their first ``git add``; no diff shows them."""
        listing = ("ls-files", "--others", "--exclude-standard", "--full-name", "-z", "--")
        return tuple(Path(name) for name in self._git.run(*listing, *_ALL_CODE).split("\0") if name)

    def _ensure_repository(self) -> Path:
        return Path(self._git.run("rev-parse", "--show-toplevel").strip())

    def _fork_point(self, base_ref: str) -> str | None:
        """Return the commit this branch started from, as a merge request diff does.

        None if this checkout does not have it, as after a shallow clone.
        """
        unknown = (
            f"This checkout has no branch, tag or commit named '{base_ref}'. If the name is right, "
            "fetch it first: a CI job often has only a part of the history."
        )
        if base_ref.startswith("^"):  # git accepts this: it means "without this commit"
            raise GitRepositoryError(unknown)
        try:
            # Refuses every option too. "git diff" would write to the file of --output=FILE.
            self._git.run("rev-parse", "--verify", "--quiet", f"{base_ref}^{{commit}}")
        except GitRepositoryError as exc:
            raise GitRepositoryError(unknown) from exc
        try:
            return self._git.run("merge-base", base_ref, "HEAD").strip()
        except GitRepositoryError as exc:
            logger.warning("No common commit with '%s': %s", base_ref, exc)
            return None

    def _diff(self, base: str, *options: str, paths: Sequence[str] = ()) -> str:
        return self._git.run("diff", *_STABLE_DIFF_OPTIONS, *options, base, "--", *paths)
