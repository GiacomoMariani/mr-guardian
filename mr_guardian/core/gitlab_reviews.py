"""GitLab-triggered review orchestration."""

import logging
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from mr_guardian.core.review import ReviewRequest, review_merge_request
from mr_guardian.core.review_history import store_review_result
from mr_guardian.models.gitlab import GitLabMergeRequestWebhook
from mr_guardian.models.history import ReviewRunRecord
from mr_guardian.models.review import RiskLevel
from mr_guardian.providers.gitlab_api import GitLabApiError
from mr_guardian.providers.gitlab_sync import (
    GitLabRepositorySync,
    GitLabRepositorySyncError,
    GitLabSyncedReviewTarget,
)
from mr_guardian.reporting.report import render_review_report
from mr_guardian.summarizer_ai import (
    LlmReviewSummaryRunner,
    LlmRuleRunner,
)

logger = logging.getLogger(__name__)


class GitLabTriggeredReview(BaseModel):
    """Stored review created from a GitLab webhook."""

    model_config = ConfigDict(frozen=True)

    review_id: int
    risk: RiskLevel
    comment_error: str = ""


class GitLabReviewCommenter(Protocol):
    """Interface for posting review comments to a GitLab MR."""

    def post_merge_request_note(
        self,
        *,
        project_ref: str,
        merge_request_iid: str,
        body: str,
    ) -> None:
        """Post one review comment."""


def review_gitlab_merge_request(
    merge_request: GitLabMergeRequestWebhook,
    *,
    repo_path: str | Path,
    worktree_dir: str | Path,
    remote_name: str,
    policy_directory: str | Path,
    database_path: Path,
    llm_rule_runner: LlmRuleRunner,
    llm_summary_runner: LlmReviewSummaryRunner | None = None,
    llm_summary_max_chars: int = 700,
    review_commenter: GitLabReviewCommenter | None = None,
) -> GitLabTriggeredReview:
    """Run and store a local review for an accepted GitLab MR webhook."""
    sync = GitLabRepositorySync(
        repo_path=repo_path,
        worktree_dir=worktree_dir,
        remote_name=remote_name,
    )
    target = sync.prepare(merge_request)
    try:
        result = review_merge_request(
            ReviewRequest(
                base=target.base_ref,
                policy_directory=Path(policy_directory),
                review_scope="gitlab-webhook",
                title=merge_request.title,
                description=merge_request.description,
            ),
            repo_path=target.repo_path,
            llm_rule_runner=llm_rule_runner,
            llm_summary_runner=llm_summary_runner,
            llm_summary_max_chars=llm_summary_max_chars,
        )
        result = result.model_copy(
            update={"developer_id": merge_request.author, "commit_sha": target.commit_sha}
        )
        report = render_review_report(result)
        record = store_review_result(
            result,
            report=report,
            database_path=database_path,
            mr_id=merge_request.merge_request_id,
        )
    finally:
        _remove_worktree(sync, target)

    comment_error = ""
    if review_commenter is not None:
        comment_error = _post_review_comment(review_commenter, merge_request, record, report)
    return GitLabTriggeredReview(
        review_id=record.review_id, risk=record.risk, comment_error=comment_error
    )


def _post_review_comment(
    commenter: GitLabReviewCommenter,
    merge_request: GitLabMergeRequestWebhook,
    record: ReviewRunRecord,
    report: str,
) -> str:
    """Post the report as a comment; return why it failed, or an empty string.

    The review is already stored, so a refused comment must not turn it into a failed job.
    Anybody can read the answer, and only our own errors are known to hold no secret: Python's
    HTTP client quotes a token that it cannot send.
    """
    try:
        commenter.post_merge_request_note(
            project_ref=merge_request.project_ref,
            merge_request_iid=merge_request.merge_request_id or "",
            body=report,
        )
    except Exception as exc:
        logger.exception("Review %s is stored, but its comment was not posted.", record.review_id)
        return str(exc) if isinstance(exc, GitLabApiError) else "See the server log."
    return ""


def _remove_worktree(sync: GitLabRepositorySync, target: GitLabSyncedReviewTarget) -> None:
    """Remove the temporary worktree; a leftover folder must not hide the review result."""
    try:
        sync.cleanup(target)
    except GitLabRepositorySyncError:
        logger.exception("Temporary worktree %s was not removed.", target.repo_path)
