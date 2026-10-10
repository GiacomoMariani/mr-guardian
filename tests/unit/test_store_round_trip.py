"""What goes into the store comes back out, field by field."""

from datetime import date, timedelta
from pathlib import Path

import pytest

from mr_guardian.models.developer_review import DeveloperLlmReviewCreate
from mr_guardian.models.history import ReviewPolicySummary
from mr_guardian.models.review import (
    Finding,
    FindingCounts,
    LlmDeveloperProfile,
    LlmReviewSummary,
    LlmRuleMetric,
    ReviewEvaluation,
)
from mr_guardian.storage import ReviewHistoryStore
from tests.factories import REVIEWED_AT, make_run, make_weekly

# Every number is different, so two swapped columns can never compare equal.
SUMMARY = LlmReviewSummary(
    status="succeeded",
    provider="openai",
    model="m-1",
    duration_ms=101,
    text="Fine.",
    score=77,
    input_tokens=11,
    output_tokens=12,
    total_tokens=23,
    estimated_cost_usd=0.25,
    error_message="e1",
)
PROFILE = LlmDeveloperProfile(
    status="failed",
    provider="other",
    model="m-2",
    duration_ms=202,
    lookback_days=30,
    text="Calm.",
    input_tokens=31,
    output_tokens=32,
    total_tokens=63,
    estimated_cost_usd=0.5,
    error_message="e2",
)
METRIC = LlmRuleMetric(
    rule_id="LLM-1",
    provider="openai",
    model="m-3",
    status="rate_limited",
    duration_ms=303,
    input_tokens=41,
    output_tokens=42,
    total_tokens=83,
    estimated_cost_usd=1.0,
    error_message="e3",
)
FULL_RUN = make_run(
    is_final=True,
    mr_id="7",
    commit_sha="abc",
    risk="blocking",
    policy_version=2,
    blocking_count=1,
    high_count=2,
    warning_count=3,
    info_count=4,
    changed_file_count=5,
    changed_line_count=6,
    review_score=70,
    currency="EUR",
    findings=[
        Finding(
            rule_id="A-1",
            severity="high",
            message="m",
            source="s",
            evaluation="mr_structure",
            rule_type="llm",
            file_path=Path("Assets/A.cs"),
            line_number=9,
        ),
        Finding(rule_id="A-2", severity="info", message="no file", source="s"),
    ],
    triggered_rule_ids=["A-1", "A-2", "A-1"],
    evaluations=[
        ReviewEvaluation(
            evaluation="coding",
            risk="high",
            counts=FindingCounts(blocking=1, high=2, warning=3, info=4),
            triggered_rule_ids=["A-1", "A-2"],
        )
    ],
    llm_metrics=[METRIC],
    llm_summary=SUMMARY,
    developer_profile=PROFILE,
    policy_summaries=[
        ReviewPolicySummary(
            policy_path="p.yml", policy_version=3, enabled_rule_count=4, disabled_rule_count=5
        )
    ],
)


def test_review_run(store: ReviewHistoryStore) -> None:
    record = store.store_review_run(FULL_RUN)

    assert record.model_dump(exclude={"review_id", "estimated_cost_usd"}) == FULL_RUN.model_dump()
    assert record.estimated_cost_usd == 1.75
    assert store.review_run(record.review_id) == record


def test_summary_and_profile_attached_later(store: ReviewHistoryStore) -> None:
    review_id = store.store_review_run(make_run()).review_id

    store.set_llm_summary(review_id=review_id, llm_summary=SUMMARY)
    record = store.update_developer_profile(review_id=review_id, developer_profile=PROFILE)

    assert (record.llm_summary, record.developer_profile) == (SUMMARY, PROFILE)


def test_weekly_review(store: ReviewHistoryStore) -> None:
    review = make_weekly()

    record = store.store_weekly_llm_review(review)

    assert record.model_dump(exclude={"weekly_review_id"}) == review.model_dump()


def test_developer_review(store: ReviewHistoryStore) -> None:
    weekly = make_weekly().model_dump(
        exclude={"week_start", "week_end", "phase", "mr_count", "developer_count"}
    )
    review = DeveloperLlmReviewCreate(
        **weekly,
        developer_id="Dana",
        period_start=date(2026, 4, 27),
        period_end=date(2026, 5, 10),
        review_request_count=2,
    )

    record = store.store_developer_llm_review(review)

    assert record.model_dump(exclude={"developer_review_id"}) == review.model_dump()


@pytest.mark.parametrize(("offset", "found"), [(-1, False), (0, True), (1, True), (2, False)])
def test_window_includes_both_ends(store: ReviewHistoryStore, offset: int, found: bool) -> None:
    second = timedelta(seconds=1)
    store.store_review_run(make_run(timestamp=REVIEWED_AT + offset * second))
    window = {"start_at": REVIEWED_AT, "end_at": REVIEWED_AT + second}

    assert bool(store.review_runs_between(**window)) is found
    assert bool(store.review_runs_for_developer(developer_id="Dana", **window)) is found
