"""One panel for every stored LLM review: the weekly team review and the developer review."""

from collections.abc import Sequence
from datetime import date
from typing import Final

from app.dashboard.formatting import format_datetime, score_tone
from app.dashboard.panels import tokens_card, week_cost_card
from app.streamlit_components import (
    MetricCard,
    Tone,
    cell_pill,
    escape_text,
    render_empty_state,
    render_metric_grid,
)
from mr_guardian.models.developer_review import DeveloperLlmReviewRecord
from mr_guardian.models.history import WeeklyCost
from mr_guardian.models.period_review import PeriodReviewResult
from mr_guardian.models.weekly_review import WeeklyLlmReviewRecord

LlmReview = WeeklyLlmReviewRecord | DeveloperLlmReviewRecord

WORST_FIRST: Final[tuple[Tone, ...]] = ("blocking", "high", "warning", "pass")
RESULT_TONES: Final[dict[PeriodReviewResult, Tone]] = {
    "optimal": "pass",
    "on_track": "pass",
    "needs_attention": "warning",
    "at_risk": "high",
    "blocked": "blocking",
}


def result_badge(review: LlmReview | None) -> str:
    """Show the result of a review in its colour, or nothing without a review."""
    if review is None:
        return ""
    return cell_pill(review.result.replace("_", " ").title(), RESULT_TONES[review.result]).html


def readiness_badge(review: WeeklyLlmReviewRecord | None) -> str:
    """Show the weekly score in the worse of two colours: its own and that of the result."""
    value, tone = "—", "neutral"
    if review is not None:
        value = f"{review.score}%"
        tone = min(score_tone(review.score), RESULT_TONES[review.result], key=WORST_FIRST.index)
    return (
        f'<div class="mg-readiness-badge {tone}">'
        f"<span>Readiness</span><strong>{value}</strong></div>"
    )


def weekly_panel(review: WeeklyLlmReviewRecord | None, week_cost: WeeklyCost | None = None) -> str:
    """Show one weekly review of the team, and what its whole week cost."""
    if review is None:
        return render_empty_state("No weekly LLM review has been stored yet.")
    start, end = review.week_start, review.week_end
    return _panel(
        review,
        title="Weekly assessment",
        subject=f"Week {start} to {end}",
        source="LLM-generated weekly review",
        window=("Week", start, end),
        volume=[
            MetricCard(label="MRs This Week", value=review.mr_count, tone="accent"),
            MetricCard(label="Developers", value=review.developer_count, tone="neutral"),
        ],
        closing=[week_cost_card(week_cost)] if week_cost else [],
    )


def developer_panel(review: DeveloperLlmReviewRecord | None) -> str:
    """Show one biweekly review of a developer."""
    if review is None:
        return render_empty_state("No developer LLM review has been stored yet.")
    start, end = review.period_start, review.period_end
    return _panel(
        review,
        title="Developer assessment",
        subject=f"{escape_text(review.developer_id)} · {start} to {end}",
        source="LLM-generated developer review",
        window=("Window", start, end),
        volume=[MetricCard(label="Reviews", value=review.review_request_count, tone="accent")],
    )


def _panel(
    review: LlmReview,
    *,
    title: str,
    subject: str,
    source: str,
    window: tuple[str, date, date],
    volume: Sequence[MetricCard],
    closing: Sequence[MetricCard] = (),
) -> str:
    score = f"{review.score}/100"
    summary = escape_text(review.summary).replace("&#10;", "<br>")
    window_label, start, end = window
    cards = [
        MetricCard(
            label="LLM Score",
            value=score,
            tone=score_tone(review.score),
            detail="Calculated by LLM",
        ),
        *volume,
        MetricCard(label="Tickets", value=review.ticket_count, tone="neutral"),
        MetricCard(
            label="Approved / Observed",
            value=f"{review.approved_ticket_count}/{review.observed_ticket_count}",
            tone="pass",
        ),
        MetricCard(
            label="Blocking / High / Warning",
            value=f"{review.blocking_review_count}/{review.high_risk_review_count}"
            f"/{review.warning_review_count}",
            tone=_worst_tone(review),
            detail=f"Info reviews {review.info_review_count}",
        ),
        tokens_card(
            review.total_tokens,
            review.estimated_cost_usd,
            review.currency,
            saved=review.cache_savings_usd,
        ),
        *closing,
    ]
    return "\n".join(
        [
            '<div class="mg-profile-card mg-weekly-review-card">',
            '<div class="mg-profile-card-head">',
            "<div>",
            f'<div class="mg-profile-card-title">{title}</div>',
            f'<div class="mg-profile-card-meta">{subject} · '
            f"Stored {format_datetime(review.created_at)}</div>",
            "</div>",
            '<div class="mg-weekly-score">'
            f"<span>LLM-calculated score</span><strong>{score}</strong></div>",
            "</div>",
            render_metric_grid(cards),
            f'<div class="mg-profile-card-body">{summary}</div>',
            '<div class="mg-weekly-review-lists">',
            _bullets("Top risks", review.top_risks, "No top risks recorded."),
            _bullets(
                "Recommended actions",
                review.recommended_actions,
                "No recommended actions recorded.",
            ),
            "</div>",
            '<div class="mg-profile-card-foot">',
            f"<span>{source}</span>",
            f"<span>Provider <b>{escape_text(review.provider)}</b></span>",
            f"<span>Model <b>{escape_text(review.model)}</b></span>",
            f"<span>{window_label} <b>{start}</b> to <b>{end}</b></span>",
            f"<span>{token_usage(review)}</span>",
            f"<span>Cost of this review <b>{escape_text(cost(review))}</b></span>",
            *_savings(review),
            "</div>",
            "</div>",
        ]
    )


def _bullets(title: str, values: Sequence[str], empty_message: str) -> str:
    items = "".join(f"<li>{escape_text(value)}</li>" for value in values)
    return "\n".join(
        [
            '<div class="mg-weekly-review-list">',
            f"<h3>{title}</h3>",
            f"<ul>{items or f'''<li class="empty">{empty_message}</li>'''}</ul>",
            "</div>",
        ]
    )


def _worst_tone(review: LlmReview) -> Tone:
    if review.blocking_review_count:
        return "blocking"
    if review.high_risk_review_count:
        return "high"
    return "warning" if review.warning_review_count else "pass"


def token_usage(review: LlmReview) -> str:
    """Name the stored token counts; a provider may leave some out."""
    counts = {
        "input": review.input_tokens,
        "cached": review.cached_input_tokens,
        "output": review.output_tokens,
        "total": review.total_tokens,
    }
    parts = [f"{label} {count}" for label, count in counts.items() if count is not None]
    return " · ".join(parts) or "token usage unavailable"


def _savings(review: LlmReview) -> list[str]:
    """Name what prompt caching saved, if anything."""
    if not review.cache_savings_usd:
        return []
    amount = f"{review.cache_savings_usd:.4f} {review.currency}"
    return [f"<span>Saved by prompt caching <b>{escape_text(amount)}</b></span>"]


def cost(review: LlmReview) -> str:
    """Return what writing this review cost."""
    if review.estimated_cost_usd is None:
        return "unavailable"
    return f"{review.estimated_cost_usd:.4f} {review.currency}"
