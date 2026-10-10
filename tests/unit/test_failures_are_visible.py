"""When a check cannot run, or an answer cannot be trusted, the reader is told."""

import asyncio
import subprocess
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from typer.testing import CliRunner

from app.api import app
from mr_guardian.cli.main import app as cli
from mr_guardian.core.engine import run_review
from mr_guardian.core.gitlab_reviews import _post_review_comment, _remove_worktree
from mr_guardian.core.gitlab_webhooks import process_gitlab_webhook
from mr_guardian.core.webhook_jobs import JobOutcome, WebhookReviewJobStore
from mr_guardian.models.gitlab import GitLabMergeRequestWebhook
from mr_guardian.models.policy import Policy, PolicyRule
from mr_guardian.models.review_input import ReviewInput
from mr_guardian.providers import GitUnavailableError
from mr_guardian.providers.git_client import GitClient
from mr_guardian.providers.gitlab_api import GitLabApiError, GitLabMergeRequestCommenter
from mr_guardian.providers.gitlab_sync import (
    GitLabRepositorySync,
    GitLabRepositorySyncError,
    GitLabSyncedReviewTarget,
)
from mr_guardian.rules.base import RuleEvaluationContext, Violation
from mr_guardian.rules.registry import RuleRegistry
from mr_guardian.storage import ReviewHistoryStore
from mr_guardian.summarizer_ai.diff_text import fit_diff
from mr_guardian.summarizer_ai.llm_rules import (
    LlmRuleOutput,
    LlmRuleOutputFinding,
    findings_from_llm_output,
)
from tests.factories import changed_file, findings_for, make_input, make_rule, make_run

READS_ITS_BODY_AS_TEXT = {"/webhooks/gitlab"}
WITHOUT_BODY = {("DELETE", "/reviews/{review_id}")}


class BrokenRule:
    name = "broken"

    def evaluate(self, context: RuleEvaluationContext, rule: PolicyRule) -> list[Violation]:
        raise ZeroDivisionError("no lines")


def test_a_rule_that_crashes_is_reported_with_its_severity() -> None:
    rule = make_rule("BROKEN-001", implementation="broken", severity="blocking")

    result = run_review(
        policy=Policy(version=1, rules=[rule]),
        review_input=make_input(),
        rule_registry=RuleRegistry([BrokenRule()]),
    )

    assert result.risk == "blocking"
    assert result.findings[0].message == "Rule could not run: ZeroDivisionError: no lines."


def test_a_misspelt_implementation_is_reported() -> None:
    [finding] = findings_for(make_rule("TEAM-001", implementation="size_files"), make_input())

    assert finding.message == "Rule could not run: unknown implementation 'size_files'."


def test_a_mistyped_limit_names_the_parameter() -> None:
    rule = make_rule("SIZE-FILES-001", parameters={"threshold": {"max_changed_files": "ten"}})

    [finding] = findings_for(rule, make_input())

    assert "max_changed_files" in finding.message


def test_a_git_lfs_pointer_is_a_note_not_a_measurement(tmp_path: Path) -> None:
    (tmp_path / "a.png").write_bytes(b"version https://git-lfs.github.com/spec/v1\noid sha256:0\n")
    (tmp_path / "a.png.meta").write_text("TextureImporter:\n  maxTextureSize: 8192\n")
    rule = make_rule("UNITY-ASSET-MEMORY-001", severity="blocking")

    [finding] = findings_for(rule, make_input(changed_file("a.png")), repo_root=tmp_path)

    assert finding.severity == "info"
    assert finding.message.startswith("Not checked: a.png")


@pytest.mark.parametrize(("path", "kept"), [("Assets/Hero.cs", True), ("Assets/Ghost.cs", False)])
def test_a_location_outside_the_merge_request_is_dropped(path: str, kept: bool) -> None:
    item = LlmRuleOutputFinding(message="m", severity="info", file_path=path, line_number=3)

    [finding] = findings_from_llm_output(
        rule=make_rule("LLM-1", type="llm", prompt="p"),
        output=LlmRuleOutput(findings=[item]),
        shown_lines=fit_diff([changed_file("Assets/Hero.cs", "x", "y", "z")]).shown_lines,
    )

    assert (finding.file_path, finding.line_number) == ((Path(path), 3) if kept else (None, None))


def test_a_refused_comment_is_reported(store: ReviewHistoryStore) -> None:
    class RefusingCommenter:
        def post_merge_request_note(self, **_: str) -> None:
            raise GitLabApiError("status 403")

    merge_request = GitLabMergeRequestWebhook(
        project_id="42",
        project_name="team/game",
        title="t",
        url="u",
        source_branch="s",
        target_branch="main",
        author="Dana",
        action="open",
        merge_request_id="7",
    )
    record = store.store_review_run(make_run())

    assert _post_review_comment(RefusingCommenter(), merge_request, record, "r") == "status 403"

    # Python's HTTP client quotes what it cannot send, and anybody can read the job status.
    for base_url, token in (
        ("https://gitlab.invalid", "glpat-SECRET\nsecond line"),
        ("https://bot:glpat-SECRET@gitlab.invalid", "x"),
    ):
        commenter = GitLabMergeRequestCommenter(base_url=base_url, token=token)
        assert _post_review_comment(commenter, merge_request, record, "r") == "See the server log."


def test_a_merge_request_without_a_number_gets_no_comment(store: ReviewHistoryStore) -> None:
    commenter = GitLabMergeRequestCommenter(base_url="https://gitlab.invalid", token="x")
    merge_request = GitLabMergeRequestWebhook(
        project_id="42",
        project_name="team/game",
        title="t",
        url="u",
        source_branch="s",
        target_branch="main",
        author="Dana",
        action="open",
        merge_request_id=None,
    )
    record = store.store_review_run(make_run())

    error = _post_review_comment(commenter, merge_request, record, "r")

    assert error == "GitLab Merge Request IID is required to post review comments."


def test_every_write_route_documents_its_body() -> None:
    paths = app.openapi()["paths"]
    writes = {
        (method, route.path)
        for route in app.routes
        if isinstance(route, APIRoute) and route.path not in READS_ITS_BODY_AS_TEXT
        for method in route.methods - {"GET", "HEAD"}
    }

    without = {(m, path) for m, path in writes if "requestBody" not in paths[path][m.lower()]}

    assert without == WITHOUT_BODY


def test_a_folder_without_policies_stops_the_command(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class FakeGitProvider:
        def __init__(self, repo_path: Path) -> None: ...

        def collect(self, base_ref: str) -> ReviewInput:
            return make_input(base_ref=base_ref)

        def developer_id(self) -> str:
            return "Dana"

    monkeypatch.setattr("mr_guardian.core.review.LocalGitProvider", FakeGitProvider)

    result = CliRunner().invoke(cli, ["review", "--base", "main", "--policy-dir", str(tmp_path)])

    assert result.exit_code == 2
    assert "Review failed: No YAML policy files found" in result.output


def test_a_missing_git_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_such_program(*_: object, **__: object) -> None:
        raise FileNotFoundError

    monkeypatch.setattr(subprocess, "Popen", no_such_program)

    with pytest.raises(GitUnavailableError, match="not available on PATH"):
        GitClient(Path()).run("status")


def test_a_reopened_merge_request_belongs_to_its_author() -> None:
    result = process_gitlab_webhook(
        event_name="Merge Request Hook",
        payload={
            "object_kind": "merge_request",
            "user": {"id": 1, "name": "Lead"},
            "object_attributes": {
                "action": "reopen",
                "author_id": 2,
                "last_commit": {"author": {"name": "Dana"}},
            },
        },
    )

    assert result.merge_request is not None
    assert result.merge_request.author == "Dana"


def test_a_leftover_worktree_does_not_fail_the_review(caplog: pytest.LogCaptureFixture) -> None:
    class StuckSync(GitLabRepositorySync):
        def cleanup(self, target: GitLabSyncedReviewTarget) -> None:
            raise GitLabRepositorySyncError("folder is in use")

    target = GitLabSyncedReviewTarget(repo_path=Path("x"), base_ref="main")

    _remove_worktree(StuckSync(repo_path=".", worktree_dir="."), target)

    assert "was not removed" in caplog.text


def test_only_the_latest_finished_jobs_are_kept() -> None:
    jobs = WebhookReviewJobStore(keep_finished=1)
    first, second = jobs.create(), jobs.create()

    for job in (first, second):
        asyncio.run(jobs.run(job.job_id, lambda: JobOutcome(review_id=1, risk="none")))

    assert jobs.get(first.job_id) is None
    assert jobs.get(second.job_id) is not None
