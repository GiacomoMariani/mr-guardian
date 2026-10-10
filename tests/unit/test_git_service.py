"""How the webhook service shares one checkout."""

import asyncio
import time
from pathlib import Path

import pytest

from mr_guardian.core.webhook_jobs import JobOutcome, WebhookReviewJobStore
from mr_guardian.providers import LocalGitProvider
from mr_guardian.providers.git_client import GitClient
from tests.unit.test_local_git_provider import create_repo, run_git


def test_reviews_run_one_after_the_other() -> None:
    """They share one checkout, and two fetches at once lock each other out."""
    jobs = WebhookReviewJobStore()
    running: list[int] = []
    most: list[int] = []

    def review() -> JobOutcome:
        running.append(1)
        most.append(len(running))
        time.sleep(0.05)
        running.pop()
        return JobOutcome(review_id=1, risk="none")

    async def four_webhooks() -> None:
        await asyncio.gather(*(jobs.run(jobs.create().job_id, review) for _ in range(4)))

    asyncio.run(four_webhooks())

    assert most == [1, 1, 1, 1]


def test_a_checkout_of_another_user_can_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In Docker the checkout is mounted, so it belongs to somebody else."""
    repo = create_repo(tmp_path)
    (repo / "Assets/Scripts/Player.cs").write_text("class Player {}\n", encoding="utf-8")
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")

    assert len(LocalGitProvider(repo).collect("main").changed_files) == 1


def test_git_never_asks_for_a_password(tmp_path: Path) -> None:
    repo = create_repo(tmp_path)
    run_git(repo, "config", "alias.prompt", "!echo $GIT_TERMINAL_PROMPT")

    assert GitClient(repo).run("prompt").strip() == "0"
