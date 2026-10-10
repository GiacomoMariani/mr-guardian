from pathlib import Path

import pytest

from mr_guardian.config import Settings
from mr_guardian.core.llm_setup import build_llm_runners
from mr_guardian.models.policy import PolicyRule, Severity
from mr_guardian.models.review_input import ReviewInput
from mr_guardian.summarizer_ai import DisabledLlmRuleRunner
from mr_guardian.summarizer_ai.llm_rules import (
    RULE_OUTPUT,
    LlmRuleOutput,
    LlmRuleOutputFinding,
    OpenAiLlmRuleRunner,
    findings_from_llm_output,
)
from mr_guardian.summarizer_ai.structured_output import LlmExecutionError, LlmRateLimitError
from tests.conftest import FakeOpenAi


def make_llm_rule(*, severity: Severity = "info", max_findings: int = 3) -> PolicyRule:
    return PolicyRule(
        id="PYTHON-DESIGN-LLM-001",
        type="llm",
        evaluation="coding",
        enabled=True,
        severity=severity,
        source="python-policy.yml#PYTHON-DESIGN-LLM-001",
        description="Check design concerns.",
        prompt="Review the diff.",
        parameters={"output_contract": {"max_findings": max_findings}},
    )


def make_review_input() -> ReviewInput:
    return ReviewInput(base_ref="main", changed_files=[])


def make_runner(*, timeout_seconds: float = 1.0, max_retries: int = 0) -> OpenAiLlmRuleRunner:
    return OpenAiLlmRuleRunner(
        api_key="test-key",
        model="gpt-test",
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
    )


def test_converts_valid_llm_output_into_advisory_findings() -> None:
    rule = make_llm_rule(severity="warning")
    output = LlmRuleOutput(
        findings=[
            LlmRuleOutputFinding(
                message="This abstraction is not justified by the diff.",
                severity="info",
                evaluation="mr_structure",
                file_path="mr_guardian/example.py",
                line_number=12,
            )
        ]
    )

    findings = findings_from_llm_output(rule=rule, output=output)

    assert len(findings) == 1
    assert findings[0].rule_id == "PYTHON-DESIGN-LLM-001"
    assert findings[0].severity == "info"
    assert findings[0].evaluation == "mr_structure"
    assert findings[0].rule_type == "llm"
    assert findings[0].file_path == Path("mr_guardian/example.py")
    assert findings[0].line_number == 12


@pytest.mark.parametrize(
    ("in_the_policy", "from_the_model", "reported"),
    [
        ("warning", "blocking", "warning"),
        ("high", "blocking", "high"),
        ("info", "high", "info"),
        ("high", "info", "info"),
        ("warning", None, "warning"),
    ],
)
def test_a_model_can_lower_the_severity_but_never_raise_it(
    in_the_policy: Severity, from_the_model: Severity | None, reported: Severity
) -> None:
    rule = make_llm_rule(severity=in_the_policy)
    answer = LlmRuleOutputFinding(
        message="m", severity=from_the_model, file_path=None, line_number=None
    )

    [finding] = findings_from_llm_output(rule=rule, output=LlmRuleOutput(findings=[answer]))

    assert finding.severity == reported
    assert finding.evaluation == "coding"


def test_limits_llm_findings_from_output_contract() -> None:
    rule = make_llm_rule(max_findings=1)
    output = LlmRuleOutput(
        findings=[
            LlmRuleOutputFinding(
                message="first",
                severity=None,
                evaluation=None,
                file_path=None,
                line_number=None,
            ),
            LlmRuleOutputFinding(
                message="second",
                severity=None,
                evaluation=None,
                file_path=None,
                line_number=None,
            ),
        ]
    )

    findings = findings_from_llm_output(rule=rule, output=output)

    assert [finding.message for finding in findings] == ["first"]


def test_parses_valid_llm_json_output() -> None:
    output = RULE_OUTPUT.parse(
        """
        {
          "findings": [
            {
              "message": "Use a simpler function.",
              "severity": "warning",
              "evaluation": "coding",
              "file_path": "mr_guardian/example.py",
              "line_number": 4
            }
          ]
        }
        """
    )

    assert output.findings[0].message == "Use a simpler function."
    assert output.findings[0].severity == "warning"
    assert output.findings[0].evaluation == "coding"


def test_llm_output_evaluation_defaults_to_rule_evaluation_when_omitted() -> None:
    output = RULE_OUTPUT.parse(
        """
        {
          "findings": [
            {
              "message": "Use a simpler function.",
              "severity": "warning",
              "file_path": "mr_guardian/example.py",
              "line_number": 4
            }
          ]
        }
        """
    )

    findings = findings_from_llm_output(rule=make_llm_rule(), output=output)

    assert output.findings[0].evaluation is None
    assert findings[0].evaluation == "coding"


def test_rejects_invalid_llm_output_evaluation() -> None:
    with pytest.raises(ValueError, match="Invalid LLM output structure"):
        RULE_OUTPUT.parse(
            """
            {
              "findings": [
                {
                  "message": "Use a simpler function.",
                  "severity": "warning",
                  "evaluation": "review_style",
                  "file_path": "mr_guardian/example.py",
                  "line_number": 4
                }
              ]
            }
            """
        )


def test_rejects_invalid_llm_json_output() -> None:
    with pytest.raises(ValueError, match="Invalid LLM output JSON"):
        RULE_OUTPUT.parse("{")


def test_rejects_malformed_llm_json_structure() -> None:
    with pytest.raises(ValueError, match="Invalid LLM output structure"):
        RULE_OUTPUT.parse('{"findings": [{"message": 123}]}')


def test_handles_missing_api_configuration_cleanly() -> None:
    runners = build_llm_runners(Settings(llm_provider="openai", openai_api_key=""))

    assert isinstance(runners.rules, DisabledLlmRuleRunner)


def test_configures_openai_timeout_and_retries(fake_openai: FakeOpenAi) -> None:
    fake_openai.answers('{"findings": []}')
    runner = make_runner(timeout_seconds=12.5, max_retries=4)

    answer = runner.evaluate(rule=make_llm_rule(), review_input=make_review_input())

    assert answer.output == []
    assert fake_openai.client_options == {"api_key": "test-key", "timeout": 12.5, "max_retries": 4}
    (request,) = fake_openai.requests
    assert request["model"] == "gpt-test"
    assert request["store"] is False
    assert {"instructions", "input", "text"} <= request.keys()


def test_openai_runner_captures_token_usage(fake_openai: FakeOpenAi) -> None:
    fake_openai.answers('{"findings": []}', input_tokens=100, output_tokens=20)
    runner = make_runner()

    answer = runner.evaluate(rule=make_llm_rule(), review_input=make_review_input())

    assert answer.usage is not None
    assert answer.usage.input_tokens == 100
    assert answer.usage.output_tokens == 20
    assert answer.usage.total_tokens == 120


def test_openai_schema_uses_plain_string_file_paths(fake_openai: FakeOpenAi) -> None:
    fake_openai.answers('{"findings": []}')

    make_runner().evaluate(rule=make_llm_rule(), review_input=make_review_input())

    schema = fake_openai.requests[0]["text"]["format"]["schema"]
    finding_schema = schema["$defs"]["LlmRuleOutputFinding"]
    assert finding_schema["properties"]["file_path"]["anyOf"][0] == {"type": "string"}
    assert set(finding_schema["required"]) == {
        "message",
        "severity",
        "evaluation",
        "file_path",
        "line_number",
    }
    assert schema["required"] == ["findings"]


def test_openai_runner_reports_rate_limits(fake_openai: FakeOpenAi) -> None:
    fake_openai.fails(429)

    with pytest.raises(LlmRateLimitError, match="rate limit"):
        make_runner().evaluate(rule=make_llm_rule(), review_input=make_review_input())


def test_openai_runner_reports_malformed_responses(fake_openai: FakeOpenAi) -> None:
    fake_openai.answers("{")

    with pytest.raises(LlmExecutionError, match="Invalid LLM output JSON"):
        make_runner().evaluate(rule=make_llm_rule(), review_input=make_review_input())
