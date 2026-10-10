"""Absolute project paths, so tests do not depend on the working directory."""

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE_POLICIES = PROJECT_ROOT / "sources" / "yaml"
PACKAGED_POLICIES = PROJECT_ROOT / "mr_guardian" / "defaults" / "yaml"
DASHBOARD_PAGE = PROJECT_ROOT / "app" / "streamlit_app.py"
