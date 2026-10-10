"""The shipped Unity policy judges whole scripts the way a Unity developer would."""

import struct
import zlib
from collections.abc import Iterable
from pathlib import Path

import pytest

from mr_guardian.core.engine import run_review
from mr_guardian.models.review import Finding
from mr_guardian.models.review_input import ChangedFile, DiffHunk, DiffLine, ReviewInput
from mr_guardian.policies import load_policy
from mr_guardian.rules import default_rule_registry

FIXTURES = Path(__file__).parents[1] / "fixtures" / "unity"
POLICY = load_policy(Path("sources/yaml/unity-policy.yml"))
HEADINGS = (
    "Summary",
    "Test Plan",
    "Manual Validation",
    "Risk",
    "Linked Issue",
    "Reviewer Notes",
)
PLANTED_PROBLEMS = {
    ("CSHARP-PUBLIC-FIELDS-001", 6),
    ("CSHARP-PUBLIC-FIELDS-001", 7),
    ("CSHARP-PUBLIC-FIELDS-001", 8),
    ("UNITY-EVENTS-001", 14),
    ("UNITY-PERF-GC-001", 19),
    ("CSHARP-GETCOMPONENT-001", 21),
    ("CSHARP-PARAMETERS-001", 25),
    ("UNITY-POOLING-001", 27),
}


def describe(headings: Iterable[str] = HEADINGS) -> str:
    return "\n".join(f"## {heading}\nChecked in the editor." for heading in headings)


def changed(path: str, text: str, *, only: Iterable[int] | None = None) -> ChangedFile:
    """Return ``text`` as a new file, or just the ``only`` lines as edits to an existing one."""
    lines = [
        DiffLine(kind="addition", content=line, old_line_number=None, new_line_number=number)
        for number, line in enumerate(text.splitlines(), start=1)
    ]
    blocks = [lines] if only is None else [[lines[number - 1]] for number in only]
    return ChangedFile(
        path=Path(path),
        old_path=None,
        status="added" if only is None else "modified",
        hunks=[
            DiffHunk(
                old_start=0,
                old_count=0,
                new_start=block[0].new_line_number or 1,
                new_count=len(block),
                lines=block,
            )
            for block in blocks
            if block
        ],
    )


def review(repo: Path, *files: ChangedFile, description: str | None = None) -> list[Finding]:
    result = run_review(
        policy=POLICY,
        review_input=ReviewInput(
            base_ref="main",
            title="TK-1 Add spawner",
            description=describe() if description is None else description,
            changed_files=list(files),
        ),
        rule_registry=default_rule_registry(),
        repo_root=repo,
    )
    return result.findings


def write(repo: Path, path: str, content: str | bytes) -> None:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content.encode() if isinstance(content, str) else content)


@pytest.mark.parametrize("name", ["PlayerMovement.cs", "ScoreCounter.cs"])
def test_clean_script_has_no_findings(tmp_path: Path, name: str) -> None:
    source = (FIXTURES / name).read_text(encoding="utf-8")
    write(tmp_path, f"Assets/Scripts/{name}", source)

    assert review(tmp_path, changed(f"Assets/Scripts/{name}", source)) == []


@pytest.mark.parametrize("folder", ["Assets/Scripts", "Client/Assets/Scripts"])
@pytest.mark.parametrize("as_edits", [False, True], ids=["new file", "edited lines"])
def test_every_planted_problem_is_reported_once(
    tmp_path: Path, folder: str, as_edits: bool
) -> None:
    source = (FIXTURES / "EnemySpawner.cs").read_text(encoding="utf-8")
    path = f"{folder}/EnemySpawner.cs"
    write(tmp_path, path, source)
    write(tmp_path, "Client/ProjectSettings/ProjectVersion.txt", "m_EditorVersion: 2022.3.1f1\n")
    lines = sorted(line for _, line in PLANTED_PROBLEMS) if as_edits else None

    findings = review(tmp_path, changed(path, source, only=lines))

    assert len(findings) == len(PLANTED_PROBLEMS)
    assert {(item.rule_id, item.line_number) for item in findings} == PLANTED_PROBLEMS


def test_missing_heading_is_one_finding_however_many_files_changed(tmp_path: Path) -> None:
    files = [changed(f"Assets/Scripts/Tiny{n}.cs", "public class Tiny { }\n") for n in range(12)]
    headings = [heading for heading in HEADINGS if heading != "Manual Validation"]

    findings = review(tmp_path, *files, description=describe(headings))

    assert [item.message for item in findings] == [
        "Assets/Scripts/Tiny0.cs and 11 more change production code without matching tests or "
        "MR validation."
    ]


@pytest.mark.parametrize(
    "text",
    ["No test plan yet, will add later.", "<!-- Describe your test plan here -->"],
)
def test_talking_about_a_test_plan_is_not_a_test_plan(tmp_path: Path, text: str) -> None:
    headings = [heading for heading in HEADINGS if heading != "Test Plan"]
    script = changed("Assets/Scripts/Tiny.cs", "public class Tiny { }\n")

    findings = review(tmp_path, script, description=f"{describe(headings)}\n{text}")

    assert any("Test Plan" in item.message for item in findings)


def test_git_lfs_pointer_is_noted_but_not_judged(tmp_path: Path) -> None:
    pointer = b"version https://git-lfs.github.com/spec/v1\noid sha256:0123\nsize 1048576\n"
    write(tmp_path, "Assets/Art/hero.png", pointer)
    write(tmp_path, "Assets/Art/hero.png.meta", texture_settings(max_size=4096))

    findings = review(tmp_path, changed("Assets/Art/hero.png", ""))

    assert [(item.rule_id, item.severity) for item in findings] == [
        ("UNITY-ASSET-MEMORY-001", "info")
    ]
    assert findings[0].message.startswith("Not checked: ")


def test_many_git_lfs_pointers_are_one_note(tmp_path: Path) -> None:
    pointer = b"version https://git-lfs.github.com/spec/v1\noid sha256:0123\nsize 1048576\n"
    icons = [f"Assets/Art/Icon{number:02}.png" for number in range(12)]
    for icon in icons:
        write(tmp_path, icon, pointer)

    [note] = review(tmp_path, *(changed(icon, "") for icon in icons))

    assert note.message == (
        "Not checked: Assets/Art/Icon00.png and 11 more are Git LFS pointers here, "
        "so the memory of the image is unknown."
    )


@pytest.mark.parametrize("mark", ["", "\ufeff"], ids=["plain", "byte-order mark"])
def test_a_byte_order_mark_does_not_hide_the_rest_of_the_file(tmp_path: Path, mark: str) -> None:
    """Line 1 changes too, so the rules see the whole file only if they read its mark."""
    source = mark + (FIXTURES / "EnemySpawner.cs").read_text(encoding="utf-8")
    path = "Assets/Scripts/EnemySpawner.cs"
    write(tmp_path, path, source)

    edits = {1, *(line for _, line in PLANTED_PROBLEMS)}
    findings = review(tmp_path, changed(path, source, only=sorted(edits)))

    assert {(item.rule_id, item.line_number) for item in findings} == PLANTED_PROBLEMS


def test_texture_keeps_its_shape_when_unity_shrinks_it(tmp_path: Path) -> None:
    """8192x4096 with a limit of 4096 is imported as 4096x2048, not as 4096x4096."""
    write(tmp_path, "Assets/Art/sky.png", png(width=8192, height=4096))
    write(tmp_path, "Assets/Art/sky.png.meta", texture_settings(max_size=4096))

    assert review(tmp_path, changed("Assets/Art/sky.png", "")) == []


def texture_settings(*, max_size: int) -> str:
    return (
        "TextureImporter:\n  mipmaps:\n    enableMipMap: 1\n  platformSettings:\n"
        "  - buildTarget: DefaultTexturePlatform\n"
        f"    maxTextureSize: {max_size}\n    textureCompression: 0\n"
    )


def png(*, width: int, height: int) -> bytes:
    header = b"IHDR" + struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    checksum = struct.pack(">I", zlib.crc32(header))
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + header + checksum
