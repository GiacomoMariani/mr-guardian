"""Select changed files and added lines."""

from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path

from mr_guardian.models.review_input import ChangedFile
from mr_guardian.rules.base import RuleEvaluationContext, Violation
from mr_guardian.rules.source_text import CodeLine

REVIEWABLE_STATUSES = frozenset({"added", "modified", "renamed"})


def reviewable_files(
    context: RuleEvaluationContext,
    patterns: Iterable[str] = (),
) -> Iterator[ChangedFile]:
    """Yield files that still exist after the change; no patterns means every file."""
    globs = tuple(patterns)
    for changed_file in context.review_input.changed_files:
        if changed_file.status in REVIEWABLE_STATUSES and (
            not globs or context.matches(changed_file.path, globs)
        ):
            yield changed_file


def files_that(verb: str, files: Sequence[ChangedFile]) -> str:
    """Start a sentence about ``files``: one shared cause is one finding, not one per file.

    ``verb`` is written for a single file ("requires") and loses its "s" for several.
    """
    first, *others = (file.path.as_posix() for file in files)
    return (
        f"{first} and {len(others)} more {verb.removesuffix('s')}" if others else f"{first} {verb}"
    )


def lfs_note(pointers: Sequence[Path], unknown: str) -> Iterator[Violation]:
    """Yield one note for all files that are only Git LFS pointers in this checkout."""
    if pointers:
        name, more = pointers[0].as_posix(), len(pointers) - 1
        what = f"and {more} more are Git LFS pointers" if more else "is a Git LFS pointer"
        yield Violation(f"{name} {what} here, so {unknown} is unknown.", pointers[0], is_note=True)


def added_code(
    context: RuleEvaluationContext,
    patterns: Iterable[str],
) -> Iterator[tuple[Path, CodeLine]]:
    """Yield every line added to the matching files, with the path of its file."""
    for changed_file in reviewable_files(context, patterns):
        for section in context.code_sections(changed_file):
            yield from ((changed_file.path, line) for line in section if line.added)
