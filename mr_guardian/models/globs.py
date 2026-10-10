"""Match repository paths against the globs that policies use."""

import re
from collections.abc import Iterable
from fnmatch import translate
from functools import lru_cache

_ANY_FOLDERS = re.compile(r"(?<![^/])\*\*/")


@lru_cache(maxsize=256)
def glob_regex(pattern: str) -> re.Pattern[str]:
    """Compile a policy glob: ``*`` also spans folders, and ``**/`` may stand for no folder."""
    folders_or_none = "(?:.*/)?"
    parts = map(_unanchored, _ANY_FOLDERS.split(pattern))
    return re.compile(folders_or_none.join(parts), re.DOTALL)  # a name may hold a line break


def _unanchored(part: str) -> str:
    """Translate one part of a glob, without the "end of text" that ``translate`` appends."""
    return translate(part).removesuffix(r"\Z").removesuffix(r"\z")


def matches_any(path_text: str, patterns: Iterable[str]) -> bool:
    """Return whether a POSIX path matches at least one glob."""
    return any(glob_regex(pattern).fullmatch(path_text) for pattern in patterns)
