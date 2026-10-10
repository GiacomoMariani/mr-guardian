"""Rules that hold for every route, read from the application itself."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.api import _review_commenter, app
from mr_guardian.config import Settings
from mr_guardian.storage import ReviewHistoryStore
from tests.factories import make_developer_review, make_run, make_weekly

TOKEN = "test-token"
SIGNED_BY_GITLAB = {"/webhooks/gitlab"}
WRITE_ROUTES = [
    (method, route.path)
    for route in app.routes
    if isinstance(route, APIRoute) and route.path not in SIGNED_BY_GITLAB
    for method in sorted(route.methods - {"GET", "HEAD"})
]


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("MR_GUARDIAN_ADMIN_TOKEN", TOKEN)
    with TestClient(app, headers={"x-mr-guardian-admin-token": TOKEN}) as test_client:
        yield test_client


@pytest.mark.parametrize(("method", "path"), WRITE_ROUTES)
def test_every_write_route_needs_the_admin_token(
    client: TestClient, db_path: Path, method: str, path: str
) -> None:
    url = path.replace("{review_id}", "1")

    response = client.request(method, url, headers={"x-mr-guardian-admin-token": "wrong"}, json={})

    assert response.status_code == 401
    assert not db_path.exists()


def test_import_stores_the_run(client: TestClient, store: ReviewHistoryStore) -> None:
    run = make_run(ticket_key="TK-9", warning_count=2, risk="warning", review_score=90)

    response = client.post("/reviews/import", json=run.model_dump(mode="json"))

    assert response.status_code == 201
    body = response.json()
    assert body == {
        "status": "imported",
        "review_id": body["review_id"],
        "ticket_key": "TK-9",
        "risk": "warning",
        "score": 90,
        "is_final": False,
    }
    stored = store.review_run(body["review_id"])
    assert stored is not None
    assert stored.model_dump(exclude={"review_id", "estimated_cost_usd"}) == run.model_dump()


@pytest.mark.parametrize("unset", ["0001-01-01T00:00:00", "0001-01-01T00:00:00+01:00"])
def test_a_date_nobody_set_is_stored(
    client: TestClient, store: ReviewHistoryStore, unset: str
) -> None:
    run = make_run().model_dump(mode="json") | {"timestamp": unset}

    response = client.post("/reviews/import", json=run)

    assert response.status_code == 201
    stored = store.review_run(response.json()["review_id"])
    assert stored is not None
    assert stored.timestamp == datetime(1, 1, 1, tzinfo=UTC)


def test_a_record_can_be_sent_back_as_it_was_read(
    client: TestClient, store: ReviewHistoryStore
) -> None:
    review = store.store_review_run(make_run()).model_dump(mode="json")
    note = client.post("/dashboard/eta-note", json={"message": "Friday"}).json()
    week = store.store_weekly_llm_review(make_weekly()).model_dump(mode="json")
    developer = store.store_developer_llm_review(make_developer_review()).model_dump(mode="json")

    assert client.post("/reviews", json=review).status_code == 201
    assert client.post("/dashboard/eta-note", json=note).status_code == 200
    assert client.post("/weekly-llm-reviews/manual", json=week).status_code == 201
    assert client.post("/developer-llm-reviews/manual", json=developer).status_code == 201
    bundle = {"reviews": [review], "weekly": [week], "developer_reviews": [developer]}
    assert client.post("/admin/sync", json=bundle | {"eta": [note]}).status_code == 200


def test_a_misspelt_field_is_refused(client: TestClient) -> None:
    review = make_run().model_dump(mode="json") | {"llm_sumary": None}

    response = client.post("/reviews", json=review)

    assert response.status_code == 400
    assert "llm_sumary" in response.json()["detail"]


def test_half_an_emoji_is_refused(client: TestClient, db_path: Path) -> None:
    cut_in_the_middle = make_run().model_dump(mode="json") | {"generated_review_report": "\ud83d"}

    response = client.post("/reviews", content=json.dumps(cut_in_the_middle))

    assert response.status_code == 400
    assert "half of an emoji" in response.json()["detail"]
    assert not db_path.exists()


def test_developer_reviews_can_be_filtered(client: TestClient) -> None:
    for name in ("Dana", "Lee"):
        body = make_developer_review(developer_id=name).model_dump(mode="json")
        assert client.post("/developer-llm-reviews/manual", json=body).status_code == 201

    everyone = client.get("/developer-llm-reviews").json()
    only_dana = client.get("/developer-llm-reviews", params={"developer": "Dana"}).json()

    assert {row["developer_id"] for row in everyone} == {"Dana", "Lee"}
    assert [row["developer_id"] for row in only_dana] == ["Dana"]
    one = client.get(f"/developer-llm-reviews/{only_dana[0]['developer_review_id']}")
    assert one.json() == only_dana[0]
    assert client.get("/developer-llm-reviews/999").status_code == 404


@pytest.mark.parametrize(("switch", "enabled"), [("true", True), ("false", False)])
def test_comments_are_posted_only_when_switched_on(
    monkeypatch: pytest.MonkeyPatch, switch: str, enabled: bool
) -> None:
    monkeypatch.setenv("GITLAB_POST_REVIEW_COMMENTS", switch)
    monkeypatch.setenv("GITLAB_TOKEN", "gl-token")

    commenter = _review_commenter(Settings())

    assert (commenter is not None) is enabled
    assert commenter is None or commenter.token == "gl-token"
