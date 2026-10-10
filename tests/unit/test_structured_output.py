"""The shared structured-output client: what every LLM feature gets for free."""

import sys
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, ConfigDict

from mr_guardian.summarizer_ai.structured_output import (
    LlmConfigurationError,
    LlmError,
    LlmExecutionError,
    LlmRateLimitError,
    LlmUnavailableError,
    OpenAiStructuredRunner,
    OutputContract,
    StrictJsonSchema,
    truncate_text,
)
from tests.conftest import FakeOpenAi


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    note: str | None = None


ANSWER = OutputContract(
    model=Answer, schema_name="answer", output_label="answer", request_label="LLM"
)
SLOW = httpx.ReadTimeout("slow")


def reply(status: str = "completed", *content: dict[str, str], **fields: object) -> httpx.Response:
    """Build a Responses API answer with this content and 12 tokens."""
    message = {"type": "message", "role": "assistant", "content": list(content)}
    usage = {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12}
    body = {"object": "response", "status": status, "output": [message], "usage": usage}
    return httpx.Response(200, json=body | fields)


def said(text: str) -> dict[str, str]:
    return {"type": "output_text", "text": text}


def rejected(status: int, code: str | None = None) -> httpx.Response:
    return httpx.Response(status, json={"error": {"message": "no", "code": code}})


def make_runner() -> OpenAiStructuredRunner:
    return OpenAiStructuredRunner(
        api_key="SECRET", model="gpt-test", timeout_seconds=1, max_retries=0
    )


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (
            reply(
                "incomplete",
                said('{"text": "cut of'),
                incomplete_details={"reason": "max_output_tokens"},
            ),
            r"incomplete \(reason: max_output_tokens\)",
        ),
        (reply("failed", error={"code": "server_error", "message": "boom"}), "reason: boom"),
        (reply("completed", {"type": "refusal", "refusal": "I can't."}), "refused to answer: I ca"),
        (reply("completed", said("  ")), "empty answer"),
        (reply("completed", said("{")), "Invalid answer JSON"),
        (reply("completed", said('{"text": 1}')), "Invalid answer structure"),
        (reply("completed", output=None), "not iterable"),  # an odd gateway: the SDK fails
        # How deep Python can read depends on its version and the system: either reason is fine.
        (
            reply("completed", said("[" * 100_000)),
            "while decoding a JSON array|Invalid answer JSON: Expecting value",
        ),
        (reply("failed", error={"code": "x", "message": "Bearer SECRET"}), r"Bearer \[API key\]"),
        (reply("completed", {"type": "refusal", "refusal": "No, SECRET"}), r"No, \[API key\]"),
    ],
)
def test_unusable_answers_say_why_and_keep_the_token_usage(
    fake_openai: FakeOpenAi, answer: httpx.Response, message: str
) -> None:
    fake_openai.replies(answer)
    runner = make_runner()

    with pytest.raises(LlmExecutionError, match=message) as raised:
        runner._complete(ANSWER, prompt="p")

    assert raised.value.usage is not None
    assert raised.value.usage.total_tokens == 12


@pytest.mark.parametrize(
    ("answer", "expected", "requests_for_four_calls"),
    [
        (rejected(429), LlmRateLimitError, 3),
        (rejected(400), LlmExecutionError, 4),
        (rejected(500), LlmUnavailableError, 3),
        (SLOW, LlmUnavailableError, 3),
        (httpx.ConnectError("down"), LlmUnavailableError, 3),
        (rejected(429, "insufficient_quota"), LlmConfigurationError, 1),
        (rejected(401, "invalid_api_key"), LlmConfigurationError, 1),
        (rejected(403), LlmConfigurationError, 1),
        (rejected(404, "model_not_found"), LlmConfigurationError, 1),
        (rejected(403, "model_not_found"), LlmConfigurationError, 1),
    ],
)
def test_only_errors_that_can_pass_are_sent_again(
    fake_openai: FakeOpenAi,
    answer: httpx.Response | Exception,
    expected: type[LlmError],
    requests_for_four_calls: int,
) -> None:
    fake_openai.replies(answer)
    runner = make_runner()

    with pytest.raises(expected):
        runner._complete(ANSWER, prompt="p")
    for _ in range(3):
        with pytest.raises(LlmError):
            runner._complete(ANSWER, prompt="p")

    assert len(fake_openai.requests) == requests_for_four_calls


def test_a_refusal_between_timeouts_shows_that_the_provider_still_answers(
    fake_openai: FakeOpenAi,
) -> None:
    fake_openai.replies(SLOW, SLOW, rejected(400), SLOW)
    runner = make_runner()

    for _ in range(10):
        with pytest.raises(LlmError):
            runner._complete(ANSWER, prompt="p")

    assert len(fake_openai.requests) == 6  # three timeouts in a row come after the refusal


def test_missing_sdk_is_a_configuration_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "openai", None)

    with pytest.raises(LlmConfigurationError, match=r"mr-guardian\[ai\]"):
        make_runner()._complete(ANSWER, prompt="p")


def test_one_client_serves_all_calls_and_usage_comes_with_its_answer(
    fake_openai: FakeOpenAi,
) -> None:
    def echo_length(request: dict[str, Any]) -> httpx.Response:
        usage = {"input_tokens": int(request["input"]), "output_tokens": 0, "total_tokens": 0}
        return reply("completed", said('{"text": "ok"}'), usage=usage)

    fake_openai.replies(echo_length)
    runner = make_runner()

    def call(tokens: int) -> int | None:
        usage = runner._complete(ANSWER, prompt=str(tokens)).usage
        return usage.input_tokens if usage else None

    with ThreadPoolExecutor(8) as pool:
        assert list(pool.map(call, range(200))) == list(range(200))
    assert fake_openai.clients == 1


def test_strict_schema_requires_every_field_and_carries_no_default() -> None:
    schema = Answer.model_json_schema(schema_generator=StrictJsonSchema)

    assert schema["required"] == ["text", "note"]
    assert "default" not in schema["properties"]["note"]


@pytest.mark.parametrize(
    ("text", "limit", "expected"),
    [("abcdef", 6, "abcdef"), ("abcdef", 5, "ab..."), ("abcdef", 2, "ab"), (" a ", 0, "")],
)
def test_truncate_text(text: str, limit: int, expected: str) -> None:
    assert truncate_text(text, limit) == expected
