"""A check that did not run is visible, and never looks like a pass or costs points."""

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from click.testing import Result
from typer.testing import CliRunner

from mr_guardian.cli.main import app
from mr_guardian.core.review import ReviewRequest, ReviewResult, review_merge_request
from mr_guardian.core.review_history import store_review_result
from mr_guardian.models.history import ReviewRunRecord
from mr_guardian.models.policy import PolicyRule
from mr_guardian.models.review import Finding, FindingCounts
from mr_guardian.models.review_input import ReviewInput
from mr_guardian.policies import PolicyLoadError, PolicyValidationError, load_policy
from mr_guardian.providers import GitRepositoryError
from mr_guardian.reporting.report import render_review_report
from mr_guardian.reporting.visual_report import render_visual_review_report
from mr_guardian.storage import ReviewHistoryStore
from mr_guardian.summarizer_ai import (
    DisabledLlmRuleRunner,
    LlmAnswer,
    LlmExecutionError,
    LlmRuleRunner,
)
from tests.factories import changed_file, make_input


class OneFileProvider:
    """Stands in for Git: a merge request that adds one file, by default one logging line."""

    def __init__(
        self, path: str = "Assets/Scripts/A.cs", *lines: str, checkout: Path | None = None
    ) -> None:
        self.file = changed_file(path, *lines or ("Debug.Log(1);",), status="added")
        self.checkout = checkout

    def collect(self, base_ref: str) -> ReviewInput:
        return make_input(self.file, base_ref=base_ref, repo_root=self.checkout)

    def developer_id(self) -> str:
        return "Ana"


class ProviderOutage:
    """An AI provider that never answers."""

    max_concurrency = 1

    provider_name = "openai"
    model_name = "test-model"

    def evaluate(self, *, rule: PolicyRule, review_input: ReviewInput) -> LlmAnswer[list[Finding]]:
        raise LlmExecutionError("LLM provider request timed out.")


def rule(
    rule_id: str, implementation: str = "csharp_debug_log", **changes: Any
) -> dict[str, object]:
    return {
        "id": rule_id,
        "type": "deterministic",
        "implementation": implementation,
        "enabled": True,
        "severity": "blocking",
        "source": f"policy.yml#{rule_id}",
        "description": "Test rule.",
        "parameters": {},
        **changes,
    }


def policy_directory(tmp_path: Path, *rules: dict[str, object], name: str = "policy.yml") -> Path:
    content = yaml.safe_dump({"version": 1, "rules": list(rules)})
    (tmp_path / name).write_text(content, encoding="utf-8")
    return tmp_path


def review(
    policies: Path,
    runner: LlmRuleRunner | None = None,
    *,
    provider: OneFileProvider | None = None,
    title: str = "TK-1 Add logging",
) -> ReviewResult:
    return review_merge_request(
        ReviewRequest(base="main", policy_directory=policies, title=title),
        provider=provider or OneFileProvider(),
        llm_rule_runner=runner,
    )


@pytest.fixture
def command(monkeypatch: pytest.MonkeyPatch) -> Callable[..., Result]:
    """Run ``mr-guardian review`` on one logging line, without Git."""
    monkeypatch.setattr("mr_guardian.core.review.LocalGitProvider", lambda _: OneFileProvider())
    return lambda *options: CliRunner().invoke(
        app, ["review", "--base", "main", *map(str, options)]
    )


def test_a_history_folder_that_cannot_be_created_is_explained(
    command: Callable[..., Result], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "file").touch()
    monkeypatch.setenv("MR_GUARDIAN_HISTORY_DB_PATH", str(tmp_path / "file" / "history.sqlite"))

    result = command()

    assert result.exit_code == 2
    assert "Verdict: `" in result.stdout
    assert result.stderr.startswith("The review history cannot be used: its folder cannot be cr")
    assert "Traceback" not in result.stderr


def store(result: ReviewResult, database: Path) -> ReviewRunRecord:
    return store_review_result(result, report="", database_path=database)


def test_misspelt_implementation_is_reported(tmp_path: Path) -> None:
    result = review(policy_directory(tmp_path, rule("TEAM-DEBUG-001", "csharp_debug_lgo")))

    assert result.risk == "blocking"
    assert result.engine_result.findings[0].message == (
        "Rule could not run: unknown implementation 'csharp_debug_lgo'."
    )


def test_rules_that_are_switched_off_are_counted_apart(tmp_path: Path) -> None:
    off = [rule(f"TEAM-OFF-{number}", enabled=False) for number in (1, 2)]

    [policy] = review(policy_directory(tmp_path, rule("TEAM-DEBUG-001"), *off)).policy_results

    assert (policy.enabled_rule_count, policy.disabled_rule_count) == (1, 2)


def test_a_broken_rule_blocks_but_costs_its_author_nothing(tmp_path: Path) -> None:
    result = review(policy_directory(tmp_path, rule("TEAM-DEBUG-001", "csharp_debug_lgo")))

    record = store(result, tmp_path / "history.sqlite")

    assert (record.risk, record.blocking_count) == ("blocking", 1)
    assert (record.review_score, record.triggered_rule_ids) == (100, [])


def test_a_team_can_reuse_a_check_under_its_own_rule_id(tmp_path: Path) -> None:
    result = review(policy_directory(tmp_path, rule("TEAM-DEBUG-001", severity="warning")))

    assert [(item.rule_id, item.severity) for item in result.engine_result.findings] == [
        ("TEAM-DEBUG-001", "warning")
    ]


def test_repeated_rule_id_is_refused(tmp_path: Path) -> None:
    directory = policy_directory(tmp_path, rule("TEAM-DEBUG-001"), rule("TEAM-DEBUG-001"))

    with pytest.raises(PolicyValidationError, match=r"must be unique.*TEAM-DEBUG-001"):
        load_policy(directory / "policy.yml")


def test_missing_policy_folder_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(PolicyLoadError, match="No YAML policy files found"):
        review(tmp_path / "typo")


@pytest.mark.parametrize("folder", ["typo", "sources/yaml"])
def test_a_policy_folder_named_on_the_command_line_must_hold_policies(
    command: Callable[..., Result], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    monkeypatch.chdir(tmp_path)

    named = command("--policy-dir", folder)

    assert named.exit_code == 2
    assert "Review failed: No YAML policy files found" in named.stderr
    assert command().exit_code == 0  # without the option, the packaged policies are used


# --- the exit code -----------------------------------------------------------------------


@pytest.mark.parametrize("options", [[], ["--no-store"]])
def test_a_blocking_rule_that_cannot_run_stops_the_pipeline(
    command: Callable[..., Result], store: ReviewHistoryStore, tmp_path: Path, options: list[str]
) -> None:
    policies = policy_directory(tmp_path, rule("TEAM-DEBUG-001", "csharp_debug_lgo"))

    result = command("--policy-dir", policies, "--fail-on", "blocking", *options)

    assert result.exit_code == 1
    assert len(store.recent_review_runs()) == (0 if options else 1)


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (GitRepositoryError("There is no branch 'mian'."), "Review failed: There is no branch"),
        (ZeroDivisionError("a bug"), "ZeroDivisionError: a bug"),
    ],
)
def test_a_review_that_cannot_run_never_looks_like_a_result(
    command: Callable[..., Result],
    store: ReviewHistoryStore,
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
    message: str,
) -> None:
    def collect(self: OneFileProvider, base_ref: str) -> ReviewInput:
        raise failure

    monkeypatch.setattr(OneFileProvider, "collect", collect)

    result = command("--fail-on", "blocking")

    assert result.exit_code == 2
    assert message in result.stderr
    assert result.stdout == ""
    assert store.recent_review_runs() == []


@pytest.mark.parametrize("content", [None, b"This is not a database."])
def test_a_finished_review_is_shown_even_when_it_cannot_be_stored(
    command: Callable[..., Result],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    content: bytes | None,
) -> None:
    history = tmp_path / "history"
    if content is None:
        history.mkdir()
    else:
        history.write_bytes(content)
    monkeypatch.setenv("MR_GUARDIAN_HISTORY_DB_PATH", str(history))

    result = command("--fail-on", "info")  # a rule finds something, but losing it is worse

    assert result.exit_code == 2
    assert "Verdict: `" in result.stdout
    assert result.stderr.startswith("The review history cannot be used: ")


# --- broken policies ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("version: 1\nrules:\nrules:\n", "the key 'rules' appears twice"),
        ("version: 1\nrules:\n- {id: A, id: B}\n", "the key 'id' appears twice"),
        ("version: 1\nrules:\n- {id: A, description: 2026-02-31}\n", "day"),
        pytest.param("[" * 3000, "recursion", id="deeply nested"),
        ("version: 1\nrules: {}\n", "': rules: Input should be a valid list"),
        ("version: 1\nrules: [5]\n", "': rule number 1: Input should be"),
        ("version: 1\nrules: [{}]\n", "rule number 1.id: Field required"),
        ("version: 1\nrulse: []\n", "; rulse: Extra inputs are not permitted"),
    ],
)
def test_a_broken_policy_is_explained(tmp_path: Path, content: str, message: str) -> None:
    (tmp_path / "policy.yml").write_text(content, encoding="utf-8")

    with pytest.raises(PolicyLoadError, match=r"^Invalid .*policy\.yml'") as error:
        load_policy(tmp_path / "policy.yml")

    assert message in str(error.value)
    assert "pydantic" not in str(error.value)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"severity": "critical"}, "rule TEAM-2.severity: Input should be 'blocking'"),
        ({"type": "llm", "severity": "info"}, "rule TEAM-2: LLM rules must include a prompt."),
        ({"paramters": {}}, "rule TEAM-2.paramters: Extra inputs are not permitted"),
    ],
)
def test_a_mistake_in_a_rule_names_the_rule(
    tmp_path: Path, changes: dict[str, Any], message: str
) -> None:
    policies = policy_directory(tmp_path, rule("TEAM-1"), rule("TEAM-2", **changes))

    with pytest.raises(PolicyValidationError, match=re.escape(f"policy.yml': {message}")):
        load_policy(policies / "policy.yml")


def test_an_unreadable_policy_is_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_: Path) -> bytes:
        raise PermissionError("Access is denied")

    monkeypatch.setattr(Path, "read_bytes", refuse)

    with pytest.raises(PolicyLoadError, match=r"team\.yml' could not be read: Access is denied"):
        load_policy(tmp_path / "team.yml")


def test_rules_may_still_share_settings(tmp_path: Path) -> None:
    (tmp_path / "policy.yml").write_text(
        """
version: 1
rules:
  - &first
    id: A
    type: deterministic
    implementation: size
    enabled: true
    severity: warning
    source: s
    description: d
    parameters: {match: &match {<<: &all {a: 1}, a: 2}}
  - {<<: *first, id: B, parameters: {<<: *match, b: 3}}
""",
        encoding="utf-8",
    )

    first, second = load_policy(tmp_path / "policy.yml").rules

    assert (first.id, first.parameters) == ("A", {"match": {"a": 2}})
    assert (second.id, second.severity, second.parameters) == ("B", "warning", {"a": 2, "b": 3})


def test_a_rule_may_merge_two_others(tmp_path: Path) -> None:
    rest = "type: deterministic, enabled: true, severity: info, source: s, description: d"
    (tmp_path / "policy.yml").write_text(
        "version: 1\nrules:\n"
        f"  - &logs {{id: A, implementation: csharp_debug_log, {rest}}}\n"
        f"  - &fields {{id: B, implementation: csharp_public_fields, {rest}}}\n"
        "  - {<<: *logs, <<: *fields, id: C}\n",
        encoding="utf-8",
    )

    assert [item.id for item in load_policy(tmp_path / "policy.yml").rules] == ["A", "B", "C"]


def test_both_endings_of_a_policy_file_count(tmp_path: Path) -> None:
    policy_directory(tmp_path, rule("TEAM-1"), name="a.yml")
    policy_directory(tmp_path, rule("TEAM-2"), name="b.yaml")

    assert [item.rule_id for item in review(tmp_path).engine_result.findings] == [
        "TEAM-1",
        "TEAM-2",
    ]


# --- the right check, with the right name and severity ------------------------------------


def test_the_implementation_decides_which_check_runs(tmp_path: Path) -> None:
    policies = policy_directory(tmp_path, rule("CSHARP-DEBUG-001", "csharp_public_fields"))
    script = OneFileProvider("Assets/A.cs", "public int health;", "Debug.Log(1);")

    [finding] = review(policies, provider=script).engine_result.findings

    assert "public C# field" in finding.message


def test_a_known_rule_id_does_not_hide_a_misspelt_implementation(tmp_path: Path) -> None:
    policies = policy_directory(
        tmp_path, rule("CSHARP-DEBUG-001", "csharp_debug_lgo", evaluation="mr_structure")
    )

    [finding] = review(policies).engine_result.findings

    assert finding.message.startswith("Rule could not run: unknown implementation")
    assert finding.evaluation == "mr_structure"


def test_reports_say_blocked_when_a_blocking_rule_cannot_run(tmp_path: Path) -> None:
    result = review(policy_directory(tmp_path, rule("TEAM-DEBUG-001", "csharp_debug_lgo")))
    record = store(result, tmp_path / "history.sqlite")

    assert "Verdict: `BLOCKED" in render_review_report(result)
    assert "BLOCKED" in render_visual_review_report(record)


# --- notes -------------------------------------------------------------------------------


def lfs_review(tmp_path: Path) -> ReviewResult:
    """Review a texture that is only a Git LFS pointer in the checkout, as usual in CI."""
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "a.png").write_bytes(b"version https://git-lfs.github.com/spec/v1\n")
    policies = policy_directory(tmp_path, rule("TEAM-MEMORY", "unity_asset_memory_delta"))
    return review(policies, provider=OneFileProvider("a.png", checkout=checkout))


def test_a_note_neither_costs_points_nor_stops_the_pipeline(tmp_path: Path) -> None:
    result = lfs_review(tmp_path)
    record = store(result, tmp_path / "history.sqlite")

    [note] = result.engine_result.findings
    assert (note.severity, note.message[:18]) == ("info", "Not checked: a.png")
    assert not result.fails_at("info")
    assert (record.review_score, record.triggered_rule_ids) == (100, [])


def test_a_file_name_cannot_turn_a_blocker_into_a_note(tmp_path: Path) -> None:
    needs_section = rule(
        "TEAM-SCENE",
        "changed_files_require_mr_section",
        parameters={
            "match": {"changed_files": ["*.unity"]},
            "require": {"mr_sections": ["Test Plan"]},
        },
    )
    scene = OneFileProvider("Not checked: Assets/Main.unity")

    result = review(policy_directory(tmp_path, needs_section), provider=scene)

    assert result.engine_result.findings[0].message.startswith("Not checked: Assets/Main.unity")
    assert result.fails_at("blocking")
    assert store(result, tmp_path / "history.sqlite").triggered_rule_ids == ["TEAM-SCENE"]


def test_the_words_of_a_model_are_never_a_note() -> None:
    said = Finding(
        rule_id="AI-1", severity="info", message="Not checked: x", source="s", rule_type="llm"
    )

    assert not said.is_unchecked


# --- what is stored ----------------------------------------------------------------------


def test_only_checks_that_ran_are_counted(tmp_path: Path) -> None:
    ai_rule = rule("AI-1", "", type="llm", severity="info", prompt="p")
    policies = policy_directory(tmp_path, ai_rule, rule("BROKEN", "csharp_debug_lgo"))

    record = store(review(policies, ProviderOutage()), tmp_path / "history.sqlite")

    assert len(record.findings) == 2
    assert [part.counts for part in record.evaluations] == [FindingCounts(), FindingCounts()]
    assert [part.triggered_rule_ids for part in record.evaluations] == [[], []]


def test_the_ticket_key_follows_the_pattern_of_the_team(tmp_path: Path) -> None:
    ticket = rule(
        "TEAM-TICKET", "mr_title_ticket_key", parameters={"title_pattern": r"\bABC-\d+\b"}
    )
    policies = policy_directory(tmp_path, ticket)

    result = review(policies, title="TK-1 and ABC-123: Add logging")

    assert store(result, tmp_path / "history.sqlite").ticket_key == "ABC-123"


def test_ai_outage_is_visible_but_costs_no_points(tmp_path: Path) -> None:
    normal = store(review(Path("sources/yaml")), tmp_path / "normal.sqlite")
    outage = store(review(Path("sources/yaml"), ProviderOutage()), tmp_path / "outage.sqlite")

    assert outage.review_score == normal.review_score
    assert outage.triggered_rule_ids == normal.triggered_rule_ids
    assert {metric.status for metric in outage.llm_metrics} == {"failed"}
    assert any("LLM provider request timed out." in item.message for item in outage.findings)


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        (None, "No LLM provider is configured, so"),
        ("Unknown LLM provider 'opnai'.", "Unknown LLM provider 'opnai', so"),
    ],
)
def test_report_says_why_the_ai_rules_did_not_run(reason: str | None, expected: str) -> None:
    report = render_review_report(review(Path("sources/yaml"), DisabledLlmRuleRunner(reason)))

    assert expected in report


def test_ai_rules_are_stored_as_skipped_when_ai_is_off(tmp_path: Path) -> None:
    record = store(review(Path("sources/yaml")), tmp_path / "history.sqlite")

    assert {metric.status for metric in record.llm_metrics} == {"skipped"}
