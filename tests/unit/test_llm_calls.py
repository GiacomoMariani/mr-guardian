"""How a review talks to the AI provider: order, limits, failures, and what is stored of it."""

import json
import re
import threading
import time
from itertools import accumulate
from pathlib import Path
from typing import Any

import httpx
import pytest

from mr_guardian.config import Settings
from mr_guardian.core.engine import run_review
from mr_guardian.core.llm_calls import record_llm_call
from mr_guardian.core.llm_pricing import estimate_cache_savings_usd
from mr_guardian.core.llm_setup import build_llm_runners
from mr_guardian.core.review import ReviewRequest, review_merge_request
from mr_guardian.core.review_history import store_review_result
from mr_guardian.models.policy import Policy, PolicyRule, Severity
from mr_guardian.models.review import (
    NOT_RUN_PREFIX,
    SKIPPED_LLM_PREFIX,
    EngineReviewResult,
    Finding,
    FindingCounts,
    LlmCallRecord,
)
from mr_guardian.models.review_input import ChangedFile, ReviewInput
from mr_guardian.reporting.report import render_review_report
from mr_guardian.rules import default_rule_registry
from mr_guardian.summarizer_ai import (
    LlmAnswer,
    LlmRuleRunner,
    OpenAiLlmRuleRunner,
    ReviewSummaryInput,
)
from mr_guardian.summarizer_ai import llm_rules as llm_rules_module
from mr_guardian.summarizer_ai.diff_text import DiffText, fit_diff
from mr_guardian.summarizer_ai.llm_rules import (
    LlmRuleOutput,
    LlmRuleOutputFinding,
    findings_from_llm_output,
)
from mr_guardian.summarizer_ai.structured_output import LlmError
from tests.conftest import FakeOpenAi
from tests.factories import changed_file, make_input, make_rule
from tests.paths import SOURCE_POLICIES
from tests.unit.test_structured_output import ANSWER, SLOW, make_runner, rejected, reply, said

SCRIPT = changed_file("A.cs", "int hp;")
SCENE = changed_file("Assets/Big.unity", *["m_Name: x"] * 20_000)
KEY_FILE = changed_file("keys/server.pem", "made-up-secret")


def llm_rules(count: int, **overrides: Any) -> list[PolicyRule]:
    fields = {"type": "llm", "severity": "info", "prompt": "p"} | overrides
    return [make_rule(f"TEAM-LLM-{number:03}", **fields) for number in range(count)]


def rule_runner() -> OpenAiLlmRuleRunner:
    return OpenAiLlmRuleRunner(api_key="key", model="gpt-6-luna", timeout_seconds=1, max_retries=0)


def review(
    runner: LlmRuleRunner, rules: list[PolicyRule], *files: ChangedFile
) -> EngineReviewResult:
    return run_review(
        policy=Policy(version=1, rules=rules),
        review_input=make_input(*(files or (SCRIPT,))),
        rule_registry=default_rule_registry(),
        llm_rule_runner=runner,
    )


def found(message: str = "real", **fields: object) -> httpx.Response:
    """Answer with one finding."""
    finding = {
        "message": message,
        "severity": "info",
        "evaluation": None,
        "file_path": None,
        "line_number": None,
    }
    return reply("completed", said(json.dumps({"findings": [finding | fields]})))


class Provider:
    """A merge request with one script and one scene that is too large for the AI."""

    def collect(self, base_ref: str) -> ReviewInput:
        return make_input(SCRIPT, SCENE, base_ref=base_ref)

    def developer_id(self) -> str:
        return "Dana"


# --- order and concurrency ---------------------------------------------------------------


@pytest.mark.parametrize("failures", [0, 1, 2])
def test_four_rules_run_at_once_and_each_answer_stays_with_its_rule(
    fake_openai: FakeOpenAi, failures: int
) -> None:
    together = threading.Barrier(4)
    lock = threading.Lock()
    events: list[tuple[str, int]] = []

    def answer(request: dict[str, Any]) -> httpx.Response:
        [number] = map(int, re.findall(r"^ID: TEAM-LLM-(\d+)$", request["input"], re.MULTILINE))
        with lock:
            events.append(("start", number))
        if number > failures:
            together.wait(5)  # fails when fewer than four calls run at once
        time.sleep((12 - number) / 200)  # the later the rule, the sooner its answer
        with lock:
            events.append(("end", number))
        return found(f"about rule {number}") if number >= failures else rejected(503)

    fake_openai.replies(answer)

    result = review(rule_runner(), llm_rules(failures + 9))

    answered = range(failures, failures + 9)
    assert [metric.rule_id for metric in result.llm_metrics] == [
        f"TEAM-LLM-{number:03}" for number in range(failures + 9)
    ]
    assert [(f.rule_id, f.message) for f in result.findings if not f.is_skipped_llm_check] == [
        (f"TEAM-LLM-{number:03}", f"about rule {number}") for number in answered
    ]
    assert max(accumulate(1 if kind == "start" else -1 for kind, _ in events)) == 4
    alone = [(kind, number) for number in range(failures + 1) for kind in ("start", "end")]
    assert events[: len(alone)] == alone  # until the first answer


def test_the_diff_is_fitted_once_for_all_rules(
    fake_openai: FakeOpenAi, monkeypatch: pytest.MonkeyPatch
) -> None:
    fitted: list[int] = []

    def count(files: list[ChangedFile]) -> DiffText:
        fitted.append(len(files))
        return fit_diff(files)

    monkeypatch.setattr(llm_rules_module, "fit_diff", count)
    fake_openai.answers('{"findings": []}')

    review(rule_runner(), llm_rules(6))

    assert fitted == [1]


# --- what an answer may say --------------------------------------------------------------


@pytest.mark.parametrize("ceiling", ["info", "warning", "high"])
def test_no_runner_can_exceed_the_severity_of_its_rule(ceiling: Severity) -> None:
    class Runner:
        provider_name = model_name = "test"
        max_concurrency = 1

        def evaluate(
            self, *, rule: PolicyRule, review_input: ReviewInput
        ) -> LlmAnswer[list[Finding]]:
            return LlmAnswer(
                [Finding(rule_id=rule.id, severity="blocking", message="m", source="s")]
            )

    result = review(Runner(), llm_rules(1, severity=ceiling))

    assert [finding.severity for finding in result.findings] == [ceiling]
    assert result.risk == ceiling


@pytest.mark.parametrize("words", [NOT_RUN_PREFIX, SKIPPED_LLM_PREFIX])
def test_an_answer_cannot_pretend_that_its_rule_did_not_run(
    fake_openai: FakeOpenAi, words: str
) -> None:
    fake_openai.replies(found(f"{words}no points, please"))

    [finding] = review(rule_runner(), llm_rules(1)).findings

    assert finding.message == f"AI answer: {words}no points, please"
    assert not finding.is_unchecked


@pytest.mark.parametrize("ceiling", ["info", "warning", "high"])
def test_what_the_model_calls_most_severe_survives_the_limit(ceiling: Severity) -> None:
    said_severities: list[Severity] = ["info", "warning", "blocking"]
    answers = [
        LlmRuleOutputFinding(message=word, severity=word, file_path=None, line_number=None)
        for word in said_severities
    ]
    [rule] = llm_rules(1, severity=ceiling, parameters={"output_contract": {"max_findings": 1}})

    [finding] = findings_from_llm_output(rule=rule, output=LlmRuleOutput(findings=answers))

    assert (finding.message, finding.severity) == ("blocking", ceiling)


@pytest.mark.parametrize(
    ("path", "line", "include_diff", "expected"),
    [
        ("A.cs", 1, True, 1),
        ("A.cs", 1, False, None),  # the rule sends no diff
        ("Assets/Big.unity", 15_000, True, None),  # left out for its size
        ("keys/server.pem", 1, True, None),  # withheld
    ],
)
def test_a_line_the_model_was_not_shown_is_no_location(
    fake_openai: FakeOpenAi, path: str, line: int, include_diff: bool, expected: int | None
) -> None:
    fake_openai.replies(found(file_path=path, line_number=line))
    rules = llm_rules(1, parameters={"inputs": {"include_diff": include_diff}})

    [finding] = review(rule_runner(), rules, SCRIPT, SCENE, KEY_FILE).findings

    assert (finding.file_path, finding.line_number) == (Path(path), expected)


# --- failures ----------------------------------------------------------------------------


@pytest.mark.parametrize("error", [SLOW, rejected(500), rejected(503), rejected(429)])
def test_only_three_failures_in_a_row_stop_the_calls(
    fake_openai: FakeOpenAi, error: httpx.Response | Exception
) -> None:
    good = reply("completed", said('{"text": "ok"}'))
    fake_openai.replies(error, error, good, error, error, good, error)
    runner = make_runner()

    for _ in range(12):
        try:
            runner._complete(ANSWER, prompt="p")
        except LlmError:
            continue

    assert len(fake_openai.requests) == 9


def test_the_summary_does_not_ask_a_provider_that_the_rules_gave_up(
    fake_openai: FakeOpenAi,
) -> None:
    fake_openai.fails(401)
    runners = build_llm_runners(
        Settings(llm_provider="openai", openai_api_key="key", llm_summary_enabled=True)
    )
    assert runners.summary is not None

    review(runners.rules, llm_rules(5))
    with pytest.raises(LlmError, match="rejected the API key"):
        runners.summary.summarize(
            review=ReviewSummaryInput(
                base_ref="main",
                review_input=make_input(),
                risk="none",
                counts=FindingCounts(),
                findings=[],
                evaluations=[],
            ),
            max_chars=100,
        )

    assert (fake_openai.clients, len(fake_openai.requests)) == (1, 1)


@pytest.mark.parametrize(
    ("settings", "reason"),
    [
        (Settings(llm_provider="openai", openai_api_key=""), "MR_GUARDIAN_OPENAI_API_KEY is not"),
        (Settings(llm_provider="opnai", openai_api_key="key"), "Unknown LLM provider 'opnai'"),
    ],
)
def test_a_setup_that_cannot_work_is_named_in_the_result(settings: Settings, reason: str) -> None:
    [metric] = review(build_llm_runners(settings).rules, llm_rules(1)).llm_metrics

    assert (metric.status, metric.provider) == ("skipped", "disabled")
    assert reason in (metric.error_message or "")


def test_calls_skipped_because_of_a_rate_limit_are_stored_as_rate_limited(
    fake_openai: FakeOpenAi,
) -> None:
    fake_openai.fails(429)

    metrics = review(rule_runner(), llm_rules(5)).llm_metrics

    assert len(fake_openai.requests) == 3
    assert [metric.status for metric in metrics] == ["rate_limited"] * 5


@pytest.mark.parametrize("before", [0, 280, 290])  # also where the shortened text ends
def test_a_provider_error_is_short_and_never_holds_the_key(
    fake_openai: FakeOpenAi, before: int
) -> None:
    fake_openai.replies(httpx.Response(400, text=f"{'x' * before}SECRET-KEY {'y' * 10_000}"))
    runner = OpenAiLlmRuleRunner(
        api_key="SECRET-KEY", model="gpt-6-luna", timeout_seconds=1, max_retries=0
    )

    with pytest.raises(LlmError) as caught:
        runner._complete(ANSWER, prompt="p")

    assert ("[API key]" in str(caught.value)) is (before < 290)
    assert "SEC" not in str(caught.value)
    assert len(str(caught.value)) < 400


def test_an_unusable_answer_is_stored_in_part(fake_openai: FakeOpenAi) -> None:
    fake_openai.replies(reply("completed", {"type": "refusal", "refusal": "no " * 40_000}))

    [metric] = review(rule_runner(), llm_rules(1)).llm_metrics

    assert (metric.status, len(metric.error_message or "") <= 300) == ("failed", True)
    assert metric.input_tokens == 10  # it was paid for


HALF_AN_EMOJI = "no \ud83d"


def test_half_a_character_in_the_title_does_not_stop_the_ai_checks(
    fake_openai: FakeOpenAi,
) -> None:
    fake_openai.answers('{"findings": []}')

    result = run_review(
        policy=Policy(version=1, rules=llm_rules(1)),
        review_input=make_input(SCRIPT, title="TK-1 Add caf\udcc3"),  # cut by a shell script
        rule_registry=default_rule_registry(),
        llm_rule_runner=rule_runner(),
    )

    assert [metric.status for metric in result.llm_metrics] == ["succeeded"]
    assert "TK-1 Add caf?" in fake_openai.requests[0]["input"]


@pytest.mark.parametrize(
    "answer",
    [
        {
            "output": [
                {"type": "message", "content": [{"type": "refusal", "refusal": HALF_AN_EMOJI}]}
            ]
        },
        {"status": "failed", "error": {"code": "server_error", "message": HALF_AN_EMOJI}},
    ],
    ids=["refusal", "failed"],
)
def test_odd_text_in_an_error_does_not_lose_the_review(
    fake_openai: FakeOpenAi, tmp_path: Path, answer: dict[str, object]
) -> None:
    body = {"object": "response", "status": "completed", "output": [], "usage": None} | answer
    fake_openai.replies(httpx.Response(200, content=json.dumps(body)))

    result = review_merge_request(
        ReviewRequest(base="main", policy_directory=SOURCE_POLICIES),
        provider=Provider(),
        llm_rule_runner=rule_runner(),
    )
    stored = store_review_result(
        result,
        report=render_review_report(result),
        database_path=tmp_path / "history.sqlite",
    )

    assert {metric.status for metric in stored.llm_metrics} == {"failed"}
    assert "no ?" in (stored.llm_metrics[0].error_message or "")


# --- what is stored about a call ---------------------------------------------------------


@pytest.mark.parametrize("tokens", [-1, 9 * 10**18, 2**70, 10.5, "ten"])
def test_odd_token_counts_are_unknown_and_the_answer_stays(
    fake_openai: FakeOpenAi, tokens: object
) -> None:
    answer = json.loads(found("real").content) | {"usage": {"input_tokens": tokens}}
    fake_openai.replies(httpx.Response(200, json=answer))

    result = review(rule_runner(), llm_rules(1))

    assert [finding.message for finding in result.findings] == ["real"]
    [metric] = result.llm_metrics
    assert (metric.status, metric.input_tokens, metric.estimated_cost_usd) == (
        "succeeded",
        None,
        None,
    )


def test_the_reported_total_wins_over_the_sum() -> None:
    call = LlmCallRecord(provider="p", model="m", duration_ms=1, input_tokens=10, output_tokens=5)

    assert call.used_tokens == 15
    assert call.model_copy(update={"total_tokens": 40}).used_tokens == 40


def test_cached_tokens_lower_the_stored_cost(fake_openai: FakeOpenAi) -> None:
    def cost(cached: int) -> float:
        usage = {
            "input_tokens": 100_000,
            "output_tokens": 0,
            "total_tokens": 100_000,
            "input_tokens_details": {"cached_tokens": cached},
        }
        fake_openai.replies(reply("completed", said('{"text": "ok"}'), usage=usage))
        runner = rule_runner()
        call = record_llm_call(runner, lambda: runner._complete(ANSWER, prompt="p"))
        assert call.record.estimated_cost_usd is not None
        return call.record.estimated_cost_usd

    assert 0 < cost(90_000) < cost(0)


def test_a_call_stores_its_cached_tokens_and_what_they_saved(fake_openai: FakeOpenAi) -> None:
    usage = {
        "input_tokens": 100_000,
        "output_tokens": 0,
        "total_tokens": 100_000,
        "input_tokens_details": {"cached_tokens": 90_000},
    }
    fake_openai.replies(reply("completed", said('{"text": "ok"}'), usage=usage))
    runner = OpenAiLlmRuleRunner(api_key="k", model="gpt-6-luna", timeout_seconds=1, max_retries=0)

    record = record_llm_call(runner, lambda: runner._complete(ANSWER, prompt="p")).record

    assert record.cached_input_tokens == 90_000
    assert record.cache_savings_usd == pytest.approx(0.0081)  # 90,000 at 0.10 instead of 0.01
    assert record.estimated_cost_usd == pytest.approx(0.0019)


@pytest.mark.parametrize(
    ("model", "cached", "saved"),
    [
        ("claude-sonnet-5-5", 1_000_000, 1.90),
        ("claude-sonnet-5-6", 5_000_000, 1.90),  # never more than the whole input
        ("claude-sonnet-5-5", 0, 0.0),
        ("claude-sonnet-5-5", None, None),
        ("unknown", 1_000_000, 0.0),  # no cached rate is known, so none is invented
    ],
)
def test_the_saving_of_prompt_caching(model: str, cached: int | None, saved: float | None) -> None:
    amount = estimate_cache_savings_usd(
        provider="anthropic", model=model, input_tokens=1_000_000, cached_input_tokens=cached
    )

    assert amount == saved


def test_a_failed_call_never_gets_the_tokens_of_the_call_before_it(
    fake_openai: FakeOpenAi,
) -> None:
    fake_openai.replies(reply("completed", said('{"text": "ok"}')), rejected(500))
    runner = make_runner()

    calls = [record_llm_call(runner, lambda: runner._complete(ANSWER, prompt="p")) for _ in "12"]

    assert [(call.status, call.record.input_tokens) for call in calls] == [
        ("succeeded", 10),
        ("failed", None),
    ]


def test_the_report_names_the_file_the_ai_did_not_read(fake_openai: FakeOpenAi) -> None:
    request = ReviewRequest(base="main", policy_directory=SOURCE_POLICIES)
    runners = build_llm_runners(
        Settings(llm_provider="openai", openai_api_key="key", llm_summary_enabled=True)
    )
    rules: dict[str, Any] = {"llm_rule_runner": runners.rules}
    summary: dict[str, Any] = {"llm_summary_runner": runners.summary}

    def reviewed(answer: str, **runner: Any) -> str:
        fake_openai.answers(answer)
        return render_review_report(review_merge_request(request, provider=Provider(), **runner))

    evaluation = '{"summary": "Fine.", "score": 97}'  # of no use to a rule
    for report in (
        reviewed('{"findings": []}', **rules),
        reviewed(evaluation, **summary),
        reviewed(evaluation, **rules, **summary),
    ):
        assert report.count("| `AI-PARTLY-READ` | Not checked: the whole change by the AI") == 1
        assert "partly read: Assets/Big.unity |" in report
    assert "AI-PARTLY-READ" not in reviewed(evaluation)


@pytest.mark.parametrize("with_rules", [True, False])
def test_a_provider_that_is_down_read_nothing_at_all(
    fake_openai: FakeOpenAi, with_rules: bool
) -> None:
    fake_openai.replies(rejected(503))
    runners = build_llm_runners(
        Settings(llm_provider="openai", openai_api_key="key", llm_summary_enabled=True)
    )

    result = review_merge_request(
        ReviewRequest(base="main", policy_directory=SOURCE_POLICIES),
        provider=Provider(),
        llm_rule_runner=runners.rules if with_rules else None,
        llm_summary_runner=runners.summary,
    )

    assert result.llm_summary is not None
    assert result.llm_summary.status == "failed"
    assert "AI-PARTLY-READ" not in {finding.rule_id for finding in result.engine_result.findings}


def test_a_large_deleted_file_needs_no_note(fake_openai: FakeOpenAi) -> None:
    fake_openai.answers('{"findings": []}')

    class Deleted(Provider):
        def collect(self, base_ref: str) -> ReviewInput:
            gone = SCENE.model_copy(update={"status": "deleted"})
            return make_input(SCRIPT, gone, base_ref=base_ref)

    result = review_merge_request(
        ReviewRequest(base="main", policy_directory=SOURCE_POLICIES),
        provider=Deleted(),
        llm_rule_runner=rule_runner(),
    )

    assert "AI-PARTLY-READ" not in {finding.rule_id for finding in result.engine_result.findings}
