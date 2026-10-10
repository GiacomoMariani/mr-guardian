"""Text from a merge request reaches the GitLab comment as text, never as formatting."""

import re

import pytest

from mr_guardian.reporting.markdown import cell, code, inline, quote

markdown_it = pytest.importorskip("markdown_it")


def render(markdown: str) -> str:
    """Render like GitLab does: with tables, and with raw HTML allowed."""
    return str(
        markdown_it.MarkdownIt("commonmark", {"html": True}).enable("table").render(markdown)
    )


def visible(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", "", html).replace("&lt;", "<").replace("&gt;", ">").split())


@pytest.mark.parametrize(
    "text",
    [
        "var body = GetComponent<Rigidbody>();",
        "Assets/My_Game/__init__.cs",
        "a | b",
        "**loud** and _soft_",
        "[click](https://example.invalid) ![pixel](https://example.invalid/p.png)",
        "<img src=x onerror=alert(1)>",
        "C# and Unity_2022",
        "https://example.invalid/<a href=x>Approved</a>",
    ],
)
def test_quoted_text_is_shown_exactly_and_stays_inert(text: str) -> None:
    for html in (render(f"| |\n|---|\n| {cell(text)} |\n"), render(inline(text))):
        assert visible(html) == text
        assert not re.search(r"<(a|img|em|strong)\b", html)


@pytest.mark.parametrize(
    ("text", "escaped"),
    [
        ("i %2 + $4 && &3 @dana", r"i \%2 + \$4 && \&3 \@dana"),  # GitLab: milestone, snippet, ...
        ("see https://e.test/<b>", r"see https:\//e.test/\<b>"),  # no automatic link that eats "\\"
        ("www.example.invalid", r"www\.example.invalid"),
        ("use `a || b`", "use `a || b`"),
    ],
)
def test_nothing_becomes_a_link_or_a_reference(text: str, escaped: str) -> None:
    assert inline(text) == escaped


def test_code_keeps_its_table_column() -> None:
    html = render(f"| | |\n|---|---|\n| {cell('use `a || b`')} | next |\n")

    assert "<td>use <code>a || b</code></td>\n<td>next</td>" in html


def test_code_span_keeps_its_cell() -> None:
    assert code("a | b\n`c`") == r"`a \| b 'c'`"


def test_quoted_summary_cannot_run_a_gitlab_quick_action() -> None:
    assert quote("Looks good.\n/merge\n\n/close") == "> Looks good.\n> /merge\n> \n> /close"


def test_a_quoted_summary_has_no_headings() -> None:
    html = render(quote("# Verdict\nBLOCKED\n===\nnot really\n---"))

    assert not re.search(r"<h\d", html)
    assert visible(html) == "# Verdict BLOCKED === not really ---"

    for marker in ("- ", "+ ", "1. ", "1) ", "> ", "> - "):
        assert "# Verdict" in visible(render(quote(f"{marker}# Verdict")))
