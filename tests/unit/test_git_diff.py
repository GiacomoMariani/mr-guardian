from pathlib import Path

import pytest

from mr_guardian.models.review_input import DiffHunk
from mr_guardian.providers.git_diff import parse_binary_files, parse_name_status, parse_patch


def patch_for(marker: str, *body: str, hunk: str = "@@ -2,0 +3 @@") -> str:
    """Return a one-file patch whose ---/+++ lines carry the given name."""
    old = marker.replace("b/", "a/", 1)
    return "\n".join([f"diff --git {old} {marker}", f"--- {old}", f"+++ {marker}", hunk, *body, ""])


def lines_of(hunks: list[DiffHunk]) -> list[tuple[str, str, int | None, int | None]]:
    return [
        (line.kind, line.content, line.old_line_number, line.new_line_number)
        for hunk in hunks
        for line in hunk.lines
    ]


@pytest.mark.parametrize(
    ("marker", "path"),
    [
        pytest.param("b/Assets/Player.cs", "Assets/Player.cs", id="plain"),
        pytest.param("b/Assets/My UI/Player.cs\t", "Assets/My UI/Player.cs", id="space"),
        pytest.param('"b/Assets/H\\303\\251ros.cs"', "Assets/Héros.cs", id="octal"),
        pytest.param('"b/Assets/a\\"b é.cs"\t', 'Assets/a"b é.cs', id="quote-and-raw-utf8"),
        pytest.param("b/b/Player.cs", "b/Player.cs", id="folder-named-like-the-prefix"),
    ],
)
def test_attaches_hunks_to_the_path_in_the_marker(marker: str, path: str) -> None:
    hunks = parse_patch(patch_for(marker, "+Debug.Log(1);"))

    assert lines_of(hunks[path]) == [("addition", "Debug.Log(1);", None, 3)]


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("++ b/other.cs", id="looks-like-a-file-header"),
        pytest.param("@@ -1 +1 @@", id="looks-like-a-hunk-header"),
        pytest.param("\x0c    Debug.Log(1);", id="form-feed"),
        pytest.param("a\u2028b\x85c\rd", id="unicode-line-separators-and-lone-cr"),
    ],
)
def test_keeps_one_source_line_as_one_diff_line(content: str) -> None:
    patch = patch_for("b/a.cs", f"+{content}", "+last", hunk="@@ -2,0 +3,2 @@")

    assert lines_of(parse_patch(patch)["a.cs"]) == [
        ("addition", content, None, 3),
        ("addition", "last", None, 4),
    ]


def test_reads_deletions_crlf_and_missing_final_newline() -> None:
    patch = patch_for(
        "b/a.sql",
        "--- old comment\r",
        "\\ No newline at end of file",
        "+select 1;",
        "\\ No newline at end of file",
        hunk="@@ -9 +9 @@",
    )

    assert lines_of(parse_patch(patch)["a.sql"]) == [
        ("deletion", "-- old comment", 9, None),
        ("addition", "select 1;", None, 9),
    ]


def test_uses_the_old_path_for_deleted_files() -> None:
    patch = (
        "diff --git a/My Dir/a.cs b/My Dir/a.cs\n"
        "--- a/My Dir/a.cs\t\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n"
    )

    assert lines_of(parse_patch(patch)["My Dir/a.cs"]) == [("deletion", "x", 1, None)]


def test_a_renamed_binary_file_is_found_under_its_new_name() -> None:
    renamed, text = "-\t-\t\0Assets/Old.cs\0Assets/New.cs\0", "3\t1\tAssets/Other.cs\0"

    assert parse_binary_files(renamed + text) == {Path("Assets/New.cs")}


def test_reads_nul_separated_name_status_records() -> None:
    files = parse_name_status(
        "M\0Assets/My UI/é.cs\0R095\0old.cs\0new.cs\0D\0gone.cs\0T\0link.cs\0"
    )

    assert [(f.status, f.path.as_posix()) for f in files] == [
        ("modified", "Assets/My UI/é.cs"),
        ("renamed", "new.cs"),
        ("deleted", "gone.cs"),
        ("modified", "link.cs"),
    ]
    assert files[1].old_path == Path("old.cs")
