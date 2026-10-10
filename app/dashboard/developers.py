"""The "Lead Review" tab, and the page of one developer that its table links to."""

import streamlit as st

from app.dashboard import data
from app.dashboard.agent_review import render_report
from app.dashboard.formatting import (
    TREND_PILLS,
    dashboard_link,
    format_number,
    window_label,
)
from app.dashboard.llm_review import developer_panel, result_badge
from app.dashboard.page import Page, pick_review, show
from app.dashboard.panels import tokens_card
from app.dashboard.tables import (
    developer_reviews_table,
    lead_developers_table,
    lead_evaluations_table,
    lead_repeated_rules_table,
    lead_tickets_table,
)
from app.streamlit_components import (
    MetricCard,
    escape_text,
    render_empty_state,
    render_metric_grid,
    render_page_header,
    render_section,
)
from mr_guardian.models.lead_dashboard import LeadDeveloperSummary

LOOKBACK_DAYS = 30
FIRST_DEVELOPERS = 5


def render_lead_review(page: Page) -> None:
    """Draw the table of all developers and the details of the selected one."""
    days = _lookback_days("Lead lookback days", key="lead_lookback_days")
    summary = data.lead_summary(page.history, days=days)
    developers = summary.developers
    if len(developers) > FIRST_DEVELOPERS and not st.checkbox("Show all lead developers"):
        developers = developers[:FIRST_DEVELOPERS]

    body = lead_developers_table(developers, page.place)
    if developers:
        tokens = tokens_card(
            summary.total_tokens, summary.total_estimated_cost_usd, summary.currency
        )
        body = render_metric_grid([tokens]) + body
    show(
        render_section(
            title="Lead Review View",
            anchor_id="lead-review",
            eyebrow=window_label(days, summary.end_at),
            body_html=body,
        )
    )
    if developers:
        by_id = {developer.developer_id: developer for developer in developers}
        _selected_developer(page, by_id[st.selectbox("Lead developer", list(by_id))])


def _selected_developer(page: Page, developer: LeadDeveloperSummary) -> None:
    scores = {item.evaluation: item.average_score for item in developer.evaluation_summaries}
    latest_review = next(iter(data.developer_reviews(page.history, developer.developer_id)), None)
    show(
        render_section(
            title=f"Selected Developer: {developer.developer_id}",
            action_html=result_badge(latest_review),
            body_html=render_metric_grid(
                [
                    MetricCard("Review Requests", developer.review_request_count, "accent"),
                    MetricCard("Approved Tickets", developer.approved_ticket_count, "pass"),
                    MetricCard("Coding Score", format_number(scores.get("coding")), "info"),
                    MetricCard(
                        "MR Structure Score", format_number(scores.get("mr_structure")), "warning"
                    ),
                    *_trend_and_tokens(developer),
                ]
            )
            + lead_tickets_table(developer)
            + lead_repeated_rules_table(developer)
            + lead_evaluations_table(developer)
            + '<div class="mg-card-subhead">Latest Developer LLM Review'
            " &middot; <span>AI-generated &middot; biweekly</span></div>"
            + developer_panel(latest_review),
        )
    )


def render_developer_page(page: Page, developer_id: str | None) -> None:
    """Draw the page of one developer, reached with ``?view=developer&developer=<id>``."""
    back = escape_text(dashboard_link(page.place))
    show(f'<div class="mg-back-link"><a href="{back}" target="_self">Back to dashboard</a></div>')
    if not developer_id:
        st.warning("Developer detail page requires a developer query parameter.")
        return

    show(
        render_page_header(
            title=f"Developer: {developer_id}",
            kicker="Developer Detail",
            body=(
                "Focused review history, score trend, ticket attempts, repeated rules, "
                "and review reports for this developer."
            ),
            meta_items=(("Developer", developer_id), ("Database", page.history.path.name)),
        )
    )
    days = _lookback_days("Developer detail lookback days", key="developer_detail_lookback_days")
    detail = data.developer_detail(page.history, developer_id, days=days)
    if detail is None:
        empty = render_empty_state("No review history is available for this developer and window.")
        show(render_section(title="Developer Reviews", body_html=empty))
        return

    review = pick_review(
        "Review period",
        data.developer_reviews(page.history, developer_id),
        period=lambda item: f"{item.period_start} → {item.period_end}",
        key="developer_review_period",
    )
    show(
        render_section(
            title="Latest Developer LLM Review",
            eyebrow="AI-generated · biweekly",
            action_html=result_badge(review),
            body_html=developer_panel(review),
        )
    )
    _developer_tables(detail.developer, window_label(days, detail.end_at))
    show(
        render_section(
            title="Developer Reviews",
            body_html=developer_reviews_table(detail.review_runs, page.catalog),
        )
    )
    by_id = {run.review_id: run for run in detail.review_runs}
    render_report(page, by_id[st.selectbox("Developer review report", list(by_id))])


def _developer_tables(developer: LeadDeveloperSummary, window: str) -> None:
    metrics = render_metric_grid(
        [
            MetricCard("Review Requests", developer.review_request_count, "accent"),
            MetricCard("Tickets", developer.ticket_count, "accent"),
            MetricCard("Avg Attempts", format_number(developer.average_attempts_per_ticket)),
            MetricCard("Approved Tickets", developer.approved_ticket_count, "pass"),
            *_trend_and_tokens(developer),
        ]
    )
    show(
        render_section(
            title="Developer Metrics",
            eyebrow=window,
            anchor_id="developer-metrics",
            body_html=metrics,
        )
    )
    for title, table in (
        ("Tickets", lead_tickets_table(developer)),
        ("Repeated Rules", lead_repeated_rules_table(developer)),
        ("Coding vs MR Structure", lead_evaluations_table(developer)),
    ):
        show(render_section(title=title, body_html=table))


def _lookback_days(label: str, *, key: str) -> int:
    return int(
        st.number_input(label, min_value=1, max_value=365, value=LOOKBACK_DAYS, step=1, key=key)
    )


def _trend_and_tokens(developer: LeadDeveloperSummary) -> list[MetricCard]:
    return [
        MetricCard("Trend", *TREND_PILLS[developer.trend_direction]),
        tokens_card(developer.total_tokens, developer.total_estimated_cost_usd, developer.currency),
    ]
