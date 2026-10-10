"""Typed review history models."""

from datetime import date, datetime
from typing import Annotated, Any, NamedTuple

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from mr_guardian.models.dashboard import DashboardEtaNote
from mr_guardian.models.policy import PolicyVersion
from mr_guardian.models.review import (
    Count,
    Finding,
    FindingCounts,
    LlmDeveloperProfile,
    LlmReviewSummary,
    LlmRuleMetric,
    ReviewEvaluation,
    RiskLevel,
)
from mr_guardian.models.timestamps import UtcDatetime

__all__ = [
    "DashboardEtaNote",
    "ReviewAttempt",
    "ReviewPolicySummary",
    "ReviewRunCreate",
    "ReviewRunRecord",
    "StoredAttempt",
    "TriggeredRuleStat",
    "review_run_record_schema",
]

# The key of a ticket, the number of a merge request or the ID of a commit. A blank text means
# "none": otherwise all reviews without a ticket would count as attempts at the same one.
Reference = Annotated[
    str | None, AfterValidator(lambda text: text if (text or "").strip() else None)
]


class ReviewRun(BaseModel):
    """What a review run contains before and after it is stored."""

    model_config = ConfigDict(frozen=True)

    review_scope: str
    branch_name: str
    developer_id: str = "unknown"
    ticket_key: Reference = None
    is_final: bool = False
    policy_version: PolicyVersion
    risk: RiskLevel
    blocking_count: Count
    high_count: Count
    warning_count: Count
    info_count: Count
    changed_file_count: Count
    changed_line_count: Count
    currency: str = "USD"
    findings: list[Finding] = Field(default_factory=list)
    triggered_rule_ids: list[str]
    evaluations: list[ReviewEvaluation] = Field(default_factory=list)
    llm_metrics: list[LlmRuleMetric] = Field(default_factory=list)
    llm_summary: LlmReviewSummary | None = None
    developer_profile: LlmDeveloperProfile | None = None
    policy_summaries: list["ReviewPolicySummary"] = Field(default_factory=list)
    generated_review_report: str
    mr_id: Reference = None
    commit_sha: Reference = None


class ReviewAttempt(BaseModel):
    """What trends and ticket counts need from a stored review: no findings and no report."""

    model_config = ConfigDict(frozen=True)

    review_id: int
    timestamp: UtcDatetime
    developer_id: str
    ticket_key: Reference = None
    is_final: bool = False
    risk: RiskLevel
    review_score: int = Field(default=100, ge=0, le=100)


class ReviewRunCreate(ReviewRun):
    """Data required to persist a review run."""

    timestamp: UtcDatetime | None = None
    review_score: int | None = Field(default=None, ge=0, le=100)


class ReviewRunRecord(ReviewRun, ReviewAttempt):
    """A stored review run."""

    developer_id: str = "unknown"
    estimated_cost_usd: float | None = None

    @property
    def counts(self) -> FindingCounts:
        """The stored count columns as the shared counts model."""
        return FindingCounts(
            blocking=self.blocking_count,
            high=self.high_count,
            warning=self.warning_count,
            info=self.info_count,
        )


class StoredAttempt(NamedTuple):
    """What tells a stored review from the other attempts at the same merge request."""

    review_id: int
    timestamp: datetime
    commit_sha: str | None
    generated_review_report: str


class TriggeredRuleStat(BaseModel):
    """Aggregated triggered-rule count."""

    model_config = ConfigDict(frozen=True)

    rule_id: str
    trigger_count: int


class DailyActivity(BaseModel):
    """The findings and the LLM cost of all reviews of one day (UTC)."""

    model_config = ConfigDict(frozen=True)

    date: str
    blocking_count: int
    warning_count: int
    estimated_cost_usd: float | None = None


class WeeklyCost(BaseModel):
    """What every LLM call of one week (UTC, from Monday) cost, by what it was for.

    An amount is ``None`` when no call of its kind has a price.
    """

    model_config = ConfigDict(frozen=True)

    week_start: date
    merge_requests_usd: float | None = None
    weekly_reviews_usd: float | None = None
    developer_reviews_usd: float | None = None
    cache_savings_usd: float | None = None  # already taken off the costs

    @property
    def total_usd(self) -> float | None:
        """Return the cost of the whole week, or ``None`` when nothing is priced."""
        parts = (self.merge_requests_usd, self.weekly_reviews_usd, self.developer_reviews_usd)
        known = [part for part in parts if part is not None]
        return round(sum(known), 6) if known else None


class ReviewPolicySummary(BaseModel):
    """A compact summary of one evaluated policy file."""

    model_config = ConfigDict(frozen=True)

    policy_path: str
    policy_version: PolicyVersion
    enabled_rule_count: Count
    disabled_rule_count: Count


def review_run_record_schema() -> dict[str, Any]:
    """Return the JSON schema for stored review run records."""
    schema = ReviewRunRecord.model_json_schema()
    schema["x-sqlite-columns"] = [
        "review_id",
        "timestamp",
        "review_scope",
        "branch_name",
        "developer_id",
        "ticket_key",
        "is_final",
        "mr_id",
        "commit_sha",
        "policy_version",
        "risk",
        "blocking_count",
        "high_count",
        "warning_count",
        "info_count",
        "changed_file_count",
        "changed_line_count",
        "review_score",
        "estimated_cost_usd",
        "currency",
        "llm_summary",
        "llm_summary_score",
        "llm_summary_status",
        "llm_summary_provider",
        "llm_summary_model",
        "llm_summary_duration_ms",
        "llm_summary_input_tokens",
        "llm_summary_output_tokens",
        "llm_summary_total_tokens",
        "llm_summary_cached_input_tokens",
        "llm_summary_estimated_cost_usd",
        "llm_summary_cache_savings_usd",
        "llm_summary_error_message",
        "developer_profile",
        "developer_profile_status",
        "developer_profile_provider",
        "developer_profile_model",
        "developer_profile_duration_ms",
        "developer_profile_input_tokens",
        "developer_profile_output_tokens",
        "developer_profile_total_tokens",
        "developer_profile_cached_input_tokens",
        "developer_profile_estimated_cost_usd",
        "developer_profile_cache_savings_usd",
        "developer_profile_error_message",
        "developer_profile_lookback_days",
        "generated_review_report",
    ]
    schema["x-storage-notes"] = {
        "project_name": (
            "Legacy SQLite column from older history databases. Current typed records "
            "use review_scope; migrations copy project_name into review_scope."
        ),
        "nested_values": (
            "SQLite stores findings, policies, evaluations, triggered rules, and LLM "
            "metrics across related tables. Application code exposes them as typed "
            "nested objects on ReviewRunRecord."
        ),
        "llm_summary_score": (
            "Stored as a SQLite column and exposed as llm_summary.score on typed records."
        ),
        "developer_profile": (
            "Stored as SQLite columns and exposed as developer_profile on typed records."
        ),
        "estimated_cost_usd": (
            "Review-level rollup of the estimated USD cost of every LLM call in the run "
            "(per-rule metrics + summary + developer profile), recomputed from the stored "
            "per-call costs. Per-call costs live on their own rows/columns; currency "
            "defaults to USD."
        ),
    }
    return schema
