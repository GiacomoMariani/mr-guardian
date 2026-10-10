"""LLM rules are only asked about changes they are meant for: every call costs money."""

from pathlib import Path

import pytest
import yaml

from mr_guardian.core.engine import run_review
from mr_guardian.models.policy import Policy, PolicyRule
from mr_guardian.models.review import Finding
from mr_guardian.models.review_input import ChangedFile, ReviewInput
from mr_guardian.rules import default_rule_registry
from mr_guardian.summarizer_ai import LlmAnswer

SHIPPED_POLICIES = sorted((Path(__file__).parents[2] / "sources" / "yaml").glob("*.yml"))


class CountingRunner:
    """Stands in for the AI provider and counts the questions."""

    max_concurrency = 1

    provider_name = "fake"
    model_name = "fake"

    def __init__(self) -> None:
        self.asked: list[str] = []

    def evaluate(self, *, rule: PolicyRule, review_input: ReviewInput) -> LlmAnswer[list[Finding]]:
        self.asked.append(rule.id)
        return LlmAnswer([])


def llm_rule(**match: object) -> dict[str, object]:
    return {
        "id": "TEAM-LLM-001",
        "type": "llm",
        "enabled": True,
        "severity": "info",
        "source": "team.yml#TEAM-LLM-001",
        "description": "Ask about shaders.",
        "prompt": "Look at the shaders.",
        "parameters": {"match": match} if match else {},
    }


def questions(path: str, *rules: dict[str, object], checkout: Path | None = None) -> list[str]:
    runner = CountingRunner()
    run_review(
        policy=Policy.model_validate({"version": 1, "rules": list(rules)}),
        review_input=ReviewInput(
            base_ref="main",
            changed_files=[ChangedFile(path=Path(path), status="modified", hunks=[])],
        ),
        rule_registry=default_rule_registry(),
        llm_rule_runner=runner,
        repo_root=checkout,
    )
    return runner.asked


@pytest.mark.parametrize(("path", "asked"), [("Assets/Water.shader", True), ("README.md", False)])
def test_rule_is_asked_only_when_one_of_its_files_changed(path: str, asked: bool) -> None:
    rule = llm_rule(changed_files=["Assets/**/*.shader"])

    assert questions(path, rule) == (["TEAM-LLM-001"] if asked else [])


@pytest.mark.parametrize("folder", ["", "Client/"])
def test_filter_finds_a_unity_project_in_a_subfolder(tmp_path: Path, folder: str) -> None:
    marker = tmp_path / "Client" / "ProjectSettings" / "ProjectVersion.txt"
    marker.parent.mkdir(parents=True)
    marker.touch()
    rule = llm_rule(changed_files=[f"{folder}Assets/**/*.shader"])

    assert questions("Client/Assets/Water.shader", rule, checkout=tmp_path) == ["TEAM-LLM-001"]
    assert questions("Tools/Assets/Water.shader", rule, checkout=tmp_path) == []


def test_rule_without_files_is_asked_about_every_change() -> None:
    assert questions("README.md", llm_rule()) == ["TEAM-LLM-001"]


def test_a_rule_with_a_misspelt_filter_is_not_asked_about_everything() -> None:
    assert questions("Assets/Water.shader", llm_rule(changed_file=["Assets/**/*.shader"])) == []


def test_a_readme_change_asks_one_question_with_the_shipped_policies() -> None:
    rules = [
        rule
        for path in SHIPPED_POLICIES
        for rule in yaml.safe_load(path.read_text(encoding="utf-8"))["rules"]
        if rule["type"] == "llm"
    ]

    assert questions("README.md", *rules) == ["AI-CODE-LLM-001"]
