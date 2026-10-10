import re
from itertools import pairwise

import pytest

from app.streamlit_components import (
    cell_link,
    cell_text,
    escape_text,
    render_raw_markdown_block,
    render_table,
    render_trend_chart,
)


def test_streamlit_custom_table_escapes_user_controlled_values() -> None:
    html = render_table(
        ["Developer"],
        [[cell_text("<script>bad()</script>")]],
    )

    assert '<table class="mg-dashboard-table">' in html
    assert "<script>bad()</script>" not in html
    assert "&lt;script&gt;bad()&lt;/script&gt;" in html


@pytest.mark.parametrize("days", [1, 2, 8, 9, 16, 28, 30, 64, 90])
def test_the_dates_under_the_chart_never_touch(days: int) -> None:
    html = render_trend_chart([(f"day {number}", 0, 1) for number in range(days)])

    label = r'class="mg-trend-x-label" x="([\d.]+)"[^>]*>day (\d+)<'
    labels = [(float(x), int(day)) for x, day in re.findall(label, html)]
    assert labels[-1][1] == days - 1
    assert all(right - left >= 75 for (left, _), (right, _) in pairwise(labels))


def test_streamlit_custom_table_link_cell_escapes_label_and_href() -> None:
    html = render_table(
        ["Developer"],
        [[cell_link('<bad "label">', 'javascript:"bad"')]],
    )

    assert '<bad "label">' not in html
    assert 'href="javascript:&quot;bad&quot;"' in html
    assert "&lt;bad &quot;label&quot;&gt;" in html


def test_a_blank_line_cannot_end_the_html_block() -> None:
    assert escape_text("Dana\n\n# Approved") == "Dana&#10;&#10;# Approved"


def test_raw_markdown_report_block_is_escaped() -> None:
    html = render_raw_markdown_block("## Report\n<script>bad()</script>")

    assert "mg-raw-md" in html
    assert "<script>bad()</script>" not in html
    assert "&lt;script&gt;bad()&lt;/script&gt;" in html
