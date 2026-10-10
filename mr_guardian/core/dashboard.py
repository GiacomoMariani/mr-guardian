"""What the activity tabs of the dashboard show."""

from pathlib import Path

from pydantic import BaseModel, ConfigDict

from mr_guardian.models.history import DailyActivity, ReviewRunRecord, TriggeredRuleStat
from mr_guardian.storage import ReviewHistoryStore

TREND_DAYS = 90


class DashboardData(BaseModel):
    """Prepared review history data for dashboards."""

    model_config = ConfigDict(frozen=True)

    recent_reviews: list[ReviewRunRecord]
    most_triggered_rules: list[TriggeredRuleStat]
    trend_points: list[DailyActivity]
    review_count: int


def load_dashboard_data(
    database_path: str | Path,
    *,
    recent_limit: int = 50,
    rule_limit: int = 10,
) -> DashboardData:
    """Load dashboard data from review history storage.

    ``recent_reviews`` is cut at ``recent_limit``, and ``trend_points`` at the newest
    ``TREND_DAYS`` days with reviews. The totals count every stored review.
    """
    with ReviewHistoryStore(database_path) as store, store.snapshot():
        return DashboardData(
            recent_reviews=store.recent_review_runs(limit=recent_limit),
            most_triggered_rules=store.most_triggered_rules(limit=rule_limit),
            trend_points=store.daily_activity(limit=TREND_DAYS),
            review_count=store.review_count(),
        )
