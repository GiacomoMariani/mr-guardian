"""Typed review result models."""

from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Annotated, Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field

from mr_guardian.models.policy import EvaluationDimension, PolicyRule, RuleType, Severity

RiskLevel = Literal["none", "info", "warning", "high", "blocking"]
LlmRuleStatus = Literal["succeeded", "skipped", "failed", "rate_limited"]
LlmSummaryStatus = Literal["succeeded", "failed", "rate_limited"]
EVALUATION_ORDER: tuple[EvaluationDimension, ...] = ("coding", "mr_structure")

# One limit for every stored count and cost: far above the real ones, and low enough that SQLite
# can add them up. It would keep an infinite cost, and it cannot hold more than 64 bits.
MAX_NUMBER: Final = 10**12
Count = Annotated[int, Field(ge=0, le=MAX_NUMBER)]
Cost = Annotated[float, Field(ge=0, le=MAX_NUMBER, allow_inf_nan=False)]

# Messages that reports read back. Writers and readers share these, and old rows still parse.
MISSING_SECTIONS_PREFIX: Final = "MR metadata is missing required section(s): "
SKIPPED_LLM_PREFIX: Final = "LLM rule skipped: "
NOT_CHECKED_PREFIX: Final = "Not checked: "
NOT_RUN_PREFIX: Final = "Rule could not run: "
UNREAD_CODE: Final = "UNREAD-CODE"  # the ID of a note about code that no rule could read


class Finding(BaseModel):
    """A review finding."""

    model_config = ConfigDict(frozen=True)

    rule_id: str
    severity: Severity
    message: str
    source: str
    evaluation: EvaluationDimension = "coding"
    rule_type: RuleType | None = None
    file_path: Path | None = None
    line_number: Count | None = None

    @classmethod
    def for_rule(
        cls,
        rule: PolicyRule,
        message: str,
        *,
        severity: Severity | None = None,
        evaluation: EvaluationDimension | None = None,
        file_path: Path | None = None,
        line_number: int | None = None,
    ) -> Self:
        """Create a finding of a policy rule, as severe as the rule unless told otherwise."""
        return cls(
            rule_id=rule.id,
            severity=severity or rule.severity,
            message=message,
            source=rule.source,
            evaluation=evaluation or rule.evaluation,
            rule_type=rule.type,
            file_path=file_path,
            line_number=line_number,
        )

    @property
    def location(self) -> str:
        """Return ``path:line``, ``path``, or an empty string."""
        if self.file_path is None:
            return ""
        path = self.file_path.as_posix()
        return path if self.line_number is None else f"{path}:{self.line_number}"

    @property
    def is_note(self) -> bool:
        """Whether this says that something could not be checked, which is never a violation."""
        # A blocker whose message begins with a file called "Not checked: ..." is no note.
        return (
            self.rule_type != "llm"
            and self.severity == "info"
            and self.message.startswith(NOT_CHECKED_PREFIX)
        )

    @property
    def is_unread_code(self) -> bool:
        """Whether this names code that no rule could read, so that a person has to."""
        return self.is_note and self.rule_id == UNREAD_CODE

    @property
    def is_skipped_llm_check(self) -> bool:
        """Whether this only records that an LLM rule could not run."""
        return (
            self.rule_type == "llm"
            and self.severity == "info"
            and self.message.startswith(SKIPPED_LLM_PREFIX)
        )

    @property
    def is_unchecked(self) -> bool:
        """Whether this reports a check that did not happen, not a problem in the change."""
        not_run = self.message.startswith(NOT_RUN_PREFIX)
        return not_run or self.is_note or self.is_skipped_llm_check

    @property
    def missing_sections(self) -> tuple[str, ...]:
        """Return the MR description sections this finding says are missing."""
        if self.rule_type == "llm" or not self.message.startswith(MISSING_SECTIONS_PREFIX):
            return ()
        names = self.message.removeprefix(MISSING_SECTIONS_PREFIX)
        return tuple(name.strip() for name in names.strip().rstrip(".").split(",") if name.strip())


class FindingCounts(BaseModel):
    """Counts of findings by severity."""

    model_config = ConfigDict(frozen=True)

    blocking: Count = 0
    high: Count = 0
    warning: Count = 0
    info: Count = 0

    @classmethod
    def from_findings(cls, findings: Iterable[Finding]) -> Self:
        """Count findings by severity."""
        return cls(**Counter[str](finding.severity for finding in findings))

    @property
    def risk(self) -> RiskLevel:
        """Return the most severe level that has at least one finding."""
        if self.blocking:
            return "blocking"
        if self.high:
            return "high"
        if self.warning:
            return "warning"
        return "info" if self.info else "none"


class LlmCallRecord(BaseModel):
    """What every stored LLM call has in common: who answered, how long it took, what it cost."""

    model_config = ConfigDict(frozen=True)

    provider: str
    model: str
    duration_ms: Count
    input_tokens: Count | None = None
    output_tokens: Count | None = None
    total_tokens: Count | None = None
    cached_input_tokens: Count | None = None  # part of input_tokens
    estimated_cost_usd: Cost | None = None
    cache_savings_usd: Cost | None = None  # already taken off the cost
    error_message: str | None = None

    @property
    def used_tokens(self) -> int:
        """Return the reported total, or input plus output when only those were reported."""
        return self.total_tokens or (self.input_tokens or 0) + (self.output_tokens or 0)


class LlmRuleMetric(LlmCallRecord):
    """Runtime and token metrics for one LLM rule execution."""

    rule_id: str
    status: LlmRuleStatus

    @property
    def was_attempted(self) -> bool:
        """Whether a provider was configured, so the rule had a chance to run."""
        return self.provider != "disabled"


class LlmReviewSummary(LlmCallRecord):
    """Optional LLM-generated summary for a completed review result."""

    status: LlmSummaryStatus
    text: str | None = None
    score: int | None = Field(default=None, ge=0, le=100)


class LlmDeveloperProfile(LlmCallRecord):
    """Optional LLM-generated developer profile snapshot for one review run."""

    status: LlmSummaryStatus
    lookback_days: Count
    text: str | None = None


class ReviewEvaluation(BaseModel):
    """MR-level summary for one evaluation dimension."""

    model_config = ConfigDict(frozen=True)

    evaluation: EvaluationDimension
    risk: RiskLevel
    counts: FindingCounts
    triggered_rule_ids: list[str] = Field(default_factory=list)


class EngineReviewResult(BaseModel):
    """Result returned by the shared review engine."""

    model_config = ConfigDict(frozen=True)

    risk: RiskLevel
    findings: list[Finding]
    counts: FindingCounts
    llm_metrics: list[LlmRuleMetric] = []
    evaluations: list[ReviewEvaluation] = Field(default_factory=list)

    @classmethod
    def from_findings(cls, findings: list[Finding], llm_metrics: list[LlmRuleMetric]) -> Self:
        """Derive the risk, the counts and the evaluations from the findings."""
        counts = FindingCounts.from_findings(findings)
        return cls(
            risk=counts.risk,
            findings=findings,
            counts=counts,
            llm_metrics=llm_metrics,
            evaluations=summarize_review_evaluations(findings),
        )


def summarize_review_evaluations(findings: list[Finding]) -> list[ReviewEvaluation]:
    """Summarize findings into the supported MR evaluation dimensions."""
    return [
        _review_evaluation(evaluation=evaluation, findings=findings)
        for evaluation in EVALUATION_ORDER
    ]


def _review_evaluation(
    *,
    evaluation: EvaluationDimension,
    findings: list[Finding],
) -> ReviewEvaluation:
    evaluation_findings = [finding for finding in findings if finding.evaluation == evaluation]
    counts = FindingCounts.from_findings(evaluation_findings)
    return ReviewEvaluation(
        evaluation=evaluation,
        risk=counts.risk,
        counts=counts,
        triggered_rule_ids=list(dict.fromkeys(item.rule_id for item in evaluation_findings)),
    )
