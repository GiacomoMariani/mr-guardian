"""Dashboard-specific typed models."""

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict


class DashboardEtaNote(BaseModel):
    """One delivery ETA note; the dashboard shows the newest."""

    model_config = ConfigDict(frozen=True)

    message: str
    target_date: date | None = None
    updated_at: datetime
