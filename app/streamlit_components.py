"""Reusable Streamlit HTML presentation helpers for the dashboard."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from html import escape
from math import ceil
from typing import Literal, NamedTuple

Tone = Literal["neutral", "accent", "blocking", "high", "warning", "info", "pass"]
Alignment = Literal["left", "right"]


@dataclass(frozen=True)
class MetricCard:
    """A compact dashboard metric card."""

    label: str
    value: str | int
    tone: Tone = "neutral"
    detail: str | None = None


@dataclass(frozen=True)
class TableCell:
    """An escaped or internally generated table cell."""

    html: str
    align: Alignment = "left"


class Chip(NamedTuple):
    """One label in a row of chips; with an address it is a link that opens in a new tab."""

    label: str
    href: str | None = None
    title: str | None = None  # shown on hover


def escape_text(value: str) -> str:
    """Return outside text safe to put between HTML tags or into an attribute."""
    # A blank line ends a CommonMark HTML block, so newlines are encoded: otherwise the rest
    # of the value would be parsed as Markdown (links, images, headings).
    return "&#10;".join(escape(value, quote=True).splitlines())


def render_page_header(
    *,
    title: str,
    kicker: str,
    body: str,
    meta_items: Sequence[tuple[str, str]] = (),
    top_links: Sequence[tuple[str, str]] = (),
) -> str:
    """Render the standalone-style dashboard header."""
    meta_html = "".join(
        f"<span>{escape_text(label)} <b>{escape_text(value)}</b></span>"
        for label, value in meta_items
    )
    links_html = (
        '<div class="mg-hero-links">'
        + "".join(
            '<a class="mg-hero-top-link" '
            f'href="{escape_text(url)}" target="_blank" rel="noreferrer">'
            f"{escape_text(label)}</a>"
            for label, url in top_links
        )
        + "</div>"
        if top_links
        else ""
    )
    return "\n".join(
        [
            '<section class="mg-app-hero">',
            '<div class="mg-app-hero-top">',
            f'<div class="mg-kicker">{escape_text(kicker)}</div>',
            links_html,
            "</div>",
            '<div class="mg-brand-row">',
            '<div class="mg-brand-mark">MR</div>',
            f"<h1>{escape_text(title)}</h1>",
            "</div>",
            f"<p>{escape_text(body)}</p>",
            f'<div class="mg-hero-meta">{meta_html}</div>' if meta_items else "",
            "</section>",
        ]
    )


def render_section(
    *,
    title: str,
    body_html: str,
    subtitle: str | None = None,
    eyebrow: str | None = None,
    action_html: str | None = None,
    anchor_id: str | None = None,
) -> str:
    """Render one dashboard panel; ``subtitle`` is shown muted beside the title."""
    eyebrow_html = (
        f'<span class="mg-panel-eyebrow">{escape_text(eyebrow)}</span>'
        if eyebrow is not None
        else ""
    )
    aside_html = "".join(filter(None, (eyebrow_html, action_html)))
    if eyebrow_html and action_html:
        aside_html = f'<div class="mg-panel-aside">{aside_html}</div>'
    section_id = f' id="{escape_text(anchor_id)}"' if anchor_id else ""
    subtitle_html = (
        f'<span class="mg-panel-subtitle">{escape_text(subtitle)}</span>'
        if subtitle is not None
        else ""
    )
    return "\n".join(
        [
            f'<section class="mg-dashboard-panel"{section_id}>',
            '<div class="mg-panel-head">',
            "<div>",
            f"<h2>{escape_text(title)}</h2>",
            subtitle_html,
            "</div>",
            aside_html,
            "</div>",
            body_html,
            "</section>",
        ]
    )


def render_metric_grid(cards: Sequence[MetricCard]) -> str:
    """Render a standalone-style metric strip."""
    return f'<div class="mg-metric-grid">{"".join(map(_render_metric_card, cards))}</div>'


def render_table(
    headers: Sequence[str],
    rows: Sequence[Sequence[TableCell]],
    *,
    empty_message: str = "No rows to display.",
) -> str:
    """Render a styled custom HTML table."""
    if not rows:
        return render_empty_state(empty_message)

    header_html = "".join(map(_render_header_cell, headers, rows[0]))
    row_html = "\n".join(map(_render_row, rows))
    return (
        '<div class="mg-table-wrap">'
        '<table class="mg-dashboard-table">'
        f"<thead><tr>{header_html}</tr></thead>"
        f"<tbody>{row_html}</tbody>"
        "</table>"
        "</div>"
    )


def render_empty_state(message: str) -> str:
    """Render a dashboard empty state."""
    return f'<div class="mg-empty-state">{escape_text(message)}</div>'


def render_raw_markdown_block(markdown: str) -> str:
    """Render raw Markdown text inside the standalone-style report block."""
    return f'<pre class="mg-raw-md">{escape_text(markdown)}</pre>'


def render_trend_chart(points: Sequence[tuple[str, int, int]]) -> str:
    """Render the blocking and warning findings of each day as a line chart."""
    if not points:
        return _trend_card(
            "Review Risk Trend",
            '<span class="mg-panel-eyebrow">Findings</span>',
            render_empty_state("No trend data is available yet."),
        )
    days, blocking, warnings = zip(*points, strict=True)
    plot = _Plot(point_count=len(points), top_count=max(1, *blocking, *warnings))
    return _trend_card(
        "Review Risk Trend",
        "\n".join(
            [
                '<div class="mg-trend-legend">',
                '<span><i class="blocking"></i>Blocking</span>',
                '<span><i class="warning"></i>Warnings</span>',
                "</div>",
            ]
        ),
        _trend_svg(
            plot,
            days,
            lines={"blocking": blocking, "warning": warnings},
            ticks={tick: str(tick) for tick in _trend_ticks(max(1, *blocking, *warnings))},
            axis_title="Findings",
            description="Blocking and warning findings over time",
        ),
    )


def render_cost_chart(points: Sequence[tuple[str, float]], currency: str = "USD") -> str:
    """Render what the LLM calls of each week cost as a line chart."""
    title = "LLM Expenditure per Week"
    if not any(cost for _, cost in points):
        return _trend_card(title, "", render_empty_state("No LLM cost is stored yet."))
    days, costs = zip(*points, strict=True)
    highest = max(costs)
    total = f'<span class="mg-panel-eyebrow">Total {sum(costs):.4f} {escape_text(currency)}</span>'
    return _trend_card(
        title,
        total,
        _trend_svg(
            _Plot(point_count=len(points), top_count=highest, left=74, width=822),
            days,
            lines={"info": costs},
            ticks={highest * step / 4: f"{highest * step / 4:.4f}" for step in range(5)},
            axis_title=currency,
            description="LLM expenditure per week",
        ),
    )


def cell_text(value: str | int, *, align: Alignment = "left", mono: bool = False) -> TableCell:
    """Create an escaped text cell."""
    css_class = "mg-cell-mono" if mono else ""
    return TableCell(
        html=f'<span class="{css_class}">{escape_text(str(value))}</span>',
        align=align,
    )


def cell_link(label: str, href: str) -> TableCell:
    """Create an escaped link cell."""
    return TableCell(
        html=f'<a class="mg-table-link" href="{escape_text(href)}" target="_self">'
        f"{escape_text(label)}</a>"
    )


def cell_pill(label: str, tone: Tone) -> TableCell:
    """Create a severity/status pill cell."""
    return TableCell(html=(f'<span class="mg-status-pill {tone}">{escape_text(label)}</span>'))


def cell_chips(chips: Sequence[Chip]) -> TableCell:
    """Create a cell with a row of chips."""
    if not chips:
        return cell_text("-")
    return TableCell(html=f'<div class="mg-chip-row">{"".join(map(_render_chip, chips))}</div>')


def _render_chip(chip: Chip) -> str:
    title = f' title="{escape_text(chip.title)}"' if chip.title else ""
    if not chip.href:
        return f'<span class="mg-chip"{title}>{escape_text(chip.label)}</span>'
    return (
        f'<a class="mg-chip mg-chip-link" href="{escape_text(chip.href)}" '
        f'target="_blank" rel="noopener"{title}>{escape_text(chip.label)}</a>'
    )


def _render_metric_card(card: MetricCard) -> str:
    detail = (
        f'<div class="mg-metric-detail">{escape_text(card.detail)}</div>'
        if card.detail is not None
        else ""
    )
    return "\n".join(
        [
            f'<div class="mg-metric-card {card.tone}">',
            f'<div class="mg-metric-value">{escape_text(str(card.value))}</div>',
            f'<div class="mg-metric-label">{escape_text(card.label)}</div>',
            detail,
            "</div>",
        ]
    )


def _render_row(row: Sequence[TableCell]) -> str:
    return f'<tr class="row-hover">{"".join(map(_render_cell, row))}</tr>'


def _render_header_cell(header: str, sample_cell: TableCell) -> str:
    # Mirror the column's cell alignment onto its header, so a right-aligned numeric
    # column (e.g. Score, Changed Lines) lines its header up over the values.
    align_class = ' class="right"' if sample_cell.align == "right" else ""
    return f"<th{align_class}>{escape_text(header)}</th>"


def _render_cell(cell: TableCell) -> str:
    align_class = " right" if cell.align == "right" else ""
    return f'<td class="mg-table-cell{align_class}">{cell.html}</td>'


def _trend_ticks(max_y: int) -> list[int]:
    if max_y <= 4:
        return list(range(max_y + 1))
    step = ceil(max_y / 4)
    ticks = list(range(0, max_y + 1, step))
    return ticks if ticks[-1] == max_y else [*ticks, max_y]


@dataclass(frozen=True)
class _Plot:
    """The drawing area of the trend chart: turns a day and a value into SVG coordinates."""

    point_count: int
    top_count: float
    left: int = 58
    top: int = 28
    width: int = 838
    height: int = 208

    def x(self, index: int) -> float:
        return self.left + index / max(1, self.point_count - 1) * self.width

    def y(self, count: float) -> float:
        return self.top + self.height - count / self.top_count * self.height

    def line(self, counts: Sequence[float]) -> list[tuple[float, float]]:
        """Return the corner points of one line."""
        return [(self.x(index), self.y(count)) for index, count in enumerate(counts)]


def _trend_svg(
    plot: _Plot,
    days: Sequence[str],
    *,
    lines: Mapping[Tone, Sequence[float]],
    ticks: Mapping[float, str],
    axis_title: str,
    description: str,
) -> str:
    middle = plot.y(0) - plot.height / 2
    return "\n".join(
        [
            '<div class="mg-trend-chart-body">',
            '<svg class="mg-trend-svg" viewBox="0 0 920 290" '
            f'role="img" aria-label="{escape_text(description)}">',
            *(_trend_grid_line(plot, value, label) for value, label in ticks.items()),
            *(_trend_polyline(plot, values, tone) for tone, values in lines.items()),
            *(_trend_circles(plot, values, tone) for tone, values in lines.items()),
            *(
                _trend_x_label(plot, index, day)
                for index, day in enumerate(days)
                if _should_show_x_label(index, len(days))
            ),
            f'<text class="mg-trend-axis-title" x="16" y="{middle}" '
            f'transform="rotate(-90 16 {middle})">{escape_text(axis_title)}</text>',
            "</svg>",
            "</div>",
        ]
    )


def _trend_card(title: str, head_html: str, body_html: str) -> str:
    return "\n".join(
        [
            '<section class="mg-trend-chart-card">',
            '<div class="mg-trend-chart-head">',
            f"<h2>{title}</h2>",
            head_html,
            "</div>",
            body_html,
            "</section>",
        ]
    )


def _trend_grid_line(plot: _Plot, value: float, label: str) -> str:
    y = plot.y(value)
    return (
        f'<line class="mg-trend-grid" x1="{plot.left:.2f}" y1="{y:.2f}" '
        f'x2="{plot.left + plot.width:.2f}" y2="{y:.2f}" />\n'
        f'<text class="mg-trend-y-label" x="{plot.left - 14}" '
        f'y="{y + 4:.2f}" text-anchor="end">{label}</text>'
    )


def _trend_polyline(plot: _Plot, counts: Sequence[float], tone: Tone) -> str:
    corners = " ".join(f"{x:.2f},{y:.2f}" for x, y in plot.line(counts))
    return f'<polyline class="mg-trend-line {tone}" points="{corners}" />'


def _trend_circles(plot: _Plot, counts: Sequence[float], tone: Tone) -> str:
    return "\n".join(
        f'<circle class="mg-trend-point {tone}" cx="{x:.2f}" cy="{y:.2f}" r="4.2" />'
        for x, y in plot.line(counts)
    )


def _trend_x_label(plot: _Plot, index: int, day: str) -> str:
    return (
        f'<text class="mg-trend-x-label" x="{plot.x(index):.2f}" '
        f'y="{plot.top + plot.height + 28}" text-anchor="middle">{escape_text(day)}</text>'
    )


def _should_show_x_label(index: int, point_count: int) -> bool:
    """Show at most eight dates, evenly spread and counted back from the last one."""
    return (point_count - 1 - index) % ceil(point_count / 8) == 0
