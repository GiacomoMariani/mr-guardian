"""Resolve rule IDs to their policy definitions, for the rule chips of the dashboard."""

from collections import Counter
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from mr_guardian.models.policy import PolicyRule
from mr_guardian.policies.defaults import resolve_policy_directory
from mr_guardian.policies.loader import load_policies_from_directory


class RuleCatalogSummary(BaseModel):
    """Aggregate counts over a rule catalog."""

    model_config = ConfigDict(frozen=True)

    blocking: int
    by_type: dict[str, int]
    by_dimension: dict[str, int]


def load_rule_catalog(policy_directory: str | Path) -> dict[str, PolicyRule]:
    """Return a ``{rule_id: PolicyRule}`` map for every rule in the policy directory.

    The default folder without YAML stands for the packaged policies, as in a review.
    On duplicate IDs, the last file loaded wins.
    """
    with resolve_policy_directory(Path(policy_directory)) as resolved:
        policies = load_policies_from_directory(resolved)
    catalog: dict[str, PolicyRule] = {}
    for policy in policies:
        for rule in policy.rules:
            catalog[rule.id] = rule
    return catalog


def summarize_catalog(catalog: Mapping[str, PolicyRule]) -> RuleCatalogSummary:
    """Summarize a catalog by type and evaluation dimension."""
    rules = list(catalog.values())
    return RuleCatalogSummary(
        blocking=sum(rule.severity == "blocking" for rule in rules),
        by_type=dict(Counter(str(rule.type) for rule in rules)),
        by_dimension=dict(Counter(str(rule.evaluation) for rule in rules)),
    )
