"""Checks on the merge request text."""

import re
from collections.abc import Iterable, Iterator

from pydantic import AliasPath, Field

from mr_guardian.models.policy import Word
from mr_guardian.models.review import MISSING_SECTIONS_PREFIX
from mr_guardian.rules.base import (
    ChangedFiles,
    RuleEvaluationContext,
    RuleParameters,
    Violation,
    Words,
    implementation,
)
from mr_guardian.rules.files import files_that, reviewable_files

_HTML_COMMENT = re.compile(r"<!--.*?(?:-->|\Z)", re.DOTALL)
_LIST_MARK = r"(?:[-*+]|\d+[.)])[ \t]+"
# The start of a heading, up to any of its words: ``## Manual Test Plan`` is a test plan too.
_HEADINGS = (
    r"#{1,6}[ \t][^\n]*?",
    r"(?:<details[^>\n]*>\s*)?<(?:summary|h[1-6])\b[^>\n]*>[^\n]*?",
    # Underlined with === or ---. Below a list item, a quote or a table that is only a line.
    rf"(?![ \t]*(?:{_LIST_MARK}|[>|]))(?=[^\n]*\n[ \t]{{0,3}}(?:=+|-+)[ \t]*$)[^\n]*?",
    # A bold line, also as an item of a list or a check list.
    rf"(?:{_LIST_MARK}(?:\[[ x]\][ \t]+)?)?(?:\*{{2,3}}[^*\n]*?|_{{2,3}}[^_\n]*?)",
)
_IN_HEADING = rf"[ \t]{{0,3}}(?:{'|'.join(_HEADINGS)})(?<![^\W_])"


class SectionParameters(RuleParameters):
    """The sections every description needs."""

    sections: Words = Field(validation_alias=AliasPath("require", "mr_sections"))


class SectionForFilesParameters(SectionParameters):
    """The sections a description needs when one of these files changes."""

    changed_files: ChangedFiles = ()


class EvidenceParameters(RuleParameters):
    """What proves that a change was tested: changed test files, or a section."""

    changed_files: ChangedFiles = ()
    test_files: tuple[Word, ...] = Field(
        default=(), validation_alias=AliasPath("require_any", "changed_files")
    )
    sections: tuple[Word, ...] = Field(
        default=(), validation_alias=AliasPath("require_any", "mr_sections")
    )


class ValidationParameters(EvidenceParameters):
    """The same proof, with section names that work without configuration."""

    sections: tuple[Word, ...] = Field(
        default=("Validation", "Manual Validation", "Test Plan"),
        validation_alias=AliasPath("require_any", "mr_sections"),
    )


def missing_sections(description: str, sections: Iterable[str]) -> list[str]:
    """Return the sections that no heading names and no other line starts with.

    ``## Manual Test Plan``, ``- [x] Test Plan`` and ``Test Plans: ...`` count; a mention inside
    a sentence or an unfilled template comment does not.
    """
    text = _HTML_COMMENT.sub("", description.replace("\r\n", "\n"))
    return [
        section
        for section in sections
        if not re.search(
            rf"^(?:{_IN_HEADING}|(?:\[x\]|[^\w\n]|[\d_])*){re.escape(section)}s?(?![^\W_])",
            text,
            re.IGNORECASE | re.MULTILINE,
        )
    ]


@implementation("mr_required_section", SectionParameters)
def required_section(
    context: RuleEvaluationContext, parameters: SectionParameters
) -> Iterator[Violation]:
    """Require sections in every merge request description."""
    missing = missing_sections(context.review_input.description, parameters.sections)
    if missing:
        yield Violation(f"{MISSING_SECTIONS_PREFIX}{', '.join(missing)}.")


@implementation("changed_files_require_mr_section", SectionForFilesParameters)
def section_for_changed_files(
    context: RuleEvaluationContext, parameters: SectionForFilesParameters
) -> Iterator[Violation]:
    """Require sections when matching files changed."""
    missing = missing_sections(context.review_input.description, parameters.sections)
    files = list(reviewable_files(context, parameters.changed_files))
    if missing and files:
        yield Violation(
            f"{files_that('requires', files)} MR section(s): {', '.join(missing)}.", files[0].path
        )


def _has_evidence(context: RuleEvaluationContext, parameters: EvidenceParameters) -> bool:
    if parameters.test_files and any(reviewable_files(context, parameters.test_files)):
        return True
    description = context.review_input.description
    return any(not missing_sections(description, [section]) for section in parameters.sections)


@implementation("changed_files_require_validation", ValidationParameters)
def validation_for_changed_files(
    context: RuleEvaluationContext, parameters: ValidationParameters
) -> Iterator[Violation]:
    """Require validation evidence when matching files changed."""
    files = list(reviewable_files(context, parameters.changed_files))
    if files and not _has_evidence(context, parameters):
        yield Violation(
            f"{files_that('requires', files)} validation evidence in the MR.", files[0].path
        )


@implementation("production_code_requires_tests_or_validation", EvidenceParameters)
def tests_or_validation(
    context: RuleEvaluationContext, parameters: EvidenceParameters
) -> Iterator[Violation]:
    """Require a test change or validation notes when production code changed."""
    files = list(reviewable_files(context, parameters.changed_files))
    if files and not _has_evidence(context, parameters):
        yield Violation(
            f"{files_that('changes', files)} production code without matching tests or "
            "MR validation.",
            files[0].path,
        )
