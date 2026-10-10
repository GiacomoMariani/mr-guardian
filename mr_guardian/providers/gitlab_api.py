"""GitLab API delivery helpers."""

import re
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

# GitLab runs every note line that starts with a slash as a command of the token's owner.
_QUICK_ACTION_START = re.compile(r"^(\s*)/", re.MULTILINE)


class GitLabApiError(Exception):
    """Raised when a GitLab API request fails."""


class UrlOpen(Protocol):
    """Callable compatible with urllib.request.urlopen for dependency injection."""

    def __call__(self, request: Request, /, *, timeout: float) -> AbstractContextManager[object]:
        """Open one HTTP request; the answer closes itself at the end of a ``with`` block."""


class _RefuseRedirects(HTTPRedirectHandler):
    """Report a redirect as an error: following it sends the token on and posts nothing."""

    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        """Offer no follow-up request, so urllib raises ``HTTPError``."""


_open_without_redirects = build_opener(_RefuseRedirects).open


@dataclass(frozen=True)
class GitLabMergeRequestCommenter:
    """Post generated review reports to GitLab Merge Requests."""

    base_url: str
    token: str = field(repr=False)
    timeout_seconds: float = 10.0
    opener: UrlOpen = _open_without_redirects

    def post_merge_request_note(
        self,
        *,
        project_ref: str,
        merge_request_iid: str,
        body: str,
    ) -> None:
        """Post one note to a GitLab Merge Request."""
        if not self.token:
            msg = "GitLab token is required to post review comments."
            raise GitLabApiError(msg)
        if not project_ref:
            msg = "GitLab project reference is required to post review comments."
            raise GitLabApiError(msg)
        if not merge_request_iid:
            msg = "GitLab Merge Request IID is required to post review comments."
            raise GitLabApiError(msg)

        request = Request(
            self._merge_request_notes_url(
                project_ref=project_ref,
                merge_request_iid=merge_request_iid,
            ),
            data=urlencode({"body": _without_quick_actions(body)}).encode("utf-8"),
            headers={
                "PRIVATE-TOKEN": self.token,
                "Content-Type": "application/x-www-form-urlencoded",
            },
            method="POST",
        )
        try:
            with self.opener(request, timeout=self.timeout_seconds):
                pass  # GitLab answers with the created note, which nobody needs
        except HTTPError as exc:
            msg = f"GitLab API rejected review comment with status {exc.code}."
            exc.close()
            if location := exc.headers.get("Location"):
                msg += f" Set GITLAB_BASE_URL to the address it redirects to: {location}"
            raise GitLabApiError(msg) from exc
        except URLError as exc:
            msg = f"Could not reach GitLab API: {exc.reason}"
            raise GitLabApiError(msg) from exc
        except TimeoutError as exc:
            msg = "GitLab API request timed out while posting review comment."
            raise GitLabApiError(msg) from exc

    def _merge_request_notes_url(self, *, project_ref: str, merge_request_iid: str) -> str:
        base_url = self.base_url.rstrip("/")
        encoded_project = quote(project_ref, safe="")
        encoded_mr = quote(merge_request_iid, safe="")
        return f"{base_url}/api/v4/projects/{encoded_project}/merge_requests/{encoded_mr}/notes"


def _without_quick_actions(body: str) -> str:
    """Escape leading slashes: they still read as text but no longer run as GitLab commands."""
    return _QUICK_ACTION_START.sub(r"\1\/", body)
