"""What the history promises: no review is lost, IDs stay, totals fit, upgrades repair."""

import sqlite3
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from mr_guardian.core.dashboard import load_dashboard_data
from mr_guardian.core.dashboard_eta import DashboardEtaNotePayload
from mr_guardian.core.history_sync import HistorySyncRequest, sync_history_bundle
from mr_guardian.models.history import ReviewPolicySummary, ReviewRunCreate
from mr_guardian.models.review import LlmDeveloperProfile, LlmReviewSummary, LlmRuleMetric
from mr_guardian.storage import ReviewHistoryStore, schema
from tests.factories import REVIEWED_AT, make_developer_review, make_run, make_weekly


@contextmanager
def edited(database: Path) -> Iterator[sqlite3.Connection]:
    """Change a file behind the store's back and mark it as never upgraded."""
    with closing(sqlite3.connect(database)) as connection, connection:
        yield connection
        connection.execute("PRAGMA user_version = 0")


def metric(cost: float) -> LlmRuleMetric:
    return LlmRuleMetric(
        rule_id="R",
        provider="p",
        model="m",
        status="succeeded",
        duration_ms=1,
        estimated_cost_usd=cost,
    )


def attempt(name: str, day: int, **overrides: Any) -> ReviewRunCreate:
    """Return one attempt at MR 7; its report holds its name."""
    fields = {
        "mr_id": "7",
        "commit_sha": f"commit of {name}",
        "generated_review_report": name,
        "timestamp": REVIEWED_AT + timedelta(days=day),
    }
    return make_run(**(fields | overrides))


def names(store: ReviewHistoryStore) -> dict[int, str]:
    return {run.review_id: run.generated_review_report for run in store.recent_review_runs()}


def sync(database: Path, **content: Any) -> None:
    sync_history_bundle(HistorySyncRequest(**content), database_path=database)


# --- a sync --------------------------------------------------------------------------------


def test_a_sync_without_an_older_attempt_keeps_it(store: ReviewHistoryStore, db_path: Path) -> None:
    sync(db_path, reviews=[attempt("A", 1)])
    sync(db_path, reviews=[attempt("B", 2)])

    assert names(store) == {1: "A", 2: "B"}


def test_an_attempt_keeps_its_id_when_older_ones_arrive_later(
    store: ReviewHistoryStore, db_path: Path
) -> None:
    sync(db_path, reviews=[attempt("B", 2)])
    sync(db_path, reviews=[attempt("A", 1), attempt("B", 2)])

    assert names(store) == {1: "B", 2: "A"}


def test_a_corrected_time_updates_the_row(store: ReviewHistoryStore, db_path: Path) -> None:
    for hours in (0, 1):
        corrected = REVIEWED_AT + timedelta(hours=hours)
        runs = [
            attempt(name, day, timestamp=corrected + timedelta(days=day))
            for name, day in (("A", 1), ("B", 2))
        ]
        sync(db_path, reviews=runs)

    assert names(store) == {1: "A", 2: "B"}


def test_repeating_a_sync_keeps_weekly_and_developer_ids(
    store: ReviewHistoryStore, db_path: Path
) -> None:
    bundle = {
        "weekly": [make_weekly()],
        "developer_reviews": [make_developer_review()],
        "eta": [DashboardEtaNotePayload(message="soon")],
    }
    sync(db_path, **bundle)
    store.store_weekly_llm_review(
        make_weekly(week_start=date(2026, 5, 4), week_end=date(2026, 5, 10))
    )
    store.store_developer_llm_review(make_developer_review(developer_id="Eli"))

    sync(db_path, **bundle)

    assert {row.weekly_review_id for row in store.recent_weekly_llm_reviews()} == {1, 2}
    assert {row.developer_review_id for row in store.recent_developer_llm_reviews()} == {1, 2}
    assert len(store.recent_eta_notes()) == 1


def test_a_new_date_for_the_same_note_is_synced(store: ReviewHistoryStore, db_path: Path) -> None:
    for day in (1, 2):
        note = DashboardEtaNotePayload(message="Beta", target_date=date(2026, 7, day))
        sync(db_path, eta=[note])

    current = store.get_eta_note()
    assert current is not None
    assert current.target_date == date(2026, 7, 2)


# --- one state of the file ---------------------------------------------------------------


def test_the_newest_final_attempt_stays_final_whatever_arrives_last(
    store: ReviewHistoryStore,
) -> None:
    store.store_review_run(attempt("B", 2, is_final=True))
    store.store_review_run(attempt("A", 1, is_final=True))

    finals = [run.generated_review_report for run in store.recent_review_runs() if run.is_final]
    assert finals == ["B"]


def test_a_write_in_a_snapshot_is_an_error(store: ReviewHistoryStore) -> None:
    with pytest.raises(sqlite3.OperationalError, match="readonly"), store.snapshot():
        store.store_review_run(make_run())

    store.store_review_run(make_run())  # and afterwards the store works again
    assert len(store.recent_review_runs()) == 1


def test_a_transaction_that_reads_first_can_still_write(
    store: ReviewHistoryStore, db_path: Path
) -> None:
    with ReviewHistoryStore(db_path) as reader, store.transaction():
        store.review_count()
        with (
            closing(sqlite3.connect(db_path, timeout=0)) as rival,
            pytest.raises(sqlite3.OperationalError, match="locked"),
        ):
            rival.execute("BEGIN IMMEDIATE")

        assert reader.recent_review_runs() == []


def test_a_second_writer_waits_for_its_turn(store: ReviewHistoryStore, db_path: Path) -> None:
    ready = threading.Event()

    def write() -> int:
        with ReviewHistoryStore(db_path) as other:
            other._connection.execute("PRAGMA busy_timeout = 0")  # SQLite itself does not wait
            ready.set()
            return other.store_review_run(make_run()).review_id

    with ThreadPoolExecutor(1) as pool:
        with store.transaction():
            store.store_review_run(make_run())
            waiting = pool.submit(write)
            assert ready.wait(5)
            time.sleep(0.05)
            assert not waiting.done()

        assert waiting.result(5) == 2


def test_a_writer_does_not_wait_forever(
    store: ReviewHistoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("mr_guardian.storage.history.WAIT_SECONDS", 0.05)

    with (
        ThreadPoolExecutor(1) as pool,
        store.transaction(),
        pytest.raises(sqlite3.OperationalError, match="database is locked"),
    ):
        pool.submit(sync, Path(":memory:")).result(5)


def test_another_program_gets_half_a_minute_to_finish_its_write(db_path: Path) -> None:
    with ReviewHistoryStore(db_path) as store:
        assert store._connection.execute("PRAGMA busy_timeout").fetchone()[0] == 30_000


def test_the_numbers_of_the_activity_page_come_from_one_state(
    store: ReviewHistoryStore, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.store_review_run(make_run(triggered_rule_ids=["A"]))
    read_rules = ReviewHistoryStore.most_triggered_rules

    def rules_while_someone_deletes(reader: ReviewHistoryStore, **options: int) -> object:
        with closing(sqlite3.connect(db_path, timeout=0)) as other:
            other.execute("DELETE FROM review_runs")
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.commit()
        return read_rules(reader, **options)

    monkeypatch.setattr(ReviewHistoryStore, "most_triggered_rules", rules_while_someone_deletes)

    data = load_dashboard_data(db_path)

    assert len(data.recent_reviews) == 1
    assert data.review_count == 1


# --- totals and order --------------------------------------------------------------------


def test_most_triggered_rules_counts_reviews(store: ReviewHistoryStore) -> None:
    for rule_ids in (["A", "A", "A"], ["B"], ["B"]):
        store.store_review_run(make_run(triggered_rule_ids=rule_ids))

    counts = [(rule.rule_id, rule.trigger_count) for rule in store.most_triggered_rules()]
    assert counts == [("B", 2), ("A", 1)]


def test_replacing_metrics_updates_the_total(store: ReviewHistoryStore) -> None:
    run = store.store_review_run(make_run(llm_metrics=[metric(1.0)]))

    replaced = store.replace_llm_metrics(review_id=run.review_id, metrics=[metric(0.25)])

    assert replaced.estimated_cost_usd == 0.25


def test_the_newest_review_of_a_period_comes_first(store: ReviewHistoryStore) -> None:
    later = REVIEWED_AT + timedelta(hours=1)
    for values in ({"summary": "newer", "created_at": later}, {"summary": "older"}):
        store.store_weekly_llm_review(make_weekly(**values))
        store.store_developer_llm_review(make_developer_review(**values))

    assert [row.summary for row in store.recent_weekly_llm_reviews()] == ["newer", "older"]
    assert [row.summary for row in store.recent_developer_llm_reviews()] == ["newer", "older"]


def test_reset_also_forgets_the_oldest_note(store: ReviewHistoryStore, db_path: Path) -> None:
    with edited(db_path) as connection:
        connection.execute(
            "INSERT INTO dashboard_eta_note VALUES (1, 'old', NULL, '2026-05-01T10:00:00')"
        )

    store.reset_all()

    with ReviewHistoryStore(db_path) as upgraded:
        assert upgraded.recent_eta_notes() == []


# --- an upgrade --------------------------------------------------------------------------


def test_a_failed_upgrade_leaves_the_file_as_it_was(
    store: ReviewHistoryStore, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.store_review_run(make_run())
    with edited(db_path) as connection:
        connection.execute("UPDATE review_runs SET timestamp = '2026-05-01T12:00', high_count = -1")
    before = db_path.read_bytes()

    def fail(connection: sqlite3.Connection) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(schema, "MIGRATIONS", (*schema.MIGRATIONS, fail))
    with pytest.raises(OSError, match="disk full"):
        ReviewHistoryStore(db_path)

    assert db_path.read_bytes() == before


def test_every_table_is_repaired(store: ReviewHistoryStore, db_path: Path) -> None:
    policy = ReviewPolicySummary(
        policy_path="p", policy_version=1, enabled_rule_count=1, disabled_rule_count=1
    )
    store.store_review_run(make_run(policy_summaries=[policy]))
    store.store_developer_llm_review(make_developer_review())
    with edited(db_path) as connection:
        connection.execute("UPDATE review_policies SET enabled_rule_count = -1")
        connection.execute("UPDATE developer_llm_reviews SET estimated_cost_usd = 9e999")

    with ReviewHistoryStore(db_path) as upgraded:
        [review] = upgraded.recent_review_runs()
        assert review.policy_summaries[0].enabled_rule_count == 0
        assert upgraded.recent_developer_llm_reviews()[0].estimated_cost_usd is None


def test_an_upgrade_keeps_the_known_part_of_a_cost_total(
    store: ReviewHistoryStore, db_path: Path
) -> None:
    call: Any = {"provider": "p", "model": "m", "status": "succeeded", "duration_ms": 1}
    store.store_review_run(
        make_run(
            llm_metrics=[metric(1.0), metric(0.5)],
            llm_summary=LlmReviewSummary(estimated_cost_usd=3.25, **call),
            developer_profile=LlmDeveloperProfile(lookback_days=14, estimated_cost_usd=6.5, **call),
        )
    )
    with edited(db_path) as connection:
        connection.execute(
            "UPDATE review_llm_rule_metrics SET estimated_cost_usd = 9e999 WHERE id = 1"
        )
        connection.execute("UPDATE review_runs SET estimated_cost_usd = 9e999")

    with ReviewHistoryStore(db_path) as upgraded:
        assert upgraded.recent_review_runs()[0].estimated_cost_usd == 0.5 + 3.25 + 6.5


def test_an_upgrade_sorts_reviews_by_real_time(store: ReviewHistoryStore, db_path: Path) -> None:
    times = {"older": "2026-05-04T01:00:00+02:00", "newer": "2026-05-03T23:30:00+00:00"}
    for summary in times:
        store.store_weekly_llm_review(make_weekly(summary=summary))
        store.store_developer_llm_review(make_developer_review(summary=summary))
    with edited(db_path) as connection:
        for table in ("weekly_llm_reviews", "developer_llm_reviews"):
            connection.executemany(
                f"UPDATE {table} SET created_at = ? WHERE summary = ?",
                [(time, summary) for summary, time in times.items()],
            )

    with ReviewHistoryStore(db_path) as upgraded:
        weekly = [review.summary for review in upgraded.recent_weekly_llm_reviews()]
        developer = [review.summary for review in upgraded.recent_developer_llm_reviews()]
    assert weekly == developer == ["newer", "older"]


def test_what_an_older_version_stored_after_the_upgrade_is_repaired_too(
    store: ReviewHistoryStore, db_path: Path
) -> None:
    store.store_review_run(make_run())
    with closing(sqlite3.connect(db_path)) as connection, connection:
        # The older version creates its index again and leaves user_version alone.
        connection.execute(
            f"CREATE INDEX {schema.OLD_INDEX} ON review_evaluation_triggered_rules(rule_id)"
        )
        connection.execute(
            "UPDATE review_runs SET high_count = -1, timestamp = '2026-05-01T01:00:00+02:00'"
        )

    with ReviewHistoryStore(db_path) as again:
        assert again.recent_review_runs()[0].high_count == 0
        assert again.daily_activity()[0].date == "2026-04-30"


def test_reviews_with_a_blank_ticket_belong_to_no_ticket(
    store: ReviewHistoryStore, db_path: Path
) -> None:
    for blank in ("", " "):
        names = {"ticket_key": blank, "mr_id": blank, "commit_sha": blank}
        run = store.store_review_run(make_run(**names, is_final=True))
        assert (run.ticket_key, run.mr_id, run.commit_sha) == (None, None, None)
    assert [run.is_final for run in store.recent_review_runs()] == [True, True]

    with edited(db_path) as connection:
        connection.execute("UPDATE review_runs SET ticket_key = '', mr_id = ' ', commit_sha = ''")

    with ReviewHistoryStore(db_path) as upgraded:
        found = upgraded.recent_review_runs()
    assert {(run.ticket_key, run.mr_id, run.commit_sha) for run in found} == {(None, None, None)}


def test_a_policy_version_may_be_a_date_and_time(store: ReviewHistoryStore, db_path: Path) -> None:
    version = 2026_06_01_12_30_00
    policy = ReviewPolicySummary(
        policy_path="p", policy_version=version, enabled_rule_count=1, disabled_rule_count=0
    )
    store.store_review_run(make_run(policy_version=version, policy_summaries=[policy]))
    with edited(db_path):
        pass  # the upgrade must not take it for a senseless number

    with ReviewHistoryStore(db_path) as upgraded:
        [run] = upgraded.recent_review_runs()
    assert run.policy_version == run.policy_summaries[0].policy_version == version


def test_only_the_newest_note_is_carried_over(store: ReviewHistoryStore, db_path: Path) -> None:
    with edited(db_path) as connection:
        connection.execute(
            "INSERT INTO dashboard_eta_note VALUES (1, 'old', NULL, '2026-05-01T10:00:00')"
        )
        connection.execute(
            "INSERT INTO dashboard_eta_notes (message, created_at) "
            "VALUES ('new', '2026-05-02T10:00:00')"
        )

    with ReviewHistoryStore(db_path) as upgraded:
        assert [note.message for note in upgraded.recent_eta_notes()] == ["new"]


def test_the_old_project_name_becomes_the_scope(tmp_path: Path) -> None:
    path = tmp_path / "old.sqlite"
    counts = ", ".join(
        f"{name} INTEGER NOT NULL DEFAULT 0"
        for name in (
            "blocking_count",
            "high_count",
            "warning_count",
            "info_count",
            "changed_file_count",
            "changed_line_count",
        )
    )
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "CREATE TABLE review_runs (review_id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "timestamp TEXT NOT NULL, project_name TEXT NOT NULL, branch_name TEXT NOT NULL, "
            f"mr_id TEXT, commit_sha TEXT, policy_version INTEGER NOT NULL, {counts}, "
            "risk TEXT NOT NULL, generated_review_report TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO review_runs (timestamp, project_name, branch_name, policy_version, risk, "
            "generated_review_report) VALUES ('2026-05-01T12:00:00', 'my-game', 'main', 1, "
            "'none', 'r')"
        )

    with ReviewHistoryStore(path) as upgraded:
        assert upgraded.recent_review_runs()[0].review_scope == "my-game"
