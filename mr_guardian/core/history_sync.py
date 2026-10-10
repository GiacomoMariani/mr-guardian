"""Idempotent history sync: upsert a full bundle by natural key.

Powers ``POST /admin/sync`` and the ``personal-notes/add_to_remote.py`` loader path. Each
entity is matched by its natural key and inserted-or-replaced, so re-running the same bundle
converges to the same state instead of duplicating rows — unlike the append-only import
endpoints, which create a new row on every call.
"""

from collections import Counter, defaultdict
from collections.abc import Hashable, Iterable, Mapping, Sequence
from operator import attrgetter
from pathlib import Path
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from mr_guardian.core.dashboard_eta import DashboardEtaNotePayload
from mr_guardian.models.developer_review import DeveloperLlmReviewCreate
from mr_guardian.models.history import ReviewRunCreate, StoredAttempt
from mr_guardian.models.weekly_review import WeeklyLlmReviewCreate
from mr_guardian.storage import ReviewHistoryStore

__all__ = [
    "HistorySyncRequest",
    "HistorySyncResult",
    "SyncTally",
    "sync_history_bundle",
]

# Two of its three marks make a review the same attempt; the surest match comes first.
_ALL_THREE: Final = attrgetter("timestamp", "commit_sha", "generated_review_report")
_TIME_AND_TEXT: Final = attrgetter("timestamp", "generated_review_report")
_TIME_AND_COMMIT: Final = attrgetter("timestamp", "commit_sha")
_COMMIT_AND_TEXT: Final = attrgetter("commit_sha", "generated_review_report")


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

    A review belongs to the merge request with its ``ticket_key`` and ``mr_id``, or without an
    MR number to the work of one developer on one branch; :func:`_match_attempts` tells several
    attempts at it apart. Weekly reviews are keyed on ``(week_start, week_end)``, developer
    reviews on ``(developer_id, period_start, period_end)``. A match is replaced in place and
    keeps its row ID. ETA notes are keyed on ``(message, target_date)`` and only inserted when
    absent (ETA display is latest-wins). The whole bundle is one transaction: it is applied
    completely or not at all.
    """
    with ReviewHistoryStore(database_path) as store, store.transaction():
        return HistorySyncResult(
            reviews=_sync_reviews(store, payload.reviews),
            weekly=_tally([_replace_weekly(store, week) for week in payload.weekly]),
            developer_reviews=_tally(
                [_replace_developer_review(store, review) for review in payload.developer_reviews]
            ),
            eta=_sync_eta_notes(store, payload.eta),
        )


def _tally(replaced: Sequence[bool]) -> SyncTally:
    return SyncTally(inserted=replaced.count(False), updated=replaced.count(True))


def _sync_reviews(store: ReviewHistoryStore, runs: Sequence[ReviewRunCreate]) -> SyncTally:
    matches = _stored_rows(store, runs)
    for stored in matches.values():  # an old final mark must not decide which attempt is final
        store.delete_review_run(stored.review_id)
    for position, run in enumerate(runs):
        if stored_as := matches.get(position):  # one without a time keeps the time it has
            update = {"timestamp": run.timestamp or stored_as.timestamp}
            store.store_review_run(run.model_copy(update=update), replace_id=stored_as.review_id)
        else:
            store.store_review_run(run)
    return SyncTally(inserted=len(runs) - len(matches), updated=len(matches))


def _stored_rows(
    store: ReviewHistoryStore, runs: Sequence[ReviewRunCreate]
) -> dict[int, StoredAttempt]:
    """Find the stored row of each review in a bundle; the key is its position there."""
    groups: defaultdict[tuple[str | None, ...], dict[int, ReviewRunCreate]] = defaultdict(dict)
    for position, run in enumerate(runs):
        author = () if run.mr_id else (run.developer_id, run.branch_name)
        groups[run.ticket_key, run.mr_id, *author][position] = run
    matches: dict[int, StoredAttempt] = {}
    for attempts in groups.values():
        matches |= _match_attempts(attempts, store.attempts_like(next(iter(attempts.values()))))
    return matches


def _match_attempts(
    attempts: Mapping[int, ReviewRunCreate], stored: Iterable[StoredAttempt]
) -> dict[int, StoredAttempt]:
    """Find the stored row of every attempt at one merge request; each row is used once.

    Of time, commit and text, two must be equal: the third one was corrected, or a time was not
    given. Anything else is another attempt, which must not be replaced.
    """
    matches: dict[int, StoredAttempt] = {}
    free = {row.review_id: row for row in stored}
    for marks in (_ALL_THREE, _TIME_AND_TEXT, _TIME_AND_COMMIT, _COMMIT_AND_TEXT):
        rows: defaultdict[Hashable, list[StoredAttempt]] = defaultdict(list)
        for row in reversed(free.values()):  # so that pop() takes the row stored first
            rows[marks(row)].append(row)
        for position, run in attempts.items():
            if marks is _COMMIT_AND_TEXT and run.timestamp and not run.mr_id:
                continue  # without an MR number, the same text at another time is another review
            if position not in matches and (equal := rows[marks(run)]):
                matches[position] = equal.pop()
                del free[matches[position].review_id]
    return matches


def _replace_weekly(store: ReviewHistoryStore, week: WeeklyLlmReviewCreate) -> bool:
    """Store one weekly review; return whether it replaced a stored one."""
    existing = store.find_weekly_review_id(week.week_start, week.week_end)
    store.store_weekly_llm_review(week, replace_id=existing)
    return existing is not None


def _replace_developer_review(store: ReviewHistoryStore, review: DeveloperLlmReviewCreate) -> bool:
    """Store one developer review; return whether it replaced a stored one."""
    existing = store.find_developer_review_id(
        review.developer_id, review.period_start, review.period_end
    )
    store.store_developer_llm_review(review, replace_id=existing)
    return existing is not None


def _sync_eta_notes(
    store: ReviewHistoryStore, notes: Iterable[DashboardEtaNotePayload]
) -> SyncTally:
    counts: Counter[bool] = Counter()
    for note in notes:
        known = store.eta_note_exists(note.message, note.target_date)
        if not known:
            store.set_eta_note(message=note.message, target_date=note.target_date)
        counts[known] += 1
    return SyncTally(inserted=counts[False], skipped=counts[True])
