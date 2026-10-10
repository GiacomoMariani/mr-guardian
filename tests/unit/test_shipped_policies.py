"""Every shipped rule that is on: a bad merge request triggers it, a good one does not.

Each bad example goes just past the shipped limit and the good one just reaches it, so a typing
mistake in the YAML shows here.
"""

import struct
from pathlib import Path

import pytest

from mr_guardian.models.review_input import ChangedFile, ReviewInput
from mr_guardian.policies.loader import load_policy, policy_paths_from_directory
from tests.factories import changed_file, findings_for, make_input
from tests.paths import SOURCE_POLICIES

RULES = {
    rule.id: rule
    for path in policy_paths_from_directory(SOURCE_POLICIES)
    for rule in load_policy(path).rules
    if rule.type == "deterministic" and rule.enabled
}
SECTIONS = ("Summary", "Linked Issue", "Test Plan", "Manual Validation", "Risk", "Reviewer Notes")
SCRIPT = "Assets/Game/Scripts/Hero.cs"
MESH = "Assets/Art/Rock.obj"
TEXTURE = "Assets/Art/Sky.png"


def merge_request(
    *files: ChangedFile, without: tuple[str, ...] = (), title: str = "TK-1 Move the hero"
) -> ReviewInput:
    """Return a well-described merge request, leaving out some sections."""
    description = "\n\n".join(f"## {name}\n\nDone." for name in SECTIONS if name not in without)
    return make_input(*files, title=title, description=description, review_scope="gitlab-webhook")


def script(*lines: str) -> ReviewInput:
    return merge_request(changed_file(SCRIPT, *lines))


def documents(paths: list[str], lines: int = 1) -> ReviewInput:
    return merge_request(*(changed_file(path, *["text"] * lines) for path in paths))


BAD = {
    "SIZE-FILES-001": documents([f"Docs/{n}.md" for n in range(16)]),
    "SIZE-LINES-001": documents(["Docs/a.md"], lines=501),
    "SIZE-DIRECTORIES-001": documents([f"Docs/{n}/a.md" for n in range(6)]),
    "MR-META-001": merge_request(without=("Test Plan",)),
    "MR-META-002": merge_request(without=("Summary",)),
    "MR-META-003": merge_request(without=("Linked Issue",)),
    "MR-META-004": merge_request(without=("Risk",)),
    "MR-META-005": merge_request(without=("Reviewer Notes",)),
    "MR-TICKET-001": merge_request(title="Move the hero"),
    "UNITY-SCENE-001": merge_request(
        changed_file("Assets/Levels/One.unity", "x"), without=("Manual Validation",)
    ),
    "UNITY-PREFAB-001": merge_request(
        changed_file("Assets/Art/Enemies/Orc.prefab", "x"),
        without=("Manual Validation", "Test Plan"),
    ),
    "UNITY-PROJECTSETTINGS-001": merge_request(
        changed_file("ProjectSettings/TagManager.asset", "x"), without=("Risk",)
    ),
    "UNITY-PACKAGES-001": merge_request(
        changed_file("Packages/manifest.json", "x"), without=("Reviewer Notes",)
    ),
    "UNITY-TESTS-001": merge_request(
        changed_file(SCRIPT, "int hp;"), without=("Manual Validation",)
    ),
    "UNITY-EVENTS-001": script("health.Changed += Refresh;"),
    "UNITY-PERF-GC-001": script("void Update() {", "    var hits = new List<int>();", "}"),
    "UNITY-POOLING-001": script("void Fire() {", "    Instantiate(bullet);", "}"),
    "UNITY-RESOURCES-001": script('Resources.Load("hero");'),
    "UNITY-INPUT-001": script("if (Input.GetKey(KeyCode.Space)) Jump();"),
    "CSHARP-DEBUG-001": script('Debug.Log("here");'),
    "CSHARP-GETCOMPONENT-001": script("var body = GetComponent<Rigidbody>();"),
    "CSHARP-SIZE-001": script("class Hero {", *["int hp;"] * 299, "}"),
    "CSHARP-SIZE-002": script("void Move() {", *["hp++;"] * 49, "}"),
    "CSHARP-PARAMETERS-001": script("void Move(int a, int b, int c, int d, int e, int f) { }"),
    "CSHARP-PUBLIC-FIELDS-001": script("public int health;"),
    "UNITY-GEOMETRY-BUDGET-001": merge_request(changed_file(MESH)),
    "UNITY-ASSET-MEMORY-001": merge_request(changed_file(TEXTURE)),
    "PYTHON-PRINT-001": merge_request(changed_file("Tools/build.py", "print('done')")),
}
GOOD = merge_request(  # 15 files in 5 folders and the top folder, 500 lines
    changed_file(  # a class of 300 lines, and in it a method of 50 lines with 5 parameters
        SCRIPT,
        "class Hero {",
        *("void Move(int a, int b, int c, int d, int e) {", *["hp++;"] * 48, "}"),
        *["int hp;"] * 248,
        "}",
    ),
    changed_file(MESH),
    changed_file(TEXTURE),
    changed_file("Assets/Art/One.unity", "x"),
    changed_file("Assets/Art/Orc.prefab", "x"),
    changed_file("ProjectSettings/TagManager.asset", "x"),
    changed_file("Packages/manifest.json", "x"),
    changed_file("Tools/build.py", *["log.info('done')"] * 196),
    changed_file("README.md"),
    *(changed_file(f"Tools/{n}.md") for n in range(6)),
)


def write_assets(root: Path, *, triangles: int, texture_height: int) -> None:
    (root / "Assets/Art").mkdir(parents=True)
    (root / MESH).write_text("f 1 2 3\n" * triangles, encoding="utf-8")
    size = struct.pack(">II", 4096, texture_height)
    (root / TEXTURE).write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + size)
    (root / f"{TEXTURE}.meta").write_text(
        "TextureImporter:\n  platformSettings:\n  - buildTarget: DefaultTexturePlatform\n"
        "    maxTextureSize: 8192\n    textureCompression: 0\n",
        encoding="utf-8",
    )


def test_every_shipped_rule_has_a_bad_example() -> None:
    assert BAD.keys() == RULES.keys()


@pytest.mark.parametrize("rule_id", RULES)
def test_the_bad_example_triggers_its_rule(rule_id: str, tmp_path: Path) -> None:
    write_assets(tmp_path, triangles=50_000, texture_height=4800)  # 75 MB
    rule = RULES[rule_id]

    findings = findings_for(rule, BAD[rule_id], repo_root=tmp_path)

    assert findings
    assert {(finding.rule_id, finding.severity) for finding in findings} == {
        (rule_id, rule.severity)
    }
    assert "could not run" not in findings[0].message


def test_too_many_files_cost_points_once() -> None:
    hits = [name for name, rule in RULES.items() if findings_for(rule, BAD["SIZE-FILES-001"])]

    assert hits == ["SIZE-FILES-001"]


def test_a_good_merge_request_passes_every_rule(tmp_path: Path) -> None:
    write_assets(tmp_path, triangles=49_999, texture_height=4736)  # 74 MB

    found = [f for rule in RULES.values() for f in findings_for(rule, GOOD, repo_root=tmp_path)]

    assert found == []
