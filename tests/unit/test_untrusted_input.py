"""Outside text and settings must not redirect, break or reword a review."""

import json
import os
import struct
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from typing import Any, ClassVar

import pytest
from fastapi.testclient import TestClient

from app.api import app
from mr_guardian.config import load_env_file
from mr_guardian.core.gitlab_webhooks import process_gitlab_webhook
from mr_guardian.core.review_history import store_review_result
from mr_guardian.models.policy import PolicyRule
from mr_guardian.models.review import EngineReviewResult, Finding, FindingCounts, LlmReviewSummary
from mr_guardian.models.review_input import ChangedFile, DiffHunk, DiffLine, ReviewInput
from mr_guardian.models.review_result import ReviewResult
from mr_guardian.providers.gitlab_api import GitLabApiError, GitLabMergeRequestCommenter
from mr_guardian.reporting.outcome import MAX_ROWS_PER_RULE
from mr_guardian.reporting.report import render_review_report
from mr_guardian.rules.base import RuleEvaluationContext
from mr_guardian.rules.unity_asset_memory import _estimate_megabytes
from mr_guardian.summarizer_ai.diff_text import fit_diff
from mr_guardian.summarizer_ai.llm_rules import RULE_OUTPUT, findings_from_llm_output

REVIEW_INPUT = ReviewInput(
    base_ref="main",
    changed_files=[
        ChangedFile(
            path=Path("Assets/Player.cs"),
            status="modified",
            hunks=[
                DiffHunk(
                    old_start=1,
                    old_count=0,
                    new_start=2,
                    new_count=1,
                    lines=[
                        DiffLine(
                            kind="addition",
                            content="Jump();",
                            old_line_number=None,
                            new_line_number=2,
                        )
                    ],
                )
            ],
        )
    ],
)
LLM_RULE = PolicyRule(
    id="DESIGN-LLM-001",
    type="llm",
    evaluation="coding",
    enabled=True,
    severity="warning",
    source="design.yml#DESIGN-LLM-001",
    description="Check design.",
    prompt="Review.",
)


def review_result(*findings: Finding, **fields: Any) -> ReviewResult:
    return ReviewResult(
        base_ref="main",
        policy_directory=Path("sources/yaml"),
        policy_results=[],
        review_input=REVIEW_INPUT,
        engine_result=EngineReviewResult(
            risk="warning", findings=list(findings), counts=FindingCounts(warning=len(findings))
        ),
        **fields,
    )


def warning(line: int, rule_id: str = "CSHARP-DEBUG-001") -> Finding:
    return Finding(
        rule_id=rule_id,
        severity="warning",
        message="Debug logging",
        file_path=Path("Assets/Player.cs"),
        line_number=line,
        source="csharp.yml",
        evaluation="coding",
        rule_type="deterministic",
    )


def test_env_file_sets_only_this_tools_own_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    foreign = ("OPENAI_BASE_URL", "GIT_EXTERNAL_DIFF", "GIT_SSH_COMMAND", "HTTPS_PROXY")
    for name in (*foreign, "MR_GUARDIAN_POLICY_DIR", "GITLAB_REMOTE_NAME"):
        monkeypatch.setenv(name, "")  # Recorded first, so what the loader sets is undone.
        monkeypatch.delenv(name)
    env_file = tmp_path / ".env"
    own = "MR_GUARDIAN_POLICY_DIR=policies\nGITLAB_REMOTE_NAME=upstream\n"
    env_file.write_text(own + "".join(f"{name}=planted\n" for name in foreign), encoding="utf-8")

    load_env_file(env_file)

    assert os.environ["MR_GUARDIAN_POLICY_DIR"] == "policies"
    assert os.environ["GITLAB_REMOTE_NAME"] == "upstream"
    assert not set(foreign) & set(os.environ)


class _RedirectingHandler(BaseHTTPRequestHandler):
    status = 302
    seen: ClassVar[list[tuple[str, str]]] = []

    def do_POST(self) -> None:
        self.seen.append(("POST", self.path))
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(self.status)
        self.send_header("Location", "/elsewhere")
        self.end_headers()

    def do_GET(self) -> None:
        self.seen.append(("GET", self.path))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *_args: object) -> None:
        """Keep the test output quiet."""


@pytest.fixture
def redirecting_gitlab() -> Iterator[str]:
    with HTTPServer(("127.0.0.1", 0), _RedirectingHandler) as server:
        _RedirectingHandler.seen = []
        Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}"
        server.shutdown()


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_redirected_comment_is_an_error_and_keeps_the_token(
    redirecting_gitlab: str, status: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_RedirectingHandler, "status", status)
    commenter = GitLabMergeRequestCommenter(base_url=redirecting_gitlab, token="not-a-real-token")

    with pytest.raises(GitLabApiError, match=f"status {status}.*GITLAB_BASE_URL.*/elsewhere"):
        commenter.post_merge_request_note(project_ref="42", merge_request_iid="7", body="# Review")

    assert [method for method, _ in _RedirectingHandler.seen] == ["POST"]
    assert "not-a-real-token" not in repr(commenter)


@pytest.mark.parametrize(
    ("change", "expected_line"),
    [
        ({"line_number": 2}, 2),
        ({"line_number": 2**70}, None),
        ({"line_number": 999}, None),
        ({"line_number": -1}, None),
        ({"message": "half an emoji \ud83d"}, 2),
    ],
)
def test_any_model_answer_can_be_stored(
    tmp_path: Path, change: dict[str, object], expected_line: int | None
) -> None:
    answer = {
        "message": "Too long",
        "severity": "info",
        "evaluation": "coding",
        "file_path": "Assets/Player.cs",
        "line_number": 2,
    } | change
    output = RULE_OUTPUT.parse(json.dumps({"findings": [answer]}))
    shown = fit_diff(REVIEW_INPUT.changed_files).shown_lines
    findings = findings_from_llm_output(rule=LLM_RULE, output=output, shown_lines=shown)
    result = review_result(*findings)

    record = store_review_result(
        result,
        report=render_review_report(result),
        database_path=tmp_path / "history.sqlite",
    )

    assert [item.line_number for item in record.findings] == [expected_line]


def test_ai_summary_is_shown_as_plain_text() -> None:
    summary = LlmReviewSummary(
        provider="openai",
        model="m",
        status="succeeded",
        duration_ms=1,
        text="Fine.\n[approve](https://example.test)\n<img src=x>",
    )

    report = render_review_report(review_result(llm_summary=summary))

    assert "> \\[approve](https:\\//example.test)" in report
    assert "> \\<img src=x>" in report


def test_frequent_rule_is_cut_short_and_counted() -> None:
    findings = [warning(line) for line in range(1, 6_001)] + [warning(1, "OTHER-001")]

    report = render_review_report(review_result(*findings))

    assert report.count("Debug logging (Assets/Player.cs:") == MAX_ROWS_PER_RULE + 1
    assert f"and {6_000 - MAX_ROWS_PER_RULE} more" in report
    assert "`OTHER-001`" in report
    assert len(report) < 20_000


def test_report_and_history_name_the_reviewed_commit(tmp_path: Path) -> None:
    sha = "0123456789abcdef0123456789abcdef01234567"
    result = review_result(commit_sha=sha)

    record = store_review_result(
        result,
        report=render_review_report(result),
        database_path=tmp_path / "history.sqlite",
    )

    assert record.commit_sha == sha
    assert "Commit: `0123456789ab`" in record.generated_review_report


ANN = {"id": 5, "name": "Ann Artist", "username": "ann"}
LEAD = {"id": 9, "name": "Lena Lead", "username": "lena"}


@pytest.mark.parametrize(
    ("people", "expected"),
    [
        ({"user": ANN}, "Ann Artist"),
        ({"user": LEAD, "assignees": [ANN]}, "Ann Artist"),
        ({"user": LEAD, "reviewers": [ANN]}, "Ann Artist"),
        ({"user": LEAD}, "Bob Builder"),
    ],
)
def test_reopened_merge_request_stays_with_its_author(
    people: dict[str, object], expected: str
) -> None:
    payload = {
        "object_kind": "merge_request",
        "project": {"id": 42, "path_with_namespace": "team/game"},
        "object_attributes": {
            "action": "reopen",
            "iid": 7,
            "author_id": 5,
            "last_commit": {"author": {"name": "Bob Builder"}},
        },
    } | people

    result = process_gitlab_webhook(event_name="Merge Request Hook", payload=payload)

    assert result.merge_request is not None
    assert result.merge_request.author == expected


def test_event_of_another_project_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITLAB_PROJECT_ID", "42")
    monkeypatch.setenv("GITLAB_WEBHOOK_SECRET", "")
    monkeypatch.setattr("app.api.review_gitlab_merge_request", lambda *_a, **_k: None)

    response = TestClient(app).post(
        "/webhooks/gitlab",
        headers={"X-Gitlab-Event": "Merge Request Hook"},
        json={
            "object_kind": "merge_request",
            "project": {"id": 99, "path_with_namespace": "other/game"},
            "object_attributes": {"action": "open", "iid": 1},
        },
    )

    assert response.json() == {"status": "ignored", "reason": "ignored_project"}


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_sprite_list_does_not_change_the_texture_estimate(tmp_path: Path, newline: str) -> None:
    size = struct.pack(">II", 4096, 4096)
    image = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + size + b"\x08\x06\0\0\0"
    (tmp_path / "hero.png").write_bytes(image)
    settings = "TextureImporter:\n  maxTextureSize: 2048\n  textureCompression: 0\n"
    sprites = "  spriteSheet:\n    sprites:\n" + "    - name: hero\n" * 50
    context = RuleEvaluationContext(
        review_input=ReviewInput(base_ref="main", changed_files=[]),
        repo_root=tmp_path,
    )
    estimates = []
    for meta in (settings, settings + sprites):
        meta_bytes = meta.replace("\n", newline).encode()
        (tmp_path / "hero.png.meta").write_bytes(meta_bytes)
        estimates.append(_estimate_megabytes(context, Path("hero.png")))

    assert estimates[0] == estimates[1]
    assert estimates[0]
