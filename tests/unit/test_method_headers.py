"""Which C# lines start a method: the size and parameter rules depend on it."""

import pytest

from tests.factories import changed_file, findings_for, make_input, make_rule

HEADERS = (
    "void Update",
    "private void Move",
    "public static void Move",
    "protected override void Move",
    "private async Task<int> Move",
    "public Dictionary<string, int> Move",
    "public int? Move",
    "public UnityEngine.Vector3 Move",
    "public T[] Move<T>",
    "IEnumerator Move",
    "public Hero",
    "public (int, int) Move",
    "new void Move",
)
CALLS = (
    "else if",
    "return Move",
    "await Move",
    "throw new Oops",
    "x = new Hero",
    "new Hero",
    "new Dictionary<string, int>",
    "(Hero) Move",
    "select Move",
    "yield return Move",
    "Move",
)


def reported(header: str) -> bool:
    rule = make_rule(
        "CSHARP-PARAMETERS-001",
        parameters={"threshold": {"max_method_parameters": 1}},
    )
    line = f"    {header}(int a, int b)"
    return bool(findings_for(rule, make_input(changed_file("Assets/A.cs", line))))


@pytest.mark.parametrize("header", HEADERS)
def test_a_method_header_is_recognised(header: str) -> None:
    assert reported(header)


@pytest.mark.parametrize("line", CALLS)
def test_a_call_or_condition_is_not_a_method(line: str) -> None:
    assert not reported(line)
