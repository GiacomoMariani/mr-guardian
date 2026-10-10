"""Whole reports, compared with the files in tests/snapshots."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from mr_guardian.core.review import PolicyReviewResult, ReviewResult
from mr_guardian.models.review import (
    EngineReviewResult,
    Finding,
    LlmReviewSummary,
    LlmRuleMetric,
    LlmRuleStatus,
)
from mr_guardian.reporting.report import render_review_report
from tests.factories import changed_file, make_input

BLOCKING = Finding(
    rule_id="UNITY-INPUT-001",
    severity="blocking",
    message="Added line contains discouraged token: Input.GetKey(KeyCode.Space)",
    source="unity-policy.yml#UNITY-INPUT-001",
    rule_type="deterministic",
    file_path=Path("Assets/Hero.cs"),
    line_number=12,
)
MISSING_SECTIONS = Finding(
    rule_id="MR-META-001",
    severity="warning",
    message="MR metadata is missing required section(s): Summary, Test Plan, Risk.",
    source="unity-policy.yml#MR-META-001",
    evaluation="mr_structure",
    rule_type="deterministic",
)
SKIPPED = Finding(
    rule_id="UNITY-UI-LLM-001",
    severity="info",
    message="LLM rule skipped: LLM provider rate limit reached.",
    source="unity-policy.yml#UNITY-UI-LLM-001",
    rule_type="llm",
)


def metric(status: LlmRuleStatus, **values: Any) -> LlmRuleMetric:
    return LlmRuleMetric(
        rule_id="UNITY-UI-LLM-001",
        provider="openai",
        model="m",
        duration_ms=1250,
        status=status,
        **values,
    )


@pytest.mark.parametrize(
    ("name", "findings", "metrics", "summary"),
    [
        ("passed", [], [], None),
        (
            "blocked",
            [MISSING_SECTIONS, BLOCKING],
            [metric("succeeded", total_tokens=900)],
            "Fix it.",
        ),
        ("only-metadata", [MISSING_SECTIONS.model_copy(update={"severity": "blocking"})], [], None),
        ("rate-limited", [SKIPPED], [metric("rate_limited", error_message="429")], None),
    ],
)
def test_markdown_report(
    snapshot: Callable[[str, str], None],
    name: str,
    findings: list[Finding],
    metrics: list[LlmRuleMetric],
    summary: str | None,
) -> None:
    engine_result = EngineReviewResult.from_findings(findings, metrics)
    result = ReviewResult(
        base_ref="main",
        policy_directory=Path("sources/yaml"),
        policy_results=[
            PolicyReviewResult(
                policy_path=Path("sources/yaml/unity-policy.yml"),
                policy_version=1,
                enabled_rule_count=30,
                disabled_rule_count=1,
                engine_result=engine_result,
            )
        ],
        review_input=make_input(changed_file("Assets/Hero.cs", "added();", removed=("gone();",))),
        engine_result=engine_result,
        developer_id="Dana | Lead",
        llm_summary=None
        if summary is None
        else LlmReviewSummary(
            status="succeeded", provider="openai", model="m", duration_ms=1, text=summary, score=40
        ),
    )

    snapshot(f"report-{name}.md", render_review_report(result) + "\n")
