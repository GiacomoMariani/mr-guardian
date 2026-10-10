import errno
import json
from functools import partial
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mr_guardian.cli.main import app
from mr_guardian.config import load_env_file
from mr_guardian.core.review import PolicyReviewResult, ReviewRequest, ReviewResult
from mr_guardian.models.history import ReviewRunCreate
from mr_guardian.models.review import EngineReviewResult, Finding, FindingCounts
from mr_guardian.models.review_input import ChangedFile, DiffHunk, DiffLine, ReviewInput
from mr_guardian.storage import ReviewHistoryStore


def valid_manual_review_payload() -> dict[str, object]:
    return {
        "review_scope": "manual-review",
        "branch_name": "feature/manual-review",
        "title": "TK-777 Manual review",
        "developer_id": "Test Reviewer",
        "policy_version": 1,
        "risk": "none",
        "findings": [],
        "evaluations": [
            {
                "evaluation": "coding",
                "risk": "none",
                "counts": {"blocking": 0, "high": 0, "warning": 0, "info": 0},
                "triggered_rule_ids": [],
            },
            {
                "evaluation": "mr_structure",
                "risk": "none",
                "counts": {"blocking": 0, "high": 0, "warning": 0, "info": 0},
                "triggered_rule_ids": [],
            },
        ],
        "changed_file_count": 0,
        "changed_line_count": 0,
        "generated_review_report": "## Manual Review\n\nLooks good.",
    }


def make_empty_review_result(base: str, policy_directory: Path) -> ReviewResult:
    return ReviewResult(
        base_ref=base,
        policy_directory=policy_directory,
        policy_results=[
            PolicyReviewResult(
                policy_path=policy_directory / "python-policy.yml",
                policy_version=1,
                enabled_rule_count=1,
                disabled_rule_count=0,
                engine_result=EngineReviewResult(
                    risk="none",
                    findings=[],
                    counts=FindingCounts(),
                ),
            )
        ],
        review_input=ReviewInput(base_ref=base, changed_files=[]),
        engine_result=EngineReviewResult(
            risk="none",
            findings=[],
            counts=FindingCounts(),
        ),
    )


def test_review_command_exits_successfully(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_review_merge_request(request: ReviewRequest, **_: object) -> ReviewResult:
        return make_empty_review_result(request.base, request.policy_directory)

    monkeypatch.setattr("mr_guardian.cli.main.review_merge_request", fake_review_merge_request)
    monkeypatch.setattr("mr_guardian.cli.main.store_review_result", lambda *_, **__: None)
    runner = CliRunner()

    result = runner.invoke(
        app,
        ["review", "--base", "main", "--title", "TK-234 Add CLI review"],
    )

    assert result.exit_code == 0


@pytest.mark.parametrize(
    ("options", "exit_code"),
    [
        ([], 0),
        (["--fail-on", "blocking"], 0),
        (["--fail-on", "high"], 0),
        (["--fail-on", "warning"], 1),
        (["--fail-on", "info"], 1),
    ],
)
def test_fail_on_sets_the_exit_code(
    store: ReviewHistoryStore,
    monkeypatch: pytest.MonkeyPatch,
    options: list[str],
    exit_code: int,
) -> None:
    rule = Finding(
        rule_id="R", severity="warning", message="m", source="s", rule_type="deterministic"
    )
    findings = [rule, rule.model_copy(update={"severity": "high", "rule_type": "llm"})]
    engine_result = EngineReviewResult(
        risk="high", findings=findings, counts=FindingCounts.from_findings(findings)
    )
    reviewed = make_empty_review_result("main", Path("sources/yaml")).model_copy(
        update={"engine_result": engine_result}
    )
    monkeypatch.setattr("mr_guardian.cli.main.review_merge_request", lambda *_, **__: reviewed)

    result = CliRunner().invoke(app, ["review", "--base", "main", *options])

    assert result.exit_code == exit_code
    assert "MR Guardian Review" in result.output
    assert len(store.recent_review_runs()) == 1


def test_review_command_outputs_real_report(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_review_merge_request(request: ReviewRequest, **_: object) -> ReviewResult:
        return make_empty_review_result(request.base, request.policy_directory)

    monkeypatch.setattr("mr_guardian.cli.main.review_merge_request", fake_review_merge_request)
    monkeypatch.setattr("mr_guardian.cli.main.store_review_result", lambda *_, **__: None)
    runner = CliRunner()

    result = runner.invoke(
        app,
        ["review", "--base", "main"],
    )

    assert "MR Guardian Review" in result.output
    assert "Verdict: `PASSED`" in result.output
    assert "No findings were triggered." in result.output


def test_review_command_accepts_base_and_policy_dir_options(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_request: ReviewRequest | None = None
    policy_directory = tmp_path / "custom-policies"
    policy_directory.mkdir()
    (policy_directory / "team.yml").touch()

    def fake_review_merge_request(request: ReviewRequest, **_: object) -> ReviewResult:
        nonlocal captured_request
        captured_request = request
        return make_empty_review_result(request.base, request.policy_directory)

    monkeypatch.setattr("mr_guardian.cli.main.review_merge_request", fake_review_merge_request)
    monkeypatch.setattr("mr_guardian.cli.main.store_review_result", lambda *_, **__: None)
    runner = CliRunner()

    result = runner.invoke(
        app,
        ["review", "--base", "develop", "--policy-dir", str(policy_directory)],
    )

    assert result.exit_code == 0
    assert captured_request == ReviewRequest(
        base="develop",
        policy_directory=policy_directory,
    )


def test_review_command_accepts_mr_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    captured_request: ReviewRequest | None = None

    def fake_review_merge_request(request: ReviewRequest, **_: object) -> ReviewResult:
        nonlocal captured_request
        captured_request = request
        return make_empty_review_result(request.base, request.policy_directory)

    monkeypatch.setattr("mr_guardian.cli.main.review_merge_request", fake_review_merge_request)
    monkeypatch.setattr("mr_guardian.cli.main.store_review_result", lambda *_, **__: None)
    runner = CliRunner()

    result = runner.invoke(
        app,
        [
            "review",
            "--base",
            "main",
            "--title",
            "Add player movement",
            "--description",
            "## Test Plan\n- Ran",
        ],
    )

    assert result.exit_code == 0
    assert captured_request is not None
    assert captured_request.title == "Add player movement"
    assert captured_request.description == "## Test Plan\n- Ran"


def test_review_command_accepts_description_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    description_path = tmp_path / "mr.md"
    description_path.write_text("## Summary\nUpdated movement", encoding="utf-8")
    captured_request: ReviewRequest | None = None

    def fake_review_merge_request(request: ReviewRequest, **_: object) -> ReviewResult:
        nonlocal captured_request
        captured_request = request
        return make_empty_review_result(request.base, request.policy_directory)

    monkeypatch.setattr("mr_guardian.cli.main.review_merge_request", fake_review_merge_request)
    monkeypatch.setattr("mr_guardian.cli.main.store_review_result", lambda *_, **__: None)
    runner = CliRunner()

    result = runner.invoke(
        app,
        [
            "review",
            "--base",
            "main",
            "--description-file",
            str(description_path),
        ],
    )

    assert result.exit_code == 0
    assert captured_request is not None
    assert captured_request.description == "## Summary\nUpdated movement"


def test_review_command_rejects_description_and_description_file(
    tmp_path: Path,
) -> None:
    description_path = tmp_path / "mr.md"
    description_path.write_text("## Summary\nUpdated movement", encoding="utf-8")
    runner = CliRunner()

    result = runner.invoke(
        app,
        [
            "review",
            "--base",
            "main",
            "--description",
            "inline",
            "--description-file",
            str(description_path),
        ],
    )

    assert result.exit_code != 0
    assert "Use either --description or --description-file" in result.output


def test_review_command_stores_review_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_path = tmp_path / "history.sqlite"

    def fake_review_merge_request(request: ReviewRequest, **_: object) -> ReviewResult:
        return ReviewResult(
            base_ref=request.base,
            policy_directory=request.policy_directory,
            policy_results=[
                PolicyReviewResult(
                    policy_path=request.policy_directory / "python-policy.yml",
                    policy_version=3,
                    enabled_rule_count=1,
                    disabled_rule_count=0,
                    engine_result=EngineReviewResult(
                        risk="warning",
                        findings=[
                            Finding(
                                rule_id="PYTHON-PRINT-001",
                                severity="warning",
                                message="print calls should not be introduced.",
                                source="python-policy.yml#PYTHON-PRINT-001",
                                rule_type="deterministic",
                                file_path=Path("mr_guardian/example.py"),
                                line_number=1,
                            )
                        ],
                        counts=FindingCounts(warning=1),
                    ),
                )
            ],
            developer_id="Test User",
            ticket_key="TK-234",
            review_input=ReviewInput(
                base_ref=request.base,
                title=request.title,
                changed_files=[
                    ChangedFile(
                        path=Path("mr_guardian/example.py"),
                        status="modified",
                        hunks=[
                            DiffHunk(
                                old_start=1,
                                old_count=1,
                                new_start=1,
                                new_count=1,
                                lines=[
                                    DiffLine(
                                        kind="addition",
                                        content="print('ready')",
                                        old_line_number=None,
                                        new_line_number=1,
                                    )
                                ],
                            )
                        ],
                    )
                ],
            ),
            engine_result=EngineReviewResult(
                risk="warning",
                findings=[
                    Finding(
                        rule_id="PYTHON-PRINT-001",
                        severity="warning",
                        message="print calls should not be introduced.",
                        source="python-policy.yml#PYTHON-PRINT-001",
                        rule_type="deterministic",
                        file_path=Path("mr_guardian/example.py"),
                        line_number=1,
                    )
                ],
                counts=FindingCounts(warning=1),
            ),
        )

    monkeypatch.setenv("MR_GUARDIAN_HISTORY_DB_PATH", str(database_path))
    monkeypatch.setattr("mr_guardian.cli.main.review_merge_request", fake_review_merge_request)
    runner = CliRunner()

    result = runner.invoke(
        app,
        ["review", "--base", "main", "--title", "TK-234 Add CLI review"],
    )

    store = ReviewHistoryStore(database_path)
    recent_runs = store.recent_review_runs()
    store.close()

    assert result.exit_code == 0
    assert len(recent_runs) == 1
    assert recent_runs[0].review_scope == "local-all-policies"
    assert recent_runs[0].branch_name == "main"
    assert recent_runs[0].developer_id == "Test User"
    assert recent_runs[0].ticket_key == "TK-234"
    assert recent_runs[0].review_score == 95
    assert recent_runs[0].policy_version == 3
    assert recent_runs[0].changed_file_count == 1
    assert recent_runs[0].changed_line_count == 1
    assert recent_runs[0].triggered_rule_ids == ["PYTHON-PRINT-001"]
    assert "MR Guardian Review" in recent_runs[0].generated_review_report


def test_review_command_no_store_skips_review_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_path = tmp_path / "history.sqlite"

    def fake_review_merge_request(request: ReviewRequest, **_: object) -> ReviewResult:
        return make_empty_review_result(request.base, request.policy_directory)

    monkeypatch.setenv("MR_GUARDIAN_HISTORY_DB_PATH", str(database_path))
    monkeypatch.setattr("mr_guardian.cli.main.review_merge_request", fake_review_merge_request)
    runner = CliRunner()

    result = runner.invoke(app, ["review", "--base", "main", "--no-store"])

    assert result.exit_code == 0
    assert not database_path.exists()


def test_submit_manual_review_command_stores_review(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_path = tmp_path / "history.sqlite"
    payload_path = tmp_path / "manual-review.json"
    payload_path.write_text(json.dumps(valid_manual_review_payload()), encoding="utf-8")
    monkeypatch.setenv("MR_GUARDIAN_HISTORY_DB_PATH", str(database_path))
    runner = CliRunner()

    result = runner.invoke(
        app,
        ["submit-manual-review", "--file", str(payload_path)],
    )

    store = ReviewHistoryStore(database_path)
    recent_runs = store.recent_review_runs()
    store.close()

    assert result.exit_code == 0
    assert "Manual review stored successfully." in result.output
    assert "Review ID: 1" in result.output
    assert len(recent_runs) == 1
    assert recent_runs[0].review_scope == "manual-review"
    assert recent_runs[0].ticket_key == "TK-777"
    assert recent_runs[0].generated_review_report == "## Manual Review\n\nLooks good."


def test_submit_manual_review_command_reports_validation_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_path = tmp_path / "history.sqlite"
    payload = valid_manual_review_payload()
    payload["risk"] = "high"
    payload_path = tmp_path / "manual-review.json"
    payload_path.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setenv("MR_GUARDIAN_HISTORY_DB_PATH", str(database_path))
    runner = CliRunner()

    result = runner.invoke(
        app,
        ["submit-manual-review", "--file", str(payload_path)],
    )

    assert result.exit_code != 0
    assert "Manual review submission failed" in result.output
    assert "does not match findings risk" in result.output
    assert not database_path.exists()


def test_inspect_commands_are_removed() -> None:
    runner = CliRunner()

    inspect_result = runner.invoke(app, ["inspect", "--base", "main"])
    inspect_all_result = runner.invoke(app, ["inspect-all", "--base", "main"])

    assert inspect_result.exit_code != 0
    assert inspect_all_result.exit_code != 0
    assert "No such command" in inspect_result.output
    assert "No such command" in inspect_all_result.output


def test_logs_command_outputs_review_history(tmp_path: Path) -> None:
    database_path = tmp_path / "history.sqlite"
    store = ReviewHistoryStore(database_path)
    store.store_review_run(
        ReviewRunCreate(
            review_scope="local-all-policies",
            branch_name="feature/history",
            policy_version=1,
            risk="warning",
            blocking_count=0,
            high_count=0,
            warning_count=1,
            info_count=0,
            changed_file_count=2,
            changed_line_count=5,
            triggered_rule_ids=["PYTHON-PRINT-001"],
            generated_review_report="## MR Guardian Review\n",
        )
    )
    store.close()
    runner = CliRunner()

    result = runner.invoke(app, ["logs", "--db", str(database_path)])

    assert result.exit_code == 0
    assert "MR Guardian Review History" in result.output
    assert "feature/history" in result.output
    assert "PYTHON-PRINT-001" in result.output


def test_log_report_command_outputs_stored_report(tmp_path: Path) -> None:
    database_path = tmp_path / "history.sqlite"
    store = ReviewHistoryStore(database_path)
    record = store.store_review_run(
        ReviewRunCreate(
            review_scope="local-all-policies",
            branch_name="feature/history",
            policy_version=1,
            risk="warning",
            blocking_count=0,
            high_count=0,
            warning_count=1,
            info_count=0,
            changed_file_count=2,
            changed_line_count=5,
            triggered_rule_ids=["PYTHON-PRINT-001"],
            generated_review_report="## MR Guardian Review\n\nStored report body.",
        )
    )
    store.close()
    runner = CliRunner()

    result = runner.invoke(app, ["log-report", str(record.review_id), "--db", str(database_path)])

    assert result.exit_code == 0
    assert "## MR Guardian Review" in result.output
    assert "Stored report body." in result.output


def test_log_report_command_reports_missing_review_id(tmp_path: Path) -> None:
    database_path = tmp_path / "history.sqlite"
    ReviewHistoryStore(database_path).close()
    runner = CliRunner()

    result = runner.invoke(app, ["log-report", "999", "--db", str(database_path)])

    assert result.exit_code == 2
    assert "No review run found with ID 999" in result.output
    assert "Traceback" not in result.stderr


def test_a_reader_that_closed_the_pipe_is_no_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    def closed(*_: object, **__: object) -> str:
        raise BrokenPipeError(errno.EPIPE, "Broken pipe")  # mr-guardian logs | head -1

    monkeypatch.setattr("mr_guardian.cli.main.render_review_history", closed)

    result = CliRunner().invoke(app, ["logs"])

    assert (result.exit_code, result.stderr) == (1, "")


@pytest.mark.parametrize(
    "command",
    [
        ["logs"],
        ["log-report", "1"],
        ["clear-logs", "--yes"],
        ["submit-manual-review", "--file", "review.json"],
    ],
)
def test_a_history_that_cannot_be_used_is_explained_in_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: list[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    Path("review.json").write_text(json.dumps(valid_manual_review_payload()), encoding="utf-8")
    Path("notes.txt").write_text("These are my notes. " * 50, encoding="utf-8")

    result = CliRunner().invoke(app, [*command, "--db", "notes.txt"])

    assert result.exit_code == 2
    assert result.stderr == "The review history cannot be used: file is not a database\n"


@pytest.mark.parametrize("command", [["logs", "--limit"], ["log-report", "--"]])
@pytest.mark.parametrize("number", [2**63, -(2**63) - 1])
def test_a_number_the_history_cannot_hold_is_refused(command: list[str], number: int) -> None:
    result = CliRunner().invoke(app, [*command, str(number)])

    assert result.exit_code == 2
    assert "is not in the range" in result.stderr


def test_a_crash_never_looks_like_a_finding(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("mr_guardian.cli.main.render_review_history", lambda *_, **__: 1 / 0)

    result = CliRunner().invoke(app, ["logs"])

    assert result.exit_code == 2
    assert "ZeroDivisionError: division by zero" in result.stderr


def test_a_settings_file_that_cannot_be_read_stops_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = tmp_path / "settings"
    settings.write_text("MR_GUARDIAN_ADMIN_TOKEN=x", encoding="utf-16")
    monkeypatch.setattr("mr_guardian.config.load_env_file", partial(load_env_file, settings))

    result = CliRunner().invoke(app, ["logs"])

    assert result.exit_code == 2
    assert result.stderr.startswith(f"The settings file '{settings}' could not be read as UTF-8")
    assert result.stderr.count("\n") == 1


def test_clear_logs_command_requires_confirmation(tmp_path: Path) -> None:
    database_path = tmp_path / "history.sqlite"
    runner = CliRunner()

    result = runner.invoke(app, ["clear-logs", "--db", str(database_path)])

    assert result.exit_code != 0
    assert "Pass --yes" in result.output


def test_clear_logs_command_removes_review_history(tmp_path: Path) -> None:
    database_path = tmp_path / "history.sqlite"
    store = ReviewHistoryStore(database_path)
    store.store_review_run(
        ReviewRunCreate(
            review_scope="local-all-policies",
            branch_name="feature/history",
            policy_version=1,
            risk="warning",
            blocking_count=0,
            high_count=0,
            warning_count=1,
            info_count=0,
            changed_file_count=2,
            changed_line_count=5,
            triggered_rule_ids=["PYTHON-PRINT-001"],
            generated_review_report="## MR Guardian Review\n",
        )
    )
    store.close()
    runner = CliRunner()

    result = runner.invoke(app, ["clear-logs", "--db", str(database_path), "--yes"])

    assert result.exit_code == 0
    removed = "Removed: reviews 1, weekly reviews 0, developer reviews 0, eta notes 0"
    assert removed in result.output
