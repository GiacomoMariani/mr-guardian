"""Project-manager dashboard aggregation."""

from collections import Counter
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from mr_guardian.core.review_metrics import recency, total_estimated_cost, total_tokens
from mr_guardian.core.review_window import ReviewWindow
from mr_guardian.models.history import ReviewRunRecord
from mr_guardian.models.pm_dashboard import PmDashboardSummary
from mr_guardian.models.review import RiskLevel
from mr_guardian.storage import ReviewHistoryStore

FAILING: frozenset[RiskLevel] = frozenset({"blocking", "high"})


def load_pm_dashboard_summary(
    database_path: str | Path,
    *,
    days: int,
    end_at: datetime | None = None,
) -> PmDashboardSummary:
    """Load and prepare PM dashboard data for a recent history window."""
    with ReviewHistoryStore(database_path) as store, store.snapshot():
        window = ReviewWindow.latest(store, days=days, end_at=end_at)
        review_runs = store.review_runs_between(
            start_at=window.start_at,
            end_at=window.end_at,
        )

    return prepare_pm_dashboard_summary(
        review_runs=review_runs,
        start_at=window.start_at,
        end_at=window.end_at,
    )


def prepare_pm_dashboard_summary(
    *,
    review_runs: Sequence[ReviewRunRecord],
    start_at: datetime,
    end_at: datetime,
) -> PmDashboardSummary:
    """Count the tickets by the risk of their latest review."""
    latest_risk = {
        run.ticket_key: run.risk
        for run in sorted(review_runs, key=recency)
        if run.ticket_key is not None
    }
    risks = Counter(latest_risk.values())
    tickets = len(latest_risk)
    failed = sum(risks[risk] for risk in FAILING)
    return PmDashboardSummary(
        start_at=start_at,
        end_at=end_at,
        total_ticket_count=tickets,
        pass_count=risks["none"],
        pass_with_warnings_count=risks["warning"] + risks["info"],
        fail_count=failed,
        pass_rate=round(100 * (tickets - failed) / tickets, 2) if tickets else 0.0,
        total_estimated_cost_usd=total_estimated_cost(review_runs),
        total_tokens=total_tokens(review_runs),
    )
