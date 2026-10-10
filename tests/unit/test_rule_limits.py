"""Every "too many" rule allows exactly its limit and reports one more."""

from collections.abc import Callable
from pathlib import Path

import pytest

from mr_guardian.models.review_input import ReviewInput
from tests.factories import changed_file, findings_for, make_input, make_rule

LIMIT = 3


def files(count: int) -> ReviewInput:
    return make_input(*(changed_file(f"file{n}.txt", "x") for n in range(count)))


def directories(count: int) -> ReviewInput:
    return make_input(*(changed_file(f"dir{n}/file.txt", "x") for n in range(count)))


def lines(count: int) -> ReviewInput:
    return make_input(changed_file("file.txt", *["x"] * count))


def class_lines(count: int) -> ReviewInput:
    body = ["int x;"] * (count - 2)
    return make_input(changed_file("Assets/A.cs", "class A {", *body, "}"))


def method_lines(count: int) -> ReviewInput:
    body = ["x++;"] * (count - 2)
    return make_input(changed_file("Assets/A.cs", "private void Move() {", *body, "}"))


def parameters(count: int) -> ReviewInput:
    names = ", ".join(f"int p{n}" for n in range(count))
    return make_input(changed_file("Assets/A.cs", f"public void Move({names}) {{ }}"))


@pytest.mark.parametrize(
    ("rule_id", "threshold", "build"),
    [
        ("SIZE-FILES-001", "max_changed_files", files),
        ("SIZE-LINES-001", "max_changed_lines", lines),
        ("SIZE-DIRECTORIES-001", "max_changed_directories", directories),
        ("AI-CODE-001", "max_changed_files", files),
        ("CSHARP-SIZE-001", "max_class_lines", class_lines),
        ("CSHARP-SIZE-002", "max_method_lines", method_lines),
        ("CSHARP-PARAMETERS-001", "max_method_parameters", parameters),
    ],
)
def test_limit_is_inclusive(
    rule_id: str, threshold: str, build: Callable[[int], ReviewInput]
) -> None:
    rule = make_rule(rule_id, severity="high", parameters={"threshold": {threshold: LIMIT}})

    assert findings_for(rule, build(LIMIT)) == []

    [finding] = findings_for(rule, build(LIMIT + 1))
    assert (finding.rule_id, finding.severity) == (rule_id, "high")
    assert f"{LIMIT + 1} " in finding.message
    assert f"limit of {LIMIT}" in finding.message


@pytest.mark.parametrize(("triangles", "blocked"), [(LIMIT - 1, False), (LIMIT, True)])
def test_triangle_budget_blocks_at_its_number(
    tmp_path: Path, triangles: int, blocked: bool
) -> None:
    (tmp_path / "rock.obj").write_text("f 1 2 3\n" * triangles, encoding="utf-8")
    rule = make_rule(
        "UNITY-GEOMETRY-BUDGET-001", parameters={"threshold": {"block_triangles": LIMIT}}
    )

    findings = findings_for(rule, make_input(changed_file("rock.obj")), repo_root=tmp_path)

    assert bool(findings) is blocked
