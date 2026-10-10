"""The layering described in AGENTS.md, checked against the real imports."""

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.paths import PROJECT_ROOT

PACKAGE = PROJECT_ROOT / "mr_guardian"
APP = PROJECT_ROOT / "app"
DASHBOARD = sorted({*APP.rglob("*.py")} - {*APP.glob("api*.py")})
# A package may import itself and what is on a lower layer. Nothing else.
LAYER = {
    "models": 0,
    "config": 1,
    "policies": 1,
    "providers": 1,
    "reporting": 1,
    "rules": 1,
    "storage": 1,
    "summarizer_ai": 1,
    "core": 2,
    "cli": 3,
    "app": 3,
    # Libraries of one way to use the engine: the engine itself has to work without them.
    "typer": 2,
    "fastapi": 3,
    "starlette": 3,
    "streamlit": 3,
}


def imported_packages(path: Path) -> Iterator[str]:
    """Yield what one file imports that has a layer, wherever in the file it does so."""
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module:
            modules = [f"{node.module}.{alias.name}" for alias in node.names]
        elif isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        else:
            continue
        for module in modules:
            top, _, rest = module.partition(".")
            package = rest.partition(".")[0] if top == "mr_guardian" else top
            if package in LAYER:
                yield package


@pytest.mark.parametrize("path", sorted(PACKAGE.rglob("*.py")), ids=lambda path: path.stem)
def test_imports_only_point_down(path: Path) -> None:
    own = path.relative_to(PACKAGE).parts[0].removesuffix(".py")
    upward = {
        package
        for package in imported_packages(path)
        if package != own and LAYER[package] >= LAYER.get(own, 0)
    }
    assert not upward


@pytest.mark.parametrize("path", DASHBOARD, ids=lambda path: path.stem)
def test_the_dashboard_shows_results_and_never_reviews(path: Path) -> None:
    assert not {"rules", "providers", "summarizer_ai"} & {*imported_packages(path)}
