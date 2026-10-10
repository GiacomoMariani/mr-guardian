"""Typed policy models."""

from collections import Counter
from typing import Annotated, Any, Final, Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator

Severity = Literal["blocking", "high", "warning", "info"]
RuleType = Literal["deterministic", "llm"]
EvaluationDimension = Literal["coding", "mr_structure"]
Word = Annotated[str, Field(min_length=1)]  # an empty one would match everything or nothing
# A name, often a date and time. The limit is what one column of the history can hold.
PolicyVersion = Annotated[int, Field(ge=0, le=2**63 - 1)]

SEVERITIES: Final[tuple[Severity, ...]] = get_args(Severity)  # most severe first
SEVERITY_RANK: Final[dict[Severity, int]] = {name: rank for rank, name in enumerate(SEVERITIES)}


def least_severe(*severities: Severity) -> Severity:
    """Return the mildest of the given severities."""
    return max(severities, key=SEVERITY_RANK.__getitem__)


ACTIONABLE_SEVERITIES: Final[frozenset[Severity]] = frozenset({"blocking", "high", "warning"})


class LlmInputs(BaseModel):
    """Merge request context one LLM rule receives."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    include_diff: bool = True
    include_changed_files: bool = True


class LlmOutputLimits(BaseModel):
    """Limits on what one LLM rule may report."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_findings: int = Field(default=3, ge=1)
    allow_blocking: Literal[False] = False


class LlmFileFilter(BaseModel):
    """Which changed files make an LLM rule worth asking; none means every change."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    changed_files: tuple[Word, ...] = ()


class LlmRuleParameters(BaseModel):
    """The ``parameters`` of an LLM rule. A misspelled key is an error, not a silent default."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    match: LlmFileFilter = LlmFileFilter()
    inputs: LlmInputs = LlmInputs()
    output_contract: LlmOutputLimits = LlmOutputLimits()
    rarity: str | None = None  # a note for policy authors


class PolicyRule(BaseModel):
    """Executable policy rule configuration."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    type: RuleType
    implementation: str | None = None
    evaluation: EvaluationDimension = "coding"
    enabled: bool
    severity: Severity
    source: str
    description: str
    prompt: str | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_rule_type_constraints(self) -> Self:
        """Validate constraints that depend on the rule type."""
        if self.type == "deterministic" and not self.implementation:
            msg = "Deterministic rules must include an implementation."
            raise ValueError(msg)
        if self.type == "llm":
            if self.severity == "blocking":
                msg = "LLM rules must not use blocking severity."
                raise ValueError(msg)
            if not self.prompt:
                msg = "LLM rules must include a prompt."
                raise ValueError(msg)
        return self

    @property
    def llm_parameters(self) -> LlmRuleParameters:
        """Return the typed parameters of an LLM rule; a mistake in them is a validation error."""
        return LlmRuleParameters.model_validate(self.parameters)


class Policy(BaseModel):
    """MR Guardian policy file."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: PolicyVersion
    rules: list[PolicyRule]

    @model_validator(mode="after")
    def rule_ids_are_unique(self) -> Self:
        """Reject a repeated rule ID, because findings are traced back to rules by ID."""
        counts = Counter(rule.id for rule in self.rules)
        if repeated := [rule_id for rule_id, count in counts.items() if count > 1]:
            msg = f"Rule IDs must be unique, but these are repeated: {', '.join(repeated)}."
            raise ValueError(msg)
        return self
