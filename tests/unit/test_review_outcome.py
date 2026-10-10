"""The dashboard page and the GitLab comment say the same about what blocks a merge."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from mr_guardian.core.review import ReviewResult
from mr_guardian.models.history import ReviewRunRecord
from mr_guardian.models.policy import Severity
from mr_guardian.models.review import (
    MISSING_SECTIONS_PREFIX,
    NOT_CHECKED_PREFIX,
    SKIPPED_LLM_PREFIX,
    UNREAD_CODE,
    EngineReviewResult,
    Finding,
    FindingCounts,
    LlmReviewSummary,
    LlmRuleMetric,
)
from mr_guardian.models.review_input import ReviewInput
from mr_guardian.reporting.outcome import ReviewOutcome, short_list
from mr_guardian.reporting.report import render_review_report
from mr_guardian.reporting.visual_report import render_visual_review_report
from tests.factories import make_rule

MESH = Finding(
    rule_id="UNITY-GEOMETRY-BUDGET-001",
    severity="blocking",
    message="Mesh has too many triangles.",
    source="policy.yml#UNITY-GEOMETRY-BUDGET-001",
    rule_type="deterministic",
)
MISSING_RISK = Finding(
    rule_id="MR-META-004",
    severity="blocking",
    message="MR metadata is missing required section(s): Risk.",
    source="policy.yml#MR-META-004",
    evaluation="mr_structure",
    rule_type="deterministic",
)
LONG_METHOD = MESH.model_copy(update={"severity": "warning", "rule_id": "CSHARP-SIZE-001"})
UNREAD = Finding(
    rule_id=UNREAD_CODE,
    severity="info",
    message=f"{NOT_CHECKED_PREFIX}code that no rule could read: Assets/Player.cs",
    source="review",
    rule_type="deterministic",
)
SKIPPED = Finding(
    rule_id="AI-1",
    severity="info",
    message=f"{SKIPPED_LLM_PREFIX}the provider failed.",
    source="policy.yml#AI-1",
    rule_type="llm",
)


def outcome(*findings: Finding) -> ReviewOutcome:
    return ReviewOutcome.build(findings, FindingCounts.from_findings(findings), [])


def page(*findings: Finding, developer_url: str | None = None, **details: Any) -> str:
    counts = FindingCounts.from_findings(findings)
    return render_visual_review_report(
        ReviewRunRecord(
            review_id=1,
            timestamp=datetime(2026, 6, 1, tzinfo=UTC),
            review_scope="mr",
            branch_name="feature",
            developer_id="Ana",
            policy_version=1,
            risk=counts.risk,
            blocking_count=counts.blocking,
            high_count=counts.high,
            warning_count=counts.warning,
            info_count=counts.info,
            changed_file_count=1,
            changed_line_count=1,
            review_score=30,
            findings=list(findings),
            triggered_rule_ids=[finding.rule_id for finding in findings],
            generated_review_report="",
        ).model_copy(update=details),
        developer_url=developer_url,
        rule_details={"OTHER": make_rule("OTHER")},
    )


def comment(*findings: Finding, llm_metrics: tuple[LlmRuleMetric, ...] = (), **details: Any) -> str:
    counts = FindingCounts.from_findings(findings)
    return render_review_report(
        ReviewResult(
            base_ref="main",
            policy_directory=Path("sources/yaml"),
            policy_results=[],
            developer_id="Ana",
            review_input=ReviewInput(base_ref="main", changed_files=[]),
            engine_result=EngineReviewResult(
                risk=counts.risk,
                findings=list(findings),
                counts=counts,
                llm_metrics=list(llm_metrics),
            ),
        ).model_copy(update=details)
    )


def metric(status: str, **fields: Any) -> LlmRuleMetric:
    values = {"rule_id": "AI-1", "provider": "openai", "model": "m", "duration_ms": 1}
    return LlmRuleMetric.model_validate(values | {"status": status} | fields)


def summary(status: str, text: str) -> LlmReviewSummary:
    return LlmReviewSummary.model_validate(
        {"status": status, "provider": "openai", "model": "m", "duration_ms": 1, "text": text}
    )


NOT_RUN = metric("skipped", provider="disabled", error_message="The key is <missing>.")


def test_blockers_are_split_by_what_clears_them() -> None:
    result = outcome(MISSING_RISK, MESH)

    assert result.verdict == "blocked"
    assert [section.name for section in result.missing_sections] == ["Risk"]
    assert result.other_blockers == [MESH]
    assert not result.only_metadata


def test_page_explains_every_blocker_not_only_the_missing_heading() -> None:
    html = page(MISSING_RISK, MESH)
    reasons = html[html.index("Why this is blocked") :].partition("</section>")[0]

    assert "Mesh has too many triangles." in reasons
    assert ">Risk<" in reasons
    assert "not from the code itself" not in reasons


def test_comment_explains_every_blocker_too() -> None:
    markdown = comment(MISSING_RISK, MESH)

    assert "Mesh has too many triangles." in markdown
    assert "Risk" in markdown


def test_page_names_the_ticket_and_the_merge_request() -> None:
    header = page(MESH, ticket_key="TK-815", mr_id="<4711>").partition("</header>")[0]

    ticket, _, merge_request = header.partition("TK-815")
    assert ticket.endswith("Ticket&nbsp;-&nbsp;<b>")
    assert merge_request.startswith("</b>&nbsp;/&nbsp;MR&nbsp;-&nbsp;<b>&lt;4711&gt;</b>")


# --- verdict and next step ---------------------------------------------------------------


@pytest.mark.parametrize("severity", ["high", "warning"])
def test_a_finding_that_needs_a_human_never_passes(severity: Severity) -> None:
    found = MESH.model_copy(update={"severity": severity})

    assert "`NEEDS REVIEW`** - 1 review item" in comment(found)
    assert "Needs review - 1 review item" in page(found)
    assert "High and warning findings will be routed to the lead developer" in page(found)


def test_code_that_no_rule_could_read_never_passes() -> None:
    assert "`NEEDS REVIEW`** - 1 review item" in comment(UNREAD)
    assert "Needs review - 1 review item" in page(UNREAD)

    for report in (comment(UNREAD), page(UNREAD)):
        assert "code that no rule could read: Assets/Player.cs" in report
        assert "Read the code that no rule could read" in report
        assert "igh and warning findings" not in report  # there are none
        assert "No immediate action required." not in report


def test_adding_a_heading_is_only_called_enough_when_it_is() -> None:
    assert "to unblock the merge." in comment(MISSING_RISK)
    assert "Add Risk to unblock" in page(MISSING_RISK)

    mixed = comment(MISSING_RISK, MESH)
    assert "to unblock" not in mixed
    assert "Resolve 1 blocking finding(s) before merge." in mixed
    assert "Add Risk and resolve the other blocking finding(s)" in page(MISSING_RISK, MESH)


def test_no_heading_unblocks_a_merge_with_unread_code() -> None:
    for report in (comment(MISSING_RISK, UNREAD), page(MISSING_RISK, UNREAD)):
        assert "to unblock" not in report
        assert "clear the gate" not in report
        assert "Read the code that no rule could read" in report


def test_a_warning_in_the_code_is_not_called_a_metadata_problem() -> None:
    for report in (comment(MISSING_RISK, LONG_METHOD), page(MISSING_RISK, LONG_METHOD)):
        assert "not from the code itself" not in report


def test_a_line_of_code_cannot_pose_as_a_missing_section() -> None:
    line = f"Added line contains discouraged token: Jump(); // {MISSING_SECTIONS_PREFIX}Rollback"
    disguised = MESH.model_copy(update={"message": line})

    for report in (comment(disguised), page(disguised)):
        assert "Jump();" in report
        assert "not from the code itself" not in report
        assert "to unblock" not in report


# --- what a reader relies on -------------------------------------------------------------


def test_the_page_shows_outside_text_as_text() -> None:
    html = page(
        MESH,
        llm_summary=summary("succeeded", "<img src=x>"),
        developer_url='?developer=x#"><img src=y>',
    )

    assert "<img" not in html


def test_the_page_lists_findings_of_unknown_rules_and_says_when_none_were_stored() -> None:
    html = page(MESH, LONG_METHOD)
    assert MESH.rule_id in html
    assert LONG_METHOD.rule_id in html

    for only_counted in (page(MESH, findings=[]), page(LONG_METHOD, findings=[])):
        assert "The individual findings were not stored with this review." in only_counted
        assert "No findings were triggered." not in only_counted


def test_code_in_a_finding_or_an_error_keeps_the_table_columns() -> None:
    text = "use `a || b`"

    report = comment(
        LONG_METHOD.model_copy(update={"message": text}),
        llm_metrics=(metric("failed", error_message=text),),
    )

    assert report.count(r"| use `a \|\| b` |") == 2  # the finding and the failed AI check


def test_a_section_name_from_the_policy_is_shown_as_text() -> None:
    message = f"{MISSING_SECTIONS_PREFIX}Risk | *Impact* <b>, Rollback."

    report = comment(MISSING_RISK.model_copy(update={"message": message}))

    assert report.count(r"Risk \| \*Impact\* \<b>") == 3  # table, finding, next step


def test_a_very_long_list_is_cut_and_counted_in_both() -> None:
    many = [MESH] * 6_000

    for report in (comment(*many), page(*many)):
        assert "and 5975 more" in report
        assert len(report) < 200_000


def test_both_say_that_no_ai_check_ran() -> None:
    assert "not evaluated" not in comment() + page()

    for report in (comment(llm_metrics=(NOT_RUN,)), page(llm_metrics=[NOT_RUN])):
        assert "so 1 advisory LLM rule(s) were not evaluated." in report
        assert "<missing>" not in report.replace(r"\<missing>", "")

    some = (NOT_RUN, metric("succeeded"))
    assert "not evaluated" not in comment(llm_metrics=some) + page(llm_metrics=some)


def test_the_page_says_when_a_check_should_run_again() -> None:
    for html in (
        page(llm_metrics=[metric("rate_limited")]),
        page(MESH, llm_metrics=[metric("rate_limited")]),
    ):
        assert "Re-run when the LLM provider is available." in html
        assert "No immediate action required." not in html


def test_only_the_provider_can_report_a_rate_limit() -> None:
    words = "I cannot review the frame rate limiter."
    skipped = SKIPPED.model_copy(update={"message": SKIPPED_LLM_PREFIX + words})
    refused = metric("failed", error_message=words)
    assert "returned an error" in comment(skipped, llm_metrics=(refused,))

    old = SKIPPED.model_copy(update={"message": f"{SKIPPED_LLM_PREFIX}rate limit reached."})
    assert "returned a rate limit" in comment(old)  # stored without metrics


def test_an_old_error_page_is_cut() -> None:
    whole_page = "<html>" + "bad gateway " * 500
    skipped = SKIPPED.model_copy(update={"message": SKIPPED_LLM_PREFIX + whole_page})
    failed = summary("failed", "").model_copy(update={"error_message": whole_page})

    html = page(skipped, llm_summary=failed)

    assert 0 < html.count("bad gateway") < 2 * 300 / len("bad gateway")


def test_a_failed_summary_is_not_shown_as_a_summary() -> None:
    failed = summary("failed", "half an answer")

    for report in (comment(llm_summary=failed), page(llm_summary=failed)):
        assert "LLM summary unavailable: failed." in report
        assert "half an answer" not in report


def test_an_empty_answer_is_not_called_a_success() -> None:
    empty = summary("succeeded", "")

    for report in (comment(llm_summary=empty), page(llm_summary=empty)):
        assert "LLM summary unavailable: empty answer." in report


def test_the_comment_counts_all_tokens() -> None:
    report = comment(llm_metrics=(metric("succeeded", input_tokens=3, output_tokens=4),))

    assert " 7 |" in report


@pytest.mark.parametrize(
    ("names", "text"), [("", ""), ("A", "A"), ("AB", "A, B"), ("ABC", "A, B +1 more")]
)
def test_the_badge_names_two_rules_and_counts_the_rest(names: str, text: str) -> None:
    assert short_list(list(names)) == text
