"""FastAPI service entrypoint for MR Guardian."""

import logging
import sqlite3
from functools import partial
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from app.api_dependencies import (
    DocumentedFastAPI,
    Limit,
    ReviewId,
    RowId,
    SettingsDep,
    json_body,
    require_admin,
    verify_gitlab_token,
)
from mr_guardian import __version__
from mr_guardian.config import Settings, get_settings
from mr_guardian.core.dashboard_eta import DashboardEtaNotePayload, set_dashboard_eta_note
from mr_guardian.core.gitlab_reviews import review_gitlab_merge_request
from mr_guardian.core.gitlab_webhooks import process_gitlab_webhook
from mr_guardian.core.history_reset import HistoryResetResult, reset_all_history
from mr_guardian.core.history_sync import HistorySyncRequest, HistorySyncResult, sync_history_bundle
from mr_guardian.core.llm_setup import build_llm_runners
from mr_guardian.core.manual_review import (
    ManualReviewError,
    ManualReviewPayload,
    store_manual_review_payload,
)
from mr_guardian.core.review_finality import (
    ReviewFinalityPayload,
    ReviewFinalityUpdateResult,
    set_stored_review_finality,
)
from mr_guardian.core.ticket_keys import configured_ticket_key_pattern
from mr_guardian.core.webhook_jobs import (
    JobOutcome,
    WebhookReviewJob,
    public_failure,
    webhook_review_jobs,
)
from mr_guardian.models.api import (
    DeveloperProfileUpdated,
    DeveloperReviewStored,
    EvaluationsStored,
    FindingsStored,
    HealthStatus,
    JsonSchema,
    LlmMetricsStored,
    LlmSummaryUpdated,
    ManualReviewStored,
    PoliciesStored,
    ReviewDeleted,
    ReviewRunStored,
    TriggeredRulesStored,
    WebhookIgnored,
    WebhookQueued,
    WeeklyReviewStored,
)
from mr_guardian.models.dashboard import DashboardEtaNote
from mr_guardian.models.developer_review import (
    DeveloperLlmReviewCreate,
    DeveloperLlmReviewRecord,
    developer_llm_review_payload_schema,
)
from mr_guardian.models.gitlab import GitLabMergeRequestWebhook
from mr_guardian.models.history import (
    ReviewPolicySummary,
    ReviewRunCreate,
    ReviewRunRecord,
    review_run_record_schema,
)
from mr_guardian.models.review import (
    Finding,
    LlmDeveloperProfile,
    LlmReviewSummary,
    LlmRuleMetric,
    ReviewEvaluation,
)
from mr_guardian.models.weekly_review import (
    WeeklyLlmReviewCreate,
    WeeklyLlmReviewRecord,
    weekly_llm_review_payload_schema,
)
from mr_guardian.providers.gitlab_api import GitLabMergeRequestCommenter
from mr_guardian.storage import ReviewHistoryStore, ReviewNotFoundError

logger = logging.getLogger(__name__)

NOT_FOUND: dict[int | str, dict[str, Any]] = {404: {"description": "Nothing has this ID."}}

public = APIRouter()
admin = APIRouter(
    dependencies=[Depends(require_admin)],
    responses={
        400: {"description": "Invalid JSON or payload."},
        401: {"description": "Missing or invalid admin token."},
        503: {"description": "MR_GUARDIAN_ADMIN_TOKEN is not set, or the history is busy."},
    },
)

EtaNoteBody = Annotated[
    DashboardEtaNotePayload,
    json_body(
        DashboardEtaNotePayload, invalid="Invalid ETA note structure", server_fields=["updated_at"]
    ),
]
ManualReviewBody = Annotated[
    ManualReviewPayload, json_body(ManualReviewPayload, invalid="Invalid manual review structure")
]
ReviewRunBody = Annotated[
    ReviewRunCreate,
    json_body(
        ReviewRunCreate,
        invalid="Invalid review run structure",
        server_fields=["review_id", "estimated_cost_usd"],
    ),
]
WeeklyReviewBody = Annotated[
    WeeklyLlmReviewCreate,
    json_body(
        WeeklyLlmReviewCreate,
        invalid="Invalid weekly LLM review structure",
        server_fields=["weekly_review_id"],
    ),
]
DeveloperReviewBody = Annotated[
    DeveloperLlmReviewCreate,
    json_body(
        DeveloperLlmReviewCreate,
        invalid="Invalid developer LLM review structure",
        server_fields=["developer_review_id"],
    ),
]
FinalityBody = Annotated[
    ReviewFinalityPayload,
    json_body(ReviewFinalityPayload, invalid="Invalid review finality structure"),
]
FindingsBody = Annotated[
    list[Finding], json_body(list[Finding], invalid="Invalid findings structure")
]
TriggeredRulesBody = Annotated[
    list[str], json_body(list[str], invalid="Invalid triggered rules structure")
]
EvaluationsBody = Annotated[
    list[ReviewEvaluation],
    json_body(list[ReviewEvaluation], invalid="Invalid evaluations structure"),
]
PoliciesBody = Annotated[
    list[ReviewPolicySummary],
    json_body(list[ReviewPolicySummary], invalid="Invalid policy summaries structure"),
]
LlmMetricsBody = Annotated[
    list[LlmRuleMetric], json_body(list[LlmRuleMetric], invalid="Invalid LLM metrics structure")
]
LlmSummaryBody = Annotated[
    LlmReviewSummary, json_body(LlmReviewSummary, invalid="Invalid LLM summary structure")
]
DeveloperProfileBody = Annotated[
    LlmDeveloperProfile,
    json_body(LlmDeveloperProfile, invalid="Invalid developer profile structure"),
]
SyncBody = Annotated[
    HistorySyncRequest,
    json_body(
        HistorySyncRequest,
        invalid="Invalid history sync bundle",
        server_fields=[
            "reviews.review_id",
            "reviews.estimated_cost_usd",
            "weekly.weekly_review_id",
            "developer_reviews.developer_review_id",
            "eta.updated_at",
        ],
    ),
]
JsonObjectBody = Annotated[dict[str, Any], json_body(dict[str, Any], invalid="Invalid JSON object")]


@public.get("/healthz")
async def healthz() -> HealthStatus:
    """Return a lightweight health check response."""
    return HealthStatus()


@public.get("/reviews/manual/schema")
async def manual_review_schema() -> JsonSchema:
    """Return the manual review submission JSON schema."""
    return ManualReviewPayload.model_json_schema()


@public.get("/reviews/schema")
async def review_schema() -> JsonSchema:
    """Return the stored review run JSON schema."""
    return review_run_record_schema()


@public.get("/weekly-llm-reviews/schema")
async def weekly_llm_review_schema() -> JsonSchema:
    """Return the manual weekly LLM review submission JSON schema."""
    return weekly_llm_review_payload_schema()


@public.get("/weekly-llm-reviews")
def list_weekly_llm_reviews(
    settings: SettingsDep, limit: Limit = 20
) -> list[WeeklyLlmReviewRecord]:
    """Return recent weekly LLM reviews, most recent first."""
    with ReviewHistoryStore(settings.history_db_path) as store:
        return store.recent_weekly_llm_reviews(limit=limit)


@public.get("/weekly-llm-reviews/{weekly_review_id}", responses=NOT_FOUND)
def get_weekly_llm_review(weekly_review_id: RowId, settings: SettingsDep) -> WeeklyLlmReviewRecord:
    """Return one stored weekly LLM review by ID."""
    with ReviewHistoryStore(settings.history_db_path) as store:
        record = store.find_weekly_llm_review(weekly_review_id)
    if record is None:
        raise HTTPException(404, f"Weekly LLM review {weekly_review_id} was not found.")
    return record


@public.get("/developer-llm-reviews/schema")
async def developer_llm_review_schema() -> JsonSchema:
    """Return the manual developer LLM review submission JSON schema."""
    return developer_llm_review_payload_schema()


@public.get("/developer-llm-reviews")
def list_developer_llm_reviews(
    settings: SettingsDep, developer: str | None = None, limit: Limit = 20
) -> list[DeveloperLlmReviewRecord]:
    """Return recent developer LLM reviews, most recent first (optionally one developer)."""
    with ReviewHistoryStore(settings.history_db_path) as store:
        return store.recent_developer_llm_reviews(developer_id=developer, limit=limit)


@public.get("/developer-llm-reviews/{developer_review_id}", responses=NOT_FOUND)
def get_developer_llm_review(
    developer_review_id: RowId, settings: SettingsDep
) -> DeveloperLlmReviewRecord:
    """Return one stored developer LLM review by ID."""
    with ReviewHistoryStore(settings.history_db_path) as store:
        record = store.find_developer_llm_review(developer_review_id)
    if record is None:
        raise HTTPException(404, f"Developer LLM review {developer_review_id} was not found.")
    return record


@public.get("/dashboard/eta-note/schema")
async def eta_note_schema() -> JsonSchema:
    """Return the dashboard ETA note submission JSON schema."""
    return DashboardEtaNotePayload.model_json_schema()


@public.get("/dashboard/eta-note")
def get_eta_note(settings: SettingsDep) -> DashboardEtaNote | None:
    """Return the current dashboard ETA note."""
    with ReviewHistoryStore(settings.history_db_path) as store:
        return store.get_eta_note()


@public.get("/dashboard/eta-note/history")
def get_eta_note_history(settings: SettingsDep, limit: Limit = 20) -> list[DashboardEtaNote]:
    """Return recent dashboard ETA notes, most recent first."""
    with ReviewHistoryStore(settings.history_db_path) as store:
        return store.recent_eta_notes(limit=limit)


@public.get("/admin/sync/schema")
async def sync_history_schema() -> JsonSchema:
    """Return the history sync bundle JSON schema."""
    return HistorySyncRequest.model_json_schema()


@admin.post("/dashboard/eta-note")
def post_eta_note(payload: EtaNoteBody, settings: SettingsDep) -> DashboardEtaNote:
    """Append a new dashboard ETA note, which becomes the current one."""
    return set_dashboard_eta_note(payload, database_path=settings.history_db_path)


@admin.post("/reviews/manual", status_code=201)
def submit_manual_review(payload: ManualReviewBody, settings: SettingsDep) -> ManualReviewStored:
    """Validate and store a manually written review (admin only)."""
    record = store_manual_review_payload(
        payload,
        database_path=settings.history_db_path,
        title_pattern=configured_ticket_key_pattern(settings.policy_dir),
    )
    return ManualReviewStored(
        review_id=record.review_id,
        risk=record.risk,
        score=record.review_score,
        ticket_key=record.ticket_key,
    )


@admin.post("/reviews", status_code=201)
def create_review_run(run: ReviewRunBody, settings: SettingsDep) -> ReviewRunStored:
    """Create one review run from a verbatim payload (admin only).

    The canonical entry point for feeding a review: the supplied ReviewRunCreate is
    stored as-is and the new review_id is returned, which the per-component feed
    endpoints (/reviews/{id}/findings, /evaluations, /llm-summary, ...) then target.
    Child collections may be supplied inline here or fed separately afterward.
    """
    return _store_review_run(run, settings, status="created")


@admin.post("/reviews/import", status_code=201)
def import_review_run(run: ReviewRunBody, settings: SettingsDep) -> ReviewRunStored:
    """Import one fully-formed review run, preserving all fields (admin only).

    Identical storage to POST /reviews, retained as the named entry point for porting
    an existing history database into a fresh deployment.
    """
    return _store_review_run(run, settings, status="imported")


@admin.post("/weekly-llm-reviews/manual", status_code=201)
def submit_weekly_llm_review(
    payload: WeeklyReviewBody, settings: SettingsDep
) -> WeeklyReviewStored:
    """Validate and store an externally generated weekly LLM review."""
    with ReviewHistoryStore(settings.history_db_path) as store:
        record = store.store_weekly_llm_review(payload)
    return WeeklyReviewStored.model_validate(record, from_attributes=True)


@admin.post("/developer-llm-reviews/manual", status_code=201)
def submit_developer_llm_review(
    payload: DeveloperReviewBody,
    settings: SettingsDep,
) -> DeveloperReviewStored:
    """Validate and store an externally generated biweekly developer LLM review."""
    with ReviewHistoryStore(settings.history_db_path) as store:
        record = store.store_developer_llm_review(payload)
    return DeveloperReviewStored.model_validate(record, from_attributes=True)


@admin.delete("/reviews/{review_id}", responses=NOT_FOUND)
def delete_review(review_id: ReviewId, settings: SettingsDep) -> ReviewDeleted:
    """Delete one stored review from history."""
    with ReviewHistoryStore(settings.history_db_path) as store:
        if not store.delete_review_run(review_id):
            raise ReviewNotFoundError(review_id)
    return ReviewDeleted(review_id=review_id)


@admin.post("/reviews/{review_id}/finality", responses=NOT_FOUND)
def set_review_finality(
    review_id: ReviewId,
    payload: FinalityBody,
    settings: SettingsDep,
) -> ReviewFinalityUpdateResult:
    """Set one stored review's finality flag."""
    return set_stored_review_finality(
        review_id=review_id, is_final=payload.final, database_path=settings.history_db_path
    )


@admin.post("/reviews/{review_id}/findings", responses=NOT_FOUND)
def feed_review_findings_endpoint(
    review_id: ReviewId,
    findings: FindingsBody,
    settings: SettingsDep,
) -> FindingsStored:
    """Replace the findings stored for one review run (idempotent feed)."""
    with ReviewHistoryStore(settings.history_db_path) as store:
        record = store.replace_findings(review_id=review_id, findings=findings)
    return FindingsStored(review_id=record.review_id, finding_count=len(record.findings))


@admin.post("/reviews/{review_id}/triggered-rules", responses=NOT_FOUND)
def feed_review_triggered_rules_endpoint(
    review_id: ReviewId,
    rule_ids: TriggeredRulesBody,
    settings: SettingsDep,
) -> TriggeredRulesStored:
    """Replace the triggered-rule IDs stored for one review run."""
    with ReviewHistoryStore(settings.history_db_path) as store:
        record = store.replace_triggered_rules(review_id=review_id, rule_ids=rule_ids)
    return TriggeredRulesStored(
        review_id=record.review_id, triggered_rule_count=len(record.triggered_rule_ids)
    )


@admin.post("/reviews/{review_id}/evaluations", responses=NOT_FOUND)
def feed_review_evaluations_endpoint(
    review_id: ReviewId,
    evaluations: EvaluationsBody,
    settings: SettingsDep,
) -> EvaluationsStored:
    """Replace the evaluation summaries stored for one review run."""
    with ReviewHistoryStore(settings.history_db_path) as store:
        record = store.replace_evaluations(review_id=review_id, evaluations=evaluations)
    return EvaluationsStored(review_id=record.review_id, evaluation_count=len(record.evaluations))


@admin.post("/reviews/{review_id}/policies", responses=NOT_FOUND)
def feed_review_policies_endpoint(
    review_id: ReviewId,
    policy_summaries: PoliciesBody,
    settings: SettingsDep,
) -> PoliciesStored:
    """Replace the policy summaries stored for one review run."""
    with ReviewHistoryStore(settings.history_db_path) as store:
        record = store.replace_policy_summaries(
            review_id=review_id, policy_summaries=policy_summaries
        )
    return PoliciesStored(review_id=record.review_id, policy_count=len(record.policy_summaries))


@admin.post("/reviews/{review_id}/llm-metrics", responses=NOT_FOUND)
def feed_review_llm_metrics_endpoint(
    review_id: ReviewId,
    metrics: LlmMetricsBody,
    settings: SettingsDep,
) -> LlmMetricsStored:
    """Replace the LLM rule metrics stored for one review run."""
    with ReviewHistoryStore(settings.history_db_path) as store:
        record = store.replace_llm_metrics(review_id=review_id, metrics=metrics)
    return LlmMetricsStored(review_id=record.review_id, llm_metric_count=len(record.llm_metrics))


@admin.put("/reviews/{review_id}/llm-summary", responses=NOT_FOUND)
def feed_review_llm_summary_endpoint(
    review_id: ReviewId,
    summary: LlmSummaryBody,
    settings: SettingsDep,
) -> LlmSummaryUpdated:
    """Attach or overwrite the LLM review summary for one review run."""
    with ReviewHistoryStore(settings.history_db_path) as store:
        record = store.set_llm_summary(review_id=review_id, llm_summary=summary)
    return LlmSummaryUpdated(
        review_id=record.review_id,
        llm_summary_status=record.llm_summary.status if record.llm_summary else None,
    )


@admin.put("/reviews/{review_id}/developer-profile", responses=NOT_FOUND)
def feed_review_developer_profile_endpoint(
    review_id: ReviewId,
    profile: DeveloperProfileBody,
    settings: SettingsDep,
) -> DeveloperProfileUpdated:
    """Attach or overwrite the developer profile snapshot for one review run."""
    with ReviewHistoryStore(settings.history_db_path) as store:
        record = store.update_developer_profile(review_id=review_id, developer_profile=profile)
    return DeveloperProfileUpdated(
        review_id=record.review_id,
        developer_profile_status=record.developer_profile.status
        if record.developer_profile
        else None,
    )


@admin.post("/admin/reset")
def reset_all_data(payload: JsonObjectBody, settings: SettingsDep) -> HistoryResetResult:
    """Delete ALL stored data — reviews, weekly and developer reviews, ETA notes (irreversible).

    Guarded by an explicit confirmation flag: the request body must be {"confirm": true}.
    """
    if payload.get("confirm") is not True:
        raise HTTPException(400, 'Reset requires {"confirm": true} in the request body.')
    return reset_all_history(database_path=settings.history_db_path)


@admin.post("/admin/sync")
def sync_history(payload: SyncBody, settings: SettingsDep) -> HistorySyncResult:
    """Idempotently upsert a full history bundle (admin only).

    Each entity is matched by its natural key and inserted or replaced, so re-running the same
    bundle never duplicates rows. Weekly reviews are matched by ``(week_start, week_end)``,
    developer reviews by ``(developer_id, period_start, period_end)``, ETA notes by ``(message,
    target_date)``. A review is matched by ``ticket_key``, ``mr_id`` and two of time, commit and
    report text: several attempts at one merge request stay separate. Without an ``mr_id``,
    developer and branch must be equal, too, and so must a given time.
    """
    return sync_history_bundle(payload, database_path=settings.history_db_path)


@public.post(
    "/webhooks/gitlab",
    status_code=202,
    dependencies=[Depends(verify_gitlab_token)],
    responses={
        400: {"description": "Invalid JSON or payload."},
        401: {"description": "Missing or invalid GitLab webhook token."},
    },
)
async def gitlab_webhook(
    payload: JsonObjectBody,
    background_tasks: BackgroundTasks,
    settings: SettingsDep,
    x_gitlab_event: Annotated[str | None, Header()] = None,
) -> WebhookQueued | WebhookIgnored:
    """Receive GitLab Merge Request webhook events."""
    result = process_gitlab_webhook(event_name=x_gitlab_event, payload=payload)
    mr = result.merge_request
    if mr is None:
        return WebhookIgnored(reason=result.reason)
    # One service reviews one checkout: another project's branches would be looked up in it.
    if settings.gitlab_project_id not in ("", mr.project_id):
        return WebhookIgnored(reason="ignored_project")
    logger.info(
        "GitLab MR webhook accepted: project=%s title=%s url=%s source=%s "
        "target=%s author=%s action=%s",
        mr.project_name,
        mr.title,
        mr.url,
        mr.source_branch,
        mr.target_branch,
        mr.author,
        mr.action,
    )
    job = webhook_review_jobs.create()
    background_tasks.add_task(webhook_review_jobs.run, job.job_id, partial(_review_job, mr))
    return WebhookQueued(job_id=job.job_id, merge_request=mr)


@public.get("/webhook-jobs/{job_id}", responses=NOT_FOUND)
async def webhook_job(job_id: str) -> WebhookReviewJob:
    """Return status for one webhook-triggered review job."""
    job = webhook_review_jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "Webhook review job not found.")
    return job


def _review_job(mr: GitLabMergeRequestWebhook) -> JobOutcome:
    settings = get_settings()
    try:
        llm_runners = build_llm_runners(settings)
        review = review_gitlab_merge_request(
            mr,
            repo_path=settings.repo_path,
            worktree_dir=settings.gitlab_worktree_dir,
            remote_name=settings.gitlab_remote_name,
            policy_directory=settings.policy_dir,
            database_path=settings.history_db_path,
            llm_rule_runner=llm_runners.rules,
            llm_summary_runner=llm_runners.summary,
            llm_summary_max_chars=settings.llm_summary_max_chars,
            review_commenter=_review_commenter(settings),
        )
    except Exception as exc:
        logger.exception("GitLab MR webhook review failed.")
        folders = (settings.gitlab_worktree_dir, settings.repo_path, settings.policy_dir)
        raise RuntimeError(public_failure(exc, *folders)) from exc
    return JobOutcome(
        review_id=review.review_id,
        risk=review.risk,
        detail=f"GitLab comment not posted: {review.comment_error}" if review.comment_error else "",
    )


def _review_commenter(settings: Settings) -> GitLabMergeRequestCommenter | None:
    if not settings.gitlab_post_review_comments:
        return None
    return GitLabMergeRequestCommenter(
        base_url=settings.gitlab_base_url,
        token=settings.gitlab_token,
        timeout_seconds=settings.gitlab_api_timeout_seconds,
    )


def _store_review_run(
    run: ReviewRunCreate, settings: Settings, *, status: Literal["created", "imported"]
) -> ReviewRunStored:
    with ReviewHistoryStore(settings.history_db_path) as store:
        record: ReviewRunRecord = store.store_review_run(run)
    return ReviewRunStored(
        status=status,
        review_id=record.review_id,
        ticket_key=record.ticket_key,
        risk=record.risk,
        score=record.review_score,
        is_final=record.is_final,
    )


async def _not_found(_: Request, exc: Exception) -> JSONResponse:
    return JSONResponse({"detail": str(exc)}, status_code=404)


async def _rejected(_: Request, exc: Exception) -> JSONResponse:
    return JSONResponse({"detail": str(exc)}, status_code=400)


async def _history_unusable(_: Request, exc: Exception) -> JSONResponse:
    logger.error("The review history cannot be used.", exc_info=exc)
    detail = "The review history is busy or cannot be used, so nothing was changed. Try again."
    return JSONResponse({"detail": detail}, status_code=503)


app = DocumentedFastAPI(
    title="MR Guardian",
    version=__version__,
    exception_handlers={
        ReviewNotFoundError: _not_found,
        ManualReviewError: _rejected,
        sqlite3.OperationalError: _history_unusable,
    },
)
app.include_router(public)
app.include_router(admin)
