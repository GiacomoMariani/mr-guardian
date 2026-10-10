"""Wrong input is reported where it enters, and limits mean what the policy says."""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from typer.testing import CliRunner

from app.api import app as api
from mr_guardian.cli.main import app as cli
from mr_guardian.config import load_env_file
from mr_guardian.core.engine import run_review
from mr_guardian.core.lead_dashboard import load_lead_dashboard_summary
from mr_guardian.core.llm_pricing import estimate_cost_usd
from mr_guardian.core.manual_review import ManualReviewPayload, manual_review_to_review_run
from mr_guardian.core.ticket_keys import configured_ticket_key_pattern, ticket_key_pattern
from mr_guardian.models.history import ReviewRunCreate
from mr_guardian.models.policy import Policy, PolicyRule
from mr_guardian.models.review_input import ChangedFile, DiffHunk, DiffLine, ReviewInput
from mr_guardian.models.weekly_review import WeeklyLlmReviewCreate
from mr_guardian.policies import PolicyLoadError, load_policy
from mr_guardian.rules import default_rule_registry
from mr_guardian.storage import ReviewHistoryStore
from mr_guardian.summarizer_ai.diff_text import fit_diff
from mr_guardian.summarizer_ai.llm_rules import (
    LlmRuleOutput,
    LlmRuleOutputFinding,
    _build_llm_prompt,
    findings_from_llm_output,
)


def review_run(**changes: Any) -> dict[str, Any]:
    return {
        "review_scope": "test",
        "branch_name": "main",
        "developer_id": "Dana",
        "ticket_key": "TK-1",
        "policy_version": 1,
        "risk": "none",
        "blocking_count": 0,
        "high_count": 0,
        "warning_count": 0,
        "info_count": 0,
        "changed_file_count": 1,
        "changed_line_count": 1,
        "triggered_rule_ids": [],
        "generated_review_report": "# report",
        **changes,
    }


def rule(**changes: Any) -> PolicyRule:
    return PolicyRule.model_validate(
        {
            "id": "SIZE-FILES-001",
            "type": "deterministic",
            "implementation": "size_changed_files",
            "enabled": True,
            "severity": "blocking",
            "source": "test.yml",
            "description": "Keep reviews small.",
            **changes,
        }
    )


def manual_review(**changes: Any) -> ManualReviewPayload:
    return ManualReviewPayload.model_validate(
        {
            "review_scope": "manual",
            "branch_name": "main",
            "policy_version": 1,
            "risk": "none",
            "findings": [],
            "evaluations": [],
            "changed_file_count": 1,
            "changed_line_count": 1,
            "generated_review_report": "# report",
            **changes,
        }
    )


def llm_rule() -> PolicyRule:
    return rule(id="SCOPE-LLM-001", type="llm", severity="info", prompt="Compare with the title.")


def changed_script(*lines: str) -> ReviewInput:
    added = [
        DiffLine(kind="addition", content=text, old_line_number=None, new_line_number=number)
        for number, text in enumerate(lines, start=10)
    ]
    hunk = DiffHunk(old_start=9, old_count=0, new_start=10, new_count=len(added), lines=added)
    file = ChangedFile(path=Path("Assets/A.cs"), status="modified", hunks=[hunk])
    return ReviewInput(
        base_ref="main",
        title="TK-7 Remove the shop",
        description="Deletes unused UI.",
        changed_files=[file],
    )


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> TestClient:
    monkeypatch.setenv("MR_GUARDIAN_ADMIN_TOKEN", "token")
    monkeypatch.setenv("MR_GUARDIAN_HISTORY_DB_PATH", str(tmp_path / "history.sqlite"))
    return TestClient(api, headers={"x-mr-guardian-admin-token": "token"})


@pytest.mark.parametrize(
    ("parameters", "expected"),
    [
        ({"threshold": {"max_changed_file": 15}}, "unknown key(s) threshold.max_changed_file"),
        ({"treshold": {"max_changed_files": 15}}, "unknown key(s) treshold.max_changed_files"),
    ],
)
def test_a_misspelled_limit_is_reported(parameters: dict[str, Any], expected: str) -> None:
    result = run_review(
        policy=Policy(version=1, rules=[rule(parameters=parameters)]),
        review_input=changed_script("int a;"),
        rule_registry=default_rule_registry(),
    )

    [finding] = result.findings
    assert finding.message.startswith("Rule could not run: parameters")
    assert expected in finding.message


def ticket_rule(title_pattern: str) -> PolicyRule:
    return rule(
        id="MR-TICKET-001",
        implementation="mr_title_ticket_key",
        parameters={"title_pattern": title_pattern},
    )


def test_a_broken_ticket_pattern_does_not_stop_the_review() -> None:
    result = run_review(
        policy=Policy(
            version=1,
            rules=[ticket_rule("["), rule(parameters={"threshold": {"max_changed_files": 0}})],
        ),
        review_input=changed_script("int a;"),
        rule_registry=default_rule_registry(),
    )

    assert [finding.rule_id for finding in result.findings] == ["MR-TICKET-001", "SIZE-FILES-001"]
    assert ticket_key_pattern([ticket_rule("[")]).search("TK-1")


def test_a_manual_review_uses_the_ticket_pattern_of_the_policy(tmp_path: Path) -> None:
    policy = Policy(version=1, rules=[ticket_rule(r"\bBLOOM-\d+\b")])
    (tmp_path / "team.yml").write_text(json.dumps(policy.model_dump()), encoding="utf-8")
    payload = manual_review(title="BLOOM-123 Fix the shop")

    run = manual_review_to_review_run(
        payload, title_pattern=configured_ticket_key_pattern(tmp_path)
    )

    assert run.ticket_key == "BLOOM-123"


def test_a_policy_file_may_use_utf16_and_a_legacy_encoding_is_reported(tmp_path: Path) -> None:
    text = "# règle\nversion: 1\nrules: []\n"
    (tmp_path / "utf16.yml").write_bytes(text.encode("utf-16"))
    (tmp_path / "legacy.yml").write_bytes(text.encode("cp1252"))

    assert load_policy(tmp_path / "utf16.yml").version == 1
    with pytest.raises(PolicyLoadError, match=r"legacy\.yml"):
        load_policy(tmp_path / "legacy.yml")


def test_a_rule_id_can_be_used_once_per_policy() -> None:
    with pytest.raises(ValidationError, match="SIZE-FILES-001"):
        Policy(version=1, rules=[rule(), rule()])


@pytest.mark.parametrize(
    "changes",
    [
        {"is_finall": True},
        {"findings": [{"rule_id": "R", "severity": "info", "message": "m", "source": "s", "x": 1}]},
        {"blocking_count": -1},
        {"changed_line_count": 2**70},
    ],
    ids=["misspelled key", "misspelled finding key", "negative count", "over 64 bits"],
)
def test_api_refuses_a_review_it_would_store_wrongly(
    client: TestClient, changes: dict[str, Any]
) -> None:
    assert client.post("/reviews", json=review_run(**changes)).status_code == 400


def test_api_refuses_an_infinite_cost(client: TestClient) -> None:
    metric = {"rule_id": "R", "provider": "openai", "model": "m", "status": "succeeded"}
    body = json.dumps(
        review_run(llm_metrics=[{**metric, "duration_ms": 1, "estimated_cost_usd": 1}])
    )

    response = client.post("/reviews", content=body.replace('_usd": 1', '_usd": 1e999'))

    assert response.status_code == 400


def test_a_weekly_review_covers_one_week() -> None:
    fields = WeeklyLlmReviewCreate.model_fields
    week: dict[str, Any] = {name: 0 for name in fields if name.endswith("_count")}
    week |= {"result": "on_track", "score": 80, "summary": "s", "provider": "p", "model": "m"}
    monday = date(2026, 6, 1)

    WeeklyLlmReviewCreate(week_start=monday, week_end=date(2026, 6, 7), **week)
    with pytest.raises(ValidationError, match="six days after"):
        WeeklyLlmReviewCreate(week_start=monday, week_end=date(2026, 6, 28), **week)


def test_a_ticket_keeps_one_final_review(client: TestClient, tmp_path: Path) -> None:
    for _ in range(2):
        assert client.post("/reviews", json=review_run(is_final=True)).status_code == 201

    with ReviewHistoryStore(tmp_path / "history.sqlite") as store:
        assert [(run.review_id, run.is_final) for run in store.recent_review_runs()] == [
            (2, True),
            (1, False),
        ]


def test_attempts_before_the_window_still_count(tmp_path: Path) -> None:
    now = datetime.now(UTC)
    with ReviewHistoryStore(tmp_path / "history.sqlite") as store:
        for days_ago, is_final in ((40, False), (35, False), (2, True)):
            store.store_review_run(
                ReviewRunCreate.model_validate(
                    review_run(is_final=is_final, timestamp=now - timedelta(days=days_ago))
                )
            )

    [developer] = load_lead_dashboard_summary(tmp_path / "history.sqlite", days=30).developers

    assert developer.average_attempts_to_approval == 3
    assert developer.review_request_count == 1


def test_llm_findings_keep_only_what_the_model_was_shown() -> None:
    def item(message: str, file_path: str | None, line_number: int | None) -> LlmRuleOutputFinding:
        return LlmRuleOutputFinding(
            message=message, severity="info", file_path=file_path, line_number=line_number
        )

    output = LlmRuleOutput(
        findings=[
            item("Unused.", "Assets/A.cs", 10),
            item("Unused.", "Assets/A.cs", 10),
            item("  ", "Assets/A.cs", 10),
            item("Wrong line.", "Assets/A.cs", 9999),
        ]
    )

    shown = fit_diff(changed_script("int a;").changed_files).shown_lines
    found = findings_from_llm_output(rule=llm_rule(), output=output, shown_lines=shown)

    assert [(f.message, f.location) for f in found] == [
        ("Unused.", "Assets/A.cs:10"),
        ("Wrong line.", "Assets/A.cs"),
    ]


def test_llm_rules_see_the_title_and_the_description() -> None:
    prompt = _build_llm_prompt(rule=llm_rule(), review_input=changed_script("int a;"))

    assert "TK-7 Remove the shop" in prompt
    assert "Deletes unused UI." in prompt


def test_a_very_long_description_is_cut_in_the_prompt() -> None:
    review_input = changed_script("int a;").model_copy(update={"description": "word " * 20_000})

    assert len(_build_llm_prompt(rule=llm_rule(), review_input=review_input)) < 15_000


@pytest.mark.parametrize("model", ["gpt-4.1-mini-2025-04-14", "GPT-4.1-mini"])
def test_a_dated_model_name_uses_its_own_price(model: str) -> None:
    def cost(name: str) -> float | None:
        return estimate_cost_usd(
            provider="openai", model=name, input_tokens=1_000_000, output_tokens=0
        )

    assert cost(model) == cost("gpt-4.1-mini")


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("MR_GUARDIAN_TEST=openai  # use OpenAI", "openai"),
        ('MR_GUARDIAN_TEST="a # b"  # comment', "a # b"),
        ("MR_GUARDIAN_TEST=a#b", "a#b"),
        ("MR_GUARDIAN_TEST=#starts-with-a-hash", "#starts-with-a-hash"),
        ('MR_GUARDIAN_TEST="it\'s" ', "it's"),
        ("MR_GUARDIAN_TEST='quoted'", "quoted"),
        ("MR_GUARDIAN_TEST=   # nothing set", ""),
    ],
)
def test_env_file_comments_are_not_part_of_the_value(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, line: str, expected: str
) -> None:
    environment: dict[str, str] = {}
    monkeypatch.setattr("mr_guardian.config.os.environ", environment)
    env_file = tmp_path / "settings.env"
    env_file.write_text(line, encoding="utf-8")

    load_env_file(env_file)

    assert environment == {"MR_GUARDIAN_TEST": expected}


@pytest.mark.parametrize("command", [["logs"], ["clear-logs", "--yes"]])
def test_a_mistyped_database_is_an_error_and_is_not_created(
    tmp_path: Path, command: list[str]
) -> None:
    missing = tmp_path / "typo.sqlite"

    result = CliRunner().invoke(cli, [*command, "--db", str(missing)])

    assert result.exit_code == 2
    assert not missing.exists()


@pytest.mark.parametrize("content", [None, "{}".encode("utf-16")], ids=["missing", "UTF-16"])
def test_an_unreadable_manual_review_is_a_clean_error(
    tmp_path: Path, content: bytes | None
) -> None:
    payload = tmp_path / "review.json"
    if content is not None:
        payload.write_bytes(content)

    result = CliRunner().invoke(cli, ["submit-manual-review", "--file", str(payload)])

    assert result.exit_code == 2
    assert isinstance(result.exception, SystemExit)
