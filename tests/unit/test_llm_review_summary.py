from pathlib import Path

import pytest

from mr_guardian.config import Settings
from mr_guardian.core.llm_setup import build_llm_runners
from mr_guardian.models.review import Finding, FindingCounts
from mr_guardian.models.review_input import ChangedFile, DiffHunk, DiffLine, ReviewInput
from mr_guardian.summarizer_ai.review_summary import (
    SUMMARY_OUTPUT,
    LlmReviewSummaryRunner,
    OpenAiLlmReviewSummaryRunner,
    ReviewSummaryInput,
)
from mr_guardian.summarizer_ai.structured_output import LlmExecutionError, LlmRateLimitError
from tests.conftest import FakeOpenAi


def make_summary_input() -> ReviewSummaryInput:
    return ReviewSummaryInput(
        base_ref="main",
        review_input=ReviewInput(base_ref="main", title="TK-234 Add movement", changed_files=[]),
        risk="none",
        counts=FindingCounts(),
        findings=[],
        evaluations=[],
    )


def make_large_summary_input() -> ReviewSummaryInput:
    return ReviewSummaryInput(
        base_ref="main",
        review_input=ReviewInput(
            base_ref="main",
            title="TK-234 Add movement",
            changed_files=[
                ChangedFile(
                    path=Path(f"file-{index}.py"),
                    status="modified",
                    hunks=[
                        DiffHunk(
                            old_start=1,
                            old_count=1,
                            new_start=1,
                            new_count=1,
                            lines=[
                                DiffLine(
                                    kind="addition",
                                    content=f"line {line_index}",
                                    old_line_number=None,
                                    new_line_number=line_index,
                                )
                                for line_index in range(1, 4)
                            ],
                        )
                    ],
                )
                for index in range(1, 15)
            ],
        ),
        risk="warning",
        counts=FindingCounts(warning=10),
        findings=[
            Finding(
                rule_id=f"RULE-{index:03}",
                severity="warning",
                message=f"Finding {index}",
                source="policy.yml#rule",
            )
            for index in range(1, 11)
        ],
        evaluations=[],
    )


def make_runner(
    *, timeout_seconds: float = 1.0, max_retries: int = 0
) -> OpenAiLlmReviewSummaryRunner:
    return OpenAiLlmReviewSummaryRunner(
        api_key="test-key",
        model="gpt-test",
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
    )


def test_parses_valid_llm_review_summary_output() -> None:
    output = SUMMARY_OUTPUT.parse('{"summary": "Review looks ready.", "score": 92}')

    assert output.summary == "Review looks ready."
    assert output.score == 92


def test_rejects_invalid_llm_review_summary_output() -> None:
    with pytest.raises(ValueError, match="Invalid LLM summary structure"):
        SUMMARY_OUTPUT.parse('{"summary": 123}')


def test_rejects_llm_review_summary_without_score() -> None:
    with pytest.raises(ValueError, match="Invalid LLM summary structure"):
        SUMMARY_OUTPUT.parse('{"summary": "Review looks ready."}')


def test_creates_review_summary_runner_only_when_enabled_and_configured() -> None:
    def summary_runner(*, enabled: bool, api_key: str) -> LlmReviewSummaryRunner | None:
        settings = Settings(
            llm_provider="openai", llm_summary_enabled=enabled, openai_api_key=api_key
        )
        return build_llm_runners(settings).summary

    assert summary_runner(enabled=False, api_key="key") is None
    assert summary_runner(enabled=True, api_key="") is None
    assert isinstance(summary_runner(enabled=True, api_key="key"), OpenAiLlmReviewSummaryRunner)


def test_openai_review_summary_runner_captures_usage_and_truncates(fake_openai: FakeOpenAi) -> None:
    fake_openai.answers(
        '{"summary": "This summary is longer than allowed.", "score": 88}',
        input_tokens=100,
        output_tokens=20,
    )
    runner = make_runner(timeout_seconds=12.5, max_retries=4)

    answer = runner.summarize(review=make_summary_input(), max_chars=12)
    summary = answer.output

    assert summary.summary == "This summ..."
    assert summary.score == 88
    assert fake_openai.client_options == {"api_key": "test-key", "timeout": 12.5, "max_retries": 4}
    (request,) = fake_openai.requests
    assert request["model"] == "gpt-test"
    assert {"input", "text"} <= request.keys()
    assert answer.usage is not None
    assert answer.usage.input_tokens == 100
    assert answer.usage.output_tokens == 20
    assert answer.usage.total_tokens == 120


def test_openai_review_summary_prompt_includes_full_collected_context(
    fake_openai: FakeOpenAi,
) -> None:
    fake_openai.answers('{"summary": "Review note.", "score": 80}')

    make_runner().summarize(review=make_large_summary_input(), max_chars=200)

    prompt = fake_openai.requests[0]["input"]
    assert "RULE-010" in prompt
    assert "file-14.py" in prompt
    assert "+3: line 3" in prompt
    assert "omitted from prompt" not in prompt


def test_openai_review_summary_runner_reports_rate_limits(fake_openai: FakeOpenAi) -> None:
    fake_openai.fails(429)

    with pytest.raises(LlmRateLimitError, match="rate limit"):
        make_runner().summarize(review=make_summary_input(), max_chars=700)


def test_openai_review_summary_runner_reports_malformed_responses(fake_openai: FakeOpenAi) -> None:
    fake_openai.answers("{")

    with pytest.raises(LlmExecutionError, match="Invalid LLM summary JSON"):
        make_runner().summarize(review=make_summary_input(), max_chars=700)
