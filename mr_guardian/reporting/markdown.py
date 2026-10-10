"""Escaping helpers for Markdown that quotes text MR Guardian did not write."""

import re
from textwrap import indent
from typing import Final

# A balanced code span, or one character that would start HTML, a link, an image, emphasis, a
# table column, an entity or a GitLab reference. Underscores inside words are always literal.
_ACTIVE: Final = re.compile(
    r"(?P<code>(?<!`)(?P<fence>`+)(?!`).+?(?<!`)(?P=fence)(?!`))"
    r"|[\\`*|<\[~]|@(?=\w)|[!#$%&](?=[\d\[])|&(?=#?\w+;)|(?<![^\W_])_|_(?![^\W_])"
    r"|(?<=:)/(?=/)|(?<=www)\."  # an automatic link would swallow the escapes that follow it
)
# "# Title", or the "===" or "---" that turns the line above it into one, also behind the
# markers of a list or a quote.
_HEADING: Final = re.compile(r"^((?:[ >+-]|\d+[.)])*?)(#|=+ *$|-(?= *$))", re.MULTILINE)


def inline(value: str) -> str:
    """Return ``value`` as one line of literal text. Code spans stay."""
    return _ACTIVE.sub(lambda m: m[0] if m["code"] else f"\\{m[0]}", " ".join(value.split()))


def cell(value: str) -> str:
    """Return ``inline`` text for a table, where ``|`` splits the row even inside code."""
    return re.sub(r"(?<!\\)\|", r"\\|", inline(value))


def code(value: str) -> str:
    """Return ``value`` as one inline code span, safe in a table cell."""
    text = " ".join(value.split()).replace("`", "'").replace("|", r"\|")
    return f"`{text}`"


def quote(value: str) -> str:
    """Quote every line, so no line can start a heading or a GitLab quick action."""
    return indent(_HEADING.sub(r"\1\\\2", value), "> ", lambda _line: True)
