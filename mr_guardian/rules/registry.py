"""Registry for deterministic rules."""

from collections.abc import Iterable
from typing import Any

from mr_guardian.rules import (
    csharp_shape,
    mr_metadata,
    mr_ticket_key,
    size,
    tokens,
    unity_asset_memory,
    unity_code,
    unity_geometry_budget,
)
from mr_guardian.rules.base import DeterministicRule, RuleImplementation

DEFAULT_RULES: tuple[RuleImplementation[Any], ...] = (
    size.size_changed_files,
    size.changed_lines,
    size.changed_directories,
    size.ai_code_large_change,
    mr_metadata.required_section,
    mr_metadata.section_for_changed_files,
    mr_metadata.validation_for_changed_files,
    mr_metadata.tests_or_validation,
    mr_ticket_key.title_ticket_key,
    *tokens.TOKEN_RULES,
    csharp_shape.public_fields,
    csharp_shape.class_size,
    csharp_shape.method_size,
    csharp_shape.method_parameters,
    unity_code.event_subscription,
    unity_code.per_frame_allocation,
    unity_code.runtime_instantiation,
    unity_asset_memory.asset_memory,
    unity_geometry_budget.geometry_budget,
)


class RuleRegistry:
    """Deterministic rules, found by the ``implementation`` name policies use."""

    def __init__(self, rules: Iterable[DeterministicRule] = ()) -> None:
        self._rules: dict[str, DeterministicRule] = {}
        for rule in rules:
            self.register(rule)

    def register(self, rule: DeterministicRule) -> None:
        """Register a rule under its implementation name."""
        if rule.name in self._rules:
            msg = f"A deterministic rule is already registered as '{rule.name}'."
            raise ValueError(msg)
        self._rules[rule.name] = rule

    def get(self, name: str | None) -> DeterministicRule | None:
        """Return the rule with this implementation name."""
        return self._rules.get(name or "")


def default_rule_registry() -> RuleRegistry:
    """Return a registry holding every shipped deterministic rule."""
    return RuleRegistry(DEFAULT_RULES)
