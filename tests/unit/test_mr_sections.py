"""Which lines of a merge request description count as one of its sections."""

from time import perf_counter

import pytest

from mr_guardian.rules.mr_metadata import missing_sections
from tests.factories import changed_file, findings_for, make_input, make_rule


@pytest.mark.parametrize(
    "line",
    [
        "## Risk",
        "## Risks",
        "**Risk**: none",
        "__Risk__",
        "3. Risk and rollback",
        "- [x] Risk",
        "- [ ] Risk",
        "⚠ risk: low",
    ],
)
def test_a_line_that_starts_with_the_name_is_the_section(line: str) -> None:
    assert missing_sections(f"Adds a spawner.\n{line}\nNothing else.", ["Risk"]) == []


@pytest.mark.parametrize(
    "line",
    ["There is no risk.", "Risky change", "<!-- Risk: describe it -->", "<!-- Risk: never closed"],
)
def test_other_mentions_are_not_the_section(line: str) -> None:
    assert missing_sections(f"Adds a spawner.\n{line}\nNothing else.", ["Risk"]) == ["Risk"]


@pytest.mark.parametrize("pasted", ["12.5 0.33 118 7\n", "<!--", "- "])
def test_a_long_pasted_text_is_read_quickly(pasted: str) -> None:
    started = perf_counter()

    assert missing_sections(pasted * 20_000, ["Risk"]) == ["Risk"]

    assert perf_counter() - started < 2  # minutes when the time grows with the square of the text


def test_a_section_for_every_merge_request_cannot_be_limited_to_files() -> None:
    rule = make_rule(
        "TEAM-META-001",
        "mr_required_section",
        parameters={"match": {"changed_files": ["*.cs"]}, "require": {"mr_sections": ["Risk"]}},
    )

    [finding] = findings_for(rule, make_input(changed_file("README.md", "Hello")))

    assert finding.message == (
        "Rule could not run: parameters: unknown key(s) match.changed_files."
    )
