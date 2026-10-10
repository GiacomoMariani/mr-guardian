"""When a developer's score trend is called improving, declining or stable."""

from datetime import timedelta

import pytest

from mr_guardian.core.lead_dashboard import prepare_lead_dashboard_summary
from mr_guardian.models.history import ReviewRunRecord
from tests.factories import REVIEWED_AT, make_run


@pytest.mark.parametrize(
    ("scores", "trend"),
    [
        ([90, 90, 90], "insufficient_data"),
        ([90, 90, 90, 90], "stable"),
        ([90, 90, 92, 93], "stable"),  # +2.5 is still steady
        ([90, 90, 93, 93], "improving"),  # +3.0
        ([93, 92, 90, 90], "stable"),  # -2.5
        ([93, 93, 90, 90], "declining"),  # -3.0
    ],
)
def test_trend_needs_four_reviews_and_more_than_the_delta(scores: list[int], trend: str) -> None:
    runs = [
        ReviewRunRecord(
            **make_run(
                review_score=score, timestamp=REVIEWED_AT + timedelta(days=day)
            ).model_dump(),
            review_id=day + 1,
        )
        for day, score in enumerate(scores)
    ]

    summary = prepare_lead_dashboard_summary(
        review_runs=runs, start_at=REVIEWED_AT, end_at=REVIEWED_AT + timedelta(days=30)
    )

    assert summary.developers[0].trend_direction == trend
