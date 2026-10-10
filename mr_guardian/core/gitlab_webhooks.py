"""GitLab webhook parsing and normalization."""

from collections.abc import Mapping
from typing import Any, Final, get_args

from mr_guardian.models.gitlab import (
    GitLabMergeRequestAction,
    GitLabMergeRequestWebhook,
    GitLabWebhookResult,
)

MERGE_REQUEST_EVENT_NAME = "Merge Request Hook"
MERGE_REQUEST_OBJECT_KIND = "merge_request"
SUPPORTED_MR_ACTIONS: Final[frozenset[GitLabMergeRequestAction]] = frozenset(
    get_args(GitLabMergeRequestAction)
)


def process_gitlab_webhook(
    *,
    event_name: str | None,
    payload: Mapping[str, Any],
) -> GitLabWebhookResult:
    """Normalize a GitLab webhook payload when it is a supported MR event."""
    if event_name != MERGE_REQUEST_EVENT_NAME:
        return GitLabWebhookResult(reason="ignored_event")

    if payload.get("object_kind") != MERGE_REQUEST_OBJECT_KIND:
        return GitLabWebhookResult(reason="ignored_object_kind")

    attributes = _mapping(payload.get("object_attributes"))
    action = _string(attributes.get("action"))
    if action not in SUPPORTED_MR_ACTIONS:
        return GitLabWebhookResult(reason="ignored_action")

    return GitLabWebhookResult(
        reason="accepted",
        merge_request=GitLabMergeRequestWebhook(
            project_id=_project_id(payload),
            project_name=_project_name(payload),
            title=_string(attributes.get("title")),
            description=_string(attributes.get("description")),
            url=_string(attributes.get("url")),
            source_branch=_string(attributes.get("source_branch")),
            target_branch=_string(attributes.get("target_branch")),
            author=_author(payload),
            action=action,
            merge_request_id=_optional_string(attributes.get("iid")),
            source_project_id=_optional_string(attributes.get("source_project_id")),
            target_project_id=_optional_string(attributes.get("target_project_id")),
        ),
    )


def _project_name(payload: Mapping[str, Any]) -> str:
    project = _mapping(payload.get("project"))
    return _string(project.get("path_with_namespace")) or _string(project.get("name")) or "unknown"


def _project_id(payload: Mapping[str, Any]) -> str | None:
    project = _mapping(payload.get("project"))
    return _optional_string(project.get("id"))


def _author(payload: Mapping[str, Any]) -> str:
    """Name the MR's author. "user" is whoever triggered the event, on "reopen" often a lead."""
    attributes = _mapping(payload.get("object_attributes"))
    user = _mapping(payload.get("user"))
    author_id = attributes.get("author_id", user.get("id"))
    people = [user, *_mappings(payload.get("assignees")), *_mappings(payload.get("reviewers"))]
    author = next((person for person in people if person.get("id") == author_id), None)
    if author is None:  # The payload has only the ID, so the last commit is the best hint left.
        author = _mapping(_mapping(attributes.get("last_commit")).get("author")) or user
    return _string(author.get("name")) or _string(author.get("username")) or "unknown"


def _mapping(value: object) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    return {}


def _mappings(value: object) -> list[Mapping[str, Any]]:
    return [_mapping(item) for item in value] if isinstance(value, list) else []


def _string(value: object) -> str:
    if value is None:
        return ""
    return str(value)


def _optional_string(value: object) -> str | None:
    if value is None or value == "":
        return None
    return str(value)
