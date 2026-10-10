"""Typed request and result of one merge request review."""

from pathlib import Path

from pydantic import BaseModel, ConfigDict

from mr_guardian.models.policy import SEVERITY_RANK, Severity
from mr_guardian.models.review import EngineReviewResult, LlmReviewSummary, RiskLevel
from mr_guardian.models.review_input import ReviewInput


class ReviewRequest(BaseModel):
    """Inputs needed to run a merge request review."""

    model_config = ConfigDict(frozen=True)

    base: str
    policy_directory: Path = Path("sources/yaml")
    review_scope: str = "local-all-policies"
    title: str = ""
    description: str = ""


class PolicyReviewResult(BaseModel):
    """Review result for one policy file."""

    model_config = ConfigDict(frozen=True)

    policy_path: Path
    policy_version: int
    enabled_rule_count: int
    disabled_rule_count: int
    engine_result: EngineReviewResult


class ReviewResult(BaseModel):
    """Result of a merge request review."""

    model_config = ConfigDict(frozen=True)

    base_ref: str
    policy_directory: Path
    policy_results: list[PolicyReviewResult]
    developer_id: str = "unknown"
    review_input: ReviewInput
    engine_result: EngineReviewResult
    llm_summary: LlmReviewSummary | None = None
    ticket_key: str | None = None
    commit_sha: str | None = None

    @property
    def risk(self) -> RiskLevel:
        """Return the calculated review risk."""
        return self.engine_result.risk

    def fails_at(self, severity: Severity) -> bool:
        """Whether a deterministic rule this severe found something or could not run.

        Code that no rule could read always fails: otherwise one line in .gitattributes would
        switch every code rule off. LLM rules only advise, and no other note is a reason to stop.
        """
        return any(
            finding.is_unread_code
            or (
                finding.rule_type != "llm"
                and not finding.is_note
                and SEVERITY_RANK[finding.severity] <= SEVERITY_RANK[severity]
            )
            for finding in self.engine_result.findings
        )

    @property
    def policy_version(self) -> int:
        """Return the highest policy version evaluated in this review."""
        return max(
            (policy_result.policy_version for policy_result in self.policy_results),
            default=0,
        )
