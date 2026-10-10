"""The "Agent Review" tab: one stored review, with a pager to reach the others."""

from collections.abc import Sequence
from typing import NamedTuple, Self

import streamlit as st

from app.dashboard import data
from app.dashboard.activity import RECENT_LIMIT
from app.dashboard.formatting import developer_link
from app.dashboard.page import Page, show
from app.streamlit_components import render_empty_state, render_raw_markdown_block, render_section
from mr_guardian.models.history import ReviewRunRecord
from mr_guardian.reporting.visual_report import render_visual_review_report

CAPTION = (
    "A complete review the agent produced — deterministic policy checks fused "
    "with bounded LLM reasoning into a single merge verdict."
)
PAGE_SIZE = 10
ARROW_WIDTH = 0.5  # of a number button
SELECTED_KEY = "agent_review_selected_id"
WINDOW_KEY = "agent_review_window_start"


class PagerWindow(NamedTuple):
    """The reviews the pager shows, and whether there are more on either side."""

    start: int
    visible: Sequence[int]
    has_older: bool
    has_newer: bool

    @classmethod
    def at(cls, start: int, review_ids: Sequence[int]) -> Self:
        """Return the window nearest to ``start`` that stays inside the list."""
        last_start = max(0, len(review_ids) - PAGE_SIZE)
        start = min(max(start, 0), last_start)
        visible = review_ids[start : start + PAGE_SIZE]
        return cls(start, visible, has_older=start > 0, has_newer=start < last_start)


def render(page: Page) -> None:
    """Draw the tab."""
    recent = data.dashboard_data(page.history, recent_limit=RECENT_LIMIT).recent_reviews
    if not recent:
        show(
            render_section(
                title="Agent Review",
                anchor_id="agent-review",
                body_html=render_empty_state("Run a review first, then select it here."),
            )
        )
        return

    show(
        render_section(
            title="Agent Review", subtitle=CAPTION, anchor_id="agent-review", body_html=""
        )
    )
    selected_id = _pager([run.review_id for run in reversed(recent)])  # oldest first
    selected = data.review_run(page.history, selected_id)
    if selected is None:
        show(
            render_section(
                title="Agent Review",
                body_html=render_empty_state("Selected review could not be loaded."),
            )
        )
        return
    render_report(page, selected)


def render_report(page: Page, run: ReviewRunRecord) -> None:
    """Draw one review as the visual report and as the stored Markdown."""
    visual_tab, raw_tab = st.tabs(["Visual Report", "Raw Markdown"])
    # A frame only ever grows with its content, so each report gets a new one.
    with visual_tab, st.container(key=f"mg-report-{run.review_id}"):
        st.iframe(
            render_visual_review_report(
                run,
                theme=page.theme,
                embedded=True,
                rule_details=page.catalog,  # each finding opens its rule's description and prompt
                developer_url=developer_link(run.developer_id, page.place),
            )
        )
    with raw_tab:
        show(render_raw_markdown_block(run.generated_review_report))


def _pager(review_ids: Sequence[int]) -> int:
    """Draw numbered buttons, oldest review = 1, and return the selected review ID."""
    state = st.session_state
    if state.get(SELECTED_KEY) not in review_ids:
        state[SELECTED_KEY] = review_ids[-1]
    window = PagerWindow.at(state.get(WINDOW_KEY, len(review_ids)), review_ids)
    if window.has_older or window.has_newer:  # keeps the reader's place when a review arrives
        state[WINDOW_KEY] = window.start

    show('<div class="mg-pager-label">Review</div>')
    older, *numbers, newer = st.columns([ARROW_WIDTH, *(1.0 for _ in window.visible), ARROW_WIDTH])
    older.button(
        "«",
        key="agent-review-prev",
        disabled=not window.has_older,
        width="stretch",
        on_click=_shift_window,
        args=(-1,),
    )
    for position, (column, review_id) in enumerate(
        zip(numbers, window.visible, strict=True), start=window.start + 1
    ):
        column.button(
            str(position),
            key=f"agent-review-id-{review_id}",
            type="primary" if review_id == state[SELECTED_KEY] else "secondary",
            width="stretch",
            on_click=_select,
            args=(review_id,),
        )
    newer.button(
        "»",
        key="agent-review-next",
        disabled=not window.has_newer,
        width="stretch",
        on_click=_shift_window,
        args=(1,),
    )
    return int(state[SELECTED_KEY])


def _select(review_id: int) -> None:
    st.session_state[SELECTED_KEY] = review_id


def _shift_window(step: int) -> None:
    st.session_state[WINDOW_KEY] += step
