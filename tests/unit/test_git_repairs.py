"""What happens when a review cannot be prepared or read completely."""

import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from mr_guardian.core.review import ReviewRequest, ReviewResult, review_merge_request
from mr_guardian.core.review_history import store_review_result
from mr_guardian.providers import GitRepositoryError, LocalGitProvider
from mr_guardian.providers.git_client import GitClient, _stop
from mr_guardian.providers.gitlab_sync import GitLabRepositorySync, GitLabRepositorySyncError
from mr_guardian.reporting.report import render_review_report
from mr_guardian.summarizer_ai.diff_text import fit_diff
from tests.paths import SOURCE_POLICIES
from tests.unit.test_gitlab_repository_sync import (
    create_remote_with_merge_request_branches,
    merge_request,
)
from tests.unit.test_local_git_provider import create_repo, run_git

SCRIPT = "Assets/Scripts/Player.cs"


def review(repo: Path) -> ReviewResult:
    """Review the change with two rules for Python files, which find nothing in it."""
    policies = repo.parent / "policies"
    policies.mkdir()
    shutil.copy(SOURCE_POLICIES / "python-policy.yml", policies)
    request = ReviewRequest(base="main", policy_directory=policies)
    return review_merge_request(request, repo_path=repo)


# --- the base ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "base", ["mian", "", "--cached", "--stat", "-w", "^main", "^HEAD", "HEAD^{tree}"]
)
def test_a_base_that_is_no_commit_is_named(tmp_path: Path, base: str) -> None:
    with pytest.raises(GitRepositoryError) as error:
        LocalGitProvider(create_repo(tmp_path)).collect(base)

    reason, _, advice = str(error.value).partition(". ")
    assert reason == f"This checkout has no branch, tag or commit named '{base}'"
    assert advice.startswith("If the name is right, fetch it first")


def test_a_base_is_never_read_as_an_option(tmp_path: Path) -> None:
    repo = create_repo(tmp_path)
    precious = tmp_path / "precious.txt"
    precious.write_text("keep me", encoding="utf-8")

    with pytest.raises(GitRepositoryError, match="has no branch, tag or commit named"):
        LocalGitProvider(repo).collect(f"--output={precious.as_posix()}")

    assert precious.read_text(encoding="utf-8") == "keep me"


def test_a_missing_branch_point_is_reported(tmp_path: Path) -> None:
    repo = create_repo(tmp_path)
    run_git(repo, "checkout", "-q", "--orphan", "unrelated")
    (repo / SCRIPT).write_text("class Player {}\n", encoding="utf-8")
    run_git(repo, "commit", "-am", "no common history")

    result = review(repo)

    [note] = result.engine_result.findings
    assert (note.rule_id, note.is_note) == ("BRANCH-POINT", True)
    assert "also contains what others changed" in note.message
    assert not result.fails_at("info")  # the author cannot repair it


# --- code that no rule can read ----------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "content"),
    [
        pytest.param(SCRIPT, "class Player {}\n".encode("utf-16"), id="UTF-16"),
        pytest.param("Assets/Water.SHADER", 'Shader "W" {}\n'.encode("utf-16"), id="a shader"),
        pytest.param(
            SCRIPT,
            b"version https://git-lfs.github.com/spec/v1\noid sha256:0\nsize 9\n",
            id="in Git LFS",
        ),
    ],
)
def test_code_that_no_rule_can_read_never_passes(tmp_path: Path, path: str, content: bytes) -> None:
    repo = create_repo(tmp_path)
    (repo / path).write_bytes(content)
    run_git(repo, "add", ".")

    result = review(repo)
    report = render_review_report(result)
    stored = store_review_result(result, report=report, database_path=tmp_path / "history.sqlite")

    assert result.fails_at("blocking")
    assert "`NEEDS REVIEW`** - 1 review item" in report
    [note] = stored.findings
    assert (note.rule_id, note.message.rpartition(": ")[2]) == ("UNREAD-CODE", path)
    assert (stored.risk, stored.review_score, stored.triggered_rule_ids) == ("info", 100, [])


def test_a_script_that_only_mentions_git_lfs_is_read(tmp_path: Path) -> None:
    repo = create_repo(tmp_path)
    source = "POINTER = '''\nversion https://git-lfs.github.com/spec/v1\n'''\n"
    (repo / "lfs.py").write_text(source, encoding="utf-8")
    run_git(repo, "add", ".")

    assert review(repo).engine_result.findings == []


def test_many_unreadable_files_are_one_note(tmp_path: Path) -> None:
    repo = create_repo(tmp_path)
    for number in range(12):
        (repo / f"Code{number:02}.cs").write_text("class Code {}\n", encoding="utf-16")
    run_git(repo, "add", ".")

    [note] = review(repo).engine_result.findings

    assert "Git LFS: Code00.cs, Code01.cs, " in note.message
    assert note.message.endswith("Code08.cs, Code09.cs, ... and 2 more")


@pytest.mark.parametrize("attribute", ["-diff", "binary"])
def test_code_is_read_whatever_gitattributes_says(tmp_path: Path, attribute: str) -> None:
    repo = create_repo(tmp_path)
    (repo / ".gitattributes").write_text(f"*.py {attribute}\n", encoding="utf-8")
    (repo / "build.py").write_text("print('hello')\n", encoding="utf-8")
    run_git(repo, "add", ".")

    [finding] = review(repo).engine_result.findings

    assert (finding.rule_id, finding.location) == ("PYTHON-PRINT-001", "build.py:1")


def test_code_that_gitattributes_calls_text_must_be_text(tmp_path: Path) -> None:
    repo = create_repo(tmp_path)
    (repo / ".gitattributes").write_text("*.cs diff\n", encoding="utf-8")
    (repo / "Player.cs").write_text("class Player {}\n", encoding="utf-16")
    run_git(repo, "add", ".")

    result = review(repo)

    assert result.fails_at("blocking")
    assert result.review_input.changed_files[-1].hunks == []


def test_a_script_that_was_unreadable_is_read_once_it_is_saved_as_utf8(tmp_path: Path) -> None:
    repo = create_repo(tmp_path)
    (repo / SCRIPT).write_text("class Old {}\n", encoding="utf-16")
    run_git(repo, "commit", "-am", "UTF-16")
    run_git(repo, "branch", "-f", "main")
    (repo / SCRIPT).write_text("class Player {}\n", encoding="utf-8")

    result = review(repo)

    assert result.engine_result.findings == []
    text = fit_diff(result.review_input.changed_files).text
    assert "+1: class Player {}" in text
    assert "class Old {}" in text  # as text, because a provider may refuse NUL characters
    assert "\0" not in text


def test_moving_an_unreadable_script_adds_nothing_to_read(tmp_path: Path) -> None:
    repo = create_repo(tmp_path)
    (repo / SCRIPT).write_text("class Player {}\n", encoding="utf-16")
    run_git(repo, "commit", "-am", "UTF-16")
    run_git(repo, "branch", "-f", "main")
    run_git(repo, "mv", SCRIPT, "Assets/Moved.cs")

    assert review(repo).engine_result.findings == []


def test_new_code_before_its_first_git_add_is_named(tmp_path: Path) -> None:
    repo = create_repo(tmp_path)
    (repo / ".gitignore").write_text("Library/\n", encoding="utf-8")
    (repo / "Library").mkdir()
    for path in ("Assets/Scripts/New.cs", "Library/Cache.cs", "notes.txt"):
        (repo / path).write_text("class New {}\n", encoding="utf-8")

    result = review(repo)

    [note] = result.engine_result.findings
    assert note.rule_id == "NOT-ADDED"
    assert note.message.endswith("not added to Git yet (git add): Assets/Scripts/New.cs")
    assert not result.fails_at("info")
    from_subfolder = LocalGitProvider(repo / "Library").collect("main")
    assert from_subfolder.not_added == (Path("Assets/Scripts/New.cs"),)


def test_a_deleted_script_needs_no_reader(tmp_path: Path) -> None:
    repo = create_repo(tmp_path)
    (repo / SCRIPT).write_text("class Player {}\n", encoding="utf-16")
    run_git(repo, "commit", "-am", "binary")
    run_git(repo, "branch", "-f", "main")
    (repo / SCRIPT).unlink()

    result = review(repo)

    assert [file.is_binary for file in result.review_input.changed_files] == [True]
    assert result.engine_result.findings == []


# --- the checkout of the webhook service -------------------------------------------------


def test_an_unfinished_worktree_is_removed(tmp_path: Path) -> None:
    remote = create_remote_with_merge_request_branches(tmp_path)
    service, trees = tmp_path / "service", tmp_path / "trees"
    run_git(tmp_path, "clone", str(remote), str(service))
    attributes = service / ".git" / "info" / "attributes"
    attributes.parent.mkdir(exist_ok=True)
    attributes.write_text("*.py filter=slow\n", encoding="utf-8")
    run_git(service, "config", "filter.slow.smudge", "sleep 15; cat")  # a very slow checkout
    sync = GitLabRepositorySync(repo_path=service, worktree_dir=trees, timeout_seconds=3)

    with pytest.raises(GitLabRepositorySyncError, match="timed out"):
        sync.prepare(merge_request())

    assert list(trees.iterdir()) == []


@pytest.mark.parametrize("options", [[], ["--single-branch"], ["--depth=1"]], ids=str)
def test_a_deleted_branch_does_not_keep_a_new_one_out(tmp_path: Path, options: list[str]) -> None:
    remote = create_remote_with_merge_request_branches(tmp_path)
    seed, service = tmp_path / "seed", tmp_path / "service"
    run_git(seed, "push", "origin", "main:release")
    run_git(tmp_path, "clone", *options, remote.as_uri(), str(service))
    sync = GitLabRepositorySync(repo_path=service, worktree_dir=tmp_path / "trees")
    sync.cleanup(sync.prepare(merge_request(target_branch="release")))
    run_git(seed, "push", "origin", ":release")
    run_git(seed, "push", "origin", "main:release/1.2")

    target = sync.prepare(merge_request(target_branch="release/1.2"))

    assert target.base_ref == "refs/remotes/origin/release/1.2"
    assert LocalGitProvider(target.repo_path).collect(target.base_ref).changed_files


@pytest.mark.parametrize("setting", [(), ("-c", "core.quotePath=false")])
def test_a_git_error_names_the_command_but_no_arguments(
    tmp_path: Path, setting: tuple[str, ...]
) -> None:
    """They can hold an address with a login, and anybody can read the status of a job."""
    with pytest.raises(GitRepositoryError) as error:
        GitClient(create_repo(tmp_path)).run(*setting, "diff", "--no-color", "nonsense", "--")

    assert str(error.value) == "Git command failed: git diff: fatal: bad revision 'nonsense'"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows ends a program without asking it")
def test_git_can_remove_its_lock_files_before_it_ends(tmp_path: Path) -> None:
    lock = tmp_path / "packed-refs.lock"
    stand_in = f"trap 'rm {lock}; exit' TERM; touch {lock}; while :; do sleep 0.05; done"
    process = subprocess.Popen(["sh", "-c", stand_in], start_new_session=True)
    while not lock.exists():
        time.sleep(0.01)

    _stop(process)

    assert not lock.exists()
