"""Typed biweekly developer LLM review models."""

from datetime import date
from typing import Any, Self

from pydantic import ConfigDict, model_validator

from mr_guardian.models.period_review import NonEmptyText, PeriodReview
from mr_guardian.models.review import Count
from mr_guardian.models.timestamps import UtcDatetime

# A Monday start plus 13 days lands on the second Sunday — a fixed 2-week window.
PERIOD_LENGTH_DAYS = 13


class DeveloperLlmReview(PeriodReview):
    """The fields a developer LLM review has before and after it is stored."""

    developer_id: NonEmptyText
    period_start: date
    period_end: date
    review_request_count: Count


class DeveloperLlmReviewCreate(DeveloperLlmReview):
    """Payload accepted when storing a biweekly developer LLM review."""

    model_config = ConfigDict(extra="forbid")

    created_at: UtcDatetime | None = None

    @model_validator(mode="after")
    def _is_a_two_week_period(self) -> Self:
        if self.period_start.weekday() != 0:
            msg = "period_start must be a Monday."
            raise ValueError(msg)
        if (self.period_end - self.period_start).days != PERIOD_LENGTH_DAYS:
            msg = "period_end must be the Sunday 13 days after period_start (a 2-week window)."
            raise ValueError(msg)
        return self


class DeveloperLlmReviewRecord(DeveloperLlmReview):
    """A stored biweekly developer LLM review."""

    developer_review_id: int
    created_at: UtcDatetime


def developer_llm_review_payload_schema() -> dict[str, Any]:
    """Return the JSON schema for manual biweekly developer LLM review payloads."""
    schema = DeveloperLlmReviewCreate.model_json_schema()
    schema["x-storage-notes"] = {
        "created_at": (
            "Optional on ingestion. When omitted, MR Guardian stores the current UTC timestamp."
        ),
        "developer_review_id": "Assigned by SQLite after the review is stored.",
        "period_start": "Must be a Monday.",
        "period_end": "Must be the Sunday 13 days after period_start (a 2-week window).",
        "score": "LLM-calculated developer assessment from 1 to 100.",
        "estimated_cost_usd": (
            "Estimated provider cost for generating this developer review; token counts "
            "remain the primary usage metric."
        ),
    }
    return schema
