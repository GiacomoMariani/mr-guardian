import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from mr_guardian.models.developer_review import DeveloperLlmReviewCreate
from mr_guardian.models.history import ReviewPolicySummary, ReviewRunCreate, WeeklyCost
from mr_guardian.models.review import (
    Finding,
    FindingCounts,
    LlmDeveloperProfile,
    LlmReviewSummary,
    LlmRuleMetric,
    ReviewEvaluation,
)
from mr_guardian.models.weekly_review import WeeklyLlmReviewCreate
from mr_guardian.storage import ReviewHistoryStore, ReviewNotFoundError
from tests.factories import make_developer_review, make_weekly


def make_review_run(
    *,
    review_scope: str = "local-all-policies",
    branch_name: str = "feature/reporting",
    developer_id: str = "Test User",
    ticket_key: str | None = None,
    triggered_rule_ids: list[str] | None = None,
    llm_metrics: list[LlmRuleMetric] | None = None,
    llm_summary: LlmReviewSummary | None = None,
    developer_profile: LlmDeveloperProfile | None = None,
    evaluations: list[ReviewEvaluation] | None = None,
    findings: list[Finding] | None = None,
    policy_summaries: list[ReviewPolicySummary] | None = None,
    timestamp: datetime | None = None,
    is_final: bool = False,
) -> ReviewRunCreate:
    rule_ids = triggered_rule_ids or ["PYTHON-PRINT-001"]
    return ReviewRunCreate(
        review_scope=review_scope,
        branch_name=branch_name,
        developer_id=developer_id,
        ticket_key=ticket_key,
        is_final=is_final,
        mr_id="42",
        commit_sha="abc123",
        policy_version=1,
        risk="warning",
        blocking_count=0,
        high_count=0,
        warning_count=len(rule_ids),
        info_count=0,
        changed_file_count=3,
        changed_line_count=12,
        findings=findings or [],
        triggered_rule_ids=rule_ids,
        evaluations=evaluations
        or [
            ReviewEvaluation(
                evaluation="coding",
                risk="warning",
                counts=FindingCounts(warning=len(rule_ids)),
                triggered_rule_ids=rule_ids,
            ),
            ReviewEvaluation(
                evaluation="mr_structure",
                risk="none",
                counts=FindingCounts(),
                triggered_rule_ids=[],
            ),
        ],
        llm_metrics=llm_metrics or [],
        llm_summary=llm_summary,
        developer_profile=developer_profile,
        policy_summaries=policy_summaries or [],
        generated_review_report="## MR Guardian Review\n",
        timestamp=timestamp,
    )


def table_names(database_path: Path) -> set[str]:
    with closing(sqlite3.connect(database_path)) as connection, connection:
        rows = connection.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type = 'table'
            """
        ).fetchall()
    return {str(row[0]) for row in rows}


def test_creates_sqlite_database(tmp_path: Path) -> None:
    database_path = tmp_path / "history.sqlite"
    store = ReviewHistoryStore(database_path)

    store.initialize_schema()
    store.close()

    assert database_path.exists()


def test_initializes_schema(tmp_path: Path) -> None:
    database_path = tmp_path / "history.sqlite"
    store = ReviewHistoryStore(database_path)

    store.initialize_schema()
    store.close()

    assert {
        "review_runs",
        "triggered_rules",
        "review_findings",
        "review_policies",
        "review_llm_rule_metrics",
        "review_evaluations",
        "review_evaluation_triggered_rules",
        "dashboard_eta_note",
        "weekly_llm_reviews",
    }.issubset(table_names(database_path))


def test_stores_and_reads_weekly_llm_reviews(tmp_path: Path) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")

    older = store.store_weekly_llm_review(
        WeeklyLlmReviewCreate(
            week_start=date(2026, 5, 25),
            week_end=date(2026, 5, 31),
            created_at=datetime(2026, 5, 31, 18, tzinfo=UTC),
            result="needs_attention",
            score=67,
            summary="Older weekly review.",
            mr_count=8,
            developer_count=3,
            ticket_count=5,
            approved_ticket_count=2,
            observed_ticket_count=3,
            blocking_review_count=1,
            high_risk_review_count=1,
            warning_review_count=2,
            info_review_count=4,
            top_risks=["Metadata issues are repeating."],
            recommended_actions=["Fix MR templates."],
            provider="openai",
            model="gpt-4.1-mini",
            input_tokens=100,
            output_tokens=20,
            total_tokens=120,
            estimated_cost_usd=0.001,
        )
    )
    latest = store.store_weekly_llm_review(
        WeeklyLlmReviewCreate(
            week_start=date(2026, 6, 1),
            week_end=date(2026, 6, 7),
            created_at=datetime(2026, 6, 7, 18, tzinfo=UTC),
            result="on_track",
            score=84,
            summary="Latest weekly review.",
            mr_count=12,
            developer_count=4,
            ticket_count=7,
            approved_ticket_count=5,
            observed_ticket_count=2,
            blocking_review_count=0,
            high_risk_review_count=1,
            warning_review_count=3,
            info_review_count=8,
            top_risks=["One high-risk review remains."],
            recommended_actions=["Prioritize the high-risk ticket."],
            provider="openai",
            model="gpt-4.1-mini",
            input_tokens=1200,
            output_tokens=240,
            total_tokens=1440,
            estimated_cost_usd=0.0031,
            currency="usd",
        )
    )

    found = store.latest_weekly_llm_review()
    recent = store.recent_weekly_llm_reviews()
    found_by_id = store.find_weekly_llm_review(older.weekly_review_id)
    missing = store.find_weekly_llm_review(999)
    store.close()

    assert older.weekly_review_id == 1
    assert latest.weekly_review_id == 2
    assert found is not None
    assert found.weekly_review_id == latest.weekly_review_id
    assert found.result == "on_track"
    assert found.score == 84
    assert found.currency == "USD"
    assert found.top_risks == ["One high-risk review remains."]
    assert found.recommended_actions == ["Prioritize the high-risk ticket."]
    # recent_weekly_llm_reviews lists every stored review, newest first
    assert [r.weekly_review_id for r in recent] == [
        latest.weekly_review_id,
        older.weekly_review_id,
    ]
    # find_weekly_llm_review returns the row, or None when it does not exist
    assert found_by_id is not None
    assert found_by_id.summary == "Older weekly review."
    assert missing is None


def test_reads_empty_weekly_llm_review_history() -> None:
    store = ReviewHistoryStore(":memory:")

    record = store.latest_weekly_llm_review()
    store.close()

    assert record is None


def test_stores_review_run(tmp_path: Path) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")

    record = store.store_review_run(make_review_run())
    store.close()

    assert record.review_id == 1
    assert record.review_scope == "local-all-policies"
    assert record.branch_name == "feature/reporting"
    assert record.developer_id == "Test User"
    assert record.ticket_key is None
    assert record.mr_id == "42"
    assert record.commit_sha == "abc123"
    assert record.risk == "warning"
    assert record.warning_count == 1
    assert record.review_score == 95
    assert record.changed_file_count == 3
    assert record.changed_line_count == 12
    assert record.findings == []
    assert record.policy_summaries == []
    assert record.evaluations[0].evaluation == "coding"
    assert record.evaluations[0].risk == "warning"
    assert record.evaluations[0].triggered_rule_ids == ["PYTHON-PRINT-001"]
    assert record.llm_summary is None
    assert record.developer_profile is None
    assert record.generated_review_report == "## MR Guardian Review\n"


def test_migrates_existing_history_database(tmp_path: Path) -> None:
    database_path = tmp_path / "history.sqlite"
    with closing(sqlite3.connect(database_path)) as connection, connection:
        connection.executescript(
            """
            CREATE TABLE review_runs (
                review_id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                project_name TEXT NOT NULL,
                branch_name TEXT NOT NULL,
                mr_id TEXT,
                commit_sha TEXT,
                policy_version INTEGER NOT NULL,
                risk TEXT NOT NULL,
                blocking_count INTEGER NOT NULL,
                high_count INTEGER NOT NULL,
                warning_count INTEGER NOT NULL,
                info_count INTEGER NOT NULL,
                changed_file_count INTEGER NOT NULL,
                changed_line_count INTEGER NOT NULL,
                generated_review_report TEXT NOT NULL
            );

            CREATE TABLE triggered_rules (
                review_id INTEGER NOT NULL,
                rule_id TEXT NOT NULL,
                FOREIGN KEY (review_id) REFERENCES review_runs(review_id) ON DELETE CASCADE
            );
            """
        )

    store = ReviewHistoryStore(database_path)
    record = store.store_review_run(make_review_run())
    store.close()

    assert record.developer_id == "Test User"
    assert record.review_scope == "local-all-policies"
    assert record.ticket_key is None
    assert record.review_score == 95
    assert {evaluation.evaluation for evaluation in record.evaluations} == {
        "coding",
        "mr_structure",
    }


def test_migrates_existing_rows_with_review_score(tmp_path: Path) -> None:
    database_path = tmp_path / "history.sqlite"
    with closing(sqlite3.connect(database_path)) as connection, connection:
        connection.executescript(
            """
            CREATE TABLE review_runs (
                review_id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                review_scope TEXT NOT NULL,
                branch_name TEXT NOT NULL,
                developer_id TEXT NOT NULL DEFAULT 'unknown',
                mr_id TEXT,
                commit_sha TEXT,
                policy_version INTEGER NOT NULL,
                risk TEXT NOT NULL,
                blocking_count INTEGER NOT NULL,
                high_count INTEGER NOT NULL,
                warning_count INTEGER NOT NULL,
                info_count INTEGER NOT NULL,
                changed_file_count INTEGER NOT NULL,
                changed_line_count INTEGER NOT NULL,
                generated_review_report TEXT NOT NULL
            );

            INSERT INTO review_runs (
                timestamp,
                review_scope,
                branch_name,
                developer_id,
                mr_id,
                commit_sha,
                policy_version,
                risk,
                blocking_count,
                high_count,
                warning_count,
                info_count,
                changed_file_count,
                changed_line_count,
                generated_review_report
            )
            VALUES (
                '2026-05-25T10:00:00+00:00',
                'gitlab-webhook',
                'refs/remotes/origin/main',
                'Jane Developer',
                '42',
                'abc123',
                1,
                'blocking',
                1,
                1,
                2,
                3,
                4,
                20,
                '## MR Guardian Review'
            );

            CREATE TABLE triggered_rules (
                review_id INTEGER NOT NULL,
                rule_id TEXT NOT NULL,
                FOREIGN KEY (review_id) REFERENCES review_runs(review_id) ON DELETE CASCADE
            );
            """
        )

    store = ReviewHistoryStore(database_path)
    migrated_run = store.review_run(1)
    store.close()

    assert migrated_run is not None
    assert migrated_run.ticket_key is None
    assert migrated_run.review_score == 37
    assert migrated_run.llm_summary is None
    assert migrated_run.developer_profile is None


def test_stores_triggered_rule_ids(tmp_path: Path) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")

    record = store.store_review_run(
        make_review_run(triggered_rule_ids=["PYTHON-PRINT-001", "CSHARP-DEBUG-001"])
    )
    store.close()

    assert record.triggered_rule_ids == ["PYTHON-PRINT-001", "CSHARP-DEBUG-001"]


def test_stores_structured_findings(tmp_path: Path) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")

    record = store.store_review_run(
        make_review_run(
            findings=[
                Finding(
                    rule_id="PYTHON-PRINT-001",
                    severity="warning",
                    message="print calls should be replaced with logging.",
                    source="python-policy.yml#PYTHON-PRINT-001",
                    evaluation="coding",
                    rule_type="deterministic",
                    file_path=Path("mr_guardian/example.py"),
                    line_number=4,
                )
            ]
        )
    )
    found_run = store.review_run(record.review_id)
    store.close()

    assert found_run is not None
    assert len(found_run.findings) == 1
    assert found_run.findings[0].rule_id == "PYTHON-PRINT-001"
    assert found_run.findings[0].file_path == Path("mr_guardian/example.py")
    assert found_run.findings[0].line_number == 4


def test_stores_policy_summaries(tmp_path: Path) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")

    record = store.store_review_run(
        make_review_run(
            policy_summaries=[
                ReviewPolicySummary(
                    policy_path="sources/yaml/python-policy.yml",
                    policy_version=1,
                    enabled_rule_count=2,
                    disabled_rule_count=1,
                )
            ]
        )
    )
    found_run = store.review_run(record.review_id)
    store.close()

    assert found_run is not None
    assert len(found_run.policy_summaries) == 1
    assert found_run.policy_summaries[0].policy_path == "sources/yaml/python-policy.yml"
    assert found_run.policy_summaries[0].enabled_rule_count == 2
    assert found_run.policy_summaries[0].disabled_rule_count == 1


def test_stores_ticket_key_and_review_score(tmp_path: Path) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")

    record = store.store_review_run(
        make_review_run(
            ticket_key="TK-234",
            triggered_rule_ids=["PYTHON-PRINT-001", "CSHARP-DEBUG-001"],
        )
    )
    store.close()

    assert record.ticket_key == "TK-234"
    assert record.review_score == 90


def test_stores_review_finality_flag(tmp_path: Path) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")

    stored = store.store_review_run(make_review_run(ticket_key="TK-234", is_final=True))
    found = store.review_run(stored.review_id)
    store.close()

    assert stored.is_final is True
    assert found is not None
    assert found.is_final is True


def test_sets_review_finality_and_clears_other_final_ticket_reviews(
    tmp_path: Path,
) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")
    first = store.store_review_run(make_review_run(ticket_key="TK-234", is_final=True))
    second = store.store_review_run(make_review_run(ticket_key="TK-234"))
    other_ticket = store.store_review_run(make_review_run(ticket_key="TK-999", is_final=True))

    updated, cleared_review_ids = store.set_review_finality(
        review_id=second.review_id,
        is_final=True,
    )
    first_after = store.review_run(first.review_id)
    other_after = store.review_run(other_ticket.review_id)
    store.close()

    assert updated.review_id == second.review_id
    assert updated.is_final is True
    assert cleared_review_ids == [first.review_id]
    assert first_after is not None
    assert first_after.is_final is False
    assert other_after is not None
    assert other_after.is_final is True


def test_sets_review_finality_for_unlinked_review_without_clearing_other_reviews(
    tmp_path: Path,
) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")
    first = store.store_review_run(make_review_run(ticket_key=None, is_final=True))
    second = store.store_review_run(make_review_run(ticket_key=None))

    updated, cleared_review_ids = store.set_review_finality(
        review_id=second.review_id,
        is_final=True,
    )
    first_after = store.review_run(first.review_id)
    store.close()

    assert updated.is_final is True
    assert cleared_review_ids == []
    assert first_after is not None
    assert first_after.is_final is True


def test_unsets_review_finality(tmp_path: Path) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")
    stored = store.store_review_run(make_review_run(ticket_key="TK-234", is_final=True))

    updated, cleared_review_ids = store.set_review_finality(
        review_id=stored.review_id,
        is_final=False,
    )
    store.close()

    assert updated.is_final is False
    assert cleared_review_ids == []


def test_setting_review_finality_for_missing_review_raises_key_error(
    tmp_path: Path,
) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")

    try:
        with pytest.raises(ReviewNotFoundError, match=r"Review 999 was not found\."):
            store.set_review_finality(review_id=999, is_final=True)
    finally:
        store.close()


def test_stores_llm_rule_metrics(tmp_path: Path) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")

    record = store.store_review_run(
        make_review_run(
            llm_metrics=[
                LlmRuleMetric(
                    rule_id="PYTHON-DESIGN-LLM-001",
                    provider="openai",
                    model="gpt-4.1-mini",
                    status="succeeded",
                    duration_ms=1420,
                    input_tokens=1200,
                    output_tokens=80,
                    total_tokens=1280,
                ),
                LlmRuleMetric(
                    rule_id="AI-CODE-LLM-001",
                    provider="openai",
                    model="gpt-4.1-mini",
                    status="rate_limited",
                    duration_ms=380,
                    error_message="LLM provider rate limit reached.",
                ),
            ]
        )
    )
    found_run = store.review_run(record.review_id)
    store.close()

    assert found_run is not None
    assert found_run.llm_metrics[0].rule_id == "PYTHON-DESIGN-LLM-001"
    assert found_run.llm_metrics[0].input_tokens == 1200
    assert found_run.llm_metrics[0].total_tokens == 1280
    assert found_run.llm_metrics[1].status == "rate_limited"
    assert found_run.llm_metrics[1].input_tokens is None
    assert found_run.llm_metrics[1].error_message == "LLM provider rate limit reached."


def test_stores_and_rolls_up_llm_cost(tmp_path: Path) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")

    record = store.store_review_run(
        make_review_run(
            llm_metrics=[
                LlmRuleMetric(
                    rule_id="PYTHON-DESIGN-LLM-001",
                    provider="openai",
                    model="gpt-4.1-mini",
                    status="succeeded",
                    duration_ms=1420,
                    input_tokens=1200,
                    output_tokens=80,
                    total_tokens=1280,
                    estimated_cost_usd=0.0006,
                ),
            ],
            llm_summary=LlmReviewSummary(
                status="succeeded",
                provider="openai",
                model="gpt-4.1-mini",
                duration_ms=820,
                text="Review summary.",
                score=80,
                input_tokens=300,
                output_tokens=40,
                total_tokens=340,
                estimated_cost_usd=0.0002,
            ),
        )
    )
    found_run = store.review_run(record.review_id)
    store.close()

    assert found_run is not None
    assert found_run.llm_metrics[0].estimated_cost_usd == 0.0006
    assert found_run.llm_summary is not None
    assert found_run.llm_summary.estimated_cost_usd == 0.0002
    assert found_run.currency == "USD"
    # Review-level rollup is the sum of every priced per-call cost.
    assert found_run.estimated_cost_usd == 0.0008


def test_rollup_is_none_without_priced_components(tmp_path: Path) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")
    record = store.store_review_run(make_review_run())
    store.close()

    assert record.estimated_cost_usd is None
    assert record.currency == "USD"


def test_developer_profile_cost_adds_to_rollup(tmp_path: Path) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")
    record = store.store_review_run(
        make_review_run(
            llm_metrics=[
                LlmRuleMetric(
                    rule_id="R1",
                    provider="openai",
                    model="gpt-4.1-mini",
                    status="succeeded",
                    duration_ms=10,
                    input_tokens=100,
                    output_tokens=10,
                    total_tokens=110,
                    estimated_cost_usd=0.0005,
                ),
            ],
        )
    )
    # Before the profile is attached, the rollup covers only the rule metric.
    assert record.estimated_cost_usd == 0.0005

    updated = store.update_developer_profile(
        review_id=record.review_id,
        developer_profile=LlmDeveloperProfile(
            status="succeeded",
            provider="openai",
            model="gpt-4.1-mini",
            duration_ms=900,
            lookback_days=30,
            text="Profile.",
            input_tokens=500,
            output_tokens=60,
            total_tokens=560,
            estimated_cost_usd=0.0003,
        ),
    )
    store.close()

    assert updated.developer_profile is not None
    assert updated.developer_profile.estimated_cost_usd == 0.0003
    # Attaching the profile recomputes the rollup to include its cost.
    assert updated.estimated_cost_usd == 0.0008


def test_migrates_cost_columns_on_existing_database(tmp_path: Path) -> None:
    database_path = tmp_path / "history.sqlite"
    with closing(sqlite3.connect(database_path)) as connection, connection:
        connection.executescript(
            """
            CREATE TABLE review_runs (
                review_id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                review_scope TEXT NOT NULL,
                branch_name TEXT NOT NULL,
                developer_id TEXT NOT NULL DEFAULT 'unknown',
                mr_id TEXT,
                commit_sha TEXT,
                policy_version INTEGER NOT NULL,
                risk TEXT NOT NULL,
                blocking_count INTEGER NOT NULL,
                high_count INTEGER NOT NULL,
                warning_count INTEGER NOT NULL,
                info_count INTEGER NOT NULL,
                changed_file_count INTEGER NOT NULL,
                changed_line_count INTEGER NOT NULL,
                generated_review_report TEXT NOT NULL
            );

            CREATE TABLE review_llm_rule_metrics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                review_id INTEGER NOT NULL,
                rule_id TEXT NOT NULL,
                provider TEXT NOT NULL,
                model TEXT NOT NULL,
                status TEXT NOT NULL,
                duration_ms INTEGER NOT NULL,
                input_tokens INTEGER,
                output_tokens INTEGER,
                total_tokens INTEGER,
                error_message TEXT,
                FOREIGN KEY (review_id) REFERENCES review_runs(review_id) ON DELETE CASCADE
            );
            """
        )

    store = ReviewHistoryStore(database_path)
    record = store.store_review_run(
        make_review_run(
            llm_metrics=[
                LlmRuleMetric(
                    rule_id="PYTHON-DESIGN-LLM-001",
                    provider="openai",
                    model="gpt-4.1-mini",
                    status="succeeded",
                    duration_ms=1420,
                    input_tokens=1200,
                    output_tokens=80,
                    total_tokens=1280,
                    estimated_cost_usd=0.0006,
                ),
            ],
        )
    )
    found_run = store.review_run(record.review_id)
    store.close()

    # review_llm_rule_metrics gained estimated_cost_usd; review_runs gained the rollup +
    # currency columns — all via additive migration on the pre-existing database.
    assert found_run is not None
    assert found_run.llm_metrics[0].estimated_cost_usd == 0.0006
    assert found_run.estimated_cost_usd == 0.0006
    assert found_run.currency == "USD"


def test_stores_llm_review_summary(tmp_path: Path) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")

    record = store.store_review_run(
        make_review_run(
            llm_summary=LlmReviewSummary(
                status="succeeded",
                provider="openai",
                model="gpt-4.1-mini",
                duration_ms=820,
                text="Review summary.",
                score=78,
                input_tokens=300,
                output_tokens=40,
                total_tokens=340,
            )
        )
    )
    found_run = store.review_run(record.review_id)
    store.close()

    assert found_run is not None
    assert found_run.llm_summary is not None
    assert found_run.llm_summary.status == "succeeded"
    assert found_run.llm_summary.provider == "openai"
    assert found_run.llm_summary.model == "gpt-4.1-mini"
    assert found_run.llm_summary.duration_ms == 820
    assert found_run.llm_summary.text == "Review summary."
    assert found_run.llm_summary.score == 78
    assert found_run.llm_summary.input_tokens == 300
    assert found_run.llm_summary.output_tokens == 40
    assert found_run.llm_summary.total_tokens == 340


def test_stores_failed_llm_review_summary(tmp_path: Path) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")

    record = store.store_review_run(
        make_review_run(
            llm_summary=LlmReviewSummary(
                status="failed",
                provider="openai",
                model="gpt-4.1-mini",
                duration_ms=120,
                error_message="provider unavailable",
            )
        )
    )
    found_run = store.review_run(record.review_id)
    store.close()

    assert found_run is not None
    assert found_run.llm_summary is not None
    assert found_run.llm_summary.status == "failed"
    assert found_run.llm_summary.text is None
    assert found_run.llm_summary.score is None
    assert found_run.llm_summary.error_message == "provider unavailable"


def test_stores_developer_profile_snapshot(tmp_path: Path) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")

    record = store.store_review_run(
        make_review_run(
            developer_profile=LlmDeveloperProfile(
                status="succeeded",
                provider="openai",
                model="gpt-4.1-mini",
                duration_ms=950,
                lookback_days=30,
                text="Jane is improving review readiness across recent tickets.",
                input_tokens=500,
                output_tokens=60,
                total_tokens=560,
            )
        )
    )
    found_run = store.review_run(record.review_id)
    store.close()

    assert found_run is not None
    assert found_run.developer_profile is not None
    assert found_run.developer_profile.status == "succeeded"
    assert found_run.developer_profile.provider == "openai"
    assert found_run.developer_profile.model == "gpt-4.1-mini"
    assert found_run.developer_profile.duration_ms == 950
    assert found_run.developer_profile.lookback_days == 30
    assert (
        found_run.developer_profile.text
        == "Jane is improving review readiness across recent tickets."
    )
    assert found_run.developer_profile.total_tokens == 560


def test_updates_developer_profile_snapshot(tmp_path: Path) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")
    record = store.store_review_run(make_review_run())

    updated = store.update_developer_profile(
        review_id=record.review_id,
        developer_profile=LlmDeveloperProfile(
            status="failed",
            provider="openai",
            model="gpt-4.1-mini",
            duration_ms=100,
            lookback_days=14,
            error_message="provider unavailable",
        ),
    )
    store.close()

    assert updated.developer_profile is not None
    assert updated.developer_profile.status == "failed"
    assert updated.developer_profile.text is None
    assert updated.developer_profile.lookback_days == 14
    assert updated.developer_profile.error_message == "provider unavailable"


def test_stores_evaluation_summaries(tmp_path: Path) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")

    record = store.store_review_run(
        make_review_run(
            evaluations=[
                ReviewEvaluation(
                    evaluation="coding",
                    risk="warning",
                    counts=FindingCounts(warning=2),
                    triggered_rule_ids=["PYTHON-PRINT-001", "CSHARP-DEBUG-001"],
                ),
                ReviewEvaluation(
                    evaluation="mr_structure",
                    risk="high",
                    counts=FindingCounts(high=1),
                    triggered_rule_ids=["SIZE-FILES-001"],
                ),
            ]
        )
    )
    found_run = store.review_run(record.review_id)
    store.close()

    assert found_run is not None
    assert found_run.evaluations[0].evaluation == "coding"
    assert found_run.evaluations[0].risk == "warning"
    assert found_run.evaluations[0].counts.warning == 2
    assert found_run.evaluations[0].triggered_rule_ids == [
        "PYTHON-PRINT-001",
        "CSHARP-DEBUG-001",
    ]
    assert found_run.evaluations[1].evaluation == "mr_structure"
    assert found_run.evaluations[1].risk == "high"
    assert found_run.evaluations[1].triggered_rule_ids == ["SIZE-FILES-001"]


def test_reads_recent_review_runs(tmp_path: Path) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")
    old_timestamp = datetime(2026, 5, 21, tzinfo=UTC)
    new_timestamp = old_timestamp + timedelta(days=1)

    store.store_review_run(make_review_run(branch_name="old", timestamp=old_timestamp))
    store.store_review_run(make_review_run(branch_name="new", timestamp=new_timestamp))

    recent_runs = store.recent_review_runs(limit=1)
    store.close()

    assert len(recent_runs) == 1
    assert recent_runs[0].branch_name == "new"


def test_a_commit_by_another_process_never_mixes_two_states_of_a_review(tmp_path: Path) -> None:
    database_path = tmp_path / "history.sqlite"
    with ReviewHistoryStore(database_path) as store:
        stored = store.store_review_run(make_review_run())
        other = sqlite3.connect(database_path, timeout=0)

        def delete_before_the_child_rows_are_read(statement: str) -> None:
            if "FROM triggered_rules" in statement:
                try:
                    other.execute("DELETE FROM triggered_rules")
                    other.commit()
                except sqlite3.OperationalError:
                    other.rollback()  # the reader still holds its snapshot

        store._connection.set_trace_callback(delete_before_the_child_rows_are_read)
        assert store.review_run(stored.review_id) == stored

        store._connection.set_trace_callback(None)
        other.execute("DELETE FROM triggered_rules")
        other.commit()  # and lets go of it as soon as the read is complete
        other.close()


def test_reads_scores_without_the_full_records(tmp_path: Path) -> None:
    with ReviewHistoryStore(tmp_path / "history.sqlite") as store:
        for developer_id, day in (("dan", 3), ("jack", 2), ("dan", 1)):
            timestamp = datetime(2026, 5, day, tzinfo=UTC)
            store.store_review_run(make_review_run(developer_id=developer_id, timestamp=timestamp))
        end_at = datetime(2026, 5, 2, tzinfo=UTC)

        assert [point.developer_id for point in store.review_attempts(end_at=end_at)] == [
            "dan",
            "jack",
        ]
        (dan,) = store.review_attempts(end_at=end_at, developer_id="dan")
        assert dan.review_score == store.recent_review_runs(limit=1)[0].review_score


def test_reads_review_runs_between_timestamps(tmp_path: Path) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")
    start = datetime(2026, 5, 20, tzinfo=UTC)
    inside = start + timedelta(days=1)
    outside = start - timedelta(days=1)
    store.store_review_run(make_review_run(branch_name="outside", timestamp=outside))
    expected = store.store_review_run(make_review_run(branch_name="inside", timestamp=inside))

    runs = store.review_runs_between(
        start_at=start,
        end_at=start + timedelta(days=2),
    )
    store.close()

    assert [run.review_id for run in runs] == [expected.review_id]


def test_reads_review_runs_for_developer_in_time_window(tmp_path: Path) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")
    start = datetime(2026, 5, 20, tzinfo=UTC)
    inside = start + timedelta(days=1)
    outside = start - timedelta(days=1)
    store.store_review_run(make_review_run(developer_id="Jane Developer", timestamp=outside))
    expected = store.store_review_run(
        make_review_run(
            developer_id="Jane Developer",
            ticket_key="TK-234",
            timestamp=inside,
        )
    )
    store.store_review_run(make_review_run(developer_id="Other Developer", timestamp=inside))

    runs = store.review_runs_for_developer(
        developer_id="Jane Developer",
        start_at=start,
        end_at=start + timedelta(days=2),
    )
    store.close()

    assert [run.review_id for run in runs] == [expected.review_id]


def test_reads_review_run_by_id(tmp_path: Path) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")

    stored_run = store.store_review_run(make_review_run())
    found_run = store.review_run(stored_run.review_id)
    missing_run = store.review_run(999)
    store.close()

    assert found_run is not None
    assert found_run.review_id == stored_run.review_id
    assert found_run.generated_review_report == "## MR Guardian Review\n"
    assert missing_run is None


def test_deletes_one_review_run_and_dependent_rows(tmp_path: Path) -> None:
    database_path = tmp_path / "history.sqlite"
    store = ReviewHistoryStore(database_path)
    first = store.store_review_run(
        make_review_run(
            triggered_rule_ids=["PYTHON-PRINT-001"],
            findings=[
                Finding(
                    rule_id="PYTHON-PRINT-001",
                    severity="warning",
                    message="print calls should be replaced with logging.",
                    source="python-policy.yml#PYTHON-PRINT-001",
                    evaluation="coding",
                    rule_type="deterministic",
                )
            ],
            policy_summaries=[
                ReviewPolicySummary(
                    policy_path="sources/yaml/python-policy.yml",
                    policy_version=1,
                    enabled_rule_count=2,
                    disabled_rule_count=0,
                )
            ],
            llm_metrics=[
                LlmRuleMetric(
                    rule_id="PYTHON-DESIGN-LLM-001",
                    provider="openai",
                    model="gpt-4.1-mini",
                    status="succeeded",
                    duration_ms=100,
                )
            ],
        )
    )
    second = store.store_review_run(make_review_run(triggered_rule_ids=["CSHARP-DEBUG-001"]))

    deleted = store.delete_review_run(first.review_id)
    missing_deleted = store.review_run(first.review_id)
    remaining = store.review_run(second.review_id)
    stats = store.most_triggered_rules()
    store.close()

    assert deleted is True
    assert missing_deleted is None
    assert remaining is not None
    assert remaining.review_id == second.review_id
    assert [(stat.rule_id, stat.trigger_count) for stat in stats] == [("CSHARP-DEBUG-001", 1)]

    with closing(sqlite3.connect(database_path)) as connection, connection:
        for table_name in (
            "triggered_rules",
            "review_findings",
            "review_policies",
            "review_llm_rule_metrics",
            "review_evaluations",
        ):
            row = connection.execute(
                f"SELECT COUNT(*) FROM {table_name} WHERE review_id = ?",
                (first.review_id,),
            ).fetchone()
            assert row is not None
            assert row[0] == 0


def test_delete_missing_review_run_returns_false(tmp_path: Path) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")

    deleted = store.delete_review_run(999)
    store.close()

    assert deleted is False


def test_reads_most_triggered_rules(tmp_path: Path) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")

    store.store_review_run(
        make_review_run(triggered_rule_ids=["PYTHON-PRINT-001", "CSHARP-DEBUG-001"])
    )
    store.store_review_run(make_review_run(triggered_rule_ids=["PYTHON-PRINT-001"]))

    stats = store.most_triggered_rules()
    store.close()

    assert [(stat.rule_id, stat.trigger_count) for stat in stats] == [
        ("PYTHON-PRINT-001", 2),
        ("CSHARP-DEBUG-001", 1),
    ]


def test_daily_activity_adds_up_the_cost_of_a_day() -> None:
    metric = LlmRuleMetric(rule_id="L", status="succeeded", provider="p", model="m", duration_ms=1)
    day = datetime(2026, 5, 21, tzinfo=UTC)
    with ReviewHistoryStore(":memory:") as store:
        for days, cost in ((0, None), (1, 0.002), (1, 0.003)):
            metrics = [metric.model_copy(update={"estimated_cost_usd": cost})]
            update = {"timestamp": day + timedelta(days=days), "llm_metrics": metrics}
            plain = {"llm_summary": None, "developer_profile": None}
            store.store_review_run(make_review_run().model_copy(update=update | plain))

        points = store.daily_activity()

    assert [point.estimated_cost_usd for point in points] == [None, 0.005]


def test_a_week_collects_the_cost_of_every_llm_call() -> None:
    usage = {"provider": "p", "model": "m"}
    run = make_review_run().model_copy(
        update={
            "timestamp": datetime(2026, 10, 11, 23, 59, tzinfo=UTC),  # Sunday, the last minute
            "llm_metrics": [
                LlmRuleMetric(
                    rule_id=rule,
                    status="succeeded",
                    provider="p",
                    model="m",
                    duration_ms=1,
                    estimated_cost_usd=0.001,
                    cache_savings_usd=0.0001,
                )
                for rule in ("L1", "L2")
            ],
            "llm_summary": LlmReviewSummary(
                status="succeeded",
                provider="p",
                model="m",
                duration_ms=1,
                estimated_cost_usd=0.003,
                cache_savings_usd=0.0002,
            ),
            "developer_profile": LlmDeveloperProfile(
                status="succeeded",
                provider="p",
                model="m",
                duration_ms=1,
                lookback_days=30,
                estimated_cost_usd=0.004,
                cache_savings_usd=0.0003,
            ),
        }
    )
    monday = run.model_copy(update={"timestamp": datetime(2026, 10, 12, tzinfo=UTC)})
    weekly = make_weekly(
        week_start=date(2026, 10, 5),
        week_end=date(2026, 10, 11),
        estimated_cost_usd=0.01,
        cache_savings_usd=0.001,
        **usage,
    )
    developer = make_developer_review(
        period_start=date(2026, 9, 28),
        period_end=date(2026, 10, 11),
        estimated_cost_usd=0.1,
        cache_savings_usd=0.01,
        **usage,
    )
    with ReviewHistoryStore(":memory:") as store:
        store.store_review_run(run)
        store.store_review_run(monday)
        store.store_weekly_llm_review(weekly)
        store.store_developer_llm_review(developer)

        first, second = store.weekly_costs()

    assert first == WeeklyCost(
        week_start=date(2026, 10, 5),
        merge_requests_usd=0.009,
        weekly_reviews_usd=0.01,
        developer_reviews_usd=0.1,
        cache_savings_usd=0.0117,
    )
    assert first.total_usd == 0.119
    assert (second.week_start, second.total_usd) == (date(2026, 10, 12), 0.009)
    assert second.weekly_reviews_usd is None


def test_a_week_without_a_price_has_no_cost() -> None:
    plain: dict[str, object] = {"llm_metrics": [], "llm_summary": None, "developer_profile": None}
    with ReviewHistoryStore(":memory:") as store:
        store.store_review_run(make_review_run().model_copy(update=plain))

        assert store.weekly_costs() == []


def test_daily_activity_covers_the_newest_days() -> None:
    day = datetime(2026, 5, 21, tzinfo=UTC)
    blocked = make_review_run().model_copy(update={"blocking_count": 3})
    with ReviewHistoryStore(":memory:") as store:
        for days in (0, 1, 1, 2):
            store.store_review_run(
                blocked.model_copy(update={"timestamp": day + timedelta(days=days)})
            )

        points = store.daily_activity(limit=2)

    assert [(point.date, point.blocking_count) for point in points] == [
        ("2026-05-22", 6),
        ("2026-05-23", 3),
    ]


def test_supports_in_memory_sqlite() -> None:
    store = ReviewHistoryStore(":memory:")

    record = store.store_review_run(make_review_run())
    recent_runs = store.recent_review_runs()
    store.close()

    assert record.review_id == 1
    assert len(recent_runs) == 1


def test_handles_empty_history_cleanly() -> None:
    store = ReviewHistoryStore(":memory:")

    recent_runs = store.recent_review_runs()
    stats = store.most_triggered_rules()
    store.close()

    assert recent_runs == []
    assert stats == []


def test_clears_review_history() -> None:
    store = ReviewHistoryStore(":memory:")
    store.store_review_run(make_review_run(triggered_rule_ids=["PYTHON-PRINT-001"]))
    store.store_review_run(make_review_run(triggered_rule_ids=["CSHARP-DEBUG-001"]))

    removed_run_count = store.clear_history()
    recent_runs = store.recent_review_runs()
    stats = store.most_triggered_rules()
    store.close()

    assert removed_run_count == 2
    assert recent_runs == []
    assert stats == []


def test_reset_all_clears_every_table() -> None:
    store = ReviewHistoryStore(":memory:")
    store.store_review_run(make_review_run())
    store.store_weekly_llm_review(
        WeeklyLlmReviewCreate(
            week_start=date(2026, 6, 1),
            week_end=date(2026, 6, 7),
            result="on_track",
            score=84,
            summary="Week summary.",
            mr_count=1,
            developer_count=1,
            ticket_count=1,
            approved_ticket_count=1,
            observed_ticket_count=0,
            blocking_review_count=0,
            high_risk_review_count=0,
            warning_review_count=0,
            info_review_count=0,
            provider="openai",
            model="gpt-4.1-mini",
        )
    )
    store.store_developer_llm_review(
        DeveloperLlmReviewCreate(
            developer_id="Jane",
            period_start=date(2026, 6, 1),
            period_end=date(2026, 6, 14),
            result="on_track",
            score=92,
            summary="Fortnight summary.",
            review_request_count=2,
            ticket_count=2,
            approved_ticket_count=2,
            observed_ticket_count=0,
            blocking_review_count=0,
            high_risk_review_count=0,
            warning_review_count=0,
            info_review_count=0,
            provider="openai",
            model="gpt-4.1-mini",
        )
    )
    store.set_eta_note(message="ETA note.")

    counts = store.reset_all()

    assert counts == {
        "reviews": 1,
        "weekly_reviews": 1,
        "developer_reviews": 1,
        "eta_notes": 1,
    }
    assert store.recent_review_runs() == []
    assert store.latest_weekly_llm_review() is None
    assert store.recent_developer_llm_reviews() == []
    assert store.get_eta_note() is None
    store.close()


def test_clear_history_also_clears_eta_notes() -> None:
    store = ReviewHistoryStore(":memory:")
    store.store_review_run(make_review_run())
    store.set_eta_note(message="ETA note.")

    removed_run_count = store.clear_history()

    assert removed_run_count == 1
    assert store.get_eta_note() is None
    store.close()


def test_reads_empty_eta_note() -> None:
    store = ReviewHistoryStore(":memory:")

    note = store.get_eta_note()
    store.close()

    assert note is None


def test_sets_and_reads_eta_note(tmp_path: Path) -> None:
    store = ReviewHistoryStore(tmp_path / "history.sqlite")

    stored = store.set_eta_note(
        message="Team expects the milestone to be merge-ready this Friday.",
        target_date=date(2026, 6, 5),
    )
    found = store.get_eta_note()
    store.close()

    assert stored.message == "Team expects the milestone to be merge-ready this Friday."
    assert stored.target_date == date(2026, 6, 5)
    assert found == stored


def test_eta_note_target_date_is_optional() -> None:
    store = ReviewHistoryStore(":memory:")

    note = store.set_eta_note(message="No date is committed yet.")
    found = store.get_eta_note()
    store.close()

    assert note.target_date is None
    assert found is not None
    assert found.target_date is None


def test_eta_note_keeps_history(tmp_path: Path) -> None:
    database_path = tmp_path / "history.sqlite"
    store = ReviewHistoryStore(database_path)

    first = store.set_eta_note(
        message="First ETA.",
        target_date=date(2026, 6, 5),
    )
    second = store.set_eta_note(message="Second ETA.")
    found = store.get_eta_note()
    history = store.recent_eta_notes()
    store.close()

    # get_eta_note returns the latest note; prior notes are retained as history.
    assert first.updated_at <= second.updated_at
    assert found == second
    assert second.message == "Second ETA."
    assert second.target_date is None
    assert [note.message for note in history] == ["Second ETA.", "First ETA."]

    with closing(sqlite3.connect(database_path)) as connection, connection:
        row = connection.execute("SELECT COUNT(*) FROM dashboard_eta_notes").fetchone()
    assert row is not None
    assert row[0] == 2


def test_eta_note_migrates_legacy_singleton(tmp_path: Path) -> None:
    database_path = tmp_path / "history.sqlite"
    # Seed a legacy singleton row, as older deployments stored it.
    with closing(sqlite3.connect(database_path)) as connection, connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS dashboard_eta_note (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                message TEXT NOT NULL,
                target_date TEXT,
                updated_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            "INSERT INTO dashboard_eta_note (id, message, target_date, updated_at) "
            "VALUES (1, 'Legacy ETA.', '2026-06-05', '2026-06-03T10:30:00+00:00')"
        )
        connection.commit()

    store = ReviewHistoryStore(database_path)
    note = store.get_eta_note()
    history = store.recent_eta_notes()
    store.close()

    assert note is not None
    assert note.message == "Legacy ETA."
    assert note.target_date == date(2026, 6, 5)
    assert len(history) == 1


def test_eta_note_rejects_empty_message() -> None:
    store = ReviewHistoryStore(":memory:")

    try:
        with pytest.raises(ValueError, match=r"ETA note message must not be empty\."):
            store.set_eta_note(message="   ")
    finally:
        store.close()


def test_storing_a_final_review_leaves_one_final_per_ticket(tmp_path: Path) -> None:
    with ReviewHistoryStore(tmp_path / "history.sqlite") as store:
        store.store_review_run(make_review_run(ticket_key="TK-234", is_final=True))
        store.store_review_run(make_review_run(ticket_key="TK-234"))
        store.store_review_run(make_review_run(ticket_key="TK-999", is_final=True))
        store.store_review_run(make_review_run(ticket_key="TK-234", is_final=True))
        finals = [run.review_id for run in store.recent_review_runs() if run.is_final]

    assert sorted(finals) == [3, 4]
