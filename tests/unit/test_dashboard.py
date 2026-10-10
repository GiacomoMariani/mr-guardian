from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import get_args

import pytest

import app.streamlit_app as streamlit_app
from app.dashboard import formatting, llm_review, panels, tables
from app.dashboard.agent_review import PagerWindow
from app.dashboard.data import current_history
from app.streamlit_components import render_cost_chart, render_page_header, render_trend_chart
from app.streamlit_style import THEMES, dashboard_css
from mr_guardian.core.dashboard import load_dashboard_data
from mr_guardian.core.lead_dashboard import prepare_lead_dashboard_summary
from mr_guardian.models.developer_review import DeveloperLlmReviewRecord
from mr_guardian.models.history import (
    DailyActivity,
    DashboardEtaNote,
    ReviewRunCreate,
    TriggeredRuleStat,
)
from mr_guardian.models.lead_dashboard import TrendDirection
from mr_guardian.models.policy import PolicyRule
from mr_guardian.models.review import (
    LlmDeveloperProfile,
    LlmReviewSummary,
    RiskLevel,
)
from mr_guardian.models.weekly_review import WeeklyLlmReviewRecord
from mr_guardian.storage import ReviewHistoryStore


def make_review_run(
    *,
    risk: RiskLevel = "warning",
    triggered_rule_ids: list[str] | None = None,
    timestamp: datetime | None = None,
    developer_id: str = "Test User",
    ticket_key: str | None = None,
    developer_profile: LlmDeveloperProfile | None = None,
    llm_summary: LlmReviewSummary | None = None,
    is_final: bool = False,
) -> ReviewRunCreate:
    rule_ids = triggered_rule_ids or ["PYTHON-PRINT-001"]
    return ReviewRunCreate(
        review_scope="local-all-policies",
        branch_name="main",
        developer_id=developer_id,
        ticket_key=ticket_key,
        is_final=is_final,
        policy_version=1,
        risk=risk,
        blocking_count=1 if risk == "blocking" else 0,
        high_count=1 if risk == "high" else 0,
        warning_count=1 if risk == "warning" else 0,
        info_count=1 if risk == "info" else 0,
        changed_file_count=2,
        changed_line_count=10,
        triggered_rule_ids=rule_ids,
        generated_review_report="## MR Guardian Review\n",
        timestamp=timestamp,
        developer_profile=developer_profile,
        llm_summary=llm_summary,
    )


def test_dashboard_data_comes_from_the_stored_history(tmp_path: Path) -> None:
    with ReviewHistoryStore(tmp_path / "history.sqlite") as store:
        store.store_review_run(
            make_review_run(
                risk="blocking",
                triggered_rule_ids=["MR-META-001"],
                timestamp=datetime(2026, 5, 24, tzinfo=UTC),
            )
        )
        store.store_review_run(
            make_review_run(
                triggered_rule_ids=["MR-META-001", "MR-META-002"],
                timestamp=datetime(2026, 5, 25, tzinfo=UTC),
            )
        )

    data = load_dashboard_data(tmp_path / "history.sqlite", rule_limit=1)

    assert [run.review_id for run in data.recent_reviews] == [2, 1]
    assert data.most_triggered_rules == [TriggeredRuleStat(rule_id="MR-META-001", trigger_count=2)]
    assert data.trend_points == [
        DailyActivity(date="2026-05-24", blocking_count=1, warning_count=0),
        DailyActivity(date="2026-05-25", blocking_count=0, warning_count=1),
    ]
    assert data.review_count == 2


def test_the_limit_shortens_the_review_list_but_not_the_totals(tmp_path: Path) -> None:
    day = datetime(2026, 5, 24, tzinfo=UTC)
    with ReviewHistoryStore(tmp_path / "history.sqlite") as store:
        for hours in (0, 1, 23, 24):
            store.store_review_run(make_review_run(timestamp=day + timedelta(hours=hours)))

    data = load_dashboard_data(tmp_path / "history.sqlite", recent_limit=1)

    assert [run.timestamp for run in data.recent_reviews] == [day + timedelta(days=1)]
    assert [(point.date, point.warning_count) for point in data.trend_points] == [
        ("2026-05-24", 3),
        ("2026-05-25", 1),
    ]
    assert data.review_count == 4


def test_streamlit_app_imports_without_running_review() -> None:
    assert callable(streamlit_app.main)


def test_developer_link_is_url_safe() -> None:
    assert (
        formatting.developer_link("Jane Developer/Lead")
        == "?view=developer&developer=Jane%20Developer%2FLead"
    )


def test_recent_reviews_render_custom_table_with_clickable_developer() -> None:
    store = ReviewHistoryStore(":memory:")
    record = store.store_review_run(
        make_review_run(
            developer_id="Jane <Lead>",
            ticket_key="TK-234",
            timestamp=datetime(2026, 5, 29, tzinfo=UTC),
            is_final=True,
        )
    )
    store.close()

    html = tables.recent_reviews_table([record])

    assert "mg-dashboard-table" in html
    assert "Developer Page" not in html
    assert "Jane &lt;Lead&gt;" in html
    assert 'href="?view=developer&amp;developer=Jane%20%3CLead%3E"' in html
    assert "TK-234" in html
    assert "<th>Final</th>" in html
    assert "Approved" in html


def test_recent_reviews_empty_state_uses_standalone_style() -> None:
    html = tables.recent_reviews_table([])

    assert "mg-empty-state" in html
    assert "No review history has been stored yet." in html


def test_dashboard_declares_clickable_tab_labels() -> None:
    assert tuple(streamlit_app.TABS) == (
        "Delivery Health",
        "Agent Review",
        "Recent Reviews",
        "Lead Review",
        "Trends",
        "Triggered Rules",
    )


@pytest.mark.parametrize(
    ("count", "start", "visible", "has_older", "has_newer"),
    [
        (5, 0, range(1, 6), False, False),
        (10, 0, range(1, 11), False, False),
        (15, 0, range(1, 11), False, True),
        (30, 10, range(11, 21), True, True),
        (15, 5, range(6, 16), True, False),
        (15, 99, range(6, 16), True, False),
        (15, -1, range(1, 11), False, True),
    ],
)
def test_pager_shows_ten_reviews_and_knows_what_lies_beyond(
    count: int, start: int, visible: range, has_older: bool, has_newer: bool
) -> None:
    window = PagerWindow.at(start, range(1, count + 1))

    assert list(window.visible) == list(visible)
    assert (window.has_older, window.has_newer) == (has_older, has_newer)


def test_history_that_does_not_exist_yet_still_has_a_cache_key(tmp_path: Path) -> None:
    database = tmp_path / "history.sqlite"
    assert current_history(database).modified_at == 0.0

    database.write_text("x", encoding="utf-8")

    assert current_history(database).modified_at > 0


def test_how_it_works_shows_three_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[str] = []

    monkeypatch.setattr("streamlit.markdown", lambda html, **_: captured.append(html))
    streamlit_app._render_how_it_works()
    html = "".join(captured)
    assert "mg-howitworks" in html
    assert "How it works" in html
    assert "Merge-request diff" in html
    assert "Deterministic policy checks + bounded LLM reasoning" in html
    assert "Single merge verdict" in html
    assert html.count("mg-howitworks-arrow") == 2  # two arrows between three steps


def test_trend_chart_uses_dashboard_design_classes() -> None:
    html = render_trend_chart(
        [
            ("2026-06-01", 1, 2),
            ("2026-06-02", 0, 1),
        ]
    )
    css = dashboard_css("dark")

    assert "mg-trend-chart-card" in html
    assert "mg-trend-svg" in html
    assert "Blocking" in html
    assert "Warnings" in html
    assert "mg-trend-line blocking" in html
    assert "mg-trend-line warning" in html
    assert "2026-06-01" in html
    assert ">2<" in html
    assert ".mg-trend-chart-card" in css
    assert "background: var(--surface);" in css
    assert "stroke: var(--block);" in css
    assert "stroke: var(--warn);" in css


def test_trend_chart_renders_empty_state() -> None:
    html = render_trend_chart([])

    assert "mg-trend-chart-card" in html
    assert "No trend data is available yet." in html


def test_the_cost_chart_shows_each_week_and_the_total() -> None:
    html = render_cost_chart([("2026-10-01", 0.002), ("2026-10-02", 0.004)])

    assert "LLM Expenditure per Week" in html
    assert "Total 0.0060 USD" in html
    assert html.count("mg-trend-point info") == 2
    assert ">0.0040</text>" in html  # the top of the scale is the dearest week
    assert ">0.0010</text>" in html


@pytest.mark.parametrize("points", [[], [("2026-10-01", 0.0)]])
def test_the_cost_chart_says_so_when_nothing_was_spent(points: list[tuple[str, float]]) -> None:
    assert "No LLM cost is stored yet." in render_cost_chart(points)


def _weekly_review_record(*, score: int = 84) -> WeeklyLlmReviewRecord:
    return WeeklyLlmReviewRecord(
        weekly_review_id=1,
        week_start=date(2026, 6, 1),
        week_end=date(2026, 6, 7),
        created_at=datetime(2026, 6, 7, 18, tzinfo=UTC),
        result="on_track",
        score=score,
        summary="Weekly summary.",
        phase="Beta Phase",
        mr_count=12,
        developer_count=4,
        ticket_count=7,
        approved_ticket_count=5,
        observed_ticket_count=2,
        blocking_review_count=0,
        high_risk_review_count=1,
        warning_review_count=3,
        info_review_count=8,
        provider="openai",
        model="gpt-4.1-mini",
    )


def test_readiness_badge_is_prominent() -> None:
    html = llm_review.readiness_badge(_weekly_review_record(score=75))
    css = dashboard_css("dark")

    assert "mg-readiness-badge" in html
    assert "<strong>75%</strong>" in html
    assert ".mg-readiness-badge" in css
    assert "font-size: 22px;" in css
    # No weekly review yet -> readiness is unknown, not a misleading 0%.
    assert "<strong>—</strong>" in llm_review.readiness_badge(None)


def test_dashboard_exposes_source_and_best_practices_links() -> None:
    assert streamlit_app.BEST_PRACTICES_URL == (
        "https://github.com/GiacomoMariani/UnityBestPractices"
    )
    assert formatting.SOURCE_URL == "https://github.com/GiacomoMariani/mr-guardian"
    html = render_page_header(
        title="MR Guardian",
        kicker="Review Intelligence",
        body="Review body.",
        top_links=(
            ("View source ↗", formatting.SOURCE_URL),
            ("Best practices applied ↗", streamlit_app.BEST_PRACTICES_URL),
        ),
    )
    assert "mg-app-hero-top" in html
    assert "mg-hero-links" in html
    assert "Review Intelligence" in html
    assert "View source ↗" in html
    assert "Best practices applied ↗" in html
    assert formatting.SOURCE_URL in html
    assert streamlit_app.BEST_PRACTICES_URL in html


def test_eta_note_panel_renders_empty_state_with_disclaimer() -> None:
    html = panels.eta_note_panel(None, "Beta Phase")

    assert "No beta phase ETA note has been set yet." in html
    assert "Confirm beta phase dates" in html


def test_eta_note_panel_renders_note_with_target_and_updated_timestamp() -> None:
    html = panels.eta_note_panel(
        DashboardEtaNote(
            message="Milestone looks merge-ready by Friday.",
            target_date=date(2026, 6, 5),
            updated_at=datetime(2026, 6, 3, 10, 30, tzinfo=UTC),
        ),
        "Beta Phase",
    )

    assert "Milestone looks merge-ready by Friday." in html
    assert "2026-06-05" in html
    assert "2026-06-03 10:30" in html  # human-formatted, not raw ISO
    assert "Confirm beta phase dates" in html


def test_eta_note_panel_uses_custom_phase_label() -> None:
    html = panels.eta_note_panel(None, "Release Candidate")

    assert "No release candidate ETA note has been set yet." in html
    assert "Confirm release candidate dates" in html


def test_eta_note_history_panel_lists_previous_notes() -> None:
    html = panels.eta_note_history_panel(
        [
            DashboardEtaNote(
                message="Older ETA note.",
                target_date=date(2026, 6, 1),
                updated_at=datetime(2026, 6, 1, 9, 0, tzinfo=UTC),
            )
        ]
    )

    assert "Older ETA note." in html
    assert "2026-06-01" in html


def test_metric_formatters_humanize_values() -> None:
    # scores: whole numbers drop the trailing ".0"; genuine fractions keep one decimal
    assert formatting.format_number(75.0) == "75"
    assert formatting.format_number(100.0) == "100"
    assert formatting.format_number(1.33) == "1.3"
    assert formatting.format_number(None) == "-"
    # datetimes render human-readable, not as a raw ISO string
    assert (
        formatting.format_datetime(datetime(2026, 6, 2, 10, 53, 25, tzinfo=UTC))
        == "2026-06-02 10:53"
    )
    # every trend has words and a colour; too few reviews read as Stable
    assert set(formatting.TREND_PILLS) == set(get_args(TrendDirection))
    assert formatting.TREND_PILLS["insufficient_data"] == formatting.TREND_PILLS["stable"]


def test_rule_chips_link_to_source_with_tooltip() -> None:
    catalog = {
        "UNITY-FIND-LLM-001": PolicyRule(
            id="UNITY-FIND-LLM-001",
            type="llm",
            evaluation="coding",
            enabled=True,
            severity="warning",
            source="unity-policy.yml#UNITY-FIND-LLM-001",
            description="Flags Find/GetComponent calls in hot paths.",
            prompt="Does the change add Find/GetComponent calls in a hot path?",
        )
    }
    html = tables._rule_chips(["UNITY-FIND-LLM-001", "STALE-001"], catalog).html
    # known rule -> link to source + description tooltip, new tab
    assert 'class="mg-chip mg-chip-link"' in html
    assert "unity-policy.yml" in html
    assert 'title="Flags Find/GetComponent calls in hot paths."' in html
    assert 'target="_blank"' in html
    # unknown / stale id -> plain chip, no link
    assert '<span class="mg-chip">STALE-001</span>' in html
    # more rules than fit -> the rest is counted
    many = tables._rule_chips(list("ABCDEF"), {}).html
    assert many.count("<span") == tables.MAX_RULE_CHIPS + 1
    assert "+2 more" in many


@pytest.mark.parametrize(
    ("count", "last"), [(0, "-"), (1, "R1"), (4, "R4"), (5, "+1 more"), (9, "+5 more")]
)
def test_a_long_list_of_rules_says_how_many_more(count: int, last: str) -> None:
    html = tables._rule_chips([f"R{number}" for number in range(1, count + 1)], {}).html

    assert f">{last}<" in html
    assert ("more" in html) == (count > 4)


def test_weekly_llm_review_panel_renders_stored_summary() -> None:
    record = WeeklyLlmReviewRecord(
        weekly_review_id=1,
        week_start=date(2026, 6, 1),
        week_end=date(2026, 6, 7),
        created_at=datetime(2026, 6, 7, 18, tzinfo=UTC),
        result="on_track",
        score=84,
        summary="The week is on track with one remaining high-risk review.",
        mr_count=12,
        developer_count=4,
        ticket_count=7,
        approved_ticket_count=5,
        observed_ticket_count=2,
        blocking_review_count=0,
        high_risk_review_count=1,
        warning_review_count=3,
        info_review_count=8,
        top_risks=["One ticket still has a high-risk review."],
        recommended_actions=["Clear the high-risk ticket before the beta cut."],
        provider="openai",
        model="gpt-4.1-mini",
        input_tokens=1200,
        output_tokens=240,
        total_tokens=1440,
        cached_input_tokens=900,
        estimated_cost_usd=0.0031,
        cache_savings_usd=0.0017,
    )

    html = llm_review.weekly_panel(record)
    badge_html = llm_review.result_badge(record)

    assert "Weekly assessment" in html
    assert "The week is on track with one remaining high-risk review." in html
    assert "84/100" in html
    assert "LLM-calculated score" in html
    assert "MRs This Week" in html
    assert "One ticket still has a high-risk review." in html
    assert "Clear the high-risk ticket before the beta cut." in html
    assert "gpt-4.1-mini" in html
    assert "input 1200" in html
    assert "0.0031 USD" in html
    assert "LLM Tokens" in html
    assert "1,440" in html
    assert "est." not in html
    assert "0.0031 USD · 0.0017 USD saved by prompt caching" in html  # the card
    assert "Saved by prompt caching <b>0.0017 USD</b>" in html  # the footer
    assert "cached 900" in html
    assert "On Track" in badge_html


def test_developer_llm_review_panel_renders_stored_review() -> None:
    record = DeveloperLlmReviewRecord(
        developer_review_id=1,
        developer_id="Jack",
        period_start=date(2026, 6, 1),
        period_end=date(2026, 6, 14),
        created_at=datetime(2026, 6, 14, 18, tzinfo=UTC),
        result="on_track",
        score=94,
        summary="Strong fortnight; warnings cleared.",
        review_request_count=5,
        ticket_count=4,
        approved_ticket_count=3,
        observed_ticket_count=1,
        blocking_review_count=0,
        high_risk_review_count=0,
        warning_review_count=2,
        info_review_count=3,
        top_risks=["Recurring pattern: hardcoded gameplay constants."],
        recommended_actions=["Maintain current review hygiene."],
        provider="openai",
        model="gpt-4.1-mini",
        input_tokens=1500,
        output_tokens=300,
        total_tokens=1800,
        estimated_cost_usd=0.0011,
    )

    html = llm_review.developer_panel(record)
    badge = llm_review.result_badge(record)

    assert "Developer assessment" in html
    assert "94/100" in html
    assert "2026-06-01" in html
    assert "2026-06-14" in html
    assert "Strong fortnight; warnings cleared." in html
    assert "LLM Tokens" in html
    assert "1,800" in html
    assert "est." not in html
    assert "prompt caching" not in html  # nothing was saved
    assert (
        "Cost of this review <b>0.0011 USD" in html
    )  # cost is in the provenance footer too, not just the card
    assert "input 1500" in html  # footer token usage, mirroring the weekly panel
    assert "Recurring pattern: hardcoded gameplay constants." in html
    assert "On Track" in badge


def test_developer_llm_review_panel_empty_state() -> None:
    assert "No developer LLM review has been stored yet." in (llm_review.developer_panel(None))


def test_llm_score_tone_bands() -> None:
    # Score colour is by band, independent of the result label: >90 green, 75-90 amber, <75 red.
    assert formatting.score_tone(98) == "pass"
    assert formatting.score_tone(91) == "pass"
    assert formatting.score_tone(90) == "warning"
    assert formatting.score_tone(88) == "warning"
    assert formatting.score_tone(75) == "warning"
    assert formatting.score_tone(74) == "blocking"


def test_no_risk_is_green() -> None:
    assert formatting.risk_tone("none") == "pass"
    assert formatting.risk_tone("high") == "high"


def test_a_ticket_reviewed_again_keeps_its_approval_date() -> None:
    first = datetime(2026, 5, 28, 9, 30, tzinfo=UTC)
    with ReviewHistoryStore(":memory:") as store:
        runs = [
            store.store_review_run(
                make_review_run(
                    developer_id="Jane", ticket_key="TK-1", timestamp=moment, is_final=is_final
                )
            )
            for moment, is_final in ((first, True), (first + timedelta(hours=1), False))
        ]
    [developer] = prepare_lead_dashboard_summary(
        review_runs=runs, start_at=first, end_at=first + timedelta(days=1)
    ).developers

    # The first review, and the approval.
    assert tables.lead_tickets_table(developer).count(formatting.format_datetime(first)) == 2


def test_weekly_llm_review_panel_renders_empty_state() -> None:
    html = llm_review.weekly_panel(None)

    assert "No weekly LLM review has been stored yet." in html


def test_lead_developers_render_name_as_link_without_extra_open_column() -> None:
    store = ReviewHistoryStore(":memory:")
    record = store.store_review_run(
        make_review_run(
            developer_id="Jane Developer",
            ticket_key="TK-234",
            timestamp=datetime(2026, 5, 29, tzinfo=UTC),
        )
    )
    store.close()
    summary = prepare_lead_dashboard_summary(
        review_runs=[record],
        start_at=datetime(2026, 5, 28, tzinfo=UTC),
        end_at=datetime(2026, 5, 30, tzinfo=UTC),
    )

    html = tables.lead_developers_table(summary.developers)

    assert "Jane Developer</a>" in html
    assert "Developer Page" not in html
    assert "<th>Developer</th>" in html  # text column stays left
    # numeric column headers now right-align to match their values
    assert '<th class="right">Review Requests</th>' in html
    assert '<th class="right">Approved Tickets</th>' in html
    assert '<th class="right">Avg Approval Attempts</th>' in html


def test_developer_detail_tables_render_real_ticket_and_rule_data() -> None:
    first = datetime(2026, 5, 28, tzinfo=UTC)
    store = ReviewHistoryStore(":memory:")
    first_record = store.store_review_run(
        make_review_run(
            developer_id="Jane",
            ticket_key="TK-234",
            timestamp=first,
            triggered_rule_ids=["MR-META-001"],
        )
    )
    second_record = store.store_review_run(
        make_review_run(
            developer_id="Jane",
            ticket_key="TK-234",
            timestamp=first + timedelta(hours=1),
            triggered_rule_ids=["MR-META-001", "PYTHON-PRINT-001"],
        )
    )
    store.close()
    summary = prepare_lead_dashboard_summary(
        review_runs=[first_record, second_record],
        start_at=first - timedelta(days=1),
        end_at=first + timedelta(days=1),
    )
    developer = summary.developers[0]

    tickets_html = tables.lead_tickets_table(developer)
    repeated_rules_html = tables.lead_repeated_rules_table(developer)
    reviews_html = tables.developer_reviews_table([second_record], {})

    assert "TK-234" in tickets_html
    assert "Observed" in tickets_html
    assert "Attempts To Approval" in tickets_html
    assert "MR-META-001" in repeated_rules_html
    assert "PYTHON-PRINT-001" in reviews_html
    assert "<th>Final</th>" in reviews_html
    assert "mg-chip" in reviews_html


def test_dashboard_theme_css_supports_light_and_dark_modes() -> None:
    light_css = dashboard_css("light")
    dark_css = dashboard_css("dark")

    assert THEMES == {"Light": "light", "Dark": "dark"}
    assert "--paper: #F1EBDD;" in light_css
    assert "--paper: #15120D;" in dark_css
    assert "Hanken Grotesk" in light_css
    assert "JetBrains Mono" in dark_css
    assert "mg-app-hero" in light_css
    assert "mg-hero-top-link" in light_css
    assert "mg-hero-links" in light_css
    assert "mg-pager-label" in light_css
    assert '[data-testid="stTextInput"] input' in light_css
    assert "-webkit-text-fill-color: var(--ink)" in light_css
    assert '[data-baseweb="tab-list"]' in light_css
    assert '[data-testid="stSidebar"]' in light_css
    assert "display: none;" in light_css
    assert ".mg-readonly-value" in light_css
    assert "pointer-events: none;" in light_css
    assert "stMetric" in dark_css


def test_standalone_placeholder_values_do_not_appear_in_dashboard_rendering() -> None:
    html = "\n".join(
        [
            tables.recent_reviews_table([]),
            tables.triggered_rules_table([]),
        ]
    )

    assert "RagDemo" not in html
    assert "Demo Developer" not in html


def test_rule_source_url_maps_to_repo_file() -> None:
    assert formatting.rule_source_url("unity-policy.yml#UNITY-INPUT-001") == (
        "https://github.com/GiacomoMariani/mr-guardian/blob/main/sources/yaml/unity-policy.yml"
    )
    assert formatting.rule_source_url("local-all-policies") is None
