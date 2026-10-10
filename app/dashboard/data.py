"""Cached reads of the review history.

Streamlit runs the whole page again on every click. A loader keeps its result for one
``HistoryFile`` value, so switching tabs is instant and a review stored a moment ago still
shows up on the next click.
"""

from datetime import UTC, date, datetime
from pathlib import Path
from typing import NamedTuple

import streamlit as st

from mr_guardian.core.dashboard import DashboardData, load_dashboard_data
from mr_guardian.core.lead_dashboard import load_lead_dashboard_summary, load_lead_developer_detail
from mr_guardian.core.pm_dashboard import load_pm_dashboard_summary
from mr_guardian.models.dashboard import DashboardEtaNote
from mr_guardian.models.developer_review import DeveloperLlmReviewRecord
from mr_guardian.models.history import ReviewRunRecord, WeeklyCost
from mr_guardian.models.lead_dashboard import LeadDashboardSummary, LeadDeveloperDetail
from mr_guardian.models.pm_dashboard import PmDashboardSummary
from mr_guardian.models.weekly_review import WeeklyLlmReviewRecord
from mr_guardian.storage import ReviewHistoryStore


class HistoryFile(NamedTuple):
    """The history file as it is now; a changed file or a new day is a new cache key."""

    path: Path
    modified_at: float
    today: date


def current_history(path: Path) -> HistoryFile:
    """Describe the history file, which does not exist before the first review."""
    try:
        modified_at = path.stat().st_mtime
    except OSError:
        modified_at = 0.0
    return HistoryFile(path, modified_at, datetime.now(UTC).date())


_cached = st.cache_data(show_spinner=False, max_entries=32)


@_cached
def dashboard_data(history: HistoryFile, *, recent_limit: int) -> DashboardData:
    """Return the newest reviews, the most triggered rules and the findings per day."""
    return load_dashboard_data(history.path, recent_limit=recent_limit)


@_cached
def pm_summary(history: HistoryFile, *, days: int) -> PmDashboardSummary:
    """Return the ticket outcomes of the last ``days`` days."""
    return load_pm_dashboard_summary(history.path, days=days)


@_cached
def lead_summary(history: HistoryFile, *, days: int) -> LeadDashboardSummary:
    """Return how the reviews of every developer went in the last ``days`` days."""
    return load_lead_dashboard_summary(history.path, days=days)


@_cached
def developer_detail(
    history: HistoryFile, developer_id: str, *, days: int
) -> LeadDeveloperDetail | None:
    """Return one developer's reviews and tickets, or ``None`` when there are none."""
    return load_lead_developer_detail(history.path, developer_id=developer_id, days=days)


@_cached
def weekly_reviews(history: HistoryFile) -> list[WeeklyLlmReviewRecord]:
    """Return the stored weekly LLM reviews, newest first."""
    with ReviewHistoryStore(history.path) as store:
        return store.recent_weekly_llm_reviews()


@_cached
def weekly_costs(history: HistoryFile) -> list[WeeklyCost]:
    """Return what the LLM calls of each week cost, oldest first."""
    with ReviewHistoryStore(history.path) as store:
        return store.weekly_costs()


@_cached
def developer_reviews(history: HistoryFile, developer_id: str) -> list[DeveloperLlmReviewRecord]:
    """Return one developer's biweekly LLM reviews, newest first."""
    with ReviewHistoryStore(history.path) as store:
        return store.recent_developer_llm_reviews(developer_id=developer_id)


@_cached
def eta_notes(history: HistoryFile) -> list[DashboardEtaNote]:
    """Return the stored ETA notes, newest first."""
    with ReviewHistoryStore(history.path) as store:
        return store.recent_eta_notes()


@_cached
def review_run(history: HistoryFile, review_id: int) -> ReviewRunRecord | None:
    """Return one review, or ``None`` when it has been deleted meanwhile."""
    with ReviewHistoryStore(history.path) as store:
        return store.review_run(review_id)
