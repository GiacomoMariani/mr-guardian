from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mr_guardian.core.pm_dashboard import (
    load_pm_dashboard_summary,
    prepare_pm_dashboard_summary,
)
from mr_guardian.models.history import ReviewRunCreate, ReviewRunRecord
from mr_guardian.models.review import LlmRuleMetric, RiskLevel
from mr_guardian.storage import ReviewHistoryStore


def make_review_run(
    *,
    ticket_key: str | None,
    timestamp: datetime,
    risk: RiskLevel,
    triggered_rule_ids: list[str] | None = None,
    is_final: bool = False,
    llm_metrics: list[LlmRuleMetric] | None = None,
) -> ReviewRunCreate:
    rule_ids = triggered_rule_ids or (["RULE-001"] if risk != "none" else [])
    return ReviewRunCreate(
        review_scope="gitlab-webhook",
        branch_name="refs/remotes/origin/main",
        developer_id="Test Developer",
        ticket_key=ticket_key,
        is_final=is_final,
        mr_id="42",
        policy_version=1,
        risk=risk,
        blocking_count=1 if risk == "blocking" else 0,
        high_count=1 if risk == "high" else 0,
        warning_count=1 if risk == "warning" else 0,
        info_count=1 if risk == "info" else 0,
        changed_file_count=2,
        changed_line_count=12,
        llm_metrics=llm_metrics or [],
        triggered_rule_ids=rule_ids,
        generated_review_report="## MR Guardian Review\n",
        timestamp=timestamp,
    )


def stored_runs(*runs: ReviewRunCreate) -> list[ReviewRunRecord]:
    store = ReviewHistoryStore(":memory:")
    try:
        return [store.store_review_run(run) for run in runs]
    finally:
        store.close()


def _metric(cost: float) -> LlmRuleMetric:
    return LlmRuleMetric(
        rule_id="LLM-1",
        provider="openai",
        model="gpt-4.1-mini",
        status="succeeded",
        duration_ms=100,
        input_tokens=100,
        output_tokens=10,
        total_tokens=110,
        estimated_cost_usd=cost,
    )


NOW = datetime(2026, 5, 25, 10, tzinfo=UTC)


@pytest.mark.parametrize(
    ("risk", "counts"),
    [
        ("none", (1, 0, 0)),
        ("info", (0, 1, 0)),
        ("warning", (0, 1, 0)),
        ("high", (0, 0, 1)),
        ("blocking", (0, 0, 1)),
    ],
)
def test_every_risk_belongs_to_one_status(risk: RiskLevel, counts: tuple[int, int, int]) -> None:
    runs = stored_runs(make_review_run(ticket_key="TK-1", timestamp=NOW, risk=risk))

    summary = prepare_pm_dashboard_summary(review_runs=runs, start_at=NOW, end_at=NOW)

    assert (summary.pass_count, summary.pass_with_warnings_count, summary.fail_count) == counts


def test_of_two_reviews_at_one_moment_the_one_stored_last_decides() -> None:
    first, second = stored_runs(
        make_review_run(ticket_key="TK-1", timestamp=NOW, risk="high"),
        make_review_run(ticket_key="TK-1", timestamp=NOW, risk="none"),
    )

    summary = prepare_pm_dashboard_summary(review_runs=[second, first], start_at=NOW, end_at=NOW)

    assert (summary.pass_count, summary.fail_count) == (1, 0)


def test_pm_summary_totals_estimated_cost() -> None:
    base_time = datetime(2026, 5, 25, 10, tzinfo=UTC)
    review_runs = stored_runs(
        make_review_run(
            ticket_key="TK-1",
            timestamp=base_time,
            risk="warning",
            llm_metrics=[_metric(0.0030)],
        ),
        make_review_run(
            ticket_key="TK-2",
            timestamp=base_time,
            risk="none",
            llm_metrics=[_metric(0.0008)],
        ),
        make_review_run(ticket_key="TK-3", timestamp=base_time, risk="none"),
        make_review_run(
            ticket_key=None, timestamp=base_time, risk="none", llm_metrics=[_metric(0.0002)]
        ),
    )

    summary = prepare_pm_dashboard_summary(
        review_runs=review_runs,
        start_at=base_time - timedelta(days=1),
        end_at=base_time + timedelta(days=1),
    )

    assert summary.total_ticket_count == 3
    assert summary.total_estimated_cost_usd == 0.0040  # also of the review without a ticket
    assert summary.total_tokens == 330
    assert summary.currency == "USD"


def test_pm_summary_cost_is_none_without_priced_reviews() -> None:
    base_time = datetime(2026, 5, 25, 10, tzinfo=UTC)
    review_runs = stored_runs(
        make_review_run(ticket_key="TK-1", timestamp=base_time, risk="none"),
    )

    summary = prepare_pm_dashboard_summary(
        review_runs=review_runs,
        start_at=base_time - timedelta(days=1),
        end_at=base_time + timedelta(days=1),
    )

    assert summary.total_estimated_cost_usd is None
    assert summary.total_tokens is None


def test_pm_summary_groups_by_ticket_and_uses_latest_review_status() -> None:
    base_time = datetime(2026, 5, 25, 10, tzinfo=UTC)
    review_runs = stored_runs(
        make_review_run(
            ticket_key="TK-100",
            timestamp=base_time,
            risk="none",
        ),
        make_review_run(
            ticket_key="TK-100",
            timestamp=base_time + timedelta(days=1),
            risk="high",
            triggered_rule_ids=["MR-META-001"],
        ),
        make_review_run(
            ticket_key="TK-200",
            timestamp=base_time + timedelta(hours=1),
            risk="none",
        ),
        make_review_run(
            ticket_key="TK-300",
            timestamp=base_time + timedelta(hours=2),
            risk="warning",
        ),
        make_review_run(
            ticket_key=None,
            timestamp=base_time + timedelta(hours=3),
            risk="blocking",
            triggered_rule_ids=["UNLINKED-001"],
        ),
    )

    summary = prepare_pm_dashboard_summary(
        review_runs=review_runs,
        start_at=base_time - timedelta(days=1),
        end_at=base_time + timedelta(days=2),
    )

    assert summary.total_ticket_count == 3
    assert summary.pass_count == 1
    assert summary.pass_with_warnings_count == 1
    assert summary.fail_count == 1
    assert summary.pass_rate == 66.67


def test_load_pm_dashboard_summary_uses_selected_time_window(tmp_path: Path) -> None:
    now = datetime(2026, 5, 28, 10, tzinfo=UTC)
    store = ReviewHistoryStore(tmp_path / "history.sqlite")
    store.store_review_run(
        make_review_run(
            ticket_key="TK-OLD",
            timestamp=now - timedelta(days=10),
            risk="blocking",
        )
    )
    store.store_review_run(
        make_review_run(
            ticket_key="TK-NEW",
            timestamp=now - timedelta(days=1),
            risk="none",
        )
    )
    store.close()

    summary = load_pm_dashboard_summary(
        tmp_path / "history.sqlite",
        days=3,
        end_at=now,
    )

    assert summary.total_ticket_count == 1
    assert summary.pass_count == 1
