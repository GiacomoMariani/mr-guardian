"""What the API does with unusual requests: no error 500, no open door, no blocked server."""

import inspect
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Annotated, Any

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.api import app
from app.api_dependencies import DocumentedFastAPI, json_body, require_admin, secrets_match
from mr_guardian.core.webhook_jobs import public_failure
from mr_guardian.models.review import summarize_review_evaluations
from mr_guardian.policies import PolicyLoadError
from mr_guardian.providers.gitlab_sync import GitLabRepositorySyncError
from mr_guardian.storage import ReviewHistoryStore
from tests.factories import make_developer_review, make_weekly
from tests.integration.test_gitlab_webhook_review_flow import merge_request_payload

TOKEN = "tökén-42"
LISTS = ["/weekly-llm-reviews", "/developer-llm-reviews", "/dashboard/eta-note/history"]
TOO_LARGE = 2**63
MANUAL_REVIEW = {
    "review_scope": "manual-review",
    "branch_name": "feature/x",
    "policy_version": 1,
    "risk": "none",
    "findings": [],
    "evaluations": [e.model_dump(mode="json") for e in summarize_review_evaluations([])],
    "changed_file_count": 1,
    "changed_line_count": 1,
    "generated_review_report": "r",
}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("MR_GUARDIAN_ADMIN_TOKEN", TOKEN)
    with TestClient(app, raise_server_exceptions=False) as test_client:
        # Bytes, because httpx accepts only ASCII as str.
        test_client.headers.update({b"x-mr-guardian-admin-token": TOKEN.encode()})
        yield test_client


# --- secrets -----------------------------------------------------------------------------


@pytest.mark.parametrize("encoding", ["utf-8", "latin-1"])  # curl and GitLab; urllib and requests
def test_a_token_with_an_accent_is_accepted(encoding: str) -> None:
    received = TOKEN.encode(encoding).decode("latin-1")  # Starlette decodes headers as latin-1

    assert secrets_match(received, TOKEN)
    assert not secrets_match(received + "x", TOKEN)


def test_a_token_that_is_not_utf8_in_the_environment_never_ends_in_an_error() -> None:
    configured = b"t\xf6k".decode("utf-8", "surrogateescape")  # what os.environ holds on Linux

    assert secrets_match("t\xf6k", configured)
    assert not secrets_match(None, configured)


@pytest.mark.parametrize("blank", ["", " ", "\t"])
def test_a_blank_secret_matches_nothing(blank: str) -> None:
    assert not secrets_match(blank, blank)
    assert not secrets_match(None, blank)


def test_a_wrong_token_with_an_accent_is_refused(client: TestClient) -> None:
    wrong = {b"x-mr-guardian-admin-token": "é".encode()}

    assert client.post("/admin/reset", json={"confirm": True}).status_code == 200
    assert client.post("/admin/reset", json={"confirm": True}, headers=wrong).status_code == 401


@pytest.mark.parametrize(
    "headers", [{}, {b"x-gitlab-token": b"wrong"}, {b"x-gitlab-token": "é".encode()}]
)
def test_the_webhook_secret_is_checked_before_the_body(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, headers: dict[bytes, bytes]
) -> None:
    monkeypatch.setenv("GITLAB_WEBHOOK_SECRET", "expected")

    assert client.post("/webhooks/gitlab", headers=headers, content="{").status_code == 401


@pytest.mark.parametrize("sent", [{}, {"x-gitlab-token": ""}, {"x-gitlab-token": " "}])
def test_a_blank_webhook_secret_does_not_open_the_webhook(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, sent: dict[str, str]
) -> None:
    monkeypatch.setenv("GITLAB_WEBHOOK_SECRET", " ")

    assert client.post("/webhooks/gitlab", json={}, headers=sent).status_code == 401


def test_a_failed_job_names_no_server_folder_and_no_login(tmp_path: Path) -> None:
    worktrees = tmp_path / "worktrees"
    error = GitLabRepositorySyncError(
        f"git worktree add {worktrees / 'mr-7'} failed: fatal: {worktrees.as_posix()}/mr-7 exists, "
        "https://bot:password@gitlab.example.com/team/game.git"
    )

    text = public_failure(error, worktrees)

    assert text.replace("\\", "/") == (
        "git worktree add worktrees/mr-7 failed: fatal: worktrees/mr-7 exists, "
        "https://gitlab.example.com/team/game.git"
    )
    broken = PolicyLoadError(f"Invalid YAML in policy file {tmp_path / 'a.yml'}")
    assert public_failure(broken, tmp_path).endswith(f"{tmp_path.name}{Path('/a.yml')}")
    unexpected = OSError(f"{tmp_path}: no space left on device")
    assert public_failure(unexpected) == "The review failed. See the server log."


@pytest.mark.parametrize(
    ("message", "shown"),
    [
        (
            "fatal: '/srv/git/game.git' is no repository",
            "fatal: '(server folder)' is no repository",
        ),
        ("cannot open C:\\Game\\a.yml: denied", "cannot open (server folder) denied"),
        ("cannot open C:/Game/a.yml", "cannot open (server folder)"),
        ("cannot open \\\\nas01\\team\\a.yml", "cannot open (server folder)"),
        ("no repository at file:///srv/game", "no repository at (server folder)"),
        ("CAfile:/etc/ssl/ca.pem is missing", "CAfile:(server folder) is missing"),
        ("no access to https://bot:p@ss/word@git.lab/a.git", "no access to https://git.lab/a.git"),
        ("no refs/heads/main at https://gitlab.com/a/b", None),
    ],
)
def test_a_failed_job_shows_no_absolute_path(message: str, shown: str | None) -> None:
    assert public_failure(GitLabRepositorySyncError(message)) == (shown or message)


def finished_job(client: TestClient) -> dict[str, Any]:
    """Send one merge request event and return the status that everybody can read."""
    event = {"x-gitlab-event": "Merge Request Hook"}
    queued = client.post("/webhooks/gitlab", headers=event, json=merge_request_payload()).json()
    status: dict[str, Any] = client.get(f"/webhook-jobs/{queued['job_id']}").json()
    return status


def test_the_status_of_a_job_shows_no_configured_folder(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policies = tmp_path / "team policies"
    monkeypatch.setenv("MR_GUARDIAN_POLICY_DIR", str(policies))

    def broken_policy(*_: object, **__: object) -> None:
        raise PolicyLoadError(f"Invalid YAML in policy file '{policies / 'a.yml'}'")

    monkeypatch.setattr("app.api.review_gitlab_merge_request", broken_policy)

    job = finished_job(client)
    assert (job["status"], str(tmp_path) in job["detail"]) == ("failed", False)
    assert "team policies" in job["detail"]


def test_a_job_that_fails_before_its_review_shows_no_secret(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def wrong_proxy(_: object) -> None:
        raise ValueError("Invalid proxy http://user:SECRET@10.0.0.4")

    monkeypatch.setattr("app.api.build_llm_runners", wrong_proxy)

    job = finished_job(client)

    assert (job["status"], job["detail"]) == ("failed", "The review failed. See the server log.")


def test_a_busy_history_is_explained(
    client: TestClient,
    db_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client.post("/reviews/manual", json=MANUAL_REVIEW).raise_for_status()
    monkeypatch.setattr("mr_guardian.storage.history.WAIT_SECONDS", 0.05)

    with closing(sqlite3.connect(db_path)) as other:
        other.execute("BEGIN EXCLUSIVE")  # a database browser with unsaved changes
        answers = [client.post("/reviews/manual", json=MANUAL_REVIEW), client.get(LISTS[0])]

    assert [answer.status_code for answer in answers] == [503, 503]
    assert answers[0].json()["detail"].startswith("The review history is busy")
    assert "database is locked" in caplog.text  # the reason, for whoever runs the server


# --- limits and numbers ------------------------------------------------------------------


@pytest.mark.parametrize("path", LISTS)
@pytest.mark.parametrize("limit", [-1, 0, 501, TOO_LARGE])
def test_a_list_has_a_sensible_limit(client: TestClient, path: str, limit: int) -> None:
    assert client.get(path, params={"limit": limit}).status_code == 422


def test_a_list_returns_no_more_than_asked(client: TestClient, store: ReviewHistoryStore) -> None:
    for name in ("Dana", "Lee"):
        client.post("/dashboard/eta-note", json={"message": name}).raise_for_status()
        store.store_developer_llm_review(make_developer_review(developer_id=name))
        store.store_weekly_llm_review(make_weekly())

    counts = {p: [len(client.get(p, params={"limit": n}).json()) for n in (1, 2)] for p in LISTS}

    assert counts == {path: [1, 2] for path in LISTS}


@pytest.mark.parametrize("row_id", [TOO_LARGE, -TOO_LARGE - 1])
@pytest.mark.parametrize("path", ["/weekly-llm-reviews", "/developer-llm-reviews"])
def test_an_id_that_sqlite_cannot_hold_is_refused(
    client: TestClient, path: str, row_id: int
) -> None:
    assert client.get(f"{path}/{row_id}").status_code == 422


@pytest.mark.parametrize("field", ["policy_version", "changed_file_count", "changed_line_count"])
def test_a_manual_review_with_a_huge_number_is_refused(client: TestClient, field: str) -> None:
    assert client.post("/reviews/manual", json=MANUAL_REVIEW).status_code == 201

    response = client.post("/reviews/manual", json=MANUAL_REVIEW | {field: TOO_LARGE})

    assert response.status_code == 400
    assert field in response.json()["detail"]


def test_a_manual_review_keeps_its_commit(client: TestClient, store: ReviewHistoryStore) -> None:
    review = MANUAL_REVIEW | {"commit_sha": "abc123"}
    client.post("/reviews/manual", json=review).raise_for_status()

    assert [run.commit_sha for run in store.recent_review_runs()] == ["abc123"]


def test_a_misspelt_field_next_to_a_server_field_is_refused(client: TestClient) -> None:
    note = client.post("/dashboard/eta-note", json={"message": "Friday"}).json()

    response = client.post("/dashboard/eta-note", json=note | {"target_dat": "2026-06-05"})

    assert response.status_code == 400
    assert "target_dat" in response.json()["detail"]


def test_a_cost_that_cannot_be_real_is_refused(client: TestClient) -> None:
    metric = {"rule_id": "R", "provider": "p", "model": "m", "status": "succeeded"}
    review_id = client.post("/reviews/manual", json=MANUAL_REVIEW).json()["review_id"]

    response = client.post(
        f"/reviews/{review_id}/llm-metrics",
        json=[metric | {"duration_ms": 1, "estimated_cost_usd": 1e308}],
    )

    assert response.status_code == 400
    assert "estimated_cost_usd" in response.json()["detail"]


@pytest.mark.parametrize("start", ["9999-12-20", "9999-12-27"])
def test_a_period_at_the_end_of_the_calendar_is_refused(client: TestClient, start: str) -> None:
    end = "9999-12-26"
    developer = make_developer_review().model_dump(mode="json")
    weekly = make_weekly().model_dump(mode="json")
    answers = [
        client.post(
            "/developer-llm-reviews/manual",
            json=developer | {"period_start": start, "period_end": end},
        ),
        client.post(
            "/weekly-llm-reviews/manual", json=weekly | {"week_start": start, "week_end": end}
        ),
    ]

    # 20 to 26 December is a real week, and too short for a developer review.
    assert [answer.status_code for answer in answers] == [400, 201 if start < end else 400]


# --- bodies ------------------------------------------------------------------------------


def test_a_manual_review_with_a_cost_is_refused(client: TestClient) -> None:
    response = client.post("/reviews/manual", json=MANUAL_REVIEW | {"estimated_cost_usd": 12.5})

    assert response.status_code == 400
    assert "estimated_cost_usd" in response.json()["detail"]


def test_a_record_sent_back_with_one_mistake_names_only_that_mistake(client: TestClient) -> None:
    note = client.post("/dashboard/eta-note", json={"message": "Friday"}).json()

    detail = client.post("/dashboard/eta-note", json=note | {"message": 1}).json()["detail"]

    assert "1 validation error" in detail


def test_a_very_deep_body_is_refused(client: TestClient) -> None:
    assert client.post("/reviews", content="[" * 200_000).status_code == 400


# --- the server stays free ---------------------------------------------------------------


def test_routes_that_open_the_database_run_in_a_thread() -> None:
    in_the_event_loop = {
        route.path
        for route in app.routes
        if isinstance(route, APIRoute)
        and inspect.iscoroutinefunction(route.endpoint)
        and "settings" in inspect.signature(route.endpoint).parameters
    }

    assert in_the_event_loop == {"/webhooks/gitlab"}  # it only queues the review


# --- the published document --------------------------------------------------------------


def resolved(document: dict[str, Any], node: Any) -> dict[str, Any]:
    """Follow a reference; a dead one raises ``KeyError``."""
    while "$ref" in node:
        reference = node["$ref"]
        node = document
        for part in reference.removeprefix("#/").split("/"):
            node = node[part]
    return dict(node)


def test_the_document_has_no_dead_reference_and_refuses_what_the_server_refuses() -> None:
    document = app.openapi()

    def references(node: Any) -> Iterator[dict[str, Any]]:
        if isinstance(node, dict):
            if "$ref" in node:
                yield node
            for value in node.values():
                yield from references(value)
        elif isinstance(node, list):
            for value in node:
                yield from references(value)

    assert all(resolved(document, node) for node in references(document))
    for path, operations in document["paths"].items():
        for operation in operations.values():
            assert ("{" in path) <= ("404" in operation["responses"]), path
            for body in operation.get("requestBody", {}).get("content", {}).values():
                schema = resolved(document, body["schema"])
                schema = resolved(document, schema.get("items", schema))
                assert schema.get("additionalProperties") is False or "properties" not in schema


def test_the_document_declares_the_login_of_every_protected_route() -> None:
    needs_login = {
        (route.path, method.lower())
        for route in app.routes
        if isinstance(route, APIRoute)
        and require_admin in {dependency.call for dependency in route.dependant.dependencies}
        for method in route.methods
    }
    declared = {
        (path, method)
        for path, operations in app.openapi()["paths"].items()
        for method, operation in operations.items()
        if operation.get("security")
    }

    assert len(needs_login) >= 17
    assert declared == needs_login


def test_a_hidden_route_does_not_break_the_document() -> None:
    hidden = DocumentedFastAPI()

    @hidden.post("/internal", include_in_schema=False)
    def internal(payload: Annotated[Any, json_body(dict[str, Any], invalid="no")]) -> None: ...

    assert hidden.openapi()["paths"] == {}


def test_the_document_is_valid_json() -> None:
    assert json.loads(json.dumps(app.openapi()))["info"]["title"]
