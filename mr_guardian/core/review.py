"""Review orchestration entry points."""

from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Final

from mr_guardian.core.engine import run_review
from mr_guardian.core.llm_calls import record_llm_call
from mr_guardian.core.ticket_keys import extract_ticket_key_from_title, ticket_key_pattern
from mr_guardian.models.policy import Policy
from mr_guardian.models.review import (
    NOT_CHECKED_PREFIX,
    UNREAD_CODE,
    EngineReviewResult,
    Finding,
    LlmReviewSummary,
)
from mr_guardian.models.review_input import ReviewInput
from mr_guardian.models.review_result import PolicyReviewResult, ReviewRequest, ReviewResult
from mr_guardian.policies import (
    PolicyLoadError,
    load_policy,
    policy_paths_from_directory,
    resolve_policy_directory,
)
from mr_guardian.providers import LocalGitProvider, ReviewInputProvider
from mr_guardian.rules import RuleRegistry, default_rule_registry
from mr_guardian.summarizer_ai import (
    LlmReviewSummaryRunner,
    LlmRuleRunner,
    ReviewSummaryInput,
)
from mr_guardian.summarizer_ai.diff_text import fit_diff, shorten_list

__all__ = ["PolicyReviewResult", "ReviewRequest", "ReviewResult", "review_merge_request"]

MAX_NAMED_FILES: Final = 10  # in one note


def review_merge_request(
    request: ReviewRequest,
    *,
    repo_path: str | Path = ".",
    provider: ReviewInputProvider | None = None,
    llm_rule_runner: LlmRuleRunner | None = None,
    llm_summary_runner: LlmReviewSummaryRunner | None = None,
    llm_summary_max_chars: int = 700,
) -> ReviewResult:
    """Run the local review pipeline for a merge request."""
    provider = provider or LocalGitProvider(repo_path)
    review_input = provider.collect(request.base).model_copy(
        update={
            "review_scope": request.review_scope,
            "title": request.title,
            "description": request.description,
        }
    )
    registry = default_rule_registry()

    with resolve_policy_directory(request.policy_directory) as policy_directory:
        policies = {
            path: load_policy(path) for path in policy_paths_from_directory(policy_directory)
        }
        if not policies:
            msg = f"No YAML policy files found in '{request.policy_directory}'."
            raise PolicyLoadError(msg)
        policy_results = [
            _review_policy(
                policy_path=policy_path,
                policy=policy,
                review_input=review_input,
                rule_registry=registry,
                llm_rule_runner=llm_rule_runner,
                repo_root=review_input.repo_root or Path(repo_path),
            )
            for policy_path, policy in policies.items()
        ]
    result = ReviewResult(
        base_ref=request.base,
        policy_directory=request.policy_directory,
        policy_results=policy_results,
        developer_id=provider.developer_id(),
        review_input=review_input,
        engine_result=_combine_engine_results(
            [policy_result.engine_result for policy_result in policy_results], review_input
        ),
        ticket_key=extract_ticket_key_from_title(
            request.title,
            ticket_key_pattern(rule for policy in policies.values() for rule in policy.rules),
        ),
    )
    if llm_summary_runner is not None:
        result = _with_llm_summary(
            result,
            llm_summary_runner=llm_summary_runner,
            max_chars=llm_summary_max_chars,
        )
    return _with_ai_blind_spot(result)


def _review_policy(
    *,
    policy_path: Path,
    policy: Policy,
    review_input: ReviewInput,
    rule_registry: RuleRegistry,
    llm_rule_runner: LlmRuleRunner | None,
    repo_root: Path,
) -> PolicyReviewResult:
    return PolicyReviewResult(
        policy_path=policy_path,
        policy_version=policy.version,
        enabled_rule_count=sum(rule.enabled for rule in policy.rules),
        disabled_rule_count=sum(not rule.enabled for rule in policy.rules),
        engine_result=run_review(
            policy=policy,
            review_input=review_input,
            rule_registry=rule_registry,
            llm_rule_runner=llm_rule_runner,
            repo_root=repo_root,
        ),
    )


def _combine_engine_results(
    results: list[EngineReviewResult], review_input: ReviewInput
) -> EngineReviewResult:
    findings = [finding for result in results for finding in result.findings]
    return EngineReviewResult.from_findings(
        findings=[*findings, *_blind_spots(review_input)],
        llm_metrics=[metric for result in results for metric in result.llm_metrics],
    )


def _blind_spots(review_input: ReviewInput) -> Iterator[Finding]:
    """Name what no rule could see, so that silence is not read as approval.

    A cause that several files share is one finding, not one for each file.
    """
    files = review_input.changed_files
    if not review_input.branch_point_found:
        yield _note(
            "BRANCH-POINT",
            "where this branch started. The checkout does not have that commit, so the review "
            "also contains what others changed. Fetch more history.",
        )
    if unread := [file.path for file in files if file.is_unread_code]:
        yield _note(
            UNREAD_CODE,
            "code that no rule could read, because it is not saved as UTF-8 text or is stored in "
            f"Git LFS: {_names(unread)}",
        )
    if review_input.not_added:
        yield _note(
            "NOT-ADDED",
            f"new code that is not added to Git yet (git add): {_names(review_input.not_added)}",
        )


def _with_ai_blind_spot(result: ReviewResult) -> ReviewResult:
    """Name the files that the AI did not read completely, if it has answered at all."""
    engine_result = result.engine_result
    answers = [metric.status for metric in engine_result.llm_metrics]
    if result.llm_summary is not None:
        answers.append(result.llm_summary.status)
    if "succeeded" not in answers:
        return result
    files = result.review_input.changed_files
    gone = {file.path for file in files if file.status == "deleted"}
    cut = [path for path in fit_diff(files).incomplete if path not in gone]
    if not cut:
        return result
    note = _note(
        "AI-PARTLY-READ",
        "the whole change by the AI, because it is too large. Not or only partly read: "
        f"{_names(cut)}",
    )
    with_note = EngineReviewResult.from_findings(
        [*engine_result.findings, note], engine_result.llm_metrics
    )
    return result.model_copy(update={"engine_result": with_note})


def _names(paths: Sequence[Path]) -> str:
    return ", ".join(shorten_list([path.as_posix() for path in paths], MAX_NAMED_FILES))


def _note(rule_id: str, what: str) -> Finding:
    return Finding(
        rule_id=rule_id,
        severity="info",
        message=NOT_CHECKED_PREFIX + what,
        source="review",
        rule_type="deterministic",
    )


def _with_llm_summary(
    result: ReviewResult,
    *,
    llm_summary_runner: LlmReviewSummaryRunner,
    max_chars: int,
) -> ReviewResult:
    engine_result = result.engine_result
    review = ReviewSummaryInput(
        base_ref=result.base_ref,
        review_input=result.review_input,
        risk=engine_result.risk,
        counts=engine_result.counts,
        findings=engine_result.findings,
        evaluations=engine_result.evaluations,
    )
    call = record_llm_call(
        llm_summary_runner,
        lambda: llm_summary_runner.summarize(review=review, max_chars=max_chars),
    )
    summary = LlmReviewSummary(
        text=call.result.summary if call.result else None,
        score=call.result.score if call.result else None,
        status=call.status,
        **dict(call.record),
    )
    return result.model_copy(update={"llm_summary": summary})
