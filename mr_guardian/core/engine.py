"""Shared review engine: runs every rule of a policy, deterministic and AI."""

import logging
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import NamedTuple

from pydantic import ValidationError

from mr_guardian.core.llm_calls import record_llm_call
from mr_guardian.models.policy import Policy, PolicyRule, least_severe
from mr_guardian.models.review import (
    NOT_CHECKED_PREFIX,
    NOT_RUN_PREFIX,
    SKIPPED_LLM_PREFIX,
    EngineReviewResult,
    Finding,
    LlmRuleMetric,
)
from mr_guardian.models.review_input import ReviewInput
from mr_guardian.models.validation import describe_error
from mr_guardian.rules.base import RuleEvaluationContext, Violation
from mr_guardian.rules.registry import RuleRegistry
from mr_guardian.summarizer_ai import DisabledLlmRuleRunner, LlmRuleRunner
from mr_guardian.summarizer_ai.structured_output import MAX_FAILURES_IN_A_ROW

logger = logging.getLogger(__name__)


class LlmRuleOutcome(NamedTuple):
    """What one LLM rule reported, and how its call went."""

    findings: list[Finding]
    metric: LlmRuleMetric


def run_review(
    *,
    policy: Policy,
    review_input: ReviewInput,
    rule_registry: RuleRegistry,
    llm_rule_runner: LlmRuleRunner | None = None,
    repo_root: Path | None = None,
) -> EngineReviewResult:
    """Run the enabled policy rules: the deterministic ones first, then the AI."""
    context = RuleEvaluationContext(review_input=review_input, repo_root=repo_root)
    findings: list[Finding] = []
    questions: list[PolicyRule] = []
    for rule in policy.rules:
        if not rule.enabled:
            continue
        with _problems_as_findings(rule, findings):
            if rule.type == "deterministic":
                findings += _evaluate_deterministic_rule(rule, context, rule_registry)
            elif _is_relevant(rule, context):
                questions.append(rule)

    outcomes = _evaluate_llm_rules(
        questions,
        review_input=review_input,
        llm_runner=llm_rule_runner or DisabledLlmRuleRunner(),
    )
    findings += [finding for outcome in outcomes for finding in outcome.findings]
    return EngineReviewResult.from_findings(findings, [outcome.metric for outcome in outcomes])


@contextmanager
def _problems_as_findings(rule: PolicyRule, findings: list[Finding]) -> Iterator[None]:
    """Turn what keeps a rule from running into a visible finding, so the other rules go on."""
    try:
        yield
    except ValidationError as exc:  # a mistake in the policy, not a bug: no traceback
        reason = _parameter_errors(exc)
        logger.warning("Rule %s could not run: %s", rule.id, reason)
        findings.append(_not_run(rule, reason))
    except Exception as exc:
        logger.exception("Rule %s failed", rule.id)
        findings.append(_not_run(rule, f"{type(exc).__name__}: {exc}"))


def _evaluate_deterministic_rule(
    policy_rule: PolicyRule,
    context: RuleEvaluationContext,
    rule_registry: RuleRegistry,
) -> list[Finding]:
    rule = rule_registry.get(policy_rule.implementation)
    if rule is None:
        logger.warning("No implementation %r for %s", policy_rule.implementation, policy_rule.id)
        return [_not_run(policy_rule, f"unknown implementation '{policy_rule.implementation}'")]
    return [_finding(policy_rule, found) for found in rule.evaluate(context, policy_rule)]


def _finding(rule: PolicyRule, violation: Violation) -> Finding:
    is_note, message = violation.is_note, violation.message
    return Finding.for_rule(
        rule,
        f"{NOT_CHECKED_PREFIX}{message}" if is_note else message,
        severity="info" if is_note else None,
        file_path=violation.file_path,
        line_number=violation.line_number,
    )


def _not_run(rule: PolicyRule, reason: str) -> Finding:
    return Finding.for_rule(rule, f"{NOT_RUN_PREFIX}{reason}.")


def _parameter_errors(exc: ValidationError) -> str:
    return "; ".join(describe_error(error, ("parameters", *error["loc"])) for error in exc.errors())


def _is_relevant(rule: PolicyRule, context: RuleEvaluationContext) -> bool:
    """Tell whether the merge request changes a file the LLM rule asks about."""
    patterns = rule.llm_parameters.match.changed_files
    return not patterns or any(
        context.matches(changed_file.path, patterns)
        for changed_file in context.review_input.changed_files
    )


def _evaluate_llm_rules(
    rules: Sequence[PolicyRule],
    *,
    review_input: ReviewInput,
    llm_runner: LlmRuleRunner,
) -> list[LlmRuleOutcome]:
    """Evaluate LLM rules, several at a time when the runner allows it."""
    if isinstance(llm_runner, DisabledLlmRuleRunner):
        return [_skip_llm_rule(rule, llm_runner) for rule in rules]

    evaluate = partial(_evaluate_llm_rule, review_input=review_input, llm_runner=llm_runner)
    # Calls run alone until one is answered: it fills the provider's prompt cache, and the SDK
    # builds its response models then, which is not safe to do from several threads at once.
    outcomes: list[LlmRuleOutcome] = []
    for rule in rules[:MAX_FAILURES_IN_A_ROW]:
        outcomes.append(evaluate(rule))
        if outcomes[-1].metric.status == "succeeded":
            break
    with ThreadPoolExecutor(llm_runner.max_concurrency, thread_name_prefix="llm-rule") as pool:
        outcomes.extend(pool.map(evaluate, rules[len(outcomes) :]))
    return outcomes


def _evaluate_llm_rule(
    rule: PolicyRule,
    *,
    review_input: ReviewInput,
    llm_runner: LlmRuleRunner,
) -> LlmRuleOutcome:
    call = record_llm_call(
        llm_runner,
        lambda: llm_runner.evaluate(rule=rule, review_input=review_input),
    )
    metric = LlmRuleMetric(rule_id=rule.id, status=call.status, **dict(call.record))
    if call.result is None:
        message = f"{SKIPPED_LLM_PREFIX}{call.record.error_message}"
        return LlmRuleOutcome([Finding.for_rule(rule, message, severity="info")], metric)
    return LlmRuleOutcome([_advisory(finding, rule) for finding in call.result], metric)


def _advisory(finding: Finding, rule: PolicyRule) -> Finding:
    """Tie an LLM finding to its rule, which also sets the highest severity it may have."""
    message = finding.message
    if message.startswith((NOT_RUN_PREFIX, SKIPPED_LLM_PREFIX)):
        message = f"AI answer: {message}"  # only the engine may say that: it takes no points
    return finding.model_copy(
        update={
            "rule_id": rule.id,
            "message": message,
            "severity": least_severe(finding.severity, rule.severity),
            "source": rule.source,
            "rule_type": rule.type,
        }
    )


def _skip_llm_rule(rule: PolicyRule, runner: DisabledLlmRuleRunner) -> LlmRuleOutcome:
    """Record that a rule did not run, and why when it was supposed to."""
    metric = LlmRuleMetric(
        rule_id=rule.id,
        provider=runner.provider_name,
        model=runner.model_name,
        status="skipped",
        duration_ms=0,
        error_message=runner.reason,
    )
    return LlmRuleOutcome([], metric)
