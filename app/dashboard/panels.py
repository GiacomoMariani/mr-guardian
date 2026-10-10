"""Small shared panels: the ETA notes and the token card. Pure: models in, HTML out."""

from collections.abc import Iterable

from app.dashboard.formatting import cost_detail, format_amount, format_datetime, format_tokens
from app.streamlit_components import MetricCard, escape_text
from mr_guardian.models.dashboard import DashboardEtaNote
from mr_guardian.models.history import WeeklyCost


def eta_note_panel(note: DashboardEtaNote | None, phase_label: str) -> str:
    """Show the current ETA note above a reminder to confirm the dates with the team."""
    phase = escape_text(phase_label.lower())
    disclaimer = (
        '<div class="mg-eta-disclaimer">'
        f"Based on AI evaluation. Confirm {phase} dates and delivery risk with the team."
        "</div>"
    )
    if note is not None:
        return _eta_note(note, footer=disclaimer)
    message = f'<div class="mg-eta-message">No {phase} ETA note has been set yet.</div>'
    return f'<div class="mg-eta-note empty">\n{message}\n{disclaimer}\n</div>'


def eta_note_history_panel(notes: Iterable[DashboardEtaNote]) -> str:
    """Show the older ETA notes, without the reminder."""
    return '<div class="mg-eta-history">' + "\n".join(map(_eta_note, notes)) + "</div>"


def _eta_note(note: DashboardEtaNote, footer: str = "") -> str:
    target_date = note.target_date.isoformat() if note.target_date is not None else "-"
    lines = [
        '<div class="mg-eta-note">',
        f'<div class="mg-eta-message">{escape_text(note.message)}</div>',
        '<div class="mg-eta-meta">',
        f"<span>Target <b>{target_date}</b></span>",
        f"<span>Updated <b>{format_datetime(note.updated_at)}</b></span>",
        "</div>",
        footer,
        "</div>",
    ]
    return "\n".join(filter(None, lines))


def week_cost_card(cost: WeeklyCost) -> MetricCard:
    """Show what a whole week cost, with its parts and the caching saving below."""
    parts = {
        "Merge requests": cost.merge_requests_usd,
        "weekly review": cost.weekly_reviews_usd,
        "developer reviews": cost.developer_reviews_usd,
        "saved by prompt caching": cost.cache_savings_usd or None,
    }
    return MetricCard(
        "Total Week Cost (USD)",
        format_amount(cost.total_usd),
        "neutral",
        detail=" · ".join(
            f"{name} {format_amount(amount)}"
            for name, amount in parts.items()
            if amount is not None
        ),
    )


def tokens_card(
    tokens: int | None, cost: float | None, currency: str, *, saved: float | None = None
) -> MetricCard:
    """Show LLM usage, with its cost and the caching saving below when the calls are priced."""
    return MetricCard(
        "LLM Tokens",
        format_tokens(tokens),
        "neutral",
        detail=cost_detail(cost, currency, saved=saved),
    )
