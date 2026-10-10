"""The "Recent Reviews", "Trends" and "Triggered Rules" tabs."""

import streamlit as st

from app.dashboard import data
from app.dashboard.page import Page, show
from app.dashboard.tables import (
    recent_reviews_table,
    trend_table,
    triggered_rules_table,
    weekly_cost_table,
)
from app.streamlit_components import render_cost_chart, render_section, render_trend_chart
from mr_guardian.core.dashboard import TREND_DAYS

RECENT_LIMIT = 50
TREND_WEEKS = 26


def render_recent_reviews(page: Page) -> None:
    """Draw the newest reviews, as many as the reader asks for."""
    limit = st.number_input(
        "Recent review limit",
        min_value=1,
        max_value=500,
        value=RECENT_LIMIT,
        step=10,
        key="recent_reviews_limit",
    )
    recent = data.dashboard_data(page.history, recent_limit=int(limit)).recent_reviews
    show(
        render_section(
            title="Recent Reviews",
            anchor_id="recent-reviews",
            body_html=recent_reviews_table(recent, page.place),
        )
    )


def render_trends(page: Page) -> None:
    """Draw the risk per day and the expenditure per week, each with the numbers behind it."""
    points = data.dashboard_data(page.history, recent_limit=RECENT_LIMIT).trend_points
    show(
        render_trend_chart(
            [(point.date, point.blocking_count, point.warning_count) for point in points]
        )
    )
    weeks = data.weekly_costs(page.history)[-TREND_WEEKS:]
    show(render_cost_chart([(str(week.week_start), week.total_usd or 0.0) for week in weeks]))
    show(
        render_section(
            title="Weekly Expenditure",
            eyebrow=f"Last {TREND_WEEKS} weeks with a cost",
            body_html=weekly_cost_table(weeks),
        )
    )
    show(
        render_section(
            title="Daily Numbers",
            eyebrow=f"Last {TREND_DAYS} active days",
            anchor_id="trends",
            body_html=trend_table(points),
        )
    )


def render_triggered_rules(page: Page) -> None:
    """Draw the rules that fire in most reviews."""
    stats = data.dashboard_data(page.history, recent_limit=RECENT_LIMIT).most_triggered_rules
    show(
        render_section(
            title="Most Triggered Rules",
            anchor_id="triggered-rules",
            body_html=triggered_rules_table(stats),
        )
    )
