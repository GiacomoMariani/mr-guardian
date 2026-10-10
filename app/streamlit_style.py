"""Shared Streamlit styling for the MR Guardian dashboard."""

from importlib.resources import files

from mr_guardian.reporting.design_system import DesignTheme, design_system_css

THEMES: dict[str, DesignTheme] = {"Light": "light", "Dark": "dark"}  # by the name readers see


def dashboard_css(theme: DesignTheme) -> str:
    """Return CSS that aligns Streamlit chrome with MR Guardian reports."""
    static_css = files("app").joinpath("assets/dashboard.css").read_text(encoding="utf-8")
    return f"\n<style>\n{design_system_css(theme)}\n\n{static_css}</style>\n"
