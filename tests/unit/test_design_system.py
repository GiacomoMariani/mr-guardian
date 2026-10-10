import re

from mr_guardian.reporting.design_system import (
    css_variable_block,
    design_system_css,
    palette_for_theme,
)
from tests.paths import PROJECT_ROOT


def test_design_system_css_uses_standalone_tokens_and_local_fonts() -> None:
    css = design_system_css("light")

    assert "--paper: #F1EBDD;" in css
    assert "--surface: #FBF7EE;" in css
    assert "Hanken Grotesk" in css
    assert "JetBrains Mono" in css
    assert "data:font/woff2;base64," in css
    assert "https://" not in css
    assert "http://" not in css


def test_design_system_css_supports_dark_theme() -> None:
    css = css_variable_block("dark")
    palette = palette_for_theme("dark")

    assert palette.paper == "#15120D"
    assert "--paper: #15120D;" in css
    assert "--accent: #6E8FC9;" in css
    assert "--mg-sans: 'Hanken Grotesk'" in css


def test_every_variable_of_the_style_sheets_is_defined() -> None:
    folders = ("mr_guardian/reporting/assets", "app/assets")
    sheets = [sheet for folder in folders for sheet in (PROJECT_ROOT / folder).glob("*.css")]
    css = "\n".join(sheet.read_text(encoding="utf-8") for sheet in sheets)
    css += css_variable_block("dark")

    assert len(sheets) == 3
    assert set(re.findall(r"var\(--([\w-]+)", css)) <= set(re.findall(r"--([\w-]+)\s*:", css))
