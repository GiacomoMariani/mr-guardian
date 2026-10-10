"""The shared setup in ``conftest.py`` really protects a developer's keys."""

import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from mr_guardian.config import get_settings

ROOT = Path(__file__).parents[2]
PRIVATE_SETTINGS = {
    "MR_GUARDIAN_LLM_PROVIDER": "openai",
    "MR_GUARDIAN_OPENAI_API_KEY": "made-up",
    "GITLAB_TOKEN": "made-up",
}


def test_tests_never_see_the_developers_keys() -> None:
    """Run one of the tests below the way a developer with a filled ``.env`` would."""
    env = {**os.environ, **PRIVATE_SETTINGS}
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    run = subprocess.run(
        [*command, f"{__file__}::test_settings_are_the_defaults"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert run.returncode == 0, run.stdout


def test_settings_are_the_defaults() -> None:
    settings = get_settings()

    assert settings.llm_provider == "disabled"
    assert settings.openai_api_key == ""
    assert settings.gitlab_token == ""


def test_contacting_another_computer_fails_the_test() -> None:
    with pytest.raises(pytest.fail.Exception, match=r"tried to contact example\.com"):
        socket.create_connection(("example.com", 443), timeout=1)
