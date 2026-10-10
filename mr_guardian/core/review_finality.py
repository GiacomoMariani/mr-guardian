"""Review finality update orchestration."""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, StrictBool

from mr_guardian.storage import ReviewHistoryStore


class ReviewFinalityPayload(BaseModel):
    """Input accepted by the review finality API."""

    model_config = ConfigDict(frozen=True)

    final: StrictBool


class ReviewFinalityUpdateResult(BaseModel):
    """Result returned after updating review finality."""

    model_config = ConfigDict(frozen=True)

    status: Literal["updated"]
    review_id: int
    is_final: bool
    ticket_key: str | None
    cleared_review_ids: list[int]


def set_stored_review_finality(
    *,
    review_id: int,
    is_final: bool,
    database_path: str | Path,
) -> ReviewFinalityUpdateResult:
    """Set a stored review's finality flag."""
    with ReviewHistoryStore(database_path) as store:
        record, cleared_review_ids = store.set_review_finality(
            review_id=review_id, is_final=is_final
        )

    return ReviewFinalityUpdateResult(
        status="updated",
        review_id=record.review_id,
        is_final=record.is_final,
        ticket_key=record.ticket_key,
        cleared_review_ids=cleared_review_ids,
    )
