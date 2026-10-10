"""Manual review submission and validation."""

import json
import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from mr_guardian.core.review_score import calculate_review_score_from_counts
from mr_guardian.core.ticket_keys import DEFAULT_TITLE_PATTERN, extract_ticket_key_from_title
from mr_guardian.models.history import ReviewRunCreate, ReviewRunRecord
from mr_guardian.models.policy import PolicyVersion
from mr_guardian.models.review import (
    EVALUATION_ORDER,
    Count,
    Finding,
    FindingCounts,
    ReviewEvaluation,
    RiskLevel,
    summarize_review_evaluations,
)
from mr_guardian.models.timestamps import UtcDatetime
from mr_guardian.storage import ReviewHistoryStore


class ManualReviewError(Exception):
    """Base error for manual review submission failures."""


class ManualReviewJsonError(ManualReviewError):
    """Raised when a manual review file is not valid JSON."""


class ManualReviewValidationError(ManualReviewError):
    """Raised when a manual review payload is structurally invalid."""


class ManualReviewPayload(BaseModel):
    """Validated manual review submission payload."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    review_scope: str
    branch_name: str
    title: str = ""
    developer_id: str = "unknown"
    policy_version: PolicyVersion
    risk: RiskLevel
    findings: list[Finding]
    evaluations: list[ReviewEvaluation]
    changed_file_count: Count
    changed_line_count: Count
    generated_review_report: str
    mr_id: str | None = None
    commit_sha: str | None = None
    timestamp: UtcDatetime | None = None

    @field_validator("review_scope", "branch_name", "developer_id", "generated_review_report")
    @classmethod
    def validate_non_empty_text(cls, value: str) -> str:
        """Reject empty required string fields."""
        if not value.strip():
            msg = "Field must not be empty."
            raise ValueError(msg)
        return value


def load_manual_review_payload(path: str | Path) -> ManualReviewPayload:
    """Load, parse, and validate a manual review JSON payload."""
    payload_path = Path(path)
    try:
        raw_payload = json.loads(payload_path.read_text(encoding="utf-8-sig"))
        json.dumps(raw_payload, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError as exc:  # JSON can hold half of an emoji, SQLite cannot
        msg = f"Invalid JSON in manual review file '{payload_path}': a text holds half an emoji."
        raise ManualReviewJsonError(msg) from exc
    except (OSError, UnicodeDecodeError) as exc:
        msg = f"Manual review file '{payload_path}' could not be read as UTF-8 text: {exc}"
        raise ManualReviewJsonError(msg) from exc
    except (ValueError, RecursionError) as exc:  # also a number with thousands of digits
        msg = f"Invalid JSON in manual review file '{payload_path}': {exc}"
        raise ManualReviewJsonError(msg) from exc

    if not isinstance(raw_payload, dict):
        msg = f"Invalid manual review file '{payload_path}': expected a JSON object."
        raise ManualReviewValidationError(msg)

    try:
        payload = ManualReviewPayload.model_validate(raw_payload, extra="forbid")
    except ValidationError as exc:
        msg = f"Invalid manual review structure in '{payload_path}': {exc}"
        raise ManualReviewValidationError(msg) from exc

    validate_manual_review_payload(payload)
    return payload


def validate_manual_review_payload(payload: ManualReviewPayload) -> None:
    """Check that the submitted risk and evaluations say the same as the findings."""
    expected_risk = FindingCounts.from_findings(payload.findings).risk
    if payload.risk != expected_risk:
        msg = f"Manual review risk '{payload.risk}' does not match findings risk '{expected_risk}'."
        raise ManualReviewValidationError(msg)

    submitted: dict[str, ReviewEvaluation] = {}
    for evaluation in payload.evaluations:
        if evaluation.evaluation in submitted:
            msg = f"Duplicate manual review evaluation '{evaluation.evaluation}'."
            raise ManualReviewValidationError(msg)
        submitted[evaluation.evaluation] = evaluation
    if submitted.keys() != set(EVALUATION_ORDER):
        dimensions = ", ".join(EVALUATION_ORDER)
        msg = f"Manual review evaluations must include exactly these dimensions: {dimensions}."
        raise ManualReviewValidationError(msg)

    for expected in summarize_review_evaluations(payload.findings):
        found = submitted[expected.evaluation]
        if found.risk != expected.risk:
            problem = f"risk '{found.risk}' does not match findings risk '{expected.risk}'"
        elif found.counts != expected.counts:
            problem = "counts do not match submitted findings"
        elif found.triggered_rule_ids != expected.triggered_rule_ids:
            problem = "triggered_rule_ids do not match submitted findings"
        else:
            continue
        msg = f"Manual review evaluation '{expected.evaluation}' {problem}."
        raise ManualReviewValidationError(msg)


def manual_review_to_review_run(
    payload: ManualReviewPayload,
    *,
    title_pattern: re.Pattern[str] = DEFAULT_TITLE_PATTERN,
) -> ReviewRunCreate:
    """Convert a validated manual review payload into storage input."""
    counts = FindingCounts.from_findings(payload.findings)
    evaluations = summarize_review_evaluations(payload.findings)
    return ReviewRunCreate(
        review_scope=payload.review_scope,
        branch_name=payload.branch_name,
        developer_id=payload.developer_id,
        ticket_key=extract_ticket_key_from_title(payload.title, title_pattern),
        mr_id=payload.mr_id,
        commit_sha=payload.commit_sha,
        policy_version=payload.policy_version,
        risk=counts.risk,
        blocking_count=counts.blocking,
        high_count=counts.high,
        warning_count=counts.warning,
        info_count=counts.info,
        changed_file_count=payload.changed_file_count,
        changed_line_count=payload.changed_line_count,
        review_score=calculate_review_score_from_counts(counts),
        findings=payload.findings,
        triggered_rule_ids=list(dict.fromkeys(item.rule_id for item in payload.findings)),
        evaluations=evaluations,
        generated_review_report=payload.generated_review_report,
        timestamp=payload.timestamp,
    )


def store_manual_review_file(
    path: str | Path,
    *,
    database_path: str | Path,
    title_pattern: re.Pattern[str] = DEFAULT_TITLE_PATTERN,
) -> ReviewRunRecord:
    """Load, validate, and store one manual review payload."""
    return store_manual_review_payload(
        load_manual_review_payload(path),
        database_path=database_path,
        title_pattern=title_pattern,
    )


def store_manual_review_payload(
    payload: ManualReviewPayload,
    *,
    database_path: str | Path,
    title_pattern: re.Pattern[str] = DEFAULT_TITLE_PATTERN,
) -> ReviewRunRecord:
    """Validate and store one manual review payload."""
    validate_manual_review_payload(payload)
    with ReviewHistoryStore(database_path) as store:
        return store.store_review_run(
            manual_review_to_review_run(payload, title_pattern=title_pattern)
        )


def manual_review_error_report(exc: ManualReviewError) -> str:
    """Render a concise manual review submission error."""
    return f"Manual review submission failed: {exc}"


def manual_review_success_report(record: ReviewRunRecord) -> str:
    """Render a concise manual review submission confirmation."""
    return "\n".join(
        [
            "Manual review stored successfully.",
            f"Review ID: {record.review_id}",
            f"Scope: {record.review_scope}",
            f"Branch: {record.branch_name}",
            f"Ticket: {record.ticket_key or '-'}",
            f"Score: {record.review_score}",
            f"Risk: {record.risk}",
        ]
    )
