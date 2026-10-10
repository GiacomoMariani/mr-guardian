"""What a review reads from a real repository, whatever its names, encodings and settings."""

import time
from pathlib import Path

import pytest

from mr_guardian.core.gitlab_reviews import review_gitlab_merge_request
from mr_guardian.models.review_input import ChangedFile
from mr_guardian.policies import PolicyLoadError
from mr_guardian.providers import GitRepositoryError, LocalGitProvider
from mr_guardian.providers.git_client import GitClient
from mr_guardian.storage import ReviewHistoryStore
from mr_guardian.summarizer_ai import DisabledLlmRuleRunner
from tests.unit.test_gitlab_repository_sync import (
    create_remote_with_merge_request_branches,
    merge_request,
)
from tests.unit.test_local_git_provider import create_repo, run_git


def added(file: ChangedFile) -> list[tuple[int | None, str]]:
    lines = (line for hunk in file.hunks for line in hunk.lines if line.kind == "addition")
    return [(line.new_line_number, line.content) for line in lines]


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A branch that adds one line to a script whose name and content are not plain ASCII."""
    repo = create_repo(tmp_path)
    script = repo / "Assets" / "My UI" / "Héros.cs"
    script.parent.mkdir()
    script.write_bytes("// caf\xe9\n\nclass Hero {}\n".encode("latin-1"))
    run_git(repo, "add", ".")
    run_git(repo, "commit", "-m", "add script")
    run_git(repo, "branch", "-f", "main")
    script.write_bytes("// caf\xe9\n\nint hp;\nclass Hero {}\n".encode("latin-1"))
    return repo


@pytest.mark.parametrize("quote_path", ["true", "false"])
def test_personal_git_settings_do_not_change_what_is_read(repo: Path, quote_path: str) -> None:
    settings = {
        "core.quotePath": quote_path,
        "color.diff": "always",
        "diff.mnemonicPrefix": "true",
        "diff.noprefix": "true",
        "diff.external": "false",
        "diff.suppressBlankEmpty": "true",
    }
    for name, value in settings.items():
        run_git(repo, "config", name, value)

    review_input = LocalGitProvider(repo).collect("main")

    [file] = review_input.changed_files
    assert file.path == Path("Assets/My UI/Héros.cs")
    assert added(file) == [(3, "int hp;")]
    assert file.hunks[0].lines[0].content == "// caf\ufffd"  # context, in a legacy encoding
    assert review_input.repo_root == repo


def test_a_review_started_in_a_sub_folder_sees_the_whole_change(repo: Path) -> None:
    run_git(repo, "config", "diff.relative", "true")

    [file] = LocalGitProvider(repo / "Assets").collect("main").changed_files

    assert file.path == Path("Assets/My UI/Héros.cs")


@pytest.mark.parametrize(
    ("setting", "value"), [("diff.submodule", "log"), ("diff.ignoreSubmodules", "all")]
)
def test_a_submodule_that_moved_is_read_as_one_changed_line(
    tmp_path: Path, setting: str, value: str
) -> None:
    repo = create_repo(tmp_path)
    library = create_repo(repo / "Assets")  # a repository inside the repository
    run_git(repo, "add", ".")
    run_git(repo, "commit", "-m", "add the library")
    run_git(repo, "branch", "-f", "main")
    run_git(library, "commit", "--allow-empty", "-m", "newer")
    run_git(repo, "commit", "-am", "use the newer library")
    run_git(repo, "config", setting, value)

    [file] = LocalGitProvider(repo).collect("main").changed_files

    assert file.path == Path("Assets/repo")
    assert [line.kind for hunk in file.hunks for line in hunk.lines] == ["deletion", "addition"]


def test_work_merged_by_others_is_not_part_of_the_review(repo: Path) -> None:
    run_git(repo, "commit", "-am", "mine")
    run_git(repo, "checkout", "-q", "main")
    (repo / "theirs.cs").write_text("class Theirs {}\n", encoding="utf-8")
    run_git(repo, "add", ".")
    run_git(repo, "commit", "-m", "theirs")
    run_git(repo, "checkout", "-q", "feature")

    files = LocalGitProvider(repo).collect("main").changed_files

    assert [file.path.name for file in files] == ["Héros.cs"]


def test_a_stalled_fetch_ends_at_the_time_limit(repo: Path) -> None:
    run_git(repo, "config", "ssh.variant", "simple")
    run_git(repo, "config", "core.sshCommand", "sleep 15 #")  # stands in for a dead connection
    started = time.monotonic()

    with pytest.raises(GitRepositoryError, match="timed out after 1 seconds"):
        GitClient(repo, timeout_seconds=1).run("fetch", "ssh://git.invalid/game.git", "main")

    assert time.monotonic() - started < 10


@pytest.mark.parametrize("policy_directory", ["sources/yaml", "no-such-folder"])
def test_a_webhook_review_names_its_commit_and_leaves_no_worktree(
    tmp_path: Path, policy_directory: str
) -> None:
    remote = create_remote_with_merge_request_branches(tmp_path)
    service, trees = tmp_path / "service", tmp_path / "trees"
    run_git(tmp_path, "clone", str(remote), str(service))
    reviewed = GitClient(service).run("rev-parse", "origin/feature/webhooks").strip()

    try:
        review_gitlab_merge_request(
            merge_request(),
            repo_path=service,
            worktree_dir=trees,
            remote_name="origin",
            policy_directory=policy_directory,
            database_path=tmp_path / "history.sqlite",
            llm_rule_runner=DisabledLlmRuleRunner(),
        )
    except PolicyLoadError:
        assert policy_directory == "no-such-folder"
    else:
        with ReviewHistoryStore(tmp_path / "history.sqlite") as store:
            [run] = store.recent_review_runs()
        assert run.commit_sha == reviewed
        assert reviewed[:12] in run.generated_review_report

    assert list(trees.iterdir()) == []
