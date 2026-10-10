"""Numbers every dashboard derives from the same review runs."""

from collections.abc import Iterable
from datetime import datetime
from statistics import fmean

from mr_guardian.models.history import ReviewAttempt, ReviewRunRecord


def latest_final_run(review_runs: Iterable[ReviewAttempt]) -> ReviewAttempt | None:
    """Return the latest review marked final, if any."""
    return max((run for run in review_runs if run.is_final), key=recency, default=None)


def attempts_to_approval(
    review_runs: Iterable[ReviewAttempt], final: ReviewAttempt | None
) -> int | None:
    """Count the attempts up to and including the final review."""
    if final is None:
        return None
    return sum(recency(run) <= recency(final) for run in review_runs)


def average(numbers: Iterable[float]) -> float | None:
    """Return the mean, rounded for display, or None without numbers."""
    values = list(numbers)
    return round(fmean(values), 2) if values else None


def average_score(review_runs: Iterable[ReviewAttempt]) -> float | None:
    """Return the mean review score, or None without reviews."""
    return average(run.review_score for run in review_runs)


def total_estimated_cost(review_runs: Iterable[ReviewRunRecord]) -> float | None:
    """Return the estimated LLM spend, or None when nothing is priced."""
    costs = [run.estimated_cost_usd for run in review_runs if run.estimated_cost_usd is not None]
    return round(sum(costs), 6) if costs else None


def total_tokens(review_runs: Iterable[ReviewRunRecord]) -> int | None:
    """Return the tokens of all LLM calls, or None when no call reported usage."""
    tokens = sum(
        call.used_tokens
        for run in review_runs
        for call in (run.llm_summary, run.developer_profile, *run.llm_metrics)
        if call is not None
    )
    return tokens or None


def recency(run: ReviewAttempt) -> tuple[datetime, int]:
    """Order reviews from oldest to newest; of two at the same moment, the first stored is older."""
    return run.timestamp, run.review_id
