"""The real dashboard page in Streamlit's own test runner: what a reader sees and clicks."""

import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from app.streamlit_app import TABS
from mr_guardian.models.developer_review import DeveloperLlmReviewCreate
from mr_guardian.models.history import ReviewRunCreate
from mr_guardian.models.review import Finding, summarize_review_evaluations
from mr_guardian.storage import ReviewHistoryStore
from tests.factories import make_run, make_weekly
from tests.paths import DASHBOARD_PAGE

NOW = datetime.now(UTC)
MONDAY = date.today() - timedelta(days=date.today().weekday() + 14)
LEAD = "Jane <Lead>"
EXPECTED = {
    "Delivery Health": ("Pass Rate", "Current note", "Older note", "Beta Phase ETA"),
    "Agent Review": ("A complete review the agent produced", "# Report 12"),
    "Recent Reviews": ("Jane &lt;Lead&gt;", "T-5"),
    "Lead Review": ("Selected Developer: Jane &lt;Lead&gt;", "Avg Approval Attempts"),
    "Trends": ("mg-trend-svg", "Blocking Findings"),
    "Triggered Rules": ("UNITY-INPUT-001",),
}
NOTHING_STORED = {
    "Delivery Health": "No weekly LLM review has been stored yet.",
    "Agent Review": "Run a review first, then select it here.",
    "Recent Reviews": "No review history has been stored yet.",
    "Lead Review": "No developer review history has been stored yet.",
    "Trends": "No trend data is available yet.",
    "Triggered Rules": "No triggered rules have been stored yet.",
}


def _review(number: int) -> ReviewRunCreate:
    finding = Finding(
        rule_id="UNITY-INPUT-001",
        severity="blocking" if number == 12 else "warning",
        message="m",
        source="s",
    )
    return make_run(
        developer_id=(LEAD, "Omar")[number % 2],
        ticket_key=f"T-{(number - 1) // 2}",
        risk=finding.severity,
        blocking_count=int(number == 12),
        warning_count=int(number != 12),
        findings=[finding],
        triggered_rule_ids=[finding.rule_id],
        evaluations=summarize_review_evaluations([finding]),
        generated_review_report=f"# Report {number}",
        timestamp=NOW - timedelta(days=12 - number, minutes=1),
        is_final=number % 3 == 0,
    )


def _developer_review(start: date) -> DeveloperLlmReviewCreate:
    shared = make_weekly().model_dump(exclude={"week_start", "week_end", "mr_count", "phase"})
    shared.pop("developer_count")
    return DeveloperLlmReviewCreate.model_validate(
        {
            **shared,
            "developer_id": LEAD,
            "period_start": start,
            "period_end": start + timedelta(days=13),
            "review_request_count": 2,
        }
    )


@pytest.fixture
def history(store: ReviewHistoryStore) -> None:
    """Twelve reviews in the last twelve days, two weekly and two developer reviews, two notes."""
    with store.transaction():
        for number in range(1, 13):
            store.store_review_run(_review(number))
        for start in (MONDAY, MONDAY + timedelta(weeks=1)):
            week = {"week_start": start, "week_end": start + timedelta(days=6)}
            store.store_weekly_llm_review(make_weekly(**week))
            store.store_developer_llm_review(_developer_review(start))
    for message in ("Older note", "Current note"):
        store.set_eta_note(message=message)


def open_page(**query: str) -> AppTest:
    page = AppTest.from_file(str(DASHBOARD_PAGE), default_timeout=30)
    for key, value in query.items():
        page.query_params[key] = value
    return page.run()


def open_section(label: str) -> AppTest:
    return open_page().radio(key="dashboard_section").set_value(label).run()


def text(page: AppTest) -> str:
    assert not page.exception, [error.message for error in page.exception]
    return "\n".join(block.value for block in page.markdown if "<style>" not in block.value)


@pytest.mark.parametrize("label", TABS)
def test_section_shows_its_data(history: None, label: str) -> None:
    shown = text(open_section(label))

    assert [part for part in EXPECTED[label] if part not in shown] == []


@pytest.mark.parametrize("label", TABS)
def test_section_says_that_nothing_is_stored_yet(label: str) -> None:
    assert NOTHING_STORED[label] in text(open_section(label))


@pytest.mark.parametrize("label", TABS)
def test_stored_text_is_never_markup(store: ReviewHistoryStore, label: str) -> None:
    attack = "<img src=x onerror=alert(1)>"
    names = dict.fromkeys(("developer_id", "ticket_key", "branch_name"), attack)
    store.store_review_run(
        make_run(
            **names, triggered_rule_ids=[attack], generated_review_report=attack, timestamp=NOW
        )
    )

    assert not re.search(r"<img[^>]*onerror", text(open_section(label)))


def test_page_opens_on_agent_review_with_its_links(history: None) -> None:
    page = open_page()

    assert page.radio(key="dashboard_section").value == "Agent Review"
    assert "View source ↗" in text(page)
    assert "Best practices applied ↗" in text(page)


def test_an_open_page_finds_a_review_stored_later(history: None, store: ReviewHistoryStore) -> None:
    page = open_page()
    assert page.button(key="agent-review-next").disabled

    store.store_review_run(make_run(generated_review_report="# Report 13", timestamp=NOW))
    page.run().button(key="agent-review-next").click().run()
    page.button(key="agent-review-id-13").click().run()

    assert "# Report 13" in text(page)


def test_looking_at_every_page_changes_nothing(history: None, db_path: Path) -> None:
    before = db_path.read_bytes()

    for label in TABS:
        text(open_section(label))
    text(open_page(view="developer", developer=LEAD))

    assert db_path.read_bytes() == before


def test_recent_reviews_can_be_limited(history: None) -> None:
    page = open_section("Recent Reviews")
    assert "T-0" in text(page)

    page.number_input(key="recent_reviews_limit").set_value(1).run()
    assert "T-0" not in text(page)


def test_an_older_week_can_be_selected(history: None) -> None:
    page = open_section("Delivery Health")
    assert str(MONDAY) not in text(page)

    page.selectbox(key="weekly_review_week").select_index(1).run()
    assert str(MONDAY) in text(page)


def test_one_week_reviewed_twice_offers_no_choice(store: ReviewHistoryStore) -> None:
    for summary, day in (("First version.", 4), ("Corrected.", 5)):
        store.store_weekly_llm_review(
            make_weekly(summary=summary, created_at=datetime(2026, 5, day, tzinfo=UTC))
        )

    page = open_section("Delivery Health")

    assert "Corrected." in text(page)
    assert "weekly_review_week" not in {box.key for box in page.selectbox}


@pytest.mark.parametrize("choose", [0, 1], ids=["newest week", "older week"])
def test_a_corrected_week_stays_on_screen(
    history: None, store: ReviewHistoryStore, choose: int
) -> None:
    start = MONDAY + timedelta(weeks=1 - choose)
    week = {"week_start": start, "week_end": start + timedelta(days=6)}
    store.store_weekly_llm_review(make_weekly(**week, summary="Corrected.", created_at=NOW))

    page = open_section("Delivery Health")
    page.selectbox(key="weekly_review_week").select_index(choose).run()

    assert "Corrected." in text(page)
    assert "Corrected." in text(page.run())  # after a click on anything else


@pytest.mark.parametrize("chosen", [0, 1], ids=["nothing", "older week"])
def test_an_open_page_follows_the_newest_week_until_the_reader_chooses(
    history: None, store: ReviewHistoryStore, chosen: int
) -> None:
    page = open_section("Delivery Health")
    page.selectbox(key="weekly_review_week").select_index(chosen).run()
    start = MONDAY + timedelta(weeks=2)
    week = {"week_start": start, "week_end": start + timedelta(days=6)}
    store.store_weekly_llm_review(make_weekly(**week, summary="Newest week."))

    shown = text(page.run())

    assert ("Newest week." in shown) == (chosen == 0)
    assert (str(MONDAY) in shown) == (chosen == 1)


def test_a_chosen_week_may_disappear(history: None, store: ReviewHistoryStore) -> None:
    page = open_section("Delivery Health")
    page.selectbox(key="weekly_review_week").select_index(1).run()
    store.reset_all()
    for start in (MONDAY + timedelta(weeks=1), MONDAY + timedelta(weeks=2)):
        week = {"week_start": start, "week_end": start + timedelta(days=6)}
        store.store_weekly_llm_review(make_weekly(**week, summary=f"Week of {start}."))

    assert f"Week of {start}." in text(page.run())


def test_trend_chart_comes_before_its_table(history: None) -> None:
    shown = text(open_section("Trends"))

    assert shown.index("mg-trend-svg") < shown.index("<table")


def test_pager_slides_and_selects(history: None) -> None:
    page = open_page()

    page.button(key="agent-review-prev").click().run()
    assert [b.label for b in page.button if b.label.isdigit()] == [str(n) for n in range(2, 12)]

    page.button(key="agent-review-id-5").click().run()
    assert "# Report 5<" in text(page)


def test_developer_page_shows_only_that_developer(history: None) -> None:
    page = open_page(view="developer", developer=LEAD)
    assert "Developer: Jane &lt;Lead&gt;" in text(page)
    assert "Developer assessment" in text(page)
    assert "# Report 11" not in text(page)

    page.selectbox(key="developer_review_period").select_index(1).run()
    assert str(MONDAY) in text(page)


def test_developer_page_without_matches(history: None) -> None:
    assert "No review history is available" in text(open_page(view="developer", developer="Nobody"))
    assert open_page(view="developer").warning[0].value.startswith("Developer detail page requires")


def test_browse_all_policies_opens(history: None) -> None:
    page = open_page().button(key="browse_all_checks_btn").click().run()

    assert any("deterministic" in caption.value for caption in page.caption)
    assert sum("switched off" in caption.value for caption in page.caption) == 1
    assert "**UNITY-INPUT-001**" in text(page)


def test_page_starts_dark_and_can_be_light(history: None) -> None:
    page = open_page()
    assert "--paper: #15120D;" in page.markdown[0].value

    page.selectbox(key="dashboard_theme").set_value("Light").run()
    assert "--paper: #F1EBDD;" in page.markdown[0].value


def test_reviews_stay_readable_with_an_invalid_policy_file(
    history: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "broken.yml").write_text("version: 1\nrules:\n  - id: X\n", encoding="utf-8")
    monkeypatch.setenv("MR_GUARDIAN_POLICY_DIR", str(tmp_path))

    page = open_page()

    [warning] = page.warning
    assert warning.value.startswith("The policy catalog could not be loaded.")
    assert "# Report 12" in text(page)


def test_a_mistyped_policy_folder_is_named(
    history: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MR_GUARDIAN_POLICY_DIR", str(tmp_path / "ymal"))

    [warning] = open_page().warning

    assert warning.value.startswith("The policy catalog is empty")
    assert "ymal" in warning.value


def test_a_policy_file_without_rules_is_not_called_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "team.yml").write_text("version: 1\nrules: []\n", encoding="utf-8")
    monkeypatch.setenv("MR_GUARDIAN_POLICY_DIR", str(tmp_path))

    [warning] = open_page().warning

    assert "there is no rule in" in warning.value


def test_lead_table_starts_with_five_developers(store: ReviewHistoryStore) -> None:
    for number in range(6):
        store.store_review_run(make_run(developer_id=f"Developer {number}", timestamp=NOW))
    page = open_section("Lead Review")
    assert text(page).count("?view=developer") == 5

    page.checkbox[0].check().run()
    assert text(page).count("?view=developer") == 6
