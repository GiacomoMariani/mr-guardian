"""In-memory webhook review job tracking."""

import asyncio
import re
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock
from typing import Final, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict

from mr_guardian.models.review import RiskLevel
from mr_guardian.policies import PolicyLoadError
from mr_guardian.providers.gitlab_sync import GitLabRepositorySyncError

JobStatus = Literal["queued", "waiting", "running", "succeeded", "failed"]
# "C:\x", "\\server\x", "file:/x" or "/x", but not the slashes in an address or a branch name.
_ABSOLUTE_PATH: Final = re.compile(
    r"""(?:(?<![A-Za-z])[A-Za-z]:[\\/]|(?<![\w\\])\\\\|file://|(?<![\w:/.])/|(?<=\w:)/(?!/))"""
    r"""[^\s'"]*"""
)
_LOGIN: Final = re.compile(r"://[^\s'\"]*@")  # up to the last @: a password may contain one


class JobOutcome(BaseModel):
    """What a finished review job reports."""

    model_config = ConfigDict(frozen=True)

    review_id: int
    risk: RiskLevel
    detail: str = ""


class WebhookReviewJob(BaseModel):
    """Status for one asynchronous webhook-triggered review."""

    model_config = ConfigDict(frozen=True)

    job_id: str
    status: JobStatus
    detail: str = ""
    review_id: int | None = None
    risk: RiskLevel | None = None


class WebhookReviewJobStore:
    """Thread-safe in-memory store that runs webhook review jobs.

    Jobs run on the store's own threads. A job waiting for its turn therefore never holds
    one of the server's shared worker threads, which the request handlers need.
    """

    def __init__(self, *, keep_finished: int = 200) -> None:
        self._jobs: dict[str, WebhookReviewJob] = {}
        self._finished: deque[str] = deque()
        self._keep_finished = keep_finished
        self._lock = Lock()
        # One review at a time: they all fetch into the same checkout.
        self._executor = ThreadPoolExecutor(1, thread_name_prefix="mr-review")

    def create(self) -> WebhookReviewJob:
        """Create a queued job."""
        return self._save(WebhookReviewJob(job_id=uuid4().hex, status="queued"))

    def get(self, job_id: str) -> WebhookReviewJob | None:
        """Return one job by ID."""
        with self._lock:
            return self._jobs.get(job_id)

    async def run(self, job_id: str, worker: Callable[[], JobOutcome]) -> None:
        """Run a job when a review slot is free and record its outcome."""
        self._save(WebhookReviewJob(job_id=job_id, status="waiting"))
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(self._executor, self._execute, job_id, worker)

    def _execute(self, job_id: str, worker: Callable[[], JobOutcome]) -> None:
        self._save(WebhookReviewJob(job_id=job_id, status="running"))
        try:
            outcome = worker()
        except Exception as exc:
            self._finish(WebhookReviewJob(job_id=job_id, status="failed", detail=str(exc)))
        else:
            self._finish(
                WebhookReviewJob(job_id=job_id, status="succeeded", **outcome.model_dump())
            )

    def _save(self, job: WebhookReviewJob) -> WebhookReviewJob:
        with self._lock:
            self._jobs[job.job_id] = job
        return job

    def _finish(self, job: WebhookReviewJob) -> None:
        with self._lock:
            self._jobs[job.job_id] = job
            self._finished.append(job.job_id)
            while len(self._finished) > self._keep_finished:
                self._jobs.pop(self._finished.popleft(), None)


def public_failure(exc: Exception, *server_folders: Path) -> str:
    """Say why a job failed to anybody who knows its ID: no server folders and no logins."""
    if not isinstance(exc, (GitLabRepositorySyncError, PolicyLoadError)):
        return "The review failed. See the server log."
    text = _LOGIN.sub("://", str(exc))
    for folder in server_folders:  # by name first, because a folder may contain spaces
        for path in (folder, folder.resolve()):
            if path.is_absolute():
                for spelling in (str(path), path.as_posix(), repr(str(path))[1:-1]):
                    text = text.replace(spelling, folder.resolve().name)
    return _ABSOLUTE_PATH.sub("(server folder)", text)


webhook_review_jobs = WebhookReviewJobStore()
