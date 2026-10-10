"""Parse ``git diff`` output into typed changed files and hunks.

Pure functions: text in, models out. Nothing in this module runs git, so every edge
case can be tested with a plain string.
"""

import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from pathlib import Path

from mr_guardian.models.review_input import (
    ChangedFile,
    DiffHunk,
    DiffLine,
    DiffLineKind,
    FileStatus,
)

_STATUS_BY_CODE: dict[str, FileStatus] = {
    "A": "added",
    "D": "deleted",
    "M": "modified",
    "R": "renamed",
    "T": "modified",  # type change, for example a symlink replaced by a regular file
}
_TWO_PATH_CODES = frozenset("CR")
_HUNK_HEADER = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def parse_name_status(output: str) -> list[ChangedFile]:
    """Parse the NUL-separated records of ``git diff --name-status -z``."""
    fields = iter(output.split("\0"))
    # The loop reads a status code; _changed_file takes the path(s) that follow it.
    return [_changed_file(code, fields) for code in fields if code]


def parse_binary_files(output: str) -> set[Path]:
    """Return the files that ``git diff --numstat -z`` lists without line counts."""
    fields = iter(output.split("\0"))
    binary: set[Path] = set()
    for record in filter(None, fields):
        added, _, path = record.split("\t", 2)
        if not path:  # a rename: the old and the new path follow
            _, path = next(fields), next(fields)
        if added == "-":
            binary.add(Path(path))
    return binary


def parse_patch(patch: str) -> dict[str, list[DiffHunk]]:
    """Group the hunks of a unified diff by the repository path they belong to."""
    hunks_by_path: defaultdict[str, list[DiffHunk]] = defaultdict(list)
    lines = iter(patch.split("\n"))  # not splitlines(): \f, \x85, \u2028 are content
    path: str | None = None
    for line in lines:
        if line.startswith("diff --git "):
            path = None
        elif line.startswith(("--- ", "+++ ")):
            path = _marker_path(line) or path
        elif path is not None and (header := _HUNK_HEADER.match(line)):
            hunks_by_path[path].append(_read_hunk(header, lines))
    return dict(hunks_by_path)


def is_text(hunks: Iterable[DiffHunk]) -> bool:
    """Whether the new lines are text. UTF-16 and other binary data hold NUL characters."""
    return not any(
        "\0" in line.content for hunk in hunks for line in hunk.lines if line.kind != "deletion"
    )


def _changed_file(code: str, fields: Iterator[str]) -> ChangedFile:
    old_path = Path(next(fields)) if code[0] in _TWO_PATH_CODES else None
    return ChangedFile(
        path=Path(next(fields)),
        old_path=old_path,
        status=_STATUS_BY_CODE.get(code[0], "unknown"),
        hunks=[],
    )


def _read_hunk(header: re.Match[str], lines: Iterator[str]) -> DiffHunk:
    """Consume exactly the lines the header announces, whatever they look like."""
    old_start, old_count, new_start, new_count = (int(value or 1) for value in header.groups())
    old_number, old_end = old_start, old_start + old_count
    new_number, new_end = new_start, new_start + new_count
    body: list[DiffLine] = []

    while old_number < old_end or new_number < new_end:
        line = next(lines, None)
        if line is None:
            break
        content = line[1:].removesuffix("\r")
        old: int | None = old_number
        new: int | None = new_number
        kind: DiffLineKind = "context"
        match line[:1]:
            case "\\":  # "\ No newline at end of file"
                continue
            case "+":
                kind, old = "addition", None
            case "-":
                kind, new = "deletion", None
            case _:
                pass  # an unchanged line
        body.append(DiffLine(kind=kind, content=content, old_line_number=old, new_line_number=new))
        old_number += old is not None
        new_number += new is not None

    return DiffHunk(
        old_start=old_start,
        old_count=old_count,
        new_start=new_start,
        new_count=new_count,
        lines=body,
    )


def _marker_path(line: str) -> str | None:
    """Return the path of a ``---``/``+++`` line, or None for ``/dev/null``."""
    name = _unquote(line[4:].removesuffix("\t"))  # git adds a tab when a name has a space
    return None if name == "/dev/null" else name[2:]  # drop the forced a/ or b/ prefix


def _unquote(name: str) -> str:
    r"""Undo git's C-style quoting, for example ``"b/H\303\251ros.cs"``."""
    if not name.startswith('"'):
        return name
    raw_bytes = name[1:-1].encode("utf-8").decode("unicode_escape").encode("latin-1")
    return raw_bytes.decode("utf-8", errors="replace")
