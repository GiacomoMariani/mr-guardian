"""Load and validate YAML policy files."""

from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from mr_guardian.models.policy import Policy
from mr_guardian.models.validation import describe_error


class PolicyLoadError(Exception):
    """Base error for policy loading failures."""


class PolicyYamlError(PolicyLoadError):
    """Raised when a policy file contains invalid YAML."""


class PolicyValidationError(PolicyLoadError):
    """Raised when a policy file has an invalid structure."""


class _PolicyYaml(yaml.SafeLoader):
    """Refuse a repeated key: YAML keeps the last one, and the rules of the first are gone."""

    def compose_mapping_node(self, anchor: Any) -> yaml.MappingNode:
        node = super().compose_mapping_node(anchor)
        seen: set[tuple[str, str]] = set()
        for key, _ in node.value:
            if not isinstance(key, yaml.ScalarNode) or key.tag == "tag:yaml.org,2002:merge":
                continue
            if (key.tag, key.value) in seen:
                problem = f"the key '{key.value}' appears twice"
                raise yaml.composer.ComposerError(problem=problem, problem_mark=key.start_mark)
            seen.add((key.tag, key.value))
        return node


def load_policy(path: str | Path) -> Policy:
    """Load a policy YAML file from disk into typed models."""
    policy_path = Path(path)

    try:
        # Bytes, because YAML detects the encoding. The loader is a SafeLoader.
        raw_policy = yaml.load(policy_path.read_bytes(), Loader=_PolicyYaml)
    except OSError as exc:
        msg = f"Policy file '{policy_path}' could not be read: {exc}"
        raise PolicyLoadError(msg) from exc
    except (yaml.YAMLError, ValueError, RecursionError) as exc:  # ValueError: 2026-02-31
        msg = f"Invalid YAML in policy file '{policy_path}': {exc}"
        raise PolicyYamlError(msg) from exc

    if not isinstance(raw_policy, Mapping):
        msg = (
            f"Invalid policy structure in '{policy_path}': "
            "expected a YAML mapping at the top level."
        )
        raise PolicyValidationError(msg)

    try:
        return Policy.model_validate(raw_policy)
    except ValidationError as exc:
        problems = "; ".join(_problems(exc, raw_policy))
        msg = f"Invalid policy structure in '{policy_path}': {problems}"
        raise PolicyValidationError(msg) from exc


def _problems(exc: ValidationError, raw_policy: Mapping[str, Any]) -> Iterator[str]:
    """Name each rule by its ID: "rules.37" helps nobody in a file with 55 rules."""
    for error in exc.errors():
        match error["loc"]:
            case ("rules", int(index), *field):
                rule = raw_policy["rules"][index]
                rule_id = rule.get("id") if isinstance(rule, Mapping) else None
                yield describe_error(error, (f"rule {rule_id or f'number {index + 1}'}", *field))
            case place:
                yield describe_error(error, place)


def load_policies_from_directory(directory: str | Path) -> list[Policy]:
    """Load every YAML policy file from a directory."""
    return [load_policy(path) for path in policy_paths_from_directory(directory)]


def policy_paths_from_directory(directory: str | Path) -> list[Path]:
    """Return every YAML policy path from a directory."""
    policy_directory = Path(directory)
    return sorted(
        path
        for pattern in ("*.yml", "*.yaml")
        for path in policy_directory.glob(pattern)
        if path.is_file()
    )
