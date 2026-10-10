"""Typed review input models."""

from pathlib import Path
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict

FileStatus = Literal["added", "modified", "deleted", "renamed", "unknown"]
DiffLineKind = Literal["context", "addition", "deletion"]

CODE_SUFFIXES: Final = frozenset({".cs", ".py", ".shader", ".hlsl", ".cginc", ".compute"})
LFS_POINTER: Final = "version https://git-lfs.github.com/spec/v1"  # its first line


def is_code(path: Path) -> bool:
    """Whether a file holds code, which most rules and the AI checks are about."""
    return path.suffix.lower() in CODE_SUFFIXES


class DiffLine(BaseModel):
    """A single line inside a unified diff hunk."""

    model_config = ConfigDict(frozen=True)

    kind: DiffLineKind
    content: str
    old_line_number: int | None
    new_line_number: int | None


class DiffHunk(BaseModel):
    """A unified diff hunk for a changed file."""

    model_config = ConfigDict(frozen=True)

    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: list[DiffLine]


class ChangedFile(BaseModel):
    """A file changed relative to the review base."""

    model_config = ConfigDict(frozen=True)

    path: Path
    status: FileStatus
    hunks: list[DiffHunk]
    old_path: Path | None = None
    is_binary: bool = False  # its new lines are no text, so no rule can judge it

    @property
    def is_unread_code(self) -> bool:
        """Whether this is code of which the diff shows no line: binary, or in Git LFS."""
        if self.status == "deleted" or not is_code(self.path):
            return False
        return self.is_binary or any(
            line.new_line_number == 1 and line.content.startswith(LFS_POINTER)
            for hunk in self.hunks
            for line in hunk.lines
        )


class ReviewInput(BaseModel):
    """Input collected from a review provider."""

    model_config = ConfigDict(frozen=True)

    base_ref: str
    review_scope: str = "local-all-policies"
    changed_files: list[ChangedFile]
    title: str = ""
    description: str = ""
    repo_root: Path | None = None
    branch_point_found: bool = True  # if not, changes of other people are in here as well
    not_added: tuple[Path, ...] = ()  # new code that git does not know yet

    @property
    def changed_line_count(self) -> int:
        """Return how many lines the change adds and deletes."""
        return sum(
            line.kind != "context"
            for changed_file in self.changed_files
            for hunk in changed_file.hunks
            for line in hunk.lines
        )
