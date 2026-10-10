"""Code, text and settings that the rules once judged wrongly."""

import time
from pathlib import Path
from typing import Any

import pytest

from mr_guardian.models.globs import matches_any
from mr_guardian.models.policy import PolicyRule
from mr_guardian.policies import load_policy
from mr_guardian.rules.mr_metadata import missing_sections
from tests.factories import changed_file, findings_for, make_input, make_rule

RULES = {rule.id: rule for rule in load_policy(Path("sources/yaml/unity-policy.yml")).rules}
BRANCHES = """void Update() {
#if ENABLE_INPUT_SYSTEM
    if (Keyboard.current.f1Key.isPressed) {
#else
    if (Pressed()) {
#endif
        Toggle();
    }
}
void Awake() { names = new List<string>(); }"""
ELIF = BRANCHES.replace("#else", "#elif UNITY_STANDALONE")
BRACKETS = """void Update() =>
#if UNITY_EDITOR
    Draw(
#else
    Show(
#endif
        1);
void Awake() { names = new List<string>(); }"""
STRUCTS = """struct Move { public float X; }
void Update() {
    var hit = new RaycastHit();
    var up = new UnityEngine.Vector3(0f, 1f, 0f);
    var move = new Move { X = 1f };
    var moves = new Move[3];
}"""
REMOVED = """void OnEnable() {
    this.door.Opened += OnOpened;
    foreach (var enemy in all) enemy.Died += OnDied;
}
void OnDisable() { door.Opened -= OnOpened; foreach (var e in all) e.Died -= OnDied; }"""


UNITY_VALUES = """position localPosition anchoredPosition eulerAngles localEulerAngles localScale
sizeDelta velocity linearVelocity angularVelocity color text value x y z w r g b a""".split()
EVENTS = [
    (REMOVED, []),
    *((f"part.{value} += other.Amount;", []) for value in UNITY_VALUES),
    ("int Step { get; }\nvoid Add() { score += Step; }", []),
    ("void Add() { score += items.Sum(i => i * 2) + 1; }", []),
    ("_score += enemy.Points;\ntotal += bag.Items.Count;", []),
    ("Show(_score += enemy.Points);\nChanged?.Invoke(total += bag.Items.Count);", []),
    (
        "((Boss)this.enemy).Died += OnDied;\n(x ? a : b).Died += OnDied;\nGet(a, b).Died += Go;",
        [1, 2, 3],
    ),
    ("this._score += enemy.Points;\nif (hit) total += enemy.Points;", []),
    ("transform.position += settings.Offset;\n_body.linearVelocity += wind.Force;", []),
    ("for (int i = 0; i < n; i++) total += items.Count;", []),
    ("Text += Environment.NewLine;\nAngle += Mathf.PI;", []),
    ("enemy.Died += game.Restart;\nDied += game.Restart;", [1, 2]),
    ("button.clicked += menu.Open;\nonDied += hud.Show;", [1, 2]),
    ("event Action started, ended;\nvoid A() { started += hud.Show; ended += hud.Hide; }", [2]),
    ("_changed += bag.OnChanged;\n_changed += bag.HandleChange;\n_onHit += PlayHit;", [1, 2, 3]),
    ("void Add() { door.Opened += (a, b) => Go(); }", [1]),
    ("a.Opened += async () => await Go();", [1]),
    ("a.Opened += static () => Go();", [1]),
    ("a.Opened += async() => await Go();\nb.Opened += static(x) => Go(x);", [1, 2]),
    ("a.Opened += OnOpened;\nb.Opened -= OnClosed;", [1]),
    ("a.Opened += Go;\nAction Pick() { return Go; }", [1]),
    ("a.Opened += Go;\na.onClick.RemoveAllListeners();", [1]),
    ("b.onClick.AddListener(Go);\nb.onClick.RemoveAllListeners();", []),
    # Each statement of a line counts for itself, also without blanks.
    ("if(hit){combo+=e.Points;}score+=e.Points;", []),
    ("void Add(Enemy e) { e.Died += Go; _points += e.Points; }", [1]),
    ("void Add(Enemy e) { _points += e.Points; e.Died += Go; }", [1]),
    ("enemy.Died += e => _score += e.Points;", [1]),
    ("a.Opened += Go; b.Closed += Stop;\na.Opened -= Go;", [1]),
    ("a.Opened += Go; b.Closed += Stop;\na.Opened -= Go; b.Closed -= Stop;", []),
    ("scores[i] += enemy.Points;\ngrid[x, y] += cell.Cost;", []),
    ("score += this.Points;\nAssert.AreEqual(5,score+=enemy.Points);", []),
    ("_handlers[i] += hud.OnHit;\n_handlers[i] += Refresh;", [1, 2]),
    # Only the names behind the type are events, and only a declaration has any.
    ("event Action<(int score, int combo)> Changed;\nvoid A() { score += e.Points; }", []),
    ("event Action<(int a, int b)> started, ended;\nvoid A() { ended += hud.Hide; }", [2]),
    ("if (@event is Killed killed)\n    score += killed.Points;", []),
    # However a subscription is written, its removal may be written in another way.
    ("void A() { a.Died += this.OnDied; }\nvoid B() { b.Died -= this.OnDied; }", []),
    ("a.Died += this.OnDied;\nb.Died -= OnDied;", []),
    ("all.ForEach(e => e.Died += OnDied);\nall.ForEach(e => total += e.Points);", [1]),
    ("all.ForEach(e=>total+=e.Points);\nall.ForEach(e => (total += e.Points));", []),
    ("all.ForEach(e=>e.Died+=OnDied);\nall.ForEach((e, i)=>e.Hit+=OnHit);", [1, 2]),
    ("all.ForEach(e=>e.Died+=OnDied);\nforeach (var x in all) x.Died -= OnDied;", []),
    ("foreach (var e in all) e.Died += OnDied;\nall.ForEach((x) => (x.Died -= OnDied));", []),
    ("a.Died += new EventHandler(this.OnDied);\nb.Died -= new EventHandler(this.OnDied);", []),
    ("all.ForEach(b => b.onClick.AddListener(Go));\na.onClick.RemoveListener(this.Go);", []),
    ("a.onClick.AddListener(Go);\nRun(() => all.ForEach(b => b.onClick.RemoveListener(Go)));", []),
    ("all.ForEach(b =>\n    b.onClick.AddListener(Go)\n);\na.onClick.RemoveListener(Go);", []),
    ("all.ForEach(b =>\n    b.onClick.AddListener(Go)\n);\na.onClick.RemoveListener(Stop);", [2]),
    ("_b[this.i].onClick.AddListener(() => Go());\n_b[this.i].onClick.RemoveAllListeners();", []),
]
# Written out: a list that is read from the code would not notice a missing name.
FREE_STRUCTS = """Vector2 Vector3 Vector4 Vector2Int Vector3Int Quaternion Matrix4x4 Color Color32
Rect RectInt Bounds BoundsInt Ray Ray2D Plane Pose LayerMask ContactFilter2D RaycastHit
RaycastCommand NativeArray TimeSpan DateTime float2 float3 float4 int2 int3 quaternion""".split()
ALLOCATIONS = [
    (BRANCHES, []),
    (ELIF, []),
    (BRACKETS, []),
    (STRUCTS, [6]),
    ("void ITick.Update() { names = new List<string>(); }", [1]),
    ('void Update() {\n var a = new[] { 1f };\n b = $@"{n}";\n}', [2, 3]),
    ("struct Pair<T> { }\nvoid Update() { var a = new Pair<int>(); }", []),
    ("struct Pair<T> { }\nvoid Update() { var a = new Pair<int>[2]; }", [2]),
    ("struct Grid { class Node { } }\nvoid Update() { var a = new Grid.Node(); }", [2]),
    *((f"void Update() {{ var a = new {struct}(1); }}", []) for struct in FREE_STRUCTS),
]
OTHERS = [
    ("UNITY-INPUT-001", 'label.text = $"Axis {Input.GetAxis("Vertical"):F1}";', [1]),
    ("UNITY-INPUT-001", 'label.text = $"{{Input.GetAxis(1)}} is text";', []),
    ("UNITY-POOLING-001", "void Fire() { var shot = Instantiate<Bullet>(bullet); }", [1]),
    ("CSHARP-GETCOMPONENT-001", "if (TryGetComponent<Rigidbody>(out var b)) b.Move();", [1]),
    ("CSHARP-PUBLIC-FIELDS-001", "public List<(int x, int y)> cells;", [1]),
    ("CSHARP-PUBLIC-FIELDS-001", "public Action Died = delegate { };", [1]),
    ("CSHARP-PUBLIC-FIELDS-001", "public readonly static int Version = 2;", []),
    ("CSHARP-PUBLIC-FIELDS-001", "public record GamePaused;", []),
    ("CSHARP-PARAMETERS-001", "public ref int Slot(int a, int b, int c, int d, int e, int f)", [1]),
]


def reported_lines(rule: PolicyRule, source: str) -> list[int | None]:
    review = make_input(changed_file("Assets/A.cs", *source.split("\n")))
    return [finding.line_number for finding in findings_for(rule, review)]


@pytest.mark.parametrize(("source", "lines"), EVENTS)
def test_event_leaks(source: str, lines: list[int]) -> None:
    assert reported_lines(RULES["UNITY-EVENTS-001"], source) == lines


def test_a_token_inside_another_one_finds_an_event_once() -> None:
    match = {
        "subscribe_tokens": [".AddListener(", "AddListener("],
        "unsubscribe_tokens": [".RemoveListener("],
    }
    rule = make_rule("UNITY-EVENTS-001", parameters={"match": match})

    assert reported_lines(rule, "b.onClick.AddListener(Go);") == [1]
    assert reported_lines(rule, "b.onClick.AddListener(Go);\nb.onClick.RemoveListener(Go);") == []


@pytest.mark.parametrize(
    ("tokens", "added", "removed"),
    [
        ((".Enable()", ".Disable()"), "_input.Enable();", "_input.Disable();"),
        (("+=", "-= "), "door.Opened += Go;", "door.Opened -= Go;"),
        (("+=", "= null"), "door.Opened += Go;", "door.Opened = null;"),
        (("this.On(", "this.Off("), "this.On(Go);", "this.Off(Go);"),
    ],
)
def test_a_team_may_write_its_tokens_as_in_the_code(
    tokens: tuple[str, str], added: str, removed: str
) -> None:
    match = {"subscribe_tokens": [tokens[0]], "unsubscribe_tokens": [tokens[1]]}
    rule = make_rule("UNITY-EVENTS-001", parameters={"match": match})

    assert reported_lines(rule, added) == [1]
    assert reported_lines(rule, f"{added}\n{removed}") == []


def test_blanks_in_a_token_hide_nothing_and_add_nothing() -> None:
    match = {"subscribe_tokens": ["+= "], "unsubscribe_tokens": ["-= ", " "]}
    rule = make_rule("UNITY-EVENTS-001", parameters={"match": match})

    assert reported_lines(rule, "_score += 5;\ndoor.Opened += Go;") == [2]


@pytest.mark.parametrize(("source", "lines"), ALLOCATIONS)
def test_allocations_in_every_frame(source: str, lines: list[int]) -> None:
    assert reported_lines(RULES["UNITY-PERF-GC-001"], source) == lines


@pytest.mark.parametrize(("rule_id", "source", "lines"), OTHERS)
def test_other_code(rule_id: str, source: str, lines: list[int]) -> None:
    assert reported_lines(RULES[rule_id], source) == lines


@pytest.mark.parametrize(
    "heading",
    [
        "## Manual Test Plan",
        "# Manual Test Plan",
        "  ## Manual Test Plan",
        "**Manual Test Plan**",
        "**QA Test Plan:**",
        "1. __Manual Test Plan__",
        "Manual Test Plan\n================",
        "Manual Test Plan\n---",
        "Manual Test Plan\n   ---",
        "Manual Test Plan\r\n---\r",
        "- **Manual Test Plan:** played it twice",
        "* **Manual Test Plan**",
        "- [x] __Manual Test Plan__",
        "- [ ] **Manual Test Plan**",
        "+ **Manual Test Plan**",
        "***Manual Test Plan***",
        "___Manual Test Plan___",
        "Manual Test Plan\n-",
        "## :test_tube: Test Plan",
        "<h2>Test Plan</h2>",
        "### Setup / Test Plan",
        "<details><summary>Test Plan</summary>",
    ],
)
def test_a_heading_may_carry_more_words(heading: str) -> None:
    assert missing_sections(f"{heading}\nPlayed the scene.", ["Test Plan"]) == []


@pytest.mark.parametrize(
    "text",
    [
        "No test plan yet.",
        "**Note:** no test plan yet.",
        "The test plan\n\n---",
        "## Latest Plan",
        # Below a list item, a quote or a table, ``---`` is only a line.
        "- no test plan yet\n---\n## Risk",
        "1. no test plan yet\n===",
        "> no test plan yet\n---",
        "| no test plan yet\n---",
        "no test plan yet\n--- | ---",
        "no test plan yet\n--- x",
    ],
)
def test_a_sentence_or_another_word_is_no_heading(text: str) -> None:
    assert missing_sections(text, ["Test Plan"]) == ["Test Plan"]


@pytest.mark.parametrize(
    "pattern", ["*.cs", "Assets/*", "Assets/*.cs", "*/Game/*", "Assets/**/*.cs"]
)
def test_a_star_spans_folders(pattern: str) -> None:
    assert matches_any("Assets/Game/Hero.cs", [pattern])


def test_an_impossible_range_in_a_pattern_is_no_error() -> None:
    assert not matches_any("Assets/Hero.cs", ["Assets/[3rd-Party]/*.cs"])


@pytest.mark.parametrize("path", ["Packages/com.team.core/Runtime/Hero.cs", "Runtime/Hero.cs"])
def test_a_rule_without_patterns_reads_every_script(path: str) -> None:
    review = make_input(changed_file(path, "public int health;"))
    assert len(findings_for(make_rule("CSHARP-PUBLIC-FIELDS-001"), review)) == 1


@pytest.mark.parametrize(
    ("rule_id", "parameters"),
    [
        ("MR-TICKET-001", {"title_pattern": ""}),
        ("MR-META-001", {}),
        ("MR-META-001", {"require": {"mr_sections": []}}),
        ("UNITY-INPUT-001", {"match": {"added_lines_contain": [""]}}),
        ("CSHARP-PUBLIC-FIELDS-001", {"changed_files": ["Game/*.cs"]}),  # belongs under "match"
        # Without one of these lists the rule would never report anything.
        ("UNITY-EVENTS-001", {"match": {"subscribe_tokens": []}}),
        ("UNITY-PERF-GC-001", {"match": {"callbacks": []}}),
        ("UNITY-PERF-GC-001", {"match": {"allocation_tokens": []}}),
        ("UNITY-POOLING-001", {"match": {"pooling_tokens": []}}),
        ("UNITY-POOLING-001", {"match": {"runtime_method_name_contains": []}}),
    ],
)
def test_a_rule_with_unusable_settings_is_reported(
    rule_id: str, parameters: dict[str, Any]
) -> None:
    [finding] = findings_for(make_rule(rule_id, parameters=parameters), make_input(title="No key"))
    assert finding.message.startswith("Rule could not run: ")


@pytest.mark.parametrize("match", [None, {"value_types": []}], ids=["nothing", "no value types"])
def test_an_empty_setting_is_not_an_error(match: dict[str, Any] | None) -> None:
    """``match:`` with every key commented out means the defaults; no type at all may be free."""
    rule = make_rule("UNITY-PERF-GC-001", parameters={"match": match})
    assert reported_lines(rule, "void Update() { names = new List<string>(); }") == [1]


@pytest.mark.parametrize(("own", "lines"), [(None, [2]), (["Damage"], [3]), ([], [2, 3])])
def test_a_team_can_list_its_own_structs(own: list[str] | None, lines: list[int]) -> None:
    match = {} if own is None else {"value_types": own}
    rule = make_rule("UNITY-PERF-GC-001", parameters={"match": match})
    source = "void Update() {\nhit = new Damage(5);\nat = new Vector3(1, 0, 0);\n}"
    assert reported_lines(rule, source) == lines


def test_a_very_long_line_is_quoted_in_part() -> None:
    line = f"var body = GetComponent<Rigidbody>(); // {'x' * 100_000}"

    [finding] = findings_for(
        RULES["CSHARP-GETCOMPONENT-001"], make_input(changed_file("Assets/A.cs", line))
    )

    assert "GetComponent<Rigidbody>()" in finding.message
    assert len(finding.message) < 300


def test_a_mesh_in_git_lfs_is_noted(tmp_path: Path) -> None:
    (tmp_path / "M.obj").write_bytes(b"version https://git-lfs.github.com/spec/v1\nsize 9\n")
    review = make_input(changed_file("M.obj"))
    [note] = findings_for(RULES["UNITY-GEOMETRY-BUDGET-001"], review, repo_root=tmp_path)
    assert note.message.startswith("Not checked: M.obj is a Git LFS pointer")


@pytest.mark.parametrize(
    "line",
    [
        "Foo<" + "> a<" * 10_000 + "(",
        "public /*" + "x" * 40_000 + "*/ void F() { }",
        "speed /*" + "x" * 40_000 + "*/ = Compute(1);",
        "\\'" * 20_000,
    ],
    ids=["generics", "comment before a method", "comment in a statement", "quotes"],
)
def test_one_long_line_is_read_quickly(line: str) -> None:
    review = make_input(changed_file("Assets/A.cs", line))
    start = time.perf_counter()
    for rule_id in ("CSHARP-PUBLIC-FIELDS-001", "CSHARP-SIZE-002"):
        findings_for(RULES[rule_id], review)
    assert time.perf_counter() - start < 2
