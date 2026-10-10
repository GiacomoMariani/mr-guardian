"""Readable sentences from Pydantic's validation errors."""

from collections.abc import Iterable

from pydantic_core import ErrorDetails


def describe_error(error: ErrorDetails, place: Iterable[object]) -> str:
    """Return ``place.of.the.value: what is wrong``, without Pydantic's type names and links."""
    where = ".".join(map(str, place))
    message = error["msg"].removeprefix("Value error, ")
    return f"{where}: {message}" if where else message
