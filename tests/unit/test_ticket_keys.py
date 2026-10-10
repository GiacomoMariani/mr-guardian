import re
from pathlib import Path

import pytest

from mr_guardian.core.review import ReviewRequest, review_merge_request
from mr_guardian.core.ticket_keys import (
    DEFAULT_TITLE_PATTERN,
    configured_ticket_key_pattern,
    extract_ticket_key_from_title,
    ticket_key_pattern,
)
from mr_guardian.models.policy import PolicyRule
from mr_guardian.models.review_input import ReviewInput

TICKET_RULE = """
version: 1
rules:
  - id: MR-TICKET-001
    type: deterministic
    implementation: mr_title_ticket_key
    enabled: true
    severity: blocking
    source: policy.yml#ticket
    description: Titles need a ticket.
    parameters: {parameters}
"""


class EmptyMergeRequest:
    """Stands in for Git: a merge request without changed files."""

    repo_path = Path()

    def collect(self, base_ref: str) -> ReviewInput:
        return ReviewInput(base_ref=base_ref, changed_files=[])

    def developer_id(self) -> str:
        return "Ana"


def ticket_rule(**parameters: object) -> PolicyRule:
    return PolicyRule(
        id="MR-TICKET-001",
        type="deterministic",
        implementation="mr_title_ticket_key",
        enabled=True,
        severity="blocking",
        source="policy.yml#ticket",
        description="Titles need a ticket.",
        parameters=parameters,
    )


def test_extracts_ticket_key_from_mr_title() -> None:
    assert extract_ticket_key_from_title("TK-234 Add inventory validation") == "TK-234"


def test_extracts_first_ticket_key_from_mr_title() -> None:
    assert extract_ticket_key_from_title("TK-234 follow-up for TK-235") == "TK-234"


def test_does_not_extract_ticket_key_from_non_matching_text() -> None:
    assert extract_ticket_key_from_title("MRG-234 Add inventory validation") is None


def test_uses_the_pattern_the_policy_enforces() -> None:
    pattern = ticket_key_pattern([ticket_rule(title_pattern=r"\bBLOOM-\d+\b")])

    assert pattern == re.compile(r"\bBLOOM-\d+\b")


@pytest.mark.parametrize(
    "parameters",
    [{"title_pattern": "["}, {"title_pattern": 5}, {"required_review_scopes": "gitlab-webhook"}],
)
def test_a_mistake_in_the_parameters_is_reported_and_stops_nothing(
    tmp_path: Path, parameters: dict[str, object]
) -> None:
    assert ticket_key_pattern([ticket_rule(**parameters)]) == DEFAULT_TITLE_PATTERN

    policy = TICKET_RULE.replace("{parameters}", repr(parameters).replace("'", '"'))
    (tmp_path / "policy.yml").write_text(policy, encoding="utf-8")
    result = review_merge_request(
        ReviewRequest(base="main", policy_directory=tmp_path, title="TK-234 Add x"),
        provider=EmptyMergeRequest(),
    )

    assert [finding.rule_id for finding in result.engine_result.findings] == ["MR-TICKET-001"]
    assert "could not run" in result.engine_result.findings[0].message


def test_a_broken_policy_folder_means_the_default_pattern_and_a_log_line(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "policy.yml").write_text("rules: [", encoding="utf-8")

    assert configured_ticket_key_pattern(tmp_path) == DEFAULT_TITLE_PATTERN
    assert "Using the default ticket pattern" in caplog.text
