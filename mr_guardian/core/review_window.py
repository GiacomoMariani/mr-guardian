"""The time window a dashboard reports on."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Self

from mr_guardian.storage import ReviewHistoryStore


@dataclass(frozen=True, slots=True)
class ReviewWindow:
    """An inclusive start/end pair."""

    start_at: datetime
    end_at: datetime

    @classmethod
    def latest(
        cls, store: ReviewHistoryStore, *, days: int, end_at: datetime | None = None
    ) -> Self:
        """Return the last ``days`` days, or the last active ones when the project went quiet."""
        if end_at is None:
            end_at = datetime.now(UTC)
            newest = store.latest_review_at(until=end_at)
            if newest is not None and newest < _days_before(end_at, days):
                end_at = newest
        return cls(start_at=_days_before(end_at, days), end_at=end_at)


def _days_before(moment: datetime, days: int) -> datetime:
    """Go back a number of days, at most to the first moment of the calendar."""
    try:
        return moment - timedelta(days=days)
    except OverflowError:
        return datetime.min.replace(tzinfo=UTC)
