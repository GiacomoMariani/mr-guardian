"""Every number stands under its own label: a swapped field would look right to a reader."""

import re
from datetime import UTC, datetime, timedelta
from itertools import batched

import pytest

from mr_guardian.models.policy import Severity
from mr_guardian.models.review import Finding, summarize_review_evaluations
from mr_guardian.storage import ReviewHistoryStore
from tests.factories import make_run, make_weekly
from tests.ui.test_dashboard_pages import open_page, open_section, text

NOW = datetime.now(UTC)
CARD = re.compile(r'mg-metric-value">([^<]*)</div>\s*<div class="mg-metric-label">([^<]*)<')


@pytest.fixture
def numbers(store: ReviewHistoryStore) -> None:
    """Dana's six tickets: 1 passes, 2 pass with warnings, 3 fail. Only T-1 is approved."""
    outcomes: list[tuple[str, dict[Severity, int]]] = [
        ("T-1", {"blocking": 4, "high": 3, "warning": 2, "info": 1}),
        ("T-1", {}),
        ("T-2", {"warning": 1}),
        ("T-3", {"warning": 1}),
        ("T-4", {"high": 1}),
        ("T-5", {"high": 1}),
        ("T-6", {"blocking": 1}),
    ]
    for age, (ticket, counts) in enumerate(reversed(outcomes)):
        findings = [
            Finding(rule_id="R", severity=severity, message="m", source="s")
            for severity, count in counts.items()
            for _ in range(count)
        ]
        store.store_review_run(
            make_run(
                ticket_key=ticket,
                risk=next(iter(counts), "none"),
                findings=findings,
                evaluations=summarize_review_evaluations(findings),
                is_final=not counts,
                timestamp=NOW - timedelta(days=age, minutes=1),
                **{f"{severity}_count": count for severity, count in counts.items()},
            )
        )
    store.store_weekly_llm_review(make_weekly())


def cards(html: str) -> dict[str, str]:
    """Return the metric cards as label -> value."""
    return {label: value for value, label in CARD.findall(html)}


def rows(html: str, column: str) -> list[dict[str, str]]:
    """Return the rows of the first table with this column, as column -> cell text."""
    for table in re.findall(r"<table.*?</table>", html, re.DOTALL):
        heads, cells = (
            [re.sub(r"<[^>]+>", "", cell).strip() for cell in re.findall(pattern, table, re.DOTALL)]
            for pattern in (r"<th[ >].*?</th>", r"<td[ >].*?</td>")
        )
        if column in heads:
            return [dict(zip(heads, row, strict=True)) for row in batched(cells, len(heads))]
    pytest.fail(f"no table with the column {column!r}")


def test_delivery_health_numbers(numbers: None) -> None:
    shown = cards(text(open_section("Delivery Health")))

    assert (shown["Pass"], shown["Fail"], shown["Pass Rate"]) == ("1", "3", "50.0%")
    assert shown["Approved / Observed"] == "4/5"
    assert shown["Blocking / High / Warning"] == "6/7/8"


def test_lead_review_numbers(numbers: None) -> None:
    html = text(open_section("Lead Review"))
    [dana] = rows(html, "Avg Approval Attempts")

    assert cards(html)["Approved Tickets"] == "1"
    assert (cards(html)["Coding Score"], cards(html)["MR Structure Score"]) == ("75", "100")
    assert (dana["Avg Attempts"], dana["Avg Approval Attempts"]) == ("1.2", "2")


def test_developer_page_numbers(numbers: None) -> None:
    review = rows(text(open_page(view="developer", developer="Dana")), "Changed Lines")[-1]

    shown = [review[name] for name in ("Blocking", "High", "Warnings", "Info")]
    assert shown == ["4", "3", "2", "1"]


def test_trend_chart_draws_each_severity_in_its_own_line(numbers: None) -> None:
    html = text(open_section("Trends"))

    # Four blocking findings are the maximum, so that point touches the top of the chart.
    assert re.search(r'mg-trend-point blocking" cx="[\d.]+" cy="28.00"', html)
    assert not re.search(r'mg-trend-point warning" cx="[\d.]+" cy="28.00"', html)
