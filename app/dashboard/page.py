"""What every dashboard view shares."""

from collections.abc import Callable, Mapping, Sequence
from typing import NamedTuple

import streamlit as st

from app.dashboard.data import HistoryFile
from mr_guardian.models.policy import PolicyRule
from mr_guardian.reporting.design_system import DesignTheme


class Page(NamedTuple):
    """The history and the policies a view reads, and how the reader looks at them."""

    history: HistoryFile
    theme: DesignTheme
    catalog: Mapping[str, PolicyRule]
    place: Mapping[str, str]  # the chosen tab and theme, as query parameters


def show(html: str) -> None:
    """Write HTML from the component builders, which escape every stored value."""
    st.markdown(html, unsafe_allow_html=True)


def pick_review[ReviewT](
    label: str, reviews: Sequence[ReviewT], *, period: Callable[[ReviewT], str], key: str
) -> ReviewT | None:
    """Return the review of the newest period, or of the one the reader chose."""
    by_period: dict[str, ReviewT] = {}
    for review in reviews:  # newest first, so a corrected review hides the one it corrects
        by_period.setdefault(period(review), review)
    if len(by_period) < 2:
        return next(iter(by_period.values()), None)
    newest = next(iter(by_period))
    if st.session_state.get(key) == st.session_state.get(f"{key}_newest"):
        st.session_state[key] = newest  # the reader chose no other one: follow the newest
    st.session_state[f"{key}_newest"] = newest
    return by_period[st.selectbox(label, list(by_period), key=key)]
