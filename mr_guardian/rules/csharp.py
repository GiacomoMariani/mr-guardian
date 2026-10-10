"""Recognise C# declarations and blocks by shape.

Heuristics over masked source lines, not a parser.
"""

import re
from collections.abc import Callable, Iterator, Sequence

from mr_guardian.rules.source_text import CodeLine

_ATTRIBUTES = r"^\s*(?:\[[^\]]*\]\s*)*"
# Type arguments up to three levels deep. Every ``<`` has one possible end, so this stays fast.
TYPE_ARGUMENTS = r"<[^<>=;]*+>"
for _ in range(2):
    TYPE_ARGUMENTS = rf"<(?:[^<>=;]|{TYPE_ARGUMENTS})*+>"
_TYPE = rf"(?:[\w.]+(?:{TYPE_ARGUMENTS})?|\([^(),]*,[^()]*\))(?:\[[\s,]*\]|\?)*"
_MODIFIERS = (
    r"(?:(?:public|private|protected|internal|static|virtual|override|abstract|sealed|async"
    r"|new|extern|unsafe|partial|readonly|ref)\s+)*"
)
_METHOD = re.compile(
    rf"{_ATTRIBUTES}(?P<modifiers>{_MODIFIERS})(?:(?P<type>{_TYPE})\s+(?:{_TYPE}\.)?)?"
    rf"(?P<name>\w+)\s*+(?:{TYPE_ARGUMENTS}\s*+)?\("  # possessive: a blanked comment is spaces
)
_NOT_A_METHOD = frozenset(
    "return await throw else yield in is new case goto using lock when not and or var if for"
    " foreach while switch catch fixed nameof typeof base this"
    " from where select orderby group join let".split()
)
_PUBLIC_FIELD = re.compile(
    rf"{_ATTRIBUTES}public\s++"
    r"(?!(?:class|struct|record|interface)\s+\w+\s*;)"
    r"(?![^=;]*\b(?:const|event|delegate|static\s+readonly|readonly\s+static)\b)"
    rf"(?:(?:static|readonly|volatile|new|required|unsafe)\s+)*{_TYPE}\s+\w+\s*(?:=(?![=>])|;|,)"
)
_MARKS = re.compile(r"[(){};]")
_BRANCH = re.compile(r"\s*#\s*(if|elif|else|endif)\b")
_TYPE_DECLARATION = re.compile(r"\b(?:class|struct|record)\s+(?!where\b)\w+")


def match_method(code: str) -> re.Match[str] | None:
    """Match a method or constructor declaration; the match ends after its ``(``."""
    match = _METHOD.match(code) if "(" in code else None
    if match is None or {match["type"], match["name"]} & _NOT_A_METHOD:
        return None
    # ``new Enemy(...)`` on a line of its own creates an object; it declares nothing.
    return match if match["type"] or match["modifiers"].strip() not in {"", "new", "ref"} else None


def is_public_field(code: str) -> bool:
    """Return whether a line declares a public field that is not a constant or event."""
    return _PUBLIC_FIELD.match(code) is not None


def is_type_declaration(code: str) -> bool:
    """Return whether a line declares a class, struct or record."""
    return _TYPE_DECLARATION.search(code) is not None


def blocks(
    lines: Sequence[CodeLine],
    declares: Callable[[str], object],
) -> Iterator[Sequence[CodeLine]]:
    """Yield each declaration together with its body."""
    for start, line in enumerate(lines):
        if declares(line.code):
            yield lines[start : _block_end(lines, start) + 1]


def _block_end(lines: Sequence[CodeLine], start: int) -> int:
    """Return the index of the line that closes the declaration starting at ``start``."""
    braces = parentheses = 0
    before: list[tuple[int, int]] = []  # the counts at every open ``#if``
    for index in range(start, len(lines)):
        if branch := _BRANCH.match(lines[index].code):
            if branch[1] == "if":
                before.append((braces, parentheses))
            elif branch[1] != "endif":  # only one of the branches is compiled
                braces, parentheses = before[-1] if before else (0, 0)
            elif before:
                before.pop()
            continue
        for mark in _MARKS.findall(lines[index].code):
            if mark in "()":
                parentheses += 1 if mark == "(" else -1
            elif mark in "{}":
                braces += 1 if mark == "{" else -1
            if (mark == "}" and braces <= 0) or (mark == ";" and not braces and not parentheses):
                return index  # end of the body, or an expression-bodied or bodiless member
    return len(lines) - 1


def lines_in_methods(
    lines: Sequence[CodeLine],
    selects: Callable[[str], bool],
) -> list[CodeLine]:
    """Return the lines of every method whose name is selected, without duplicates."""

    def declares(code: str) -> bool:
        method = match_method(code)
        return method is not None and selects(method["name"])

    return list(dict.fromkeys(line for block in blocks(lines, declares) for line in block))


def parameter_count(lines: Sequence[CodeLine]) -> int:
    """Count the parameters of the method declared on the first line, across lines."""
    method = match_method(lines[0].code)
    if method is None:
        return 0
    text = lines[0].code[method.end() :] + " ".join(line.code for line in lines[1:])
    depth = count = 0
    pending = False
    for char in text:
        if char == ")" and depth == 0:
            break
        if char == "," and depth == 0:
            count, pending = count + pending, False
            continue
        depth += (char in "(<[{") - (char in ")>]}")
        pending = pending or not char.isspace()
    return count + pending
