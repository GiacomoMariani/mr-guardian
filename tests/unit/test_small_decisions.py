"""Small decisions that a later change could undo without any other test noticing."""

import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest

from mr_guardian.core.review_metrics import average, latest_final_run
from mr_guardian.core.webhook_jobs import public_failure
from mr_guardian.models.review import MAX_NUMBER
from mr_guardian.providers import LocalGitProvider
from mr_guardian.providers.gitlab_sync import GitLabRepositorySyncError
from mr_guardian.storage import ReviewHistoryStore
from tests.factories import REVIEWED_AT, make_run


def test_of_two_reviews_at_one_moment_the_one_stored_last_is_newer(
    store: ReviewHistoryStore,
) -> None:
    first, second = (
        store.store_review_run(make_run(ticket_key=key, is_final=True)) for key in ("TK-1", "TK-2")
    )

    assert latest_final_run([first, second]) == latest_final_run([second, first]) == second


def test_an_average_has_two_decimals_and_needs_a_number() -> None:
    assert average([1, 2, 2]) == 1.67
    assert average([]) is None


def test_a_review_at_the_very_end_of_the_window_counts(store: ReviewHistoryStore) -> None:
    store.store_review_run(make_run())

    assert store.latest_review_at(until=REVIEWED_AT) == REVIEWED_AT


def test_the_largest_legal_number_survives_the_upgrade(
    store: ReviewHistoryStore, db_path: Path
) -> None:
    store.store_review_run(make_run(changed_line_count=MAX_NUMBER))
    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute("PRAGMA user_version = 2")

    with ReviewHistoryStore(db_path) as upgraded:
        [run] = upgraded.recent_review_runs()

    assert run.changed_line_count == MAX_NUMBER


def test_a_folder_with_a_space_is_hidden_when_a_message_escapes_its_backslashes(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "Team Work"
    error = GitLabRepositorySyncError(f"Cannot open {str(folder / 'repo')!r}")

    assert "(server folder)" not in public_failure(error, folder)  # or " Work" would stay behind
    assert tmp_path.name not in public_failure(error, folder)


def test_a_folder_is_hidden_as_it_is_configured_and_as_it_really_is(tmp_path: Path) -> None:
    configured = tmp_path / "other" / ".." / "Team Work"

    for folder in (configured, configured.resolve()):
        error = GitLabRepositorySyncError(f"Cannot open '{folder}'")
        assert public_failure(error, configured) == "Cannot open 'Team Work'"


def test_the_developer_is_not_taken_from_the_git_settings_of_the_computer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "gitconfig").write_text("[user]\n\tname = Build Server\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    subprocess.run(["git", "init", str(tmp_path / "repo")], check=True, capture_output=True)

    assert LocalGitProvider(tmp_path / "repo").developer_id() == "unknown"
