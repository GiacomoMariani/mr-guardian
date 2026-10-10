"""Prepare local Git worktrees for GitLab-triggered reviews."""

import re
from contextlib import suppress
from pathlib import Path
from time import time_ns

from pydantic import BaseModel, ConfigDict

from mr_guardian.models.gitlab import GitLabMergeRequestWebhook
from mr_guardian.providers.git_client import GitClient, GitProviderError


class GitLabRepositorySyncError(Exception):
    """Raised when GitLab branch sync cannot prepare a review worktree."""


class GitLabSyncedReviewTarget(BaseModel):
    """Prepared local repository target for a GitLab-triggered review."""

    model_config = ConfigDict(frozen=True)

    repo_path: Path
    base_ref: str
    commit_sha: str | None = None


class GitLabRepositorySync:
    """Synchronize GitLab MR refs into a temporary local worktree."""

    def __init__(
        self,
        *,
        repo_path: str | Path,
        worktree_dir: str | Path,
        remote_name: str = "origin",
        timeout_seconds: float = 600.0,
    ) -> None:
        self.repo_path = Path(repo_path)
        # git resolves relative paths against repo_path, Python against the working directory.
        self.worktree_dir = Path(worktree_dir).resolve()
        self.remote_name = remote_name
        self._git = GitClient(self.repo_path, timeout_seconds=timeout_seconds)

    def prepare(self, merge_request: GitLabMergeRequestWebhook) -> GitLabSyncedReviewTarget:
        """Fetch MR refs and create a detached worktree for the source branch."""
        self.worktree_dir.mkdir(parents=True, exist_ok=True)
        remote_source = _remote_source_ref(merge_request)
        # A name of its own: "refs/remotes/origin/feature/shop" cannot exist while an old
        # "refs/remotes/origin/feature" is still there.
        source_ref = f"refs/mr-guardian/{_review_name(merge_request)}"
        target_ref = self._remote_ref(merge_request.target_branch)

        # "+" accepts rebased branches; full ref names cannot be read as options.
        fetch = (
            "fetch",
            "--refmap=",  # do not also write refs/remotes/origin/<source branch>
            self.remote_name,
            f"+{remote_source}:{source_ref}",
            f"+refs/heads/{merge_request.target_branch}:{target_ref}",
        )
        try:
            self._run_git(*fetch)
        except GitLabRepositorySyncError as exc:
            if "git remote prune" not in str(exc):
                raise
            # git's own advice: a deleted branch "release" keeps the new "release/1.2" out. A
            # shallow or single-branch clone follows one branch, so say that all of them count.
            all_branches = f"remote.{self.remote_name}.fetch=+refs/heads/*:{self._remote_ref('*')}"
            self._run_git("-c", all_branches, "remote", "prune", self.remote_name)
            self._run_git(*fetch)

        target = GitLabSyncedReviewTarget(
            repo_path=self.worktree_dir / self._worktree_name(merge_request),
            base_ref=target_ref,
            commit_sha=self._run_git("rev-parse", source_ref).strip(),
        )
        try:
            self._run_git("worktree", "add", "--detach", str(target.repo_path), source_ref)
        except GitLabRepositorySyncError:
            with suppress(GitLabRepositorySyncError):
                self.cleanup(target)  # git removes a failed worktree, but not when it is stopped
            raise
        return target

    def cleanup(self, target: GitLabSyncedReviewTarget) -> None:
        """Remove a prepared review worktree."""
        # Twice: a worktree whose creation was stopped half way is still locked.
        self._run_git("worktree", "remove", "--force", "--force", str(target.repo_path))

    def _remote_ref(self, branch_name: str) -> str:
        return f"refs/remotes/{self.remote_name}/{branch_name}"

    def _worktree_name(self, merge_request: GitLabMergeRequestWebhook) -> str:
        return f"gitlab-mr-{_review_name(merge_request)}-{time_ns()}"

    def _run_git(self, *args: str) -> str:
        try:
            return self._git.run(*args)
        except GitProviderError as exc:
            msg = f"Could not prepare GitLab review: {exc}"
            raise GitLabRepositorySyncError(msg) from exc


def _remote_source_ref(merge_request: GitLabMergeRequestWebhook) -> str:
    """Return the ref that holds the MR's commits in the target project."""
    if merge_request.is_from_fork:
        return f"refs/merge-requests/{merge_request.merge_request_id}/head"
    return f"refs/heads/{merge_request.source_branch}"


def _review_name(merge_request: GitLabMergeRequestWebhook) -> str:
    return _safe_path_part(merge_request.merge_request_id or merge_request.source_branch)


def _safe_path_part(value: str) -> str:
    sanitized = re.sub(r"[^A-Za-z0-9_.-]+", "-", value).strip("-")
    return sanitized or "unknown"
