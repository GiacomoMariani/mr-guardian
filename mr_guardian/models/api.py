"""Typed response contracts of the HTTP API."""

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from mr_guardian.models.gitlab import GitLabMergeRequestWebhook
from mr_guardian.models.period_review import PeriodReviewResult
from mr_guardian.models.review import LlmSummaryStatus, RiskLevel

JsonSchema = dict[str, Any]


class ApiResponse(BaseModel):
    """Base for immutable API responses."""

    model_config = ConfigDict(frozen=True)


class HealthStatus(ApiResponse):
    """Liveness answer."""

    status: Literal["ok"] = "ok"


class ManualReviewStored(ApiResponse):
    """Receipt for one manual review."""

    status: Literal["stored"] = "stored"
    review_id: int
    risk: RiskLevel
    score: int
    ticket_key: str | None


class ReviewRunStored(ApiResponse):
    """Receipt for one verbatim review run."""

    status: Literal["created", "imported"]
    review_id: int
    ticket_key: str | None
    risk: RiskLevel
    score: int
    is_final: bool


class WeeklyReviewStored(ApiResponse):
    """Receipt for one weekly LLM review."""

    status: Literal["stored"] = "stored"
    weekly_review_id: int
    week_start: date
    week_end: date
    result: PeriodReviewResult
    score: int


class DeveloperReviewStored(ApiResponse):
    """Receipt for one biweekly developer LLM review."""

    status: Literal["stored"] = "stored"
    developer_review_id: int
    developer_id: str
    period_start: date
    period_end: date
    result: PeriodReviewResult
    score: int


class ReviewDeleted(ApiResponse):
    """Receipt for one deleted review."""

    status: Literal["deleted"] = "deleted"
    review_id: int


class FindingsStored(ApiResponse):
    """Receipt for a findings feed."""

    status: Literal["stored"] = "stored"
    review_id: int
    finding_count: int


class TriggeredRulesStored(ApiResponse):
    """Receipt for a triggered-rules feed."""

    status: Literal["stored"] = "stored"
    review_id: int
    triggered_rule_count: int


class EvaluationsStored(ApiResponse):
    """Receipt for an evaluations feed."""

    status: Literal["stored"] = "stored"
    review_id: int
    evaluation_count: int


class PoliciesStored(ApiResponse):
    """Receipt for a policy-summaries feed."""

    status: Literal["stored"] = "stored"
    review_id: int
    policy_count: int


class LlmMetricsStored(ApiResponse):
    """Receipt for an LLM-metrics feed."""

    status: Literal["stored"] = "stored"
    review_id: int
    llm_metric_count: int


class LlmSummaryUpdated(ApiResponse):
    """Receipt for an LLM-summary update."""

    status: Literal["updated"] = "updated"
    review_id: int
    llm_summary_status: LlmSummaryStatus | None


class DeveloperProfileUpdated(ApiResponse):
    """Receipt for a developer-profile update."""

    status: Literal["updated"] = "updated"
    review_id: int
    developer_profile_status: LlmSummaryStatus | None


class WebhookIgnored(ApiResponse):
    """Answer for a GitLab event that does not start a review."""

    status: Literal["ignored"] = "ignored"
    reason: str


class WebhookQueued(ApiResponse):
    """Answer for a GitLab event that started a review job."""

    status: Literal["queued"] = "queued"
    job_id: str
    merge_request: GitLabMergeRequestWebhook
