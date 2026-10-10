"""Line rules look at added lines only, in the files their patterns select."""

import pytest

from mr_guardian.models.globs import matches_any
from mr_guardian.models.review_input import FileStatus
from tests.factories import changed_file, findings_for, make_input, make_rule

LINE_RULES = {
    "CSHARP-DEBUG-001": 'Debug.Log("x");',
    "CSHARP-GETCOMPONENT-001": "var body = GetComponent<Rigidbody>();",
    "CSHARP-PUBLIC-FIELDS-001": "public int health;",
    "UNITY-EVENTS-001": "button.onClick.AddListener(Fire);",
    "UNITY-INPUT-001": "if (Input.GetKey(KeyCode.Space)) Jump();",
    "UNITY-RESOURCES-001": 'Resources.Load("hero");',
}


@pytest.mark.parametrize(("rule_id", "bad_line"), LINE_RULES.items())
def test_line_rule_reports_an_added_line(rule_id: str, bad_line: str) -> None:
    review = make_input(changed_file("Assets/Hero.cs", "int ok;", bad_line))

    [finding] = findings_for(make_rule(rule_id), review)

    assert finding.line_number == 2
    assert finding.file_path is not None
    assert finding.file_path.as_posix() == "Assets/Hero.cs"


@pytest.mark.parametrize(("rule_id", "bad_line"), LINE_RULES.items())
def test_line_rule_ignores_a_removed_line(rule_id: str, bad_line: str) -> None:
    review = make_input(changed_file("Assets/Hero.cs", removed=(bad_line,)))

    assert findings_for(make_rule(rule_id), review) == []


@pytest.mark.parametrize("status", ["added", "modified", "renamed"])
@pytest.mark.parametrize("rule_id", LINE_RULES)
def test_line_rule_checks_every_kind_of_live_file(rule_id: str, status: FileStatus) -> None:
    review = make_input(changed_file("Assets/Hero.cs", LINE_RULES[rule_id], status=status))

    assert len(findings_for(make_rule(rule_id), review)) == 1


@pytest.mark.parametrize("path", ["Tools/Editor.cs", "Assets/Hero.py"])
def test_debug_log_rule_stays_in_unity_csharp(path: str) -> None:
    review = make_input(changed_file(path, 'Debug.Log("x");'))

    assert findings_for(make_rule("CSHARP-DEBUG-001"), review) == []


@pytest.mark.parametrize(
    "line",
    [
        "public abstract void Fire();",
        "public int Health => 3 * Max();",
        "public class Hero {",
        "public static bool operator ==(Cell a, Cell b) => a.Equals(b);",
    ],
)
def test_public_members_that_are_not_fields(line: str) -> None:
    review = make_input(changed_file("Assets/Hero.cs", line))

    assert findings_for(make_rule("CSHARP-PUBLIC-FIELDS-001"), review) == []


def test_allocation_rule_stops_at_the_end_of_update() -> None:
    review = make_input(
        changed_file(
            "Assets/Hero.cs",
            "void Update() {",
            "    var list = new List<int>();",
            "}",
            "void Awake() {",
            "    var list = new List<int>();",
            "}",
        )
    )

    found = findings_for(make_rule("UNITY-PERF-GC-001"), review)

    assert [finding.line_number for finding in found] == [2]


@pytest.mark.parametrize(
    ("line", "allocates"),
    [
        ("body.position = new Vector3(1, 2, 3);", False),
        ("corners = new Vector3[4];", True),
        ("corners = new Vector3 [] { a, b };", True),
        ("hits = new RaycastHit[8];", True),
    ],
)
def test_a_struct_is_free_but_an_array_of_structs_is_not(line: str, allocates: bool) -> None:
    review = make_input(changed_file("Assets/Hero.cs", "void Update() {", line, "}"))

    assert bool(findings_for(make_rule("UNITY-PERF-GC-001"), review)) is allocates


@pytest.mark.parametrize(
    ("lines", "subscribes"),
    [
        (["timer.Elapsed += OnElapsed;"], True),
        (["timer.Elapsed += new EventHandler(OnElapsed);"], True),
        (["SceneManager.sceneLoaded += new UnityAction<Scene, LoadSceneMode>(OnLoaded);"], True),
        (["player.Health.Changed +=", "    (before, after) => Refresh(after);"], True),
        (["score += 10;"], False),
        (["position += new Vector3(1, 0, 0);"], False),
        (["total +=", "    bonus;"], False),
    ],
)
def test_adding_a_handler_is_not_adding_a_number(lines: list[str], subscribes: bool) -> None:
    review = make_input(changed_file("Assets/Hero.cs", *lines))

    found = findings_for(make_rule("UNITY-EVENTS-001"), review)

    assert [finding.line_number for finding in found] == ([1] if subscribes else [])


@pytest.mark.parametrize(
    ("path", "pattern", "expected"),
    [
        ("Assets/Hero.cs", "Assets/**/*.cs", True),
        ("Assets/Game/Hero.cs", "Assets/**/*.cs", True),
        ("Tools/Hero.cs", "Assets/**/*.cs", False),
        ("Assets/Hero.CS", "Assets/**/*.cs", False),
        ("Assets/Hero.cs.meta", "Assets/**/*.cs", False),
        ("Assets/Game1/Sub/Hero.cs", "Assets/Game**/Hero.cs", True),
        ("Assets/GameHero.cs", "Assets/Game**/Hero.cs", False),
        ("a\nb/Hero.cs", "**/Hero.cs", True),
        ("a.py", "**/*.py", True),
        ("src/a.py", "**/*.py", True),
    ],
)
def test_matches_pattern(path: str, pattern: str, expected: bool) -> None:
    assert matches_any(path, [pattern]) is expected
