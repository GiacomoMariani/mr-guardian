"""Open every dashboard tab and the API from the installed wheel: a missing file fails here."""

import os
from importlib.util import find_spec
from pathlib import Path
from tempfile import mkdtemp

from streamlit.testing.v1 import AppTest

from app.api import app as api
from app.streamlit_app import TABS
from mr_guardian import __version__
from mr_guardian.config import get_settings
from mr_guardian.models.history import ReviewRunCreate
from mr_guardian.storage import ReviewHistoryStore

# A database of its own: in a checkout the settings name the real review history.
os.environ["MR_GUARDIAN_HISTORY_DB_PATH"] = str(Path(mkdtemp()) / "history.sqlite")

# Without a stored review no report is drawn, and nobody would miss its stylesheet.
review = ReviewRunCreate(
    review_scope="smoke",
    branch_name="main",
    policy_version=1,
    risk="none",
    blocking_count=0,
    high_count=0,
    warning_count=0,
    info_count=0,
    changed_file_count=0,
    changed_line_count=0,
    triggered_rule_ids=[],
    generated_review_report="# Smoke test",
)
with ReviewHistoryStore(get_settings().history_db_path) as store:
    store.store_review_run(review)

spec = find_spec("app.streamlit_app")
assert spec is not None
assert spec.origin is not None
page = AppTest.from_file(spec.origin, default_timeout=60).run()
assert not page.exception, page.exception[0].value
for tab in TABS:
    page.radio(key="dashboard_section").set_value(tab).run()
    assert not page.exception, f"{tab}: {page.exception[0].value}"
assert any(button.key == "browse_all_checks_btn" for button in page.button), "no shipped policies"
assert api.version == __version__
print(f"mr-guardian {__version__}: {len(TABS)} tabs and the API start from {spec.origin}")
