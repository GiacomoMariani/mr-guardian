"""A database written by an older version opens, sorts and filters like a new one."""

import sqlite3
from contextlib import closing
from datetime import timedelta
from pathlib import Path

import pytest

from mr_guardian.core.lead_dashboard import load_lead_dashboard_summary
from mr_guardian.models.review import Finding, FindingCounts, LlmRuleMetric, ReviewEvaluation
from mr_guardian.storage import ReviewHistoryStore
from mr_guardian.storage.schema import MIGRATIONS
from tests.factories import REVIEWED_AT, make_run, make_weekly


def rewrite(database: Path, *statements: str) -> None:
    """Change stored values the way older versions left them, before this upgrade existed."""
    with closing(sqlite3.connect(database)) as connection, connection:
        for statement in statements:
            connection.execute(statement)
        connection.execute("PRAGMA user_version = 2")


@pytest.mark.parametrize("stored", ["2026-05-01T12:00:00", "2026-05-01T14:00:00+02:00"])
def test_a_time_without_utc_is_found_where_it_belongs(
    store: ReviewHistoryStore, db_path: Path, stored: str
) -> None:
    store.store_review_run(make_run(ticket_key="TK-OLD"))
    store.store_review_run(
        make_run(ticket_key="TK-NEW", timestamp=REVIEWED_AT + timedelta(hours=1))
    )
    rewrite(db_path, f"UPDATE review_runs SET timestamp = '{stored}' WHERE ticket_key = 'TK-OLD'")

    with ReviewHistoryStore(db_path) as upgraded:
        [at_noon] = upgraded.review_runs_between(start_at=REVIEWED_AT, end_at=REVIEWED_AT)
        newest_first = upgraded.recent_review_runs()

    assert (at_noon.ticket_key, at_noon.timestamp) == ("TK-OLD", REVIEWED_AT)
    assert [run.ticket_key for run in newest_first] == ["TK-NEW", "TK-OLD"]


@pytest.mark.parametrize("stored", ["0001-01-01T00:00:00+05:00", "9999-12-31T23:59:59-05:00"])
def test_a_time_outside_the_utc_calendar_keeps_its_clock_time(
    store: ReviewHistoryStore, db_path: Path, stored: str
) -> None:
    store.store_review_run(make_run())
    rewrite(db_path, f"UPDATE review_runs SET timestamp = '{stored}'")

    with ReviewHistoryStore(db_path) as upgraded:
        [run] = upgraded.recent_review_runs()

    assert run.timestamp.isoformat() == f"{stored[:19]}+00:00"


def test_one_unreadable_time_does_not_lock_the_whole_file(
    store: ReviewHistoryStore, db_path: Path
) -> None:
    store.store_review_run(make_run(ticket_key="TK-FINE"))
    store.store_review_run(make_run(ticket_key="TK-ODD"))
    rewrite(db_path, "UPDATE review_runs SET timestamp = 'soon' WHERE ticket_key = 'TK-ODD'")

    with ReviewHistoryStore(db_path) as upgraded:
        fine = upgraded.review_run(1)

    assert fine is not None
    assert fine.ticket_key == "TK-FINE"


def test_numbers_no_model_accepts_are_cleared(store: ReviewHistoryStore, db_path: Path) -> None:
    finding = Finding(rule_id="R", severity="info", message="m", source="s", line_number=3)
    metric = LlmRuleMetric(
        rule_id="R", provider="p", model="m", status="succeeded", duration_ms=5, output_tokens=7
    )
    coding = ReviewEvaluation(evaluation="coding", risk="info", counts=FindingCounts(info=1))
    store.store_review_run(make_run(findings=[finding], llm_metrics=[metric], evaluations=[coding]))
    store.store_weekly_llm_review(make_weekly())
    rewrite(
        db_path,
        "UPDATE review_runs SET changed_line_count = -4",
        "UPDATE review_findings SET line_number = -1",
        "UPDATE review_evaluations SET warning_count = -2",
        "UPDATE review_llm_rule_metrics SET estimated_cost_usd = 9e999, duration_ms = -5",
        "UPDATE weekly_llm_reviews SET mr_count = -1, estimated_cost_usd = 2e12",
    )

    with ReviewHistoryStore(db_path) as upgraded:
        [run] = upgraded.recent_review_runs()
        [week] = upgraded.recent_weekly_llm_reviews()

    assert (run.changed_line_count, run.findings[0].line_number) == (0, None)
    assert (run.llm_metrics[0].estimated_cost_usd, run.llm_metrics[0].duration_ms) == (None, 0)
    assert run.llm_metrics[0].output_tokens == 7
    assert run.evaluations[0].counts == FindingCounts(info=1)
    assert (week.mr_count, week.estimated_cost_usd, week.score) == (0, None, 81)


def test_blank_references_are_cleared(store: ReviewHistoryStore, db_path: Path) -> None:
    store.store_review_run(make_run())
    rewrite(db_path, "UPDATE review_runs SET ticket_key = '', mr_id = '  ', commit_sha = ''")

    ReviewHistoryStore(db_path).close()

    with closing(sqlite3.connect(db_path)) as connection:  # a sync compares them in SQL
        found = connection.execute("SELECT ticket_key, mr_id, commit_sha FROM review_runs")
        assert found.fetchall() == [(None, None, None)]


def test_a_file_from_before_prompt_caching_gets_its_columns(
    store: ReviewHistoryStore, db_path: Path
) -> None:
    store.close()
    columns = {
        "review_runs": ("llm_summary_", "developer_profile_"),
        "review_llm_rule_metrics": ("",),
        "weekly_llm_reviews": ("",),
        "developer_llm_reviews": ("",),
    }
    names = [
        (table, f"{prefix}{name}")
        for table, prefixes in columns.items()
        for prefix in prefixes
        for name in ("cached_input_tokens", "cache_savings_usd")
    ]
    rewrite(
        db_path,
        *(f"ALTER TABLE {table} DROP COLUMN {name}" for table, name in names),
        "PRAGMA user_version = 4",
    )

    ReviewHistoryStore(db_path).close()

    with closing(sqlite3.connect(db_path)) as connection:
        for table, name in names:
            assert connection.execute(f"SELECT {name} FROM {table}").fetchall() == []


def test_an_upgrade_happens_once(store: ReviewHistoryStore, db_path: Path) -> None:
    store.store_review_run(make_run())

    with closing(sqlite3.connect(db_path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (len(MIGRATIONS),)
    before = db_path.read_bytes()
    ReviewHistoryStore(db_path).close()

    assert db_path.read_bytes() == before


def test_lead_data_comes_from_one_state_of_the_database(
    store: ReviewHistoryStore, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.store_review_run(make_run())
    read_attempts = ReviewHistoryStore.review_attempts

    def attempts_while_someone_deletes(reader: ReviewHistoryStore, **window: object) -> object:
        with closing(sqlite3.connect(db_path, timeout=0)) as other:
            other.execute("DELETE FROM review_runs")
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.commit()
        return read_attempts(reader, **window)  # type: ignore[arg-type]

    monkeypatch.setattr(ReviewHistoryStore, "review_attempts", attempts_while_someone_deletes)

    [developer] = load_lead_dashboard_summary(db_path, days=30).developers

    assert (developer.review_request_count, developer.average_attempts_per_ticket) == (1, 1.0)
