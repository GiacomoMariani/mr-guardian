"""Dashboard delivery ETA note helpers."""

from datetime import date
from pathlib import Path

from pydantic import BaseModel, ConfigDict, field_validator

from mr_guardian.models.dashboard import DashboardEtaNote
from mr_guardian.storage import ReviewHistoryStore


class DashboardEtaNotePayload(BaseModel):
    """Input accepted by the delivery ETA API."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    message: str
    target_date: date | None = None

    @field_validator("message")
    @classmethod
    def validate_message(cls, value: str) -> str:
        """Trim and validate the ETA message."""
        clean_value = value.strip()
        if not clean_value:
            msg = "ETA note message must not be empty."
            raise ValueError(msg)
        return clean_value


def set_dashboard_eta_note(
    payload: DashboardEtaNotePayload,
    *,
    database_path: str | Path,
) -> DashboardEtaNote:
    """Append a new dashboard ETA note (prior notes are retained as history)."""
    with ReviewHistoryStore(database_path) as store:
        return store.set_eta_note(message=payload.message, target_date=payload.target_date)
