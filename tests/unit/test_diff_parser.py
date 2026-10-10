"""Parse `git diff --unified=0` text without starting git."""

import random
from pathlib import Path

import pytest

from mr_guardian.models.review_input import ChangedFile, DiffHunk, DiffLine
from mr_guardian.providers.git_diff import parse_name_status, parse_patch


def render(file: ChangedFile) -> str:
    """Write a file's hunks the way git prints them. git ends a path with a space in it by a tab."""
    path = file.path.as_posix()
    tab = "\t" if " " in path else ""
    out = [f"diff --git a/{path} b/{path}", "index 1111111..2222222 100644"]
    out += [f"--- a/{path}{tab}", f"+++ b/{path}{tab}"]
    marks = {"deletion": "-", "addition": "+"}
    for hunk in file.hunks:
        out.append(
            f"@@ -{hunk.old_start},{hunk.old_count} +{hunk.new_start},{hunk.new_count} @@ context"
        )
        out += [marks[line.kind] + line.content for line in hunk.lines]
    return "\n".join(out) + "\n"


def random_file(rng: random.Random, path: str, contents: list[str]) -> ChangedFile:
    hunks, old, new = [], 1, 1
    for _ in range(rng.randint(1, 3)):
        old, new = old + rng.randint(1, 9), new + rng.randint(1, 9)
        removed, added = rng.randint(0, 2), rng.randint(1, 3)
        lines = [
            DiffLine(
                kind="deletion",
                content=rng.choice(contents),
                old_line_number=old + n,
                new_line_number=None,
            )
            for n in range(removed)
        ] + [
            DiffLine(
                kind="addition",
                content=rng.choice(contents),
                old_line_number=None,
                new_line_number=new + n,
            )
            for n in range(added)
        ]
        hunks.append(
            DiffHunk(old_start=old, old_count=removed, new_start=new, new_count=added, lines=lines)
        )
        old, new = old + removed, new + added
    return ChangedFile(path=Path(path), status="modified", hunks=hunks)


PLAIN = [
    "",
    "    return;",
    "{",
    "}",
    "// - note",
    "a+b",
    "-1",
    "+1",
    "@@ not a header",
    "\\ backslash",
]


@pytest.mark.parametrize("seed", range(50))
def test_parsing_what_git_prints_gives_back_the_same_hunks(seed: int) -> None:
    rng = random.Random(seed)
    files = [random_file(rng, f"Assets/File{n}.cs", PLAIN) for n in range(3)]

    parsed = parse_patch("".join(render(file) for file in files))

    assert parsed == {file.path.as_posix(): file.hunks for file in files}


@pytest.mark.parametrize(
    ("label", "path", "content"),
    [
        ("path with a space", "Assets/My Scripts/Hero.cs", "int hp;"),
        ("added line starting with ++ and a space", "Assets/Hero.cs", "++ counter;"),
        ("form feed inside a line", "Assets/Hero.cs", "a\x0cb"),
        ("unicode line separator inside a string", "Assets/Hero.cs", 'var s = "a\u2028b";'),
    ],
)
def test_awkward_but_valid_git_output(label: str, path: str, content: str) -> None:
    lines = [
        DiffLine(kind="addition", content=text, old_line_number=None, new_line_number=n)
        for n, text in enumerate([content, "Debug.Log(1);"], start=1)
    ]
    file = ChangedFile(
        path=Path(path),
        status="modified",
        hunks=[DiffHunk(old_start=0, old_count=0, new_start=1, new_count=2, lines=lines)],
    )

    assert parse_patch(render(file)) == {path: file.hunks}, label


def test_name_status_lines() -> None:
    output = "M\0a.cs\0A\0b.cs\0D\0c.cs\0R087\0old.cs\0new.cs\0T\0link.cs\0"

    assert [(file.status, file.path.name) for file in parse_name_status(output)] == [
        ("modified", "a.cs"),
        ("added", "b.cs"),
        ("deleted", "c.cs"),
        ("renamed", "new.cs"),
        ("modified", "link.cs"),
    ]
