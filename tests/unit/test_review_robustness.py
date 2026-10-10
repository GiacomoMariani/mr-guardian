"""Fixes that had no test yet: one odd input must not break or distort a whole review."""

import sys
from io import BytesIO, TextIOWrapper
from pathlib import Path
from typing import Any

import pytest

from mr_guardian.cli.main import main as cli_startup
from mr_guardian.core.engine import run_review
from mr_guardian.core.gitlab_reviews import review_gitlab_merge_request
from mr_guardian.core.gitlab_webhooks import process_gitlab_webhook
from mr_guardian.models.gitlab import GitLabMergeRequestWebhook
from mr_guardian.models.policy import Policy, PolicyRule
from mr_guardian.models.review_input import ChangedFile, DiffHunk, DiffLine, ReviewInput
from mr_guardian.policies import load_policy
from mr_guardian.providers.git_client import GitClient
from mr_guardian.providers.gitlab_api import GitLabApiError
from mr_guardian.providers.gitlab_sync import GitLabRepositorySync, GitLabSyncedReviewTarget
from mr_guardian.rules import default_rule_registry
from mr_guardian.storage import ReviewHistoryStore
from mr_guardian.summarizer_ai import DisabledLlmRuleRunner

SHIPPED_RULES = {
    rule.id: rule
    for name in ("unity-policy.yml", "python-policy.yml")
    for rule in load_policy(f"sources/yaml/{name}").rules
}


def merge_request(**changes: Any) -> GitLabMergeRequestWebhook:
    payload: dict[str, Any] = {
        "object_kind": "merge_request",
        "user": {"id": 7, "name": "Lead Laura"},
        "project": {"id": 1, "path_with_namespace": "team/game"},
        "object_attributes": {
            "iid": 5,
            "action": "reopen",
            "title": "TK-1 Add shop",
            "description": "",
            "url": "https://gitlab.example/5",
            "source_branch": "feature/shop",
            "target_branch": "main",
            "source_project_id": 1,
            "target_project_id": 1,
            "author_id": 42,
            "last_commit": {"author": {"name": "Dev Dana"}},
            **changes,
        },
    }
    parsed = process_gitlab_webhook(event_name="Merge Request Hook", payload=payload)
    assert parsed.merge_request is not None
    return parsed.merge_request


def changed_file(path: str, *lines: str) -> ChangedFile:
    added = [
        DiffLine(kind="addition", content=text, old_line_number=None, new_line_number=number)
        for number, text in enumerate(lines, start=1)
    ]
    hunk = DiffHunk(old_start=0, old_count=0, new_start=1, new_count=len(added), lines=added)
    return ChangedFile(path=Path(path), status="modified", hunks=[hunk])


def messages(rules: list[PolicyRule], *files: ChangedFile, root: Path | None = None) -> list[str]:
    result = run_review(
        policy=Policy(version=1, rules=rules),
        review_input=ReviewInput(base_ref="main", changed_files=list(files)),
        rule_registry=default_rule_registry(),
        repo_root=root,
    )
    return [f"{finding.rule_id}: {finding.message}" for finding in result.findings]


@pytest.fixture
def git_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    """Record git commands instead of running them."""
    calls: list[tuple[str, ...]] = []

    def record(_: GitClient, *args: str) -> str:
        calls.append(args)
        return ""

    monkeypatch.setattr(GitClient, "run", record)
    return calls


@pytest.mark.parametrize(
    ("source_project", "source_ref"),
    [
        pytest.param(1, "refs/heads/feature/shop", id="same-project"),
        pytest.param(2, "refs/merge-requests/5/head", id="fork"),
    ],
)
def test_a_rebased_branch_and_a_fork_can_be_fetched(
    git_calls: list[tuple[str, ...]], tmp_path: Path, source_project: int, source_ref: str
) -> None:
    sync = GitLabRepositorySync(repo_path=tmp_path, worktree_dir=tmp_path / "trees")

    sync.prepare(merge_request(source_project_id=source_project))

    assert git_calls[0] == (
        "fetch",
        "--refmap=",
        "origin",
        f"+{source_ref}:refs/mr-guardian/5",
        "+refs/heads/main:refs/remotes/origin/main",
    )


def test_git_and_python_use_the_same_worktree_folder(
    git_calls: list[tuple[str, ...]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    target = GitLabRepositorySync(repo_path="checkout", worktree_dir="trees").prepare(
        merge_request()
    )

    assert git_calls[-1][:4] == ("worktree", "add", "--detach", str(target.repo_path))
    assert target.repo_path.parent == tmp_path / "trees"


def test_the_author_is_not_the_person_who_reopened_the_merge_request() -> None:
    assert merge_request().author == "Dev Dana"
    assert merge_request(author_id=7).author == "Lead Laura"


def test_a_refused_comment_does_not_fail_a_stored_review(
    git_calls: list[tuple[str, ...]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class RefusingCommenter:
        def post_merge_request_note(self, **_: str) -> None:
            msg = "status 403"
            raise GitLabApiError(msg)

    monkeypatch.setattr(
        GitLabRepositorySync,
        "prepare",
        lambda self, _: GitLabSyncedReviewTarget(repo_path=tmp_path, base_ref="main"),
    )
    database_path = tmp_path / "history.sqlite"

    review = review_gitlab_merge_request(
        merge_request(),
        repo_path=tmp_path,
        worktree_dir=tmp_path / "trees",
        remote_name="origin",
        policy_directory="sources/yaml",
        database_path=database_path,
        llm_rule_runner=DisabledLlmRuleRunner(),
        review_commenter=RefusingCommenter(),
    )

    store = ReviewHistoryStore(database_path)
    stored = [run.review_id for run in store.recent_review_runs(limit=5)]
    store.close()
    assert stored == [review.review_id]
    assert review.comment_error == "status 403"


@pytest.mark.parametrize(
    ("rule_id", "path", "reported", "ignored"),
    [
        (
            "UNITY-INPUT-001",
            "Assets/Scripts/Player.cs",
            "if (Input.GetKey(key)) Jump();",
            ["playerInput.GetKeyboard();", "MyInput.GetKeyName();", "playerInput.GetButtonMap();"],
        ),
        (
            "CSHARP-DEBUG-001",
            "Assets/Scripts/Player.cs",
            "print(x);",
            ["player.Sprint(speed);", "Blueprint(item);"],
        ),
        (
            "PYTHON-PRINT-001",
            "src/tool.py",
            "print(x)",
            ["pprint(x)", "fingerprint(data)", "app.register_blueprint(api)"],
        ),
    ],
)
def test_a_token_inside_a_longer_name_is_not_reported(
    rule_id: str, path: str, reported: str, ignored: list[str]
) -> None:
    rule = SHIPPED_RULES[rule_id]

    assert len(messages([rule], changed_file(path, reported))) == 1
    assert messages([rule], changed_file(path, *ignored)) == []


def test_a_rule_looks_only_at_the_files_named_in_the_policy() -> None:
    rule = SHIPPED_RULES["CSHARP-DEBUG-001"].model_copy(
        update={"parameters": {"match": {"changed_files": ["Assets/Scripts/**/*.cs"]}}}
    )
    log = "Debug.Log(1);"

    assert len(messages([rule], changed_file("Assets/Scripts/Player.cs", log))) == 1
    assert messages([rule], changed_file("Assets/Editor/Tool.cs", log)) == []


@pytest.mark.parametrize(
    "user_data",
    [
        pytest.param("2026-02-31", id="impossible-date"),
        pytest.param("[" * 3000 + "]" * 3000, id="deeply-nested"),
    ],
)
def test_one_unreadable_asset_does_not_hide_the_other_findings(
    tmp_path: Path, user_data: str
) -> None:
    texture = tmp_path / "Assets/A.png"
    texture.parent.mkdir()
    texture.write_bytes(b"\x89PNG\r\n\x1a\n")
    texture.with_suffix(".png.meta").write_text(
        f"TextureImporter:\n  maxTextureSize: 2048\n  userData: {user_data}\n", encoding="utf-8"
    )

    found = messages(
        [SHIPPED_RULES["UNITY-ASSET-MEMORY-001"], SHIPPED_RULES["CSHARP-DEBUG-001"]],
        changed_file("Assets/A.png"),
        changed_file("Assets/Scripts/Player.cs", "Debug.Log(1);"),
        root=tmp_path,
    )

    assert [message for message in found if message.startswith("CSHARP-DEBUG-001")]


@pytest.mark.parametrize("name", ["stdout", "stderr"])
def test_output_can_be_redirected_on_a_legacy_code_page(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    redirected = BytesIO()
    monkeypatch.setattr(sys, name, TextIOWrapper(redirected, encoding="cp1252"))

    cli_startup()
    print("Report \N{PARTY POPPER} é", file=getattr(sys, name), flush=True)

    assert redirected.getvalue().rstrip() == b"Report ? \xe9"
