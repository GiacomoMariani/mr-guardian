"""Render a merge request as prompt text."""

import re
from collections.abc import Iterable, Iterator, Sequence
from itertools import accumulate, takewhile
from pathlib import Path
from typing import Final, NamedTuple

from mr_guardian.models.globs import matches_any
from mr_guardian.models.review_input import ChangedFile, ReviewInput, is_code

# About 50,000 tokens. One Unity scene can be twenty times that on its own.
MAX_DIFF_CHARS: Final = 200_000
MAX_DESCRIPTION_CHARS: Final = 10_000
MAX_LISTED_FILES: Final = 200

# These can hold passwords and keys, so their content never leaves for a provider.
_PRIVATE_FILES: Final = (
    "**/.env*",
    "**/*.env",
    "**/*.pem",
    "**/*.p8",
    "**/*.pfx",
    "**/*.ppk",
    "**/id_rsa*",
    "**/id_dsa*",
    "**/id_ecdsa*",
    "**/id_ed25519*",
    "**/*.key",
    "**/*.p12",
    "**/*.jks",
    "**/*.keystore",
    "**/google-services.json",
    "**/googleservice-info.plist",
)
_LINE_PREFIX: Final = {"addition": "+", "deletion": "-", "context": " "}
# Any spelling a model could read as the start or the end of a block.
_FENCE: Final = re.compile(r"<(?=\s*/?\s*(?:merge_request|findings)\b)", re.IGNORECASE)


class DiffText(NamedTuple):
    """A diff that fits the budget, and what a model can see in it."""

    text: str
    shown_lines: dict[Path, set[int]]  # for every changed file, its new line numbers in the text
    incomplete: tuple[Path, ...] = ()  # files that are cut or left out


class _Line(NamedTuple):
    text: str
    number: int | None = None  # in the new version of the file


def render_merge_request(
    review_input: ReviewInput,
    *,
    include_changed_files: bool = True,
    include_diff: bool = True,
    diff: DiffText | None = None,
) -> str:
    """Render everything the author wrote, fenced so that it reads as data.

    The text is the same for every rule. A prompt that starts with it shares its longest
    part with the other calls, which is what a provider's prompt cache needs. Pass ``diff``
    to save fitting the same one again.
    """
    description = review_input.description.strip()
    if len(description) > MAX_DESCRIPTION_CHARS:
        description = f"{description[:MAX_DESCRIPTION_CHARS]}\n[Description is cut here: too long]"
    parts = [f"Title: {review_input.title or 'none'}", "Description:", description or "none"]
    if include_changed_files:
        names = [f"{file.path.as_posix()} ({file.status})" for file in review_input.changed_files]
        parts += ["", "Changed files:", *(f"- {name}" for name in shorten_list(names))]
    if include_diff:
        diff = diff or fit_diff(review_input.changed_files)
        parts += ["", "Diff:", diff.text or "none"]
    return fence("merge_request", parts)


def fence(tag: str, lines: Iterable[str]) -> str:
    """Put text that quotes the author into a block that the text itself cannot end."""
    body = _FENCE.sub("&lt;", "\n".join(lines))
    return f"<{tag}>\n{body}\n</{tag}>"


def fit_diff(files: Sequence[ChangedFile], *, max_chars: int = MAX_DIFF_CHARS) -> DiffText:
    """Render the files in order; when they do not fit, code goes first, then small files.

    The first file over the budget is cut if it is code and left out if it is not, such as a
    scene. Everything after it is left out. The text names those files for the model, and
    ``incomplete`` names them for the reader of the report.
    """
    blocks = {file.path: list(_file_lines(file)) for file in files if file.hunks}
    sizes = {path: sum(map(_size, lines)) for path, lines in blocks.items()}
    queue = sorted(blocks, key=lambda path: (not is_code(path), sizes[path]))
    fitting = _count_up_to(max_chars, accumulate(sizes[path] for path in queue))
    shown, incomplete = set(queue[:fitting]), queue[fitting:]
    if incomplete and is_code(incomplete[0]):
        cut = incomplete[0]
        lines = blocks[cut]
        room = max_chars - sum(sizes[path] for path in shown)
        lines[_count_up_to(room, accumulate(map(_size, lines))) :] = [
            _Line(f"[{cut.as_posix()} is cut here: too large]")
        ]
        shown.add(cut)

    visible = {path: lines for path, lines in blocks.items() if path in shown}
    parts = [line.text for lines in visible.values() for line in lines]
    left_out = [path.as_posix() for path in incomplete if path not in shown]
    if left_out:
        parts.append(f"[Left out, too large: {', '.join(shorten_list(left_out))}]")
    shown_lines = {
        file.path: {line.number for line in visible.get(file.path, ()) if line.number is not None}
        for file in files
    }
    return DiffText("\n".join(parts), shown_lines, tuple(incomplete))


def shorten_list(names: Sequence[str], limit: int = MAX_LISTED_FILES) -> Iterator[str]:
    """Yield the first names, then how many more there are."""
    yield from names[:limit]
    if len(names) > limit:
        yield f"... and {len(names) - limit} more"


def _is_private(path: Path | None) -> bool:
    return path is not None and matches_any(path.as_posix().lower(), _PRIVATE_FILES)


def _size(line: _Line) -> int:
    return len(line.text) + 1  # with its line break


def _count_up_to(limit: int, ends: Iterable[int]) -> int:
    """Return how many items fit, given where each of them ends."""
    return sum(1 for _ in takewhile(lambda end: end <= limit, ends))


def _file_lines(changed_file: ChangedFile) -> Iterator[_Line]:
    yield _Line(f"File: {changed_file.path.as_posix()} ({changed_file.status})")
    if _is_private(changed_file.path) or _is_private(changed_file.old_path):
        yield _Line("[Not shown: this kind of file can hold secrets]")
        return
    for hunk in changed_file.hunks:
        yield _Line(f"@@ -{hunk.old_start},{hunk.old_count} +{hunk.new_start},{hunk.new_count} @@")
        for line in hunk.lines:
            number = line.new_line_number or line.old_line_number or 0
            content = line.content.replace("\0", "").rstrip()  # a line that was UTF-16 before
            text = f"{_LINE_PREFIX[line.kind]}{number}: {content}"
            yield _Line(text, line.new_line_number)
