"""Shared review-history persistence helpers."""

from pathlib import Path

from mr_guardian.core.review_score import calculate_review_score_from_counts
from mr_guardian.models.history import (
    ReviewPolicySummary,
    ReviewRunCreate,
    ReviewRunRecord,
)
from mr_guardian.models.review import FindingCounts, summarize_review_evaluations
from mr_guardian.models.review_result import ReviewResult
from mr_guardian.storage import ReviewHistoryStore


def store_review_result(
    result: ReviewResult,
    *,
    report: str,
    database_path: Path,
    mr_id: str | None = None,
) -> ReviewRunRecord:
    """Store a completed review result and generated report."""
    counts = result.engine_result.counts
    # A check that could not run says nothing about the code or its author.
    evaluated = [item for item in result.engine_result.findings if not item.is_unchecked]
    with ReviewHistoryStore(database_path) as store:
        return store.store_review_run(
            ReviewRunCreate(
                review_scope=result.review_input.review_scope,
                branch_name=result.base_ref,
                developer_id=result.developer_id,
                ticket_key=result.ticket_key,
                mr_id=mr_id,
                commit_sha=result.commit_sha,
                policy_version=result.policy_version,
                risk=result.engine_result.risk,
                blocking_count=counts.blocking,
                high_count=counts.high,
                warning_count=counts.warning,
                info_count=counts.info,
                changed_file_count=len(result.review_input.changed_files),
                changed_line_count=result.review_input.changed_line_count,
                review_score=calculate_review_score_from_counts(
                    FindingCounts.from_findings(evaluated)
                ),
                findings=result.engine_result.findings,
                triggered_rule_ids=list(dict.fromkeys(item.rule_id for item in evaluated)),
                evaluations=summarize_review_evaluations(evaluated),
                llm_metrics=result.engine_result.llm_metrics,
                llm_summary=result.llm_summary,
                policy_summaries=[
                    ReviewPolicySummary(
                        policy_path=policy_result.policy_path.as_posix(),
                        policy_version=policy_result.policy_version,
                        enabled_rule_count=policy_result.enabled_rule_count,
                        disabled_rule_count=policy_result.disabled_rule_count,
                    )
                    for policy_result in result.policy_results
                ],
                generated_review_report=report,
            )
        )
