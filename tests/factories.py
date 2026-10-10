"""Typed builders for the domain objects tests need. Pass only what the test is about."""

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from mr_guardian.core import run_review
from mr_guardian.models.developer_review import DeveloperLlmReviewCreate
from mr_guardian.models.history import ReviewRunCreate
from mr_guardian.models.policy import Policy, PolicyRule
from mr_guardian.models.review import Finding
from mr_guardian.models.review_input import (
    ChangedFile,
    DiffHunk,
    DiffLine,
    DiffLineKind,
    FileStatus,
    ReviewInput,
)
from mr_guardian.models.weekly_review import WeeklyLlmReviewCreate
from mr_guardian.policies.catalog import load_rule_catalog
from mr_guardian.rules import default_rule_registry
from tests.paths import SOURCE_POLICIES

SHIPPED = load_rule_catalog(SOURCE_POLICIES)
REVIEWED_AT = datetime(2026, 5, 1, 12, tzinfo=UTC)


def make_run(**overrides: Any) -> ReviewRunCreate:
    """Return a clean review run. An explicit empty list stays empty."""
    fields: dict[str, Any] = {
        "review_scope": "local-all-policies",
        "branch_name": "main",
        "developer_id": "Dana",
        "ticket_key": "TK-1",
        "policy_version": 1,
        "risk": "none",
        "blocking_count": 0,
        "high_count": 0,
        "warning_count": 0,
        "info_count": 0,
        "changed_file_count": 1,
        "changed_line_count": 1,
        "triggered_rule_ids": [],
        "generated_review_report": "# Report",
        "timestamp": REVIEWED_AT,
    }
    return ReviewRunCreate(**(fields | overrides))


def make_weekly(**overrides: Any) -> WeeklyLlmReviewCreate:
    """Return a weekly review in which every number differs, so swapped columns show."""
    fields: dict[str, Any] = {
        "week_start": date(2026, 4, 27),
        "week_end": date(2026, 5, 3),
        "created_at": REVIEWED_AT,
        "result": "on_track",
        "score": 81,
        "summary": "Steady week.",
        "phase": "Beta Phase",
        "mr_count": 1,
        "developer_count": 2,
        "ticket_count": 3,
        "approved_ticket_count": 4,
        "observed_ticket_count": 5,
        "blocking_review_count": 6,
        "high_risk_review_count": 7,
        "warning_review_count": 8,
        "info_review_count": 9,
        "top_risks": ["risk"],
        "recommended_actions": ["action"],
        "provider": "openai",
        "model": "test-model",
        "input_tokens": 10,
        "output_tokens": 11,
        "total_tokens": 21,
        "estimated_cost_usd": 0.5,
        "currency": "EUR",
    }
    return WeeklyLlmReviewCreate(**(fields | overrides))


def make_developer_review(**overrides: Any) -> DeveloperLlmReviewCreate:
    """Return a developer review with the numbers of ``make_weekly``."""
    shared = make_weekly().model_dump(include=set(DeveloperLlmReviewCreate.model_fields))
    fields = shared | {
        "developer_id": "Dana",
        "period_start": date(2026, 4, 20),
        "period_end": date(2026, 5, 3),
        "review_request_count": 3,
    }
    return DeveloperLlmReviewCreate(**(fields | overrides))


def make_rule(rule_id: str, implementation: str | None = None, **overrides: Any) -> PolicyRule:
    """Return an enabled deterministic rule; a shipped ID gets its shipped implementation."""
    if implementation is None and rule_id in SHIPPED:
        implementation = SHIPPED[rule_id].implementation
    fields: dict[str, Any] = {
        "id": rule_id,
        "type": "deterministic",
        "implementation": implementation or "under_test",
        "enabled": True,
        "severity": "warning",
        "source": f"test.yml#{rule_id}",
        "description": "Rule under test.",
    }
    return PolicyRule(**(fields | overrides))


def changed_file(
    path: str,
    *added: str,
    removed: tuple[str, ...] = (),
    status: FileStatus = "modified",
) -> ChangedFile:
    """Return a file with one hunk: `removed` lines first, then `added` lines."""

    def line(kind: DiffLineKind, content: str, number: int) -> DiffLine:
        old, new = (number, None) if kind == "deletion" else (None, number)
        return DiffLine(kind=kind, content=content, old_line_number=old, new_line_number=new)

    lines = [line("deletion", text, n) for n, text in enumerate(removed, start=1)]
    lines += [line("addition", text, n) for n, text in enumerate(added, start=1)]
    hunk = DiffHunk(
        old_start=1, old_count=len(removed), new_start=1, new_count=len(added), lines=lines
    )
    return ChangedFile(path=Path(path), status=status, hunks=[hunk])


def make_input(*files: ChangedFile, **overrides: Any) -> ReviewInput:
    """Return a review input for the given files."""
    return ReviewInput(**({"base_ref": "main", "changed_files": list(files)} | overrides))


def findings_for(
    rule: PolicyRule, review_input: ReviewInput, *, repo_root: Path | None = None
) -> list[Finding]:
    """Run one rule through the real engine and registry."""
    return run_review(
        policy=Policy(version=1, rules=[rule]),
        review_input=review_input,
        rule_registry=default_rule_registry(),
        repo_root=repo_root,
    ).findings
