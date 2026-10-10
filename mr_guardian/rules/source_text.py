"""Changed files as lines of code, with comments and literals blanked out."""

import re
from collections.abc import Callable, Iterable, Iterator, Sequence
from itertools import groupby
from typing import NamedTuple

from mr_guardian.models.review_input import ChangedFile, DiffLine

# ``{expression}`` inside ``$"..."`` is code, and it may contain plain strings of its own.
_HOLE = r'\{(?!\{)(?:[^{}"\n]|"(?:\\.|[^"\\\n])*")*\}'
_CSHARP_NOISE = re.compile(
    rf"""
      //[^\n]*                                      # line comment
    | /\*.*?(?:\*/|\Z)                              # block comment
    | (?:\$@|@\$)"(?:""|{_HOLE}|[^"])*+(?:"|\Z)     # interpolated verbatim string
    | @"(?:""|[^"])*+(?:"|\Z)                       # verbatim string
    | \$"(?:\\.|\{{\{{|{_HOLE}|[^"\\\n])*+"?       # interpolated string
    | "(?:\\.|[^"\\\n])*+"?                         # regular string
    | '(?:\\[^\n][0-9A-Fa-f]{{0,8}}|[^'\\\n])'      # character literal
    """,
    re.VERBOSE | re.DOTALL,
)
_INTERPOLATED = re.compile(rf"\{{\{{|(?P<hole>{_HOLE})|[^\n]", re.DOTALL)
_PYTHON_NOISE = re.compile(
    r"""
      \#[^\n]*                                      # comment
    | (\"{3}|'{3}).*?(?:\1|\Z)                      # triple-quoted string
    | "(?:\\.|[^"\\\n])*"? | '(?:\\.|[^'\\\n])*'?   # string
    """,
    re.VERBOSE | re.DOTALL,
)
_LITERAL_PARTS = re.compile(r"(?P<open>[$@]*[\"'])(?P<body>.*?)(?P<close>[\"']?)", re.DOTALL)
_NOT_NEWLINE = re.compile(r"[^\n]")


class CodeLine(NamedTuple):
    """One source line; ``code`` has comments and literals blanked."""

    number: int | None
    text: str
    code: str
    added: bool = True


type Section = tuple[CodeLine, ...]


def mask(source: str, *, python: bool = False) -> str:
    """Blank comments and literal contents, keeping quotes, offsets and line breaks."""
    return (_PYTHON_NOISE if python else _CSHARP_NOISE).sub(_blank, source)


def _blank(noise: re.Match[str]) -> str:
    literal = _LITERAL_PARTS.fullmatch(noise.group())
    opening, body, closing = literal.groups() if literal else ("", noise.group(), "")
    if "$" in opening:
        blank = _INTERPOLATED.sub(lambda part: mask(part["hole"] or "") or " " * len(part[0]), body)
        return opening + blank + closing
    return opening + _NOT_NEWLINE.sub(" ", body) + closing


def sections(changed_file: ChangedFile, content: bytes | None) -> tuple[Section, ...]:
    """Split a changed file into runs of consecutive lines.

    With the file's ``content`` that is one run holding the whole file, so a block is
    recognised even when only its body changed. Without it, or when it is not the version
    the diff describes, every block of added lines is a run of its own: blocks are never
    joined, so one that starts a comment or a method cannot swallow the next.
    """
    python = changed_file.path.suffix == ".py"
    blocks = [
        list(lines)
        for hunk in changed_file.hunks
        for kind, lines in groupby(hunk.lines, key=lambda line: line.kind)
        if kind == "addition"
    ]
    whole_file = None if content is None else _whole_file(content, blocks, python=python)
    return (whole_file,) if whole_file else tuple(_masked(block, python) for block in blocks)


def _masked(block: Sequence[DiffLine], python: bool) -> Section:
    """Mask one block of added lines on its own."""
    code = mask("\n".join(line.content.rstrip("\r\n") for line in block), python=python)
    return tuple(
        CodeLine(line.new_line_number, line.content, masked)
        for line, masked in zip(block, code.split("\n"), strict=True)
    )


def _whole_file(
    content: bytes, blocks: Iterable[Sequence[DiffLine]], *, python: bool
) -> Section | None:
    """Return every line of the file, or None when the diff describes another version of it."""
    added = {line.new_line_number: line.content.rstrip("\r") for block in blocks for line in block}
    # A byte-order mark stays on line 1, because the diff keeps it too.
    text = content.decode("utf-8", errors="replace").replace("\r\n", "\n")
    lines = dict(enumerate(text.split("\n"), start=1))
    if any(lines.get(number or 0) != line for number, line in added.items()):
        return None
    masked = mask(text, python=python).split("\n")
    return tuple(
        CodeLine(number, line, code, number in added)
        for (number, line), code in zip(lines.items(), masked, strict=True)
    )


def token_matcher(tokens: Iterable[str], *, members: bool = True) -> Callable[[str], bool]:
    """Return a test for any token, matched at the start of an identifier.

    ``Input.GetKey`` then no longer matches ``PlayerInput.GetKey``. With ``members=False``
    a bare name such as ``print(`` does not match ``console.print(`` either.
    """
    boundary = r"(?<!\w)" if members else r"(?<![\w.])"
    pattern = re.compile(
        "|".join((boundary if re.match(r"\w", t) else "") + re.escape(t) for t in tokens) or r"(?!)"
    )
    return lambda code: pattern.search(code) is not None


def added_only(lines: Iterable[CodeLine]) -> Iterator[CodeLine]:
    """Yield the lines introduced by the change."""
    return (line for line in lines if line.added)
