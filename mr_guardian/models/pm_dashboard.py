"""Typed project-manager dashboard models."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from mr_guardian.models.review import Count


class PmDashboardSummary(BaseModel):
    """PM-facing delivery summary for a review-history window."""

    model_config = ConfigDict(frozen=True)

    start_at: datetime
    end_at: datetime
    total_ticket_count: Count
    pass_count: Count
    pass_with_warnings_count: Count
    fail_count: Count
    pass_rate: float = Field(ge=0, le=100)
    total_estimated_cost_usd: float | None = None
    total_tokens: int | None = None
    currency: str = "USD"
