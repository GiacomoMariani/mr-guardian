"""The configured policies: the catalog the reports link to, and the "browse all" list."""

from collections.abc import Mapping, Sequence
from itertools import batched
from pathlib import Path

import streamlit as st

from app.dashboard.formatting import rule_source_url
from mr_guardian.config import get_settings
from mr_guardian.models.policy import PolicyRule
from mr_guardian.policies.catalog import load_rule_catalog, summarize_catalog
from mr_guardian.policies.loader import PolicyLoadError, policy_paths_from_directory

CHECKS_PER_ROW = 4
OPEN_KEY = "browse_all_checks_open"

type PolicyFingerprint = tuple[tuple[str, int], ...]


def rule_catalog() -> dict[str, PolicyRule]:
    """Return the configured policies; the page still works when a policy file is invalid."""
    policy_dir = get_settings().policy_dir
    try:
        catalog = _cached_catalog(policy_dir, _fingerprint(policy_dir))
    except PolicyLoadError as error:
        st.warning(f"The policy catalog could not be loaded. {str(error).splitlines()[0]}")
        return {}
    if not catalog:
        st.warning(f"The policy catalog is empty: there is no rule in '{policy_dir}'.")
    return catalog


def _fingerprint(policy_dir: Path) -> PolicyFingerprint:
    """Name and mtime of every policy file: changes when one is edited, added or removed."""
    paths = policy_paths_from_directory(policy_dir)
    return tuple((path.name, path.stat().st_mtime_ns) for path in paths)


@st.cache_data(show_spinner=False, max_entries=4)
def _cached_catalog(policy_dir: Path, fingerprint: PolicyFingerprint) -> dict[str, PolicyRule]:
    return load_rule_catalog(policy_dir)


def render_browse_all(catalog: Mapping[str, PolicyRule]) -> None:
    """Draw the button that opens the list of every policy."""
    if not catalog:
        return
    active = {rule_id: rule for rule_id, rule in catalog.items() if rule.enabled}
    summary = summarize_catalog(active)
    # Not an expander: that draws its content even while closed, one popover per policy.
    if st.button(f"Browse all {len(catalog)} policies", key="browse_all_checks_btn"):
        st.session_state[OPEN_KEY] = not st.session_state.get(OPEN_KEY, False)
    if not st.session_state.get(OPEN_KEY, False):
        return
    st.caption(
        f"{summary.by_type.get('llm', 0)} LLM · "
        f"{summary.by_type.get('deterministic', 0)} deterministic · "
        f"{summary.blocking} blocking · {len(summary.by_dimension)} dimensions"
        + (f" · {off} off" if (off := len(catalog) - len(active)) else "")
    )
    for title, rule_type in (("Deterministic gates", "deterministic"), ("LLM judgment", "llm")):
        rule_ids = sorted(rule_id for rule_id, rule in catalog.items() if rule.type == rule_type)
        if rule_ids:
            running = sum(rule_id in active for rule_id in rule_ids)
            st.markdown(f"**{title}** ({running})")
            _rule_grid(rule_ids, catalog)


def _rule_grid(rule_ids: Sequence[str], catalog: Mapping[str, PolicyRule]) -> None:
    for row in batched(rule_ids, CHECKS_PER_ROW):
        for column, rule_id in zip(st.columns(CHECKS_PER_ROW), row, strict=False):
            with column:
                _rule_popover(rule_id, catalog[rule_id])


def _rule_popover(rule_id: str, rule: PolicyRule) -> None:
    kind = "LLM" if rule.type == "llm" else "Deterministic"
    with st.popover(rule_id if rule.enabled else f"{rule_id} (off)", width="stretch"):
        st.markdown(f"**{rule_id}**")
        switched_off = "" if rule.enabled else " · switched off"
        st.caption(f"{kind} · {rule.severity} · {rule.evaluation}{switched_off}")
        st.write(rule.description)
        if rule.prompt:
            st.caption("LLM prompt")
            st.code(rule.prompt.strip(), language="markdown")
        if source_url := rule_source_url(rule.source):
            st.markdown(f"[View source ↗]({source_url})")
