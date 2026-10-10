"""Syncing a history keeps every attempt, keeps IDs, and never stops half way."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mr_guardian.core.history_sync import HistorySyncRequest, SyncTally, sync_history_bundle
from mr_guardian.core.review_window import ReviewWindow
from mr_guardian.models.history import ReviewRunCreate, ReviewRunRecord
from mr_guardian.storage import ReviewHistoryStore

FIRST_ATTEMPT = datetime(2026, 6, 1, 10, tzinfo=UTC)


def attempt(number: int, *, mr_id: str | None = "7", score: int = 90) -> ReviewRunCreate:
    return ReviewRunCreate(
        developer_id="Ana",
        ticket_key="TK-1",
        mr_id=mr_id,
        branch_name="feature",
        review_scope="mr",
        policy_version=1,
        risk="none",
        blocking_count=0,
        high_count=0,
        warning_count=0,
        info_count=0,
        changed_file_count=1,
        changed_line_count=1,
        review_score=score,
        triggered_rule_ids=[],
        generated_review_report=f"attempt {number}",
        timestamp=FIRST_ATTEMPT + timedelta(days=number),
    )


def sync(database: Path, *runs: ReviewRunCreate) -> SyncTally:
    return sync_history_bundle(
        HistorySyncRequest(reviews=list(runs)), database_path=database
    ).reviews


def stored(database: Path) -> Sequence[ReviewRunRecord]:
    with ReviewHistoryStore(database) as store:
        return store.recent_review_runs()


def test_every_attempt_at_a_merge_request_is_kept(tmp_path: Path) -> None:
    database = tmp_path / "history.sqlite"

    tally = sync(database, attempt(1), attempt(2))

    assert (tally.inserted, tally.updated) == (2, 0)
    assert [run.generated_review_report for run in stored(database)] == ["attempt 2", "attempt 1"]


@pytest.mark.parametrize("mr_id", ["7", None], ids=["with MR number", "without MR number"])
def test_repeating_a_sync_updates_in_place_and_keeps_ids(tmp_path: Path, mr_id: str | None) -> None:
    database = tmp_path / "history.sqlite"
    sync(database, attempt(1, mr_id=mr_id), attempt(2, mr_id=mr_id))
    before = [run.review_id for run in stored(database)]

    tally = sync(database, attempt(1, mr_id=mr_id, score=80), attempt(2, mr_id=mr_id, score=70))

    assert (tally.inserted, tally.updated) == (0, 2)
    assert [run.review_id for run in stored(database)] == before
    assert [run.review_score for run in stored(database)] == [70, 80]


def test_an_attempt_finds_its_own_row_before_a_new_one_may_take_it(tmp_path: Path) -> None:
    database = tmp_path / "history.sqlite"
    same_words = {"generated_review_report": "No findings."}
    first, second = (attempt(number).model_copy(update=same_words) for number in (1, 2))
    sync(database, first)

    tally = sync(database, second, first)  # the new attempt comes first in the bundle

    assert (tally.inserted, tally.updated) == (1, 1)
    assert {run.review_id: run.timestamp for run in stored(database)} == {
        1: first.timestamp,
        2: second.timestamp,
    }


@pytest.mark.parametrize("known_to_both", [(), (1,)], ids=["first sync", "later sync"])
def test_a_review_that_only_the_server_has_is_never_replaced(
    tmp_path: Path, known_to_both: tuple[int, ...]
) -> None:
    database = tmp_path / "history.sqlite"
    sync(database, *map(attempt, known_to_both), attempt(2))

    sync(database, *map(attempt, known_to_both), attempt(3))  # this client never saw attempt 2

    assert [run.generated_review_report for run in stored(database)] == [
        "attempt 3",
        "attempt 2",
        *(f"attempt {number}" for number in known_to_both),
    ]


def test_without_an_mr_number_the_same_words_on_another_day_are_another_review(
    tmp_path: Path,
) -> None:
    database = tmp_path / "history.sqlite"
    same_words = {"generated_review_report": "No findings."}
    first, second = (attempt(day, mr_id=None).model_copy(update=same_words) for day in (1, 2))
    sync(database, first)

    tally = sync(database, second)

    assert (tally.inserted, tally.updated) == (1, 0)


def test_repeating_a_sync_of_equal_or_foreign_reviews_changes_nothing(tmp_path: Path) -> None:
    database = tmp_path / "history.sqlite"
    equal = [attempt(1, mr_id=None, score=score) for score in (50, 80)]
    by_bob = attempt(1, mr_id=None).model_copy(update={"developer_id": "Bob"})
    sync(database, *equal, by_bob)
    before = stored(database)

    sync(database, *equal, by_bob)

    assert stored(database) == before


PLAIN_DATE = datetime(2026, 6, 1, tzinfo=UTC)
DATE_NEVER_SET = datetime(1, 1, 1, tzinfo=UTC)  # what C# sends


def test_an_exact_copy_finds_its_own_row_first(tmp_path: Path) -> None:
    database = tmp_path / "history.sqlite"
    same = {"timestamp": PLAIN_DATE, "generated_review_report": "No findings."}
    first, second = (attempt(1).model_copy(update=same | {"commit_sha": sha}) for sha in "ab")
    sync(database, first, second)
    before = stored(database)

    sync(database, second)

    assert stored(database) == before


@pytest.mark.parametrize("other", [{"ticket_key": "TK-2"}, {"mr_id": "8"}, {"mr_id": None}])
def test_another_ticket_or_merge_request_is_another_review(
    tmp_path: Path, other: dict[str, str | None]
) -> None:
    database = tmp_path / "history.sqlite"
    pair = attempt(1), attempt(1).model_copy(update=other)
    for review in pair:
        sync(database, review)
    assert len(stored(database)) == 2

    tally = sync(database, *pair)

    assert (tally.inserted, tally.updated) == (0, 2)


def test_a_review_without_a_number_and_a_time_is_stored_once(tmp_path: Path) -> None:
    database = tmp_path / "history.sqlite"
    review = attempt(1, mr_id=None).model_copy(update={"timestamp": None})

    for _ in range(3):
        sync(database, review)

    assert len(stored(database)) == 1


@pytest.mark.parametrize("day", [PLAIN_DATE, DATE_NEVER_SET])
@pytest.mark.parametrize("other", [{"developer_id": "Bob"}, {"branch_name": "other"}])
def test_equal_times_do_not_make_two_reviews_one(
    tmp_path: Path, day: datetime, other: dict[str, str]
) -> None:
    database = tmp_path / "history.sqlite"
    local = attempt(1, mr_id=None).model_copy(update={"ticket_key": None, "timestamp": day})
    sync(database, local)

    tally = sync(database, local.model_copy(update=other))

    assert (tally.inserted, tally.updated) == (1, 0)
    assert len(stored(database)) == 2


@pytest.mark.parametrize("sent_again", [1, 2])
def test_of_two_attempts_on_one_day_the_right_one_is_updated(
    tmp_path: Path, sent_again: int
) -> None:
    database, same_day = tmp_path / "history.sqlite", {"timestamp": PLAIN_DATE}
    sync(database, *(attempt(number).model_copy(update=same_day) for number in (1, 2)))

    sync(database, attempt(sent_again, score=50).model_copy(update=same_day))

    scores = {run.generated_review_report: run.review_score for run in stored(database)}
    assert scores == {"attempt 1": 90, "attempt 2": 90} | {f"attempt {sent_again}": 50}


@pytest.mark.parametrize(
    ("corrected", "same_review"),
    [
        ({"generated_review_report": "corrected"}, True),
        ({"timestamp": PLAIN_DATE}, True),
        ({"commit_sha": "b"}, True),
        ({"commit_sha": "b", "generated_review_report": "another attempt"}, False),
        ({"commit_sha": "b", "timestamp": PLAIN_DATE}, False),
        ({"timestamp": PLAIN_DATE, "generated_review_report": "another attempt"}, False),
    ],
)
def test_a_review_with_one_correction_is_still_the_same_review(
    tmp_path: Path, corrected: dict[str, object], *, same_review: bool
) -> None:
    database = tmp_path / "history.sqlite"
    review = attempt(1).model_copy(update={"commit_sha": "a"})
    sync(database, review)

    tally = sync(database, review.model_copy(update=corrected))

    assert (tally.inserted, tally.updated) == ((0, 1) if same_review else (1, 0))


def test_a_review_sent_without_a_time_keeps_the_time_it_has(tmp_path: Path) -> None:
    database = tmp_path / "history.sqlite"
    sync(database, attempt(1), attempt(2).model_copy(update={"is_final": True}))

    sync(database, attempt(1).model_copy(update={"timestamp": None, "is_final": True}))

    assert [(run.timestamp, run.is_final) for run in stored(database)] == [
        (attempt(2).timestamp, True),  # the newest attempt stays the final one
        (attempt(1).timestamp, False),
    ]


def test_the_final_mark_may_move_to_an_older_attempt(tmp_path: Path) -> None:
    database, final = tmp_path / "history.sqlite", {"is_final": True}
    sync(database, attempt(1), attempt(2).model_copy(update=final))

    sync(database, attempt(1).model_copy(update=final), attempt(2))

    assert [run.is_final for run in stored(database)] == [False, True]  # newest first


def test_a_ticket_keeps_one_final_review(tmp_path: Path) -> None:
    database = tmp_path / "history.sqlite"

    sync(database, *(attempt(number).model_copy(update={"is_final": True}) for number in (1, 2)))

    assert [run.is_final for run in stored(database)] == [True, False]  # newest first


def test_a_failed_sync_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database = tmp_path / "history.sqlite"
    sync(database, attempt(1))
    store_review_run = ReviewHistoryStore.store_review_run

    def fail_on_second(
        store: ReviewHistoryStore, run: ReviewRunCreate, *, replace_id: int | None = None
    ) -> ReviewRunRecord:
        if run.generated_review_report == "attempt 2":
            raise OSError("disk full")
        return store_review_run(store, run, replace_id=replace_id)

    monkeypatch.setattr(ReviewHistoryStore, "store_review_run", fail_on_second)

    with pytest.raises(OSError, match="disk full"):
        sync(database, attempt(1, score=10), attempt(2))

    assert [run.review_score for run in stored(database)] == [90]


def test_window_ends_at_the_newest_review_of_a_quiet_project(tmp_path: Path) -> None:
    database = tmp_path / "history.sqlite"
    sync(database, attempt(1), attempt(2))

    with ReviewHistoryStore(database) as store:
        window = ReviewWindow.latest(store, days=30)

    assert window.end_at == FIRST_ATTEMPT + timedelta(days=2)
    assert window.start_at == window.end_at - timedelta(days=30)


def test_window_of_a_review_that_came_without_a_date(tmp_path: Path) -> None:
    database = tmp_path / "history.sqlite"
    first_moment = datetime(1, 1, 1, tzinfo=UTC)  # what C# sends for an unset date
    sync(database, attempt(1).model_copy(update={"timestamp": first_moment}))

    with ReviewHistoryStore(database) as store:
        window = ReviewWindow.latest(store, days=30)

    assert window == ReviewWindow(start_at=first_moment, end_at=first_moment)


def test_window_ends_now_while_reviews_are_recent(tmp_path: Path) -> None:
    database = tmp_path / "history.sqlite"
    now = datetime.now(UTC)
    sync(database, attempt(1).model_copy(update={"timestamp": now - timedelta(days=3)}))

    with ReviewHistoryStore(database) as store:
        window = ReviewWindow.latest(store, days=30)

    assert window.end_at >= now
