"""Details of the shipped rules: one example for each decision the code makes."""

import struct
from pathlib import Path

import pytest

from mr_guardian.policies import load_policy
from mr_guardian.rules.base import RuleEvaluationContext
from tests.factories import changed_file, findings_for, make_input, make_rule

POLICY = load_policy(Path("sources/yaml/unity-policy.yml"))
RULES = {rule.id: rule for rule in POLICY.rules}
STEPS = "\n".join(f"        Step{number}();" for number in range(300))
UPDATE = "class A\n{\n    void Update()\n    {\n        var a = new int[3];\n    }\n}"


def reported(
    rule_id: str, source: str, *, disk: tuple[Path, str] | None = None, only: int | None = None
) -> list[int | None]:
    """Return the lines a rule reports in a new file, or in an edit of line ``only``."""
    file = changed_file("Assets/Hero.cs", *source.split("\n"))
    if only is not None:
        [hunk] = file.hunks
        edit = [line for line in hunk.lines if line.new_line_number == only]
        file = file.model_copy(update={"hunks": [hunk.model_copy(update={"lines": edit})]})
    if disk is not None:
        (disk[0] / "Assets").mkdir()
        (disk[0] / "Assets/Hero.cs").write_bytes(disk[1].encode())
    found = findings_for(RULES[rule_id], make_input(file), repo_root=disk[0] if disk else None)
    return [finding.line_number for finding in found]


@pytest.mark.parametrize(
    ("rule_id", "source", "lines"),
    [
        ("CSHARP-DEBUG-001", "// Debug.Log(1);", []),
        ("CSHARP-DEBUG-001", "/* off:\nDebug.Log(1); */", []),
        ("CSHARP-DEBUG-001", 'var s = @"say ""hi""\nDebug.Log(1);\n";', []),
        ("CSHARP-DEBUG-001", "if (c == '\"') Debug.Log(c);", [1]),
        ("CSHARP-PARAMETERS-001", "void F(Map<A, B> a, Map<A, B> b, Map<A, B> c) { }", []),
        ("CSHARP-PARAMETERS-001", "if (x) F();\nelse F(a, b, c, d, e, f);", []),
        ("CSHARP-PUBLIC-FIELDS-001", "public static readonly int Hash = 5;", []),
        ("CSHARP-PUBLIC-FIELDS-001", "public int a, b;", [1]),
        ("CSHARP-PUBLIC-FIELDS-001", "[Range(0, 1)] public float speed;", [1]),
        ("CSHARP-SIZE-001", f"public struct A\n{{\n{STEPS}\n}}", [1]),
        ("CSHARP-SIZE-001", f"class A<T, U>\n where T : class where U : new()\n{{{STEPS}\n}}", [1]),
        ("UNITY-EVENTS-001", "void F() { a.On += Go; }\nvoid G() { b.Off -= Go; }", [1]),
        ("UNITY-POOLING-001", "void SpawnAll()\n{\n void SpawnOne() { Instantiate(x); }\n}", [3]),
        ("UNITY-POOLING-001", "void DoSpawn()\n{\n    Instantiate(x);\n}", [3]),
        ("UNITY-PERF-GC-001", "void Update() { r = new Quaternion(0f, 0f, 0f, 1f); }", []),
    ],
)
def test_what_counts(rule_id: str, source: str, lines: list[int]) -> None:
    assert reported(rule_id, source) == lines


def test_an_edit_is_judged_by_the_file_around_it(tmp_path: Path) -> None:
    windows = UPDATE.replace("\n", "\r\n")
    assert reported("UNITY-PERF-GC-001", UPDATE, disk=(tmp_path, windows), only=5) == [5]


def test_a_file_that_is_not_the_reviewed_version_is_not_used(tmp_path: Path) -> None:
    added = "body = GetComponent<Rigidbody>();"
    assert reported("CSHARP-GETCOMPONENT-001", added, disk=(tmp_path, "class Other { }")) == [1]


@pytest.mark.parametrize("rule_id", ["CSHARP-SIZE-002", "CSHARP-PARAMETERS-001"])
def test_old_code_is_not_held_against_a_small_edit(tmp_path: Path, rule_id: str) -> None:
    old = f"void F(int a, int b, int c, int d, int e, int f)\n{{\n{STEPS}\n}}"
    assert reported(rule_id, old) == [1]
    assert reported(rule_id, old, disk=(tmp_path, old), only=5) == []


def test_a_rule_runs_its_implementation_not_its_id() -> None:
    rule = make_rule("CSHARP-DEBUG-001", "csharp_public_fields")
    assert len(findings_for(rule, make_input(changed_file("Assets/A.cs", "public int a;")))) == 1


def test_print_is_the_builtin_only() -> None:
    review = make_input(changed_file("tools/a.py", "console.print(x)", "print(x)"))
    assert [f.line_number for f in findings_for(make_rule("PYTHON-PRINT-001"), review)] == [2]


def test_the_root_folder_is_not_a_changed_directory() -> None:
    files = [changed_file(f"D{number}/a.txt") for number in range(5)]
    review = make_input(*files, changed_file("README.md"))
    rule = make_rule(
        "SIZE-DIRECTORIES-001", parameters={"threshold": {"max_changed_directories": 5}}
    )
    assert findings_for(rule, review) == []


def test_a_scene_with_its_sections_passes() -> None:
    sections = RULES["UNITY-SCENE-001"].parameters["require"]["mr_sections"]
    scene = changed_file("Assets/Main.unity")
    description = "\n".join(f"## {name}" for name in sections)
    assert findings_for(RULES["UNITY-SCENE-001"], make_input(scene, description=description)) == []


def test_changed_import_settings_and_upper_case_suffixes_are_checked(tmp_path: Path) -> None:
    size = struct.pack(">II", 4096, 4096)
    (tmp_path / "T.PNG").write_bytes(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + size)
    (tmp_path / "T.PNG.meta").write_text(
        "TextureImporter:\n  maxTextureSize: 4096\n  platformSettings:\n"
        "  - buildTarget: DefaultTexturePlatform\n    textureCompression: 0\n",
        encoding="utf-8",
    )
    (tmp_path / "M.OBJ").write_bytes(b"f 1 2 3\n" * 50_000)
    memory = make_rule("UNITY-ASSET-MEMORY-001", parameters={"threshold": {"block_mb": 64}})
    for rule, name in ((memory, "T.PNG.meta"), (RULES["UNITY-GEOMETRY-BUDGET-001"], "M.OBJ")):
        assert len(findings_for(rule, make_input(changed_file(name)), repo_root=tmp_path)) == 1


def test_a_path_cannot_leave_the_checkout(tmp_path: Path) -> None:
    (tmp_path / "secret.png").write_bytes(b"x")
    (tmp_path / "repo").mkdir()
    context = RuleEvaluationContext(review_input=make_input(), repo_root=tmp_path / "repo")
    assert context.read_changed_bytes(Path("../secret.png")) is None


def test_a_relative_checkout_is_read_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "a.obj").write_bytes(b"f 1 2 3")
    monkeypatch.chdir(tmp_path)
    context = RuleEvaluationContext(review_input=make_input(), repo_root=Path())
    assert context.read_changed_bytes(Path("a.obj")) == b"f 1 2 3"
