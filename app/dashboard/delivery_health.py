"""The "Delivery Health" tab: ticket outcomes, the ETA note, and the weekly LLM review."""

import streamlit as st

from app.dashboard import data
from app.dashboard.formatting import window_label
from app.dashboard.llm_review import readiness_badge, result_badge, weekly_panel
from app.dashboard.page import Page, pick_review, show
from app.dashboard.panels import eta_note_history_panel, eta_note_panel, tokens_card
from app.streamlit_components import MetricCard, render_metric_grid, render_section

LOOKBACK_DAYS = 30
DEFAULT_PHASE_LABEL = "Beta Phase"


def render(page: Page) -> None:
    """Draw the tab."""
    _ticket_outcomes(page)
    _eta_notes(page)
    _weekly_review(page)


def _ticket_outcomes(page: Page) -> None:
    summary = data.pm_summary(page.history, days=LOOKBACK_DAYS)
    show(
        render_section(
            title="Delivery Health",
            eyebrow=window_label(LOOKBACK_DAYS, summary.end_at),
            anchor_id="delivery-health",
            body_html=render_metric_grid(
                [
                    MetricCard("Tickets", summary.total_ticket_count, "accent"),
                    MetricCard("Pass", summary.pass_count, "pass"),
                    MetricCard("Warnings", summary.pass_with_warnings_count, "warning"),
                    MetricCard("Fail", summary.fail_count, "blocking"),
                    MetricCard("Pass Rate", f"{summary.pass_rate:.1f}%", "pass"),
                    tokens_card(
                        summary.total_tokens, summary.total_estimated_cost_usd, summary.currency
                    ),
                ]
            ),
        )
    )


def _eta_notes(page: Page) -> None:
    notes = data.eta_notes(page.history)
    latest_review = next(iter(data.weekly_reviews(page.history)), None)
    phase_label = latest_review.phase if latest_review is not None else DEFAULT_PHASE_LABEL
    show(
        render_section(
            title=f"{phase_label} ETA",
            action_html=readiness_badge(latest_review),
            body_html=eta_note_panel(next(iter(notes), None), phase_label),
        )
    )
    if previous := notes[1:]:
        with st.expander(f"Previous notes ({len(previous)})", expanded=False):
            show(eta_note_history_panel(previous))


def _weekly_review(page: Page) -> None:
    selected = pick_review(
        "Week",
        data.weekly_reviews(page.history),
        period=lambda review: f"{review.week_start} → {review.week_end}",
        key="weekly_review_week",
    )
    costs = {cost.week_start: cost for cost in data.weekly_costs(page.history)}
    show(
        render_section(
            title="Weekly LLM Review",
            action_html=result_badge(selected),
            body_html=weekly_panel(selected, costs.get(selected.week_start) if selected else None),
        )
    )
