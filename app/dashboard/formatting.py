"""Text, tone and link helpers for the dashboard. Pure: no Streamlit, no database."""

from collections.abc import Mapping
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Final
from urllib.parse import quote, urlencode

from app.streamlit_components import Tone
from mr_guardian.models.lead_dashboard import TrendDirection
from mr_guardian.models.review import RiskLevel

SOURCE_URL = "https://github.com/GiacomoMariani/mr-guardian"
_RULE_SOURCE_BLOB = f"{SOURCE_URL}/blob/main/sources/yaml/"
# The words and the colour of a trend, in the tables and on the cards.
TREND_PILLS: Final[Mapping[TrendDirection, tuple[str, Tone]]] = {
    "improving": ("Improving", "pass"),
    "declining": ("Declining", "blocking"),
    "stable": ("Stable", "info"),
    "insufficient_data": ("Stable", "info"),  # too few reviews are no reason for concern
}


def rule_source_url(source: str) -> str | None:
    """Map a rule ``source`` (``file.yml#ID``) to its file URL on the public repo."""
    filename = source.split("#", 1)[0].strip()
    if not filename.endswith((".yml", ".yaml")):
        return None
    return _RULE_SOURCE_BLOB + filename


def format_tokens(count: int | None) -> str:
    """Dashboard token count with thousands separators; '-' when there are none."""
    if count is None:
        return "-"
    return f"{count:,}"


def format_amount(amount: float | None) -> str:
    """Return an amount of money without its currency, or "-" when it is unknown."""
    return "-" if amount is None else f"{amount:.4f}"


def cost_detail(
    amount: float | None, currency: str = "USD", *, saved: float | None = None
) -> str | None:
    """Subtitle under a token figure: the cost, and what caching saved; None when unpriced.
    A generic fallback rate (for unpriced models) is never flagged."""
    if amount is None:
        return None
    cost = f"{amount:.4f} {currency}"
    return f"{cost} · {saved:.4f} {currency} saved by prompt caching" if saved else cost


def risk_tone(risk: RiskLevel) -> Tone:
    """Return the colour of a risk level; no risk is green."""
    return "pass" if risk == "none" else risk


def score_tone(score: int) -> Tone:
    """Return the colour of a score: green above 90, yellow from 75, red below."""
    if score > 90:
        return "pass"
    return "warning" if score >= 75 else "blocking"


def evaluation_label(evaluation: str) -> str:
    """Return an evaluation dimension as readers see it."""
    if evaluation == "mr_structure":
        return "MR Structure"
    return evaluation.replace("_", " ").title()


def format_number(value: float | int | None) -> str:
    """Return a number with at most one decimal, or "-" when there is none."""
    if value is None:
        return "-"
    if isinstance(value, float):
        # Whole numbers read cleaner without a trailing ".0" (75.0 -> 75); keep one
        # decimal for genuine fractions (1.33 -> 1.3).
        return str(int(value)) if value.is_integer() else f"{value:.1f}"
    return str(value)


def format_datetime(value: datetime) -> str:
    """Return a time to the minute."""
    # Human-readable instead of a raw ISO string (no "T", seconds, or tz offset),
    # so it stays readable in cards and doesn't wrap across lines in the metric grid.
    return value.strftime("%Y-%m-%d %H:%M")


def developer_link(developer_id: str, place: Mapping[str, str] = MappingProxyType({})) -> str:
    """Link to one developer. It loads the page again, so the tab and the theme travel along."""
    query = {"view": "developer", "developer": developer_id, **place}
    return f"?{urlencode(query, safe='', quote_via=quote)}"


def dashboard_link(place: Mapping[str, str]) -> str:
    """Link back to the tab and the theme a developer page was opened from."""
    return f"./?{urlencode(place, quote_via=quote)}" if place else "./"


def window_label(days: int, end_at: datetime) -> str:
    """Name the days shown; a window that ended earlier also says when."""
    is_current = end_at.date() >= datetime.now(UTC).date()
    return f"{days} days" if is_current else f"{days} days to {end_at:%Y-%m-%d}"
