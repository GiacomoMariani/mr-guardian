"""Setup shared by every test: default settings, no network, and a stand-in for OpenAI."""

import json
import os
import socket
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest import mock

import httpx
import pytest

from mr_guardian.storage import ReviewHistoryStore

SETTINGS_PREFIXES = ("MR_GUARDIAN_", "GITLAB_", "GIT_")
LOCAL_HOSTS = {None, "", "localhost", "127.0.0.1", "::1"}


@pytest.fixture(autouse=True)
def default_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Ignore the developer's shell and ``.env``; keep the history database private to the test.

    Without this, a ``.env`` that turns on OpenAI or GitLab comments turns them on in tests too.
    """
    environment = {
        name: value for name, value in os.environ.items() if not name.startswith(SETTINGS_PREFIXES)
    }
    environment["MR_GUARDIAN_HISTORY_DB_PATH"] = str(tmp_path / "history.sqlite")
    environment |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "no_proxy": "*"}
    monkeypatch.setattr("mr_guardian.config.load_env_file", lambda: None)
    # Typer forces colours on GitHub Actions; the codes would split the texts that tests look for.
    monkeypatch.setattr("typer.rich_utils.FORCE_TERMINAL", False)
    monkeypatch.setattr("typer.rich_utils.MAX_WIDTH", 300)
    with mock.patch.dict(os.environ, environment, clear=True):
        yield


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail instead of contacting another computer."""
    look_up = socket.getaddrinfo

    def look_up_local(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host not in LOCAL_HOSTS:
            pytest.fail(f"This test tried to contact {host}.")
        return look_up(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", look_up_local)


type Reply = httpx.Response | Exception | Callable[[dict[str, Any]], httpx.Response]


class FakeOpenAi:
    """The real SDK on an in-process server: no network, but real arguments and answer types."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.client_options: dict[str, Any] = {}
        self.clients = 0
        self._replies: list[Reply] = [httpx.Response(500)]

    def replies(self, *replies: Reply) -> None:
        """Send these replies, or raise these transport errors, in turn; the last one repeats."""
        self._replies = list(replies)

    def answers(self, text: str, *, input_tokens: int = 0, output_tokens: int = 0) -> None:
        """Answer every request with this model text and token usage."""
        self.replies(
            httpx.Response(
                200,
                json={
                    "id": "resp_1",
                    "object": "response",
                    "status": "completed",
                    "output": [
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": text, "annotations": []}],
                        }
                    ],
                    "usage": {
                        "input_tokens": input_tokens,
                        "output_tokens": output_tokens,
                        "total_tokens": input_tokens + output_tokens,
                    },
                },
            )
        )

    def fails(self, status: int, code: str | None = None) -> None:
        """Reject every request with this HTTP status and provider error code."""
        self.replies(httpx.Response(status, json={"error": {"message": "no", "code": code}}))

    def _handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        reply = self._replies.pop(0) if len(self._replies) > 1 else self._replies[0]
        if callable(reply):
            reply = reply(body)
        if isinstance(reply, Exception):
            raise reply
        return httpx.Response(reply.status_code, content=reply.content, headers=reply.headers)


@pytest.fixture
def fake_openai(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeOpenAi]:
    """Route the SDK's HTTP calls to a fake server and record them."""
    openai = pytest.importorskip("openai")
    fake = FakeOpenAi()
    real_client = openai.OpenAI

    def connect(**options: Any) -> Any:
        fake.client_options = options
        fake.clients += 1
        return real_client(http_client=http_client, **options)

    monkeypatch.setattr(openai, "OpenAI", connect)
    with httpx.Client(transport=httpx.MockTransport(fake._handle)) as http_client:
        yield fake


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    """The database every entry point uses in this test."""
    return tmp_path / "history.sqlite"


@pytest.fixture
def store(db_path: Path) -> Iterator[ReviewHistoryStore]:
    """An open history store, closed even when the test fails."""
    with ReviewHistoryStore(db_path) as history:
        yield history


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--update-snapshots",
        action="store_true",
        help="rewrite tests/snapshots from the current output",
    )


@pytest.fixture
def snapshot(request: pytest.FixtureRequest) -> Callable[[str, str], None]:
    """Compare text with tests/snapshots/<name>."""
    directory = request.config.rootpath / "tests" / "snapshots"
    update = request.config.getoption("--update-snapshots")

    def check(name: str, actual: str) -> None:
        path = directory / name
        if update:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(actual, encoding="utf-8", newline="\n")
        assert path.is_file(), f"no snapshot {name}; create it with: pytest --update-snapshots"
        assert actual == path.read_text(encoding="utf-8")

    return check
