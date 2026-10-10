"""Timestamps that can always be compared and sorted, whatever a client sends."""

from contextlib import suppress
from datetime import UTC, datetime
from typing import Annotated

from pydantic import AfterValidator


def as_utc(value: datetime) -> datetime:
    """Read a time without an offset as UTC, and convert every other offset to UTC.

    C# sends the first moment of year 1 for a date nobody set. In UTC such a time can fall
    outside the calendar; it then keeps its clock time.
    """
    if value.tzinfo is not None:
        with suppress(OverflowError):
            return value.astimezone(UTC)
    return value.replace(tzinfo=UTC)


UtcDatetime = Annotated[datetime, AfterValidator(as_utc)]
