"""Streamlit dashboard for MR Guardian review history."""

import sys
from collections.abc import Callable
from pathlib import Path
from typing import Final

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import streamlit as st

from app.dashboard import activity, agent_review, delivery_health, developers, policies
from app.dashboard.data import current_history, dashboard_data
from app.dashboard.formatting import SOURCE_URL
from app.dashboard.page import Page, show
from app.streamlit_components import escape_text, render_page_header
from app.streamlit_style import THEMES, dashboard_css
from mr_guardian.config import get_settings

TABS: Final[dict[str, Callable[[Page], None]]] = {
    "Delivery Health": delivery_health.render,
    "Agent Review": agent_review.render,
    "Recent Reviews": activity.render_recent_reviews,
    "Lead Review": developers.render_lead_review,
    "Trends": activity.render_trends,
    "Triggered Rules": activity.render_triggered_rules,
}
DEFAULT_TAB = "Agent Review"
DEFAULT_THEME_LABEL = "Dark"
TAB_KEY = "dashboard_section"  # also the names of the query parameters
THEME_KEY = "dashboard_theme"
BEST_PRACTICES_URL = "https://github.com/GiacomoMariani/UnityBestPractices"


def main() -> None:
    """Render the page: one developer, or the header and the selected tab."""
    st.set_page_config(page_title="MR Guardian", layout="wide")
    place = {key: label for key in (TAB_KEY, THEME_KEY) if (label := _chosen(key))}
    page = Page(
        history=current_history(get_settings().history_db_path),
        theme=THEMES.get(place.get(THEME_KEY, ""), THEMES[DEFAULT_THEME_LABEL]),
        catalog=policies.rule_catalog(),
        place=place,
    )
    show(dashboard_css(page.theme))

    is_developer_page = st.query_params.get("view") == "developer"
    if is_developer_page:
        developers.render_developer_page(page, st.query_params.get("developer"))
    else:
        _render_header(page)
        _render_selected_tab(page)
    _render_how_it_works()
    if not is_developer_page:
        policies.render_browse_all(page.catalog)
    _render_foot(page)


def _chosen(key: str) -> str | None:
    """Return what the reader chose in a selector that is drawn later on the page, if anything."""
    return st.session_state.get(key) or st.query_params.get(key)


def _render_header(page: Page) -> None:
    stored = dashboard_data(page.history, recent_limit=activity.RECENT_LIMIT)
    show(
        render_page_header(
            title="MR Guardian",
            kicker="Review Intelligence",
            body=(
                "An agentic merge-request reviewer that pairs deterministic policy "
                "checks with bounded, advisory LLM reasoning. Used on multiple real projects."
            ),
            meta_items=(
                ("Database", page.history.path.name),
                ("Reviews", str(stored.review_count)),
                ("Mode", "Dashboard"),
            ),
            top_links=(
                ("View source ↗", SOURCE_URL),
                ("Best practices applied ↗", BEST_PRACTICES_URL),
            ),
        )
    )


def _render_selected_tab(page: Page) -> None:
    # A radio styled as tabs, not st.tabs: it can start on the second tab without showing the
    # first one for a moment, and only the selected tab is computed.
    labels = list(TABS)
    selected = st.radio(
        "Dashboard section",
        labels,
        index=labels.index(DEFAULT_TAB),
        horizontal=True,
        key=TAB_KEY,
        bind="query-params",
        label_visibility="collapsed",
    )
    TABS[selected](page)


def _render_how_it_works() -> None:
    """Draw the one-line explanation of the review pipeline."""
    *steps, verdict = (
        "Merge-request diff",
        "Deterministic policy checks + bounded LLM reasoning",
        "Single merge verdict",
    )
    arrow = '<span class="mg-howitworks-arrow">→</span>'
    flow = "".join(
        f'<span class="mg-howitworks-step">{escape_text(step)}</span>{arrow}' for step in steps
    )
    show(
        '<div class="mg-howitworks">'
        '<span class="mg-howitworks-label">How it works</span>'
        f'<div class="mg-howitworks-flow">{flow}'
        f'<span class="mg-howitworks-step accent">{verdict}</span></div>'
        "</div>"
    )


def _render_foot(page: Page) -> None:
    """Draw the theme selector and the path of the history database."""
    theme_column, database_column = st.columns([1, 2.5])
    with theme_column:
        labels = list(THEMES)
        st.selectbox(
            "Theme",
            labels,
            index=labels.index(DEFAULT_THEME_LABEL),
            key=THEME_KEY,
            bind="query-params",
        )
    with database_column:
        show(
            '<div class="mg-readonly-control">'
            '<div class="mg-readonly-label">History database</div>'
            f'<div class="mg-readonly-value">{escape_text(str(page.history.path))}</div>'
            "</div>"
        )


if __name__ == "__main__":
    main()
