"""Typed weekly LLM review models."""

from datetime import date
from typing import Any, Self

from pydantic import ConfigDict, model_validator

from mr_guardian.models.period_review import NonEmptyText, PeriodReview
from mr_guardian.models.review import Count
from mr_guardian.models.timestamps import UtcDatetime


class WeeklyLlmReview(PeriodReview):
    """The fields a weekly LLM review has before and after it is stored."""

    week_start: date
    week_end: date
    phase: NonEmptyText = "Beta Phase"
    mr_count: Count
    developer_count: Count


class WeeklyLlmReviewCreate(WeeklyLlmReview):
    """Payload accepted when storing a weekly LLM review."""

    model_config = ConfigDict(extra="forbid")

    created_at: UtcDatetime | None = None

    @model_validator(mode="after")
    def _is_a_calendar_week(self) -> Self:
        if self.week_start.weekday() != 0:
            msg = "week_start must be a Monday."
            raise ValueError(msg)
        if self.week_end.weekday() != 6:
            msg = "week_end must be a Sunday."
            raise ValueError(msg)
        if (self.week_end - self.week_start).days != 6:
            msg = "week_end must be six days after week_start."
            raise ValueError(msg)
        return self


class WeeklyLlmReviewRecord(WeeklyLlmReview):
    """A stored weekly LLM review."""

    weekly_review_id: int
    created_at: UtcDatetime


def weekly_llm_review_payload_schema() -> dict[str, Any]:
    """Return the JSON schema for manual weekly LLM review payloads."""
    schema = WeeklyLlmReviewCreate.model_json_schema()
    schema["x-storage-notes"] = {
        "created_at": (
            "Optional on ingestion. When omitted, MR Guardian stores the current UTC timestamp."
        ),
        "weekly_review_id": "Assigned by SQLite after the weekly review is stored.",
        "week_start": "Must be a Monday.",
        "week_end": "Must be the following Sunday.",
        "score": "LLM-calculated weekly assessment from 1 to 100.",
        "phase": (
            "Delivery phase this review assesses (e.g. 'Beta Phase'). Drives the "
            "dashboard ETA widget title; defaults to 'Beta Phase' when omitted."
        ),
        "estimated_cost_usd": (
            "Estimated provider cost for generating this weekly review; token "
            "counts remain the primary usage metric."
        ),
    }
    return schema
