"""Idempotent history sync: upsert a full bundle by natural key.

Powers ``POST /admin/sync`` and the ``personal-notes/add_to_remote.py`` loader path. Each
entity is matched by its natural key and inserted-or-replaced, so re-running the same bundle
converges to the same state instead of duplicating rows — unlike the append-only import
endpoints, which create a new row on every call.
"""

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from mr_guardian.core.dashboard_eta import DashboardEtaNotePayload
from mr_guardian.models.developer_review import DeveloperLlmReviewCreate
from mr_guardian.models.history import ReviewRunCreate
from mr_guardian.models.weekly_review import WeeklyLlmReviewCreate
from mr_guardian.storage import ReviewHistoryStore

__all__ = [
    "HistorySyncRequest",
    "HistorySyncResult",
    "SyncTally",
    "history_sync_request_schema",
    "sync_history_bundle",
]


class HistorySyncRequest(BaseModel):
    """A full history bundle to upsert idempotently."""

    model_config = ConfigDict(extra="forbid")

    reviews: list[ReviewRunCreate] = Field(default_factory=list)
    weekly: list[WeeklyLlmReviewCreate] = Field(default_factory=list)
    developer_reviews: list[DeveloperLlmReviewCreate] = Field(default_factory=list)
    eta: list[DashboardEtaNotePayload] = Field(default_factory=list)


class SyncTally(BaseModel):
    """Per-entity counts from one sync run."""

    model_config = ConfigDict(frozen=True)

    inserted: int = 0
    updated: int = 0
    skipped: int = 0


class HistorySyncResult(BaseModel):
    """Per-entity tallies returned by a sync run."""

    model_config = ConfigDict(frozen=True)

    status: Literal["synced"] = "synced"
    reviews: SyncTally
    weekly: SyncTally
    developer_reviews: SyncTally
    eta: SyncTally


def sync_history_bundle(
    payload: HistorySyncRequest, *, database_path: str | Path
) -> HistorySyncResult:
    """Upsert every entity in ``payload`` by natural key; return per-type tallies.

    Reviews are keyed on ``(ticket_key, mr_id)``, weekly on ``(week_start, week_end)``,
    developer reviews on ``(developer_id, period_start, period_end)`` — a match is replaced
    in place. ETA notes are keyed on ``(message, target_date)`` and only inserted when
    absent (ETA display is latest-wins). Re-running an identical bundle leaves row counts
    unchanged.
    """
    store = ReviewHistoryStore(database_path)
    try:
        reviews_inserted = reviews_updated = 0
        for run in payload.reviews:
            existing = store.find_review_run_id(run.ticket_key, run.mr_id)
            if existing is not None:
                store.delete_review_run(existing)
                reviews_updated += 1
            else:
                reviews_inserted += 1
            store.store_review_run(run)

        weekly_inserted = weekly_updated = 0
        for week in payload.weekly:
            existing = store.find_weekly_review_id(week.week_start, week.week_end)
            if existing is not None:
                store.delete_weekly_llm_review(existing)
                weekly_updated += 1
            else:
                weekly_inserted += 1
            store.store_weekly_llm_review(week)

        dev_inserted = dev_updated = 0
        for review in payload.developer_reviews:
            existing = store.find_developer_review_id(
                review.developer_id, review.period_start, review.period_end
            )
            if existing is not None:
                store.delete_developer_llm_review(existing)
                dev_updated += 1
            else:
                dev_inserted += 1
            store.store_developer_llm_review(review)

        eta_inserted = eta_skipped = 0
        for note in payload.eta:
            if store.eta_note_exists(note.message, note.target_date):
                eta_skipped += 1
            else:
                store.set_eta_note(message=note.message, target_date=note.target_date)
                eta_inserted += 1

        return HistorySyncResult(
            reviews=SyncTally(inserted=reviews_inserted, updated=reviews_updated),
            weekly=SyncTally(inserted=weekly_inserted, updated=weekly_updated),
            developer_reviews=SyncTally(inserted=dev_inserted, updated=dev_updated),
            eta=SyncTally(inserted=eta_inserted, skipped=eta_skipped),
        )
    finally:
        store.close()


def history_sync_request_schema() -> dict[str, Any]:
    """Return the JSON schema for the history sync bundle."""
    return HistorySyncRequest.model_json_schema()
