"""Technical-lead dashboard aggregation."""

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from mr_guardian.core.review_metrics import (
    attempts_to_approval,
    average,
    average_score,
    latest_final_run,
    recency,
    total_estimated_cost,
    total_tokens,
)
from mr_guardian.core.review_score import calculate_review_score_from_counts
from mr_guardian.core.review_window import ReviewWindow
from mr_guardian.models.history import ReviewAttempt, ReviewRunRecord
from mr_guardian.models.lead_dashboard import (
    LeadDashboardSummary,
    LeadDeveloperDetail,
    LeadDeveloperSummary,
    LeadEvaluationSummary,
    LeadRepeatedRule,
    LeadTicketAttemptSummary,
    TrendDirection,
)
from mr_guardian.models.policy import EvaluationDimension
from mr_guardian.models.review import EVALUATION_ORDER, FindingCounts, ReviewEvaluation
from mr_guardian.storage import ReviewHistoryStore

TREND_MIN_REVIEW_COUNT = 4
TREND_SCORE_DELTA = 2.5


def load_lead_dashboard_summary(
    database_path: str | Path,
    *,
    days: int,
    end_at: datetime | None = None,
) -> LeadDashboardSummary:
    """Load and prepare lead dashboard data for a recent history window."""
    with ReviewHistoryStore(database_path) as store, store.snapshot():
        window = ReviewWindow.latest(store, days=days, end_at=end_at)
        review_runs = store.review_runs_between(
            start_at=window.start_at,
            end_at=window.end_at,
        )
        # Trend reflects the full trajectory, not just the windowed slice.
        trend_review_runs = store.review_attempts(end_at=window.end_at)

    return prepare_lead_dashboard_summary(
        review_runs=review_runs,
        trend_review_runs=trend_review_runs,
        start_at=window.start_at,
        end_at=window.end_at,
    )


def load_lead_developer_detail(
    database_path: str | Path,
    *,
    developer_id: str,
    days: int,
    end_at: datetime | None = None,
) -> LeadDeveloperDetail | None:
    """Load one developer's lead dashboard detail data."""
    with ReviewHistoryStore(database_path) as store, store.snapshot():
        window = ReviewWindow.latest(store, days=days, end_at=end_at)
        review_runs = store.review_runs_for_developer(
            developer_id=developer_id,
            start_at=window.start_at,
            end_at=window.end_at,
        )
        # Trend reflects the developer's full trajectory, not just the window.
        trend_review_runs = store.review_attempts(end_at=window.end_at, developer_id=developer_id)

    return prepare_lead_developer_detail(
        developer_id=developer_id,
        review_runs=review_runs,
        trend_review_runs=trend_review_runs,
        start_at=window.start_at,
        end_at=window.end_at,
    )


def prepare_lead_developer_detail(
    *,
    developer_id: str,
    review_runs: list[ReviewRunRecord],
    start_at: datetime,
    end_at: datetime,
    trend_review_runs: Sequence[ReviewAttempt] | None = None,
) -> LeadDeveloperDetail | None:
    """Prepare the developer detail page data for a review-history window."""
    developer_runs = _by_developer(review_runs).get(developer_id)
    if not developer_runs:
        return None

    history = _by_developer(trend_review_runs or ()).get(developer_id, developer_runs)
    return LeadDeveloperDetail(
        start_at=start_at,
        end_at=end_at,
        developer=_developer_summary(developer_id, developer_runs, history),
        review_runs=developer_runs[::-1],
    )


def prepare_lead_dashboard_summary(
    *,
    review_runs: list[ReviewRunRecord],
    start_at: datetime,
    end_at: datetime,
    trend_review_runs: Sequence[ReviewAttempt] | None = None,
) -> LeadDashboardSummary:
    """Prepare technical-lead review iteration and developer trend data."""
    return LeadDashboardSummary(
        start_at=start_at,
        end_at=end_at,
        total_estimated_cost_usd=total_estimated_cost(review_runs),
        total_tokens=total_tokens(review_runs),
        developers=_developer_summaries(review_runs, history=trend_review_runs or ()),
    )


def _developer_summaries(
    review_runs: Sequence[ReviewRunRecord], *, history: Sequence[ReviewAttempt]
) -> list[LeadDeveloperSummary]:
    history_by_developer = _by_developer(history)
    summaries = [
        _developer_summary(developer_id, runs, history_by_developer.get(developer_id, runs))
        for developer_id, runs in _by_developer(review_runs).items()
    ]
    return sorted(
        summaries,
        key=lambda summary: (summary.latest_review_at, summary.developer_id),
        reverse=True,
    )


def _by_developer[RunT: ReviewAttempt](runs: Sequence[RunT]) -> dict[str, list[RunT]]:
    """Group reviews by developer, each group oldest first."""
    groups: dict[str, list[RunT]] = defaultdict(list)
    for run in sorted(runs, key=recency):
        groups[run.developer_id].append(run)
    return groups


def _developer_summary(
    developer_id: str, runs: Sequence[ReviewRunRecord], history: Sequence[ReviewAttempt]
) -> LeadDeveloperSummary:
    """Summarize the window's reviews; the trend and the ticket attempts use the full history."""
    tickets = _ticket_attempts(runs, history=history)
    repeated_rules = _repeated_rules(runs)
    return LeadDeveloperSummary(
        developer_id=developer_id,
        review_request_count=len(runs),
        ticket_count=len(tickets),
        average_attempts_per_ticket=average(item.review_attempt_count for item in tickets) or 0.0,
        approved_ticket_count=sum(ticket.is_approved for ticket in tickets),
        average_attempts_to_approval=average(
            item.attempts_to_approval for item in tickets if item.attempts_to_approval is not None
        ),
        average_score=average_score(runs),
        total_estimated_cost_usd=total_estimated_cost(runs),
        total_tokens=total_tokens(runs),
        latest_review_at=runs[-1].timestamp,
        trend_direction=_trend_direction(history),
        repeated_rule_count=len(repeated_rules),
        unlinked_review_count=sum(run.ticket_key is None for run in runs),
        tickets=tickets,
        repeated_rules=repeated_rules,
        evaluation_summaries=_evaluation_summaries(runs),
    )


def _ticket_attempts(
    review_runs: Sequence[ReviewAttempt], *, history: Sequence[ReviewAttempt]
) -> list[LeadTicketAttemptSummary]:
    """Summarize every ticket reviewed in the window, counting its earlier attempts too."""
    runs_by_ticket: dict[str, list[ReviewAttempt]] = {
        run.ticket_key: [] for run in review_runs if run.ticket_key is not None
    }
    for run in history:
        if run.ticket_key in runs_by_ticket:
            runs_by_ticket[run.ticket_key].append(run)

    tickets = [
        _ticket_attempt(ticket_key=ticket_key, review_runs=ticket_runs)
        for ticket_key, ticket_runs in runs_by_ticket.items()
    ]
    return sorted(
        tickets,
        key=lambda ticket: (ticket.latest_review_at, ticket.ticket_key),
        reverse=True,
    )


def _ticket_attempt(
    *,
    ticket_key: str,
    review_runs: Sequence[ReviewAttempt],
) -> LeadTicketAttemptSummary:
    latest_run = review_runs[-1]
    final_run = latest_final_run(review_runs)
    return LeadTicketAttemptSummary(
        ticket_key=ticket_key,
        review_attempt_count=len(review_runs),
        first_review_at=review_runs[0].timestamp,
        latest_review_at=latest_run.timestamp,
        is_approved=final_run is not None,
        approved_at=final_run.timestamp if final_run is not None else None,
        attempts_to_approval=attempts_to_approval(review_runs, final_run),
        average_score=average_score(review_runs) or 0.0,
        latest_risk=latest_run.risk,
    )


def _trend_direction(review_runs: Sequence[ReviewAttempt]) -> TrendDirection:
    if len(review_runs) < TREND_MIN_REVIEW_COUNT:
        return "insufficient_data"

    midpoint = len(review_runs) // 2
    first_average = average_score(review_runs[:midpoint])
    second_average = average_score(review_runs[midpoint:])
    if first_average is None or second_average is None:
        return "insufficient_data"

    delta = second_average - first_average
    if delta > TREND_SCORE_DELTA:
        return "improving"
    if delta < -TREND_SCORE_DELTA:
        return "declining"
    return "stable"


def _repeated_rules(review_runs: Sequence[ReviewRunRecord]) -> list[LeadRepeatedRule]:
    runs_by_rule: dict[str, list[ReviewRunRecord]] = defaultdict(list)
    for run in review_runs:
        for rule_id in dict.fromkeys(run.triggered_rule_ids):
            runs_by_rule[rule_id].append(run)

    repeated = [
        LeadRepeatedRule(
            rule_id=rule_id,
            review_run_count=len(rule_runs),
            latest_review_at=max(run.timestamp for run in rule_runs),
        )
        for rule_id, rule_runs in runs_by_rule.items()
        if len(rule_runs) > 1
    ]
    return sorted(
        repeated,
        key=lambda rule: (rule.review_run_count, rule.latest_review_at, rule.rule_id),
        reverse=True,
    )


def _evaluation_summaries(review_runs: Sequence[ReviewRunRecord]) -> list[LeadEvaluationSummary]:
    evaluations_by_dimension: dict[EvaluationDimension, list[ReviewEvaluation]] = {
        evaluation: [] for evaluation in EVALUATION_ORDER
    }
    for run in review_runs:
        for evaluation in run.evaluations:
            evaluations_by_dimension.setdefault(evaluation.evaluation, []).append(evaluation)

    return [
        _evaluation_summary(evaluation=dimension, evaluations=evaluations)
        for dimension, evaluations in evaluations_by_dimension.items()
        if evaluations
    ]


def _evaluation_summary(
    *,
    evaluation: EvaluationDimension,
    evaluations: list[ReviewEvaluation],
) -> LeadEvaluationSummary:
    counts = FindingCounts.model_construct(  # a sum may be larger than one review can be
        blocking=sum(item.counts.blocking for item in evaluations),
        high=sum(item.counts.high for item in evaluations),
        warning=sum(item.counts.warning for item in evaluations),
        info=sum(item.counts.info for item in evaluations),
    )
    return LeadEvaluationSummary(
        evaluation=evaluation,
        review_count=len(evaluations),
        average_score=average(
            calculate_review_score_from_counts(item.counts) for item in evaluations
        ),
        counts=counts,
    )
