"""Review size checks."""

from collections.abc import Iterator

from pydantic import AliasChoices, AliasPath, Field

from mr_guardian.rules.base import (
    Limit,
    RuleEvaluationContext,
    RuleParameters,
    Violation,
    implementation,
)


class FileLimit(RuleParameters):
    """The most files one merge request may change."""

    maximum: Limit = Field(
        validation_alias=AliasChoices(
            AliasPath("threshold", "max_changed_files"),
            AliasPath("match", "changed_files_count_greater_than"),
        )
    )


class LineLimit(RuleParameters):
    """The most lines one merge request may add and delete."""

    maximum: Limit = Field(validation_alias=AliasPath("threshold", "max_changed_lines"))


class DirectoryLimit(RuleParameters):
    """The most folders one merge request may touch."""

    maximum: Limit = Field(validation_alias=AliasPath("threshold", "max_changed_directories"))


def _over(count: int, maximum: int, unit: str) -> Iterator[Violation]:
    if count > maximum:
        yield Violation(f"Review changes {count} {unit}, above the configured limit of {maximum}.")


def changed_files(context: RuleEvaluationContext, limit: FileLimit) -> Iterator[Violation]:
    """Flag reviews that change too many files."""
    yield from _over(len(context.review_input.changed_files), limit.maximum, "files")


size_changed_files = implementation("size_changed_files", FileLimit)(changed_files)
ai_code_large_change = implementation("ai_code_large_change", FileLimit)(changed_files)


@implementation("size_changed_lines", LineLimit)
def changed_lines(context: RuleEvaluationContext, limit: LineLimit) -> Iterator[Violation]:
    """Flag reviews that add and delete too many lines."""
    yield from _over(context.review_input.changed_line_count, limit.maximum, "lines")


@implementation("size_changed_directories", DirectoryLimit)
def changed_directories(
    context: RuleEvaluationContext, limit: DirectoryLimit
) -> Iterator[Violation]:
    """Flag reviews that touch too many directories."""
    parents = {file.path.parent.as_posix() for file in context.review_input.changed_files}
    yield from _over(len(parents - {"."}), limit.maximum, "directories")
