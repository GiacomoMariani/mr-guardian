"""Promises about the whole project: layers, routes, settings, versions and the Docker image."""

import ast
import os
import re
import subprocess
import sys
import time
import tomllib
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from app.api import app
from mr_guardian.config import ENV_FILE, get_settings
from tests.paths import PROJECT_ROOT

PACKAGE = PROJECT_ROOT / "mr_guardian"
FRAMEWORKS = {"streamlit", "fastapi", "typer"}
START_SCRIPT = PROJECT_ROOT / "scripts" / "docker-entrypoint.sh"


def test_a_settings_file_in_the_working_folder_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ENV_FILE).write_text("MR_GUARDIAN_LLM_PROVIDER=openai\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    assert get_settings().llm_provider == "disabled"


@pytest.mark.parametrize("path", sorted(PACKAGE.rglob("*.py")), ids=lambda path: path.stem)
def test_web_and_cli_frameworks_stay_at_the_edge(path: Path) -> None:
    nodes = list(ast.walk(ast.parse(path.read_text(encoding="utf-8"))))
    modules = [node.module or "" for node in nodes if isinstance(node, ast.ImportFrom)]
    modules += [name.name for node in nodes if isinstance(node, ast.Import) for name in node.names]
    allowed = {"typer"} if path.is_relative_to(PACKAGE / "cli") else set()

    assert not {module.partition(".")[0] for module in modules} & FRAMEWORKS - allowed


@pytest.mark.parametrize("path", sorted(p for p in app.openapi()["paths"] if p.endswith("/schema")))
def test_every_schema_route_answers(path: str) -> None:
    assert TestClient(app).get(path).status_code == 200


def test_one_minimum_python_version_everywhere() -> None:
    project = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = project["project"]["requires-python"].removeprefix(">=")

    assert project["tool"]["mypy"]["python_version"] == version
    assert project["tool"]["ruff"]["target-version"] == f"py{version.replace('.', '')}"
    assert f"FROM python:{version}-" in (PROJECT_ROOT / "Dockerfile").read_text(encoding="utf-8")
    ci = (PROJECT_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert f'python: ["{version}"' in ci


def test_the_package_check_leaves_the_configured_history_alone(tmp_path: Path) -> None:
    history = tmp_path / "real.sqlite"
    settings = {"MR_GUARDIAN_HISTORY_DB_PATH": str(history), "PYTHONPATH": str(PROJECT_ROOT)}

    subprocess.run(
        [sys.executable, PROJECT_ROOT / "scripts" / "smoke_wheel.py"],
        cwd=tmp_path,
        env=os.environ | settings,
        check=True,
        capture_output=True,
    )

    assert not history.exists()


# --- the Docker image --------------------------------------------------------------------


def test_the_image_installs_the_tested_versions() -> None:
    dockerfile = (PROJECT_ROOT / "Dockerfile").read_text(encoding="utf-8")
    [install] = [line for line in dockerfile.splitlines() if " -e " in line]

    assert "-c constraints.txt" in install


def test_compose_starts_the_modes_of_the_start_script() -> None:
    compose = yaml.safe_load((PROJECT_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    modes = re.findall(r"^\t(\w+)\)$", START_SCRIPT.read_text(encoding="utf-8"), re.MULTILINE)

    assert {tuple(service["command"]) for service in compose["services"].values()} == {
        (mode,) for mode in modes
    }


def test_the_proxy_and_the_start_script_agree_on_the_ports() -> None:
    proxy = (PROJECT_ROOT / "Caddyfile").read_text(encoding="utf-8")
    ports = re.findall(
        r"^(?:API|DASH)_PORT=(\d+)$", START_SCRIPT.read_text(encoding="utf-8"), re.MULTILINE
    )

    assert re.findall(r"reverse_proxy 127\.0\.0\.1:(\d+)", proxy) == ports


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="the script runs on Linux, and as root it first changes to the user of the image",
)
@pytest.mark.parametrize(("lifetime", "exit_code"), [("30", 0), ("0.5", 1)])
def test_a_normal_stop_ends_with_0_and_a_lost_server_does_not(
    tmp_path: Path, lifetime: str, exit_code: int
) -> None:
    for name in ("python", "caddy"):
        stand_in = tmp_path / name
        stand_in.write_text(f"#!/bin/sh\nexec sleep {lifetime}\n", encoding="utf-8")
        stand_in.chmod(0o755)
    environment = os.environ | {"PATH": f"{tmp_path}:{os.environ['PATH']}"}

    script = subprocess.Popen(["bash", START_SCRIPT, "combined"], env=environment)
    time.sleep(1)  # the servers are up; those with a short life have ended
    script.terminate()

    assert script.wait(timeout=10) == exit_code
