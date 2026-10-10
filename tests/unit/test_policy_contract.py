"""The YAML policies, the rule registry and the packaged copy must agree."""

from pathlib import Path

import pytest

from mr_guardian.models.policy import PolicyRule
from mr_guardian.models.review import FindingCounts
from mr_guardian.policies.loader import load_policy, policy_paths_from_directory
from mr_guardian.rules import RuleRegistry, default_rule_registry
from mr_guardian.rules.base import RuleImplementation
from tests.paths import PACKAGED_POLICIES, SOURCE_POLICIES

POLICY_FILES = policy_paths_from_directory(SOURCE_POLICIES)
RULES = [rule for path in POLICY_FILES for rule in load_policy(path).rules]
DETERMINISTIC = [rule for rule in RULES if rule.type == "deterministic"]


def test_there_are_policies_to_check() -> None:
    assert len(POLICY_FILES) == 2
    assert len({rule.id for rule in RULES}) == len(RULES)


@pytest.mark.parametrize("rule", DETERMINISTIC, ids=lambda rule: rule.id)
def test_every_deterministic_rule_has_an_implementation(rule: PolicyRule) -> None:
    assert default_rule_registry().get(rule.implementation) is not None


@pytest.mark.parametrize("rule_id", ["UNITY-EVENTS-001", "UNITY-PERF-GC-001", "UNITY-POOLING-001"])
def test_the_words_in_the_code_are_the_words_in_the_policy(rule_id: str) -> None:
    [rule] = [rule for rule in DETERMINISTIC if rule.id == rule_id]
    check = default_rule_registry().get(rule.implementation)
    assert isinstance(check, RuleImplementation)

    ours, shipped = check.parameters(), check.parameters.model_validate(rule.parameters)

    different = {name for name, value in ours if value != getattr(shipped, name)}
    assert different <= {"changed_files", "rarity"}


@pytest.mark.parametrize("path", POLICY_FILES, ids=lambda path: path.name)
def test_packaged_policy_is_the_source_policy(path: Path) -> None:
    assert load_policy(PACKAGED_POLICIES / path.name) == load_policy(path)


@pytest.mark.parametrize(
    ("counts", "risk"),
    [
        ({}, "none"),
        ({"info": 1}, "info"),
        ({"info": 9, "warning": 1}, "warning"),
        ({"warning": 9, "high": 1}, "high"),
        ({"high": 9, "blocking": 1}, "blocking"),
    ],
)
def test_risk_is_the_worst_severity_present(counts: dict[str, int], risk: str) -> None:
    assert FindingCounts(**counts).risk == risk


def test_two_checks_cannot_share_one_name() -> None:
    check = default_rule_registry().get("size_changed_files")
    assert check is not None

    with pytest.raises(ValueError, match="already registered as 'size_changed_files'"):
        RuleRegistry([check, check])
