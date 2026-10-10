"""What a visitor of the demo sees. Each test fails when its old mistake comes back."""

import re
from datetime import UTC, date, datetime, timedelta, tzinfo
from html import unescape
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pytest

from app.dashboard import data, formatting, llm_review
from app.streamlit_style import dashboard_css
from mr_guardian.core.review_window import ReviewWindow
from mr_guardian.models.review import LlmReviewSummary
from mr_guardian.models.weekly_review import WeeklyLlmReviewRecord
from mr_guardian.reporting.design_system import DARK_PALETTE, LIGHT_PALETTE, DesignPalette
from mr_guardian.storage import ReviewHistoryStore
from tests.factories import make_developer_review, make_run, make_weekly
from tests.ui.test_dashboard_pages import open_page, open_section, text

NOW = datetime.now(UTC)
JUNE = datetime(2026, 6, 11, 15, 30, tzinfo=UTC)


# --- a quiet project ---------------------------------------------------------------------


def test_a_quiet_project_shows_its_last_active_days(store: ReviewHistoryStore) -> None:
    # The upload order is not the time order: the newest review has the lowest ID.
    store.store_review_run(make_run(ticket_key="T-1", timestamp=JUNE))
    store.store_review_run(make_run(ticket_key="T-0", timestamp=JUNE - timedelta(days=40)))

    assert "30 days to 2026-06-11" in text(open_section("Delivery Health"))
    lead = open_section("Lead Review")
    developer = open_page(view="developer", developer="Dana")
    for page, days in ((lead, "lead_lookback_days"), (developer, "developer_detail_lookback_days")):
        assert "30 days to 2026-06-11" in text(page)
        assert "T-1" in text(page)
        assert "T-0" not in text(page)
        page.number_input(key=days).set_value(50).run()
        assert "T-0" in text(page)


def test_a_date_in_the_future_does_not_hide_the_history(store: ReviewHistoryStore) -> None:
    store.store_review_run(make_run(timestamp=JUNE))
    store.store_review_run(make_run(timestamp=NOW + timedelta(hours=2)))

    assert ReviewWindow.latest(store, days=30).end_at == JUNE


def test_the_window_has_the_chosen_number_of_days(store: ReviewHistoryStore) -> None:
    newest = NOW - timedelta(days=10)
    store.store_review_run(make_run(timestamp=newest))

    assert ReviewWindow.latest(store, days=7).end_at == newest
    assert ReviewWindow.latest(store, days=30).end_at > newest


def test_a_current_window_has_no_date() -> None:
    assert formatting.window_label(30, NOW) == "30 days"


def test_a_new_day_is_a_new_cache_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Tomorrow(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:  # type: ignore[override]
            return datetime.now(tz) + timedelta(days=1)

    today = data.current_history(tmp_path / "history.sqlite")
    monkeypatch.setattr(data, "datetime", Tomorrow)

    assert data.current_history(tmp_path / "history.sqlite") != today


# --- the right review and the right numbers ----------------------------------------------


def test_a_week_shows_all_of_its_costs(store: ReviewHistoryStore) -> None:
    summary = LlmReviewSummary(
        status="succeeded", provider="p", model="m", duration_ms=1, estimated_cost_usd=0.003
    )
    days = {"week_start": date(2026, 10, 5), "week_end": date(2026, 10, 11)}
    period = {"period_start": date(2026, 9, 28), "period_end": date(2026, 10, 11)}
    store.store_review_run(
        make_run(llm_summary=summary, timestamp=datetime(2026, 10, 6, tzinfo=UTC))
    )
    store.store_weekly_llm_review(
        make_weekly(**days, estimated_cost_usd=0.01, cache_savings_usd=0.002)
    )
    store.store_developer_llm_review(make_developer_review(**period, estimated_cost_usd=0.1))

    weekly = text(open_section("Delivery Health"))
    trends = text(open_section("Trends"))

    assert re.search(r"0\.1130\D+Total Week Cost \(USD\)", weekly)
    assert "Merge requests 0.0030 · weekly review 0.0100 · developer reviews 0.1000" in weekly
    assert "saved by prompt caching 0.0020" in weekly
    assert "Total 0.1130 USD" in trends
    row = trends[trends.index("2026-10-05", trends.index("Weekly Expenditure")) :]
    assert re.findall(r">(\d\.\d{4})<", row)[:5] == [
        "0.0030",
        "0.0100",
        "0.1000",
        "0.1130",
        "0.0020",
    ]


def test_every_week_keeps_its_own_cost(store: ReviewHistoryStore) -> None:
    monday = date(2026, 1, 5)
    with store.transaction():
        for number in range(27):
            start = monday + timedelta(weeks=number)
            days = {"week_start": start, "week_end": start + timedelta(days=6)}
            store.store_weekly_llm_review(make_weekly(**days, estimated_cost_usd=number + 1))

    weekly = text(open_section("Delivery Health"))
    trends = text(open_section("Trends"))

    assert re.search(r">27\.0000\D+Total Week Cost", weekly)  # the newest week is selected
    table = trends[trends.index("Weekly Expenditure") :]
    assert "2026-07-06" in table  # of 27 weeks, the oldest one is left out
    assert "2026-01-05" not in table


def test_the_newest_review_opens_first_not_the_highest_id(store: ReviewHistoryStore) -> None:
    store.store_review_run(make_run(generated_review_report="# Newest", timestamp=NOW))
    older = make_run(generated_review_report="# Older", timestamp=NOW - timedelta(days=3))
    store.store_review_run(older)

    shown = text(open_page())

    assert "# Newest" in shown
    assert "# Older" not in shown


def test_the_header_counts_every_stored_review(store: ReviewHistoryStore) -> None:
    with store.transaction():
        for number in range(51):
            store.store_review_run(make_run(developer_id=f"Dev {number % 2}", timestamp=NOW))

    assert re.search(r"Reviews\D+51\b", text(open_page()))


def test_trends_keep_the_severities_apart(store: ReviewHistoryStore) -> None:
    counts = {"blocking_count": 7, "high_count": 4, "warning_count": 2}
    store.store_review_run(make_run(**counts, timestamp=NOW))

    shown = text(open_section("Trends"))

    assert "Last 90 active days" in shown
    assert re.findall(r">(\d+)<", shown[shown.index("<table") :]) == ["7", "2"]
    height = dict(re.findall(r'mg-trend-point (\w+)" cx="[\d.]+" cy="([\d.]+)"', shown))
    assert float(height["blocking"]) < float(height["warning"])  # SVG counts from the top


@pytest.mark.parametrize(
    ("result", "score", "tone"),
    [
        ("on_track", 95, "pass"),
        ("on_track", 80, "warning"),
        ("on_track", 66, "blocking"),
        ("needs_attention", 93, "warning"),
        ("at_risk", 95, "high"),
        ("blocked", 95, "blocking"),
    ],
)
def test_readiness_has_the_worse_colour_of_result_and_score(
    result: str, score: int, tone: str
) -> None:
    weekly = make_weekly(result=result, score=score).model_dump()
    badge = llm_review.readiness_badge(WeeklyLlmReviewRecord(weekly_review_id=1, **weekly))

    assert f'class="mg-readiness-badge {tone}"' in badge


def test_an_unknown_cost_is_not_zero() -> None:
    weekly = make_weekly(estimated_cost_usd=None).model_dump()

    assert llm_review.cost(WeeklyLlmReviewRecord(weekly_review_id=1, **weekly)) == "unavailable"


def test_the_current_note_is_not_repeated_under_previous_notes(store: ReviewHistoryStore) -> None:
    for message in ("Older note", "Current note"):
        store.set_eta_note(message=message)

    page = open_section("Delivery Health")

    assert [box.label for box in page.expander] == ["Previous notes (1)"]
    assert text(page).count("Current note") == 1


def test_every_readiness_colour_has_a_style() -> None:
    css = dashboard_css("dark")

    # Green is the badge's own colour.
    for tone in {"neutral", *llm_review.WORST_FIRST} - {"pass"}:
        assert f".mg-readiness-badge.{tone}" in css


def test_a_policy_that_is_switched_off_is_not_counted_as_a_gate() -> None:
    page = open_page().button(key="browse_all_checks_btn").click().run()

    [counts] = [caption.value for caption in page.caption if "dimensions" in caption.value]
    running, off = re.search(r"(\d+) deterministic .* (\d+) off$", counts).groups()  # type: ignore[union-attr]
    assert off == "1"
    assert f"**Deterministic gates** ({running})" in text(page)
    names = [node.proto.popover.label for node in page.main if node.type == "popover"]
    assert [name for name in names if name.endswith("(off)")] == ["AI-CODE-001 (off)"]


# --- links -------------------------------------------------------------------------------


def links(html: str, target: str = "_self") -> list[dict[str, str]]:
    """Return the query of every link to this page."""
    hrefs = [unescape(href) for href in re.findall(rf'href="([^"]*)" target="{target}"', html)]
    return [dict(parse_qsl(urlsplit(href).query)) for href in hrefs]


@pytest.mark.parametrize("section", ["Lead Review", "Recent Reviews"])
def test_a_developer_page_leads_back_to_the_same_tab_and_theme(
    store: ReviewHistoryStore, section: str
) -> None:
    store.store_review_run(make_run(timestamp=NOW))
    page = open_section(section)
    page.selectbox(key="dashboard_theme").set_value("Light").run()

    [to_developer] = links(text(page))
    developer_page = open_page(**to_developer)
    [back] = links(text(developer_page))

    assert to_developer == {"view": "developer", "developer": "Dana"} | back
    assert back == {"dashboard_section": section, "dashboard_theme": "Light"}
    light = page.markdown[0].value
    assert developer_page.markdown[0].value == light
    returned = open_page(**back)
    assert returned.markdown[0].value == light
    assert returned.radio(key="dashboard_section").value == section


def test_the_developer_link_in_the_report_keeps_the_place(
    store: ReviewHistoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.store_review_run(make_run(timestamp=NOW))
    reports: list[str] = []
    monkeypatch.setattr("streamlit.iframe", lambda html, **_: reports.append(html))
    place = {"dashboard_section": "Agent Review", "dashboard_theme": "Light"}

    open_page(**place)

    [link] = [link for link in links(reports[-1], target="_blank") if "developer" in link]
    assert link == {"view": "developer", "developer": "Dana"} | place


def test_a_developer_page_without_a_name_leads_back_too() -> None:
    assert links(text(open_page(view="developer", dashboard_section="Trends"))) == [
        {"dashboard_section": "Trends"}
    ]


# --- readable in both themes -------------------------------------------------------------


@pytest.mark.parametrize(
    "text_of",
    [
        "a.mg-hero-top-link",
        "a.mg-table-link",
        "a.mg-chip-link",
        '[data-testid="stCheckbox"] label div',
    ],
)
def test_text_colours_do_not_follow_the_browser(text_of: str) -> None:
    # Streamlit's own rules have one class and one element, so ours need one class more.
    rules = re.findall(r"([^{}]+)\{([^{}]*)\}", dashboard_css("dark"))

    assert any(f".stApp {text_of}" in selector and "color:" in body for selector, body in rules)


def test_open_boxes_and_links_under_the_pointer_look_different() -> None:
    css = dashboard_css("dark")

    assert "details[open] > summary {\n  background: var(--surface-2s);" in css
    assert ".stApp a.mg-table-link:hover" in css


def contrast(first: str, second: str) -> float:
    """Return the WCAG contrast of two ``#rrggbb`` colours."""

    def luminance(colour: str) -> float:
        channels = [int(colour[start : start + 2], 16) / 255 for start in (1, 3, 5)]
        red, green, blue = (
            c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels
        )
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue

    low, high = sorted((luminance(first), luminance(second)))
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("palette", [DARK_PALETTE, LIGHT_PALETTE], ids=["dark", "light"])
def test_text_on_solid_colours_is_readable(palette: DesignPalette) -> None:
    css = files("mr_guardian").joinpath("reporting/assets/report.css").read_text("utf-8")

    assert "color:#fff" not in css
    for solid in (palette.ink, palette.block, palette.warn, palette.pass_color, palette.info):
        assert contrast(palette.surface, solid) > 4


def test_the_report_frame_measures_its_content(
    store: ReviewHistoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.store_review_run(make_run(timestamp=NOW))
    options: list[dict[str, object]] = []
    monkeypatch.setattr("streamlit.iframe", lambda html, **more: options.append(more))

    text(open_page())

    assert options == [{}]  # with a fixed height an opened finding gets its own scrollbar
