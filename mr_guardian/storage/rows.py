"""Pure mapping between typed models and SQLite rows."""

import json
import sqlite3
from datetime import UTC, date, datetime
from pathlib import PurePath
from typing import Any

from pydantic import BaseModel

from mr_guardian.models.dashboard import DashboardEtaNote
from mr_guardian.models.history import ReviewRunCreate
from mr_guardian.models.review import LlmDeveloperProfile, LlmReviewSummary, ReviewEvaluation
from mr_guardian.models.review_score import calculate_review_score
from mr_guardian.models.timestamps import as_utc

type Row = dict[str, Any]

LARGEST_INTEGER = 2**63 - 1  # what one SQLite column can hold

# Stored in child tables, or flattened into prefixed columns, instead of one column each.
_NESTED_RUN_FIELDS = {
    "findings",
    "triggered_rule_ids",
    "evaluations",
    "llm_metrics",
    "llm_summary",
    "developer_profile",
    "policy_summaries",
}
# What older rows with a NULL in a required artifact column are read back as.
_ARTIFACT_DEFAULTS = {
    "provider": "unknown",
    "model": "unknown",
    "duration_ms": 0,
    "lookback_days": 0,
}


def to_sql(value: object) -> object:
    """Convert one model value to the form it is stored in."""
    match value:
        case datetime():
            return as_utc(value).isoformat()
        case date():
            return value.isoformat()
        case PurePath():
            return value.as_posix()
        case list():
            return json.dumps(value, separators=(",", ":"))
        case _:
            return value


def parse_datetime(text: str) -> datetime:
    """Read a stored timestamp; rows written before normalization may lack an offset."""
    return as_utc(datetime.fromisoformat(text))


def run_to_row(run: ReviewRunCreate) -> Row:
    """Return the review_runs columns for one run."""
    score = run.review_score
    if score is None:
        score = calculate_review_score(
            blocking_count=run.blocking_count,
            high_count=run.high_count,
            warning_count=run.warning_count,
            info_count=run.info_count,
        )
    return {
        **run.model_dump(exclude=_NESTED_RUN_FIELDS),
        "timestamp": run.timestamp or datetime.now(UTC),
        "review_score": score,
        **artifact_to_row("llm_summary", LlmReviewSummary, run.llm_summary),
        **artifact_to_row("developer_profile", LlmDeveloperProfile, run.developer_profile),
    }


def artifact_to_row[ModelT: BaseModel](
    prefix: str, model: type[ModelT], artifact: ModelT | None
) -> Row:
    """Flatten an LLM artifact into its prefixed columns (all NULL when there is none)."""
    return {_column(prefix, field): getattr(artifact, field, None) for field in model.model_fields}


def artifact_from_row[ModelT: BaseModel](
    prefix: str, model: type[ModelT], row: Row
) -> ModelT | None:
    """Rebuild an LLM artifact from its prefixed columns, or None when none was stored."""
    if row[f"{prefix}_status"] is None:
        return None
    stored = {field: row[_column(prefix, field)] for field in model.model_fields}
    return model.model_validate(
        {
            field: _ARTIFACT_DEFAULTS.get(field) if value is None else value
            for field, value in stored.items()
        }
    )


def _column(prefix: str, field: str) -> str:
    # The artifact's text lives in the bare column: llm_summary, developer_profile.
    return prefix if field == "text" else f"{prefix}_{field}"


def evaluation_to_row(evaluation: ReviewEvaluation) -> Row:
    """Return the review_evaluations columns for one evaluation summary."""
    counts = {f"{severity}_count": count for severity, count in evaluation.counts}
    return {"evaluation": evaluation.evaluation, "risk": evaluation.risk, **counts}


def evaluation_from_row(row: Row, rule_ids: list[str]) -> ReviewEvaluation:
    """Rebuild one evaluation summary from its row and its rule IDs."""
    counts = {
        name.removesuffix("_count"): value for name, value in row.items() if name.endswith("_count")
    }
    return ReviewEvaluation.model_validate(
        {**row, "counts": counts, "triggered_rule_ids": rule_ids}
    )


def llm_review_from_row[ModelT: BaseModel](model: type[ModelT], row: sqlite3.Row) -> ModelT:
    """Rebuild a weekly or developer LLM review, whose fields match its columns by name."""
    return model.model_validate(
        {
            **dict(row),
            "created_at": parse_datetime(row["created_at"]),
            "top_risks": json.loads(row["top_risks"]),
            "recommended_actions": json.loads(row["recommended_actions"]),
        }
    )


def eta_note_from_row(row: sqlite3.Row) -> DashboardEtaNote:
    """Rebuild one dashboard ETA note."""
    return DashboardEtaNote(
        message=row["message"],
        target_date=row["target_date"],
        updated_at=parse_datetime(row["created_at"]),
    )
