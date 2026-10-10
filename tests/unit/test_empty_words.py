"""An empty word in a policy is refused: it would switch a rule off, or report every line."""

from collections.abc import Iterator
from typing import Any, get_origin

import pytest
from pydantic import AliasChoices, ValidationError

from mr_guardian.models.policy import LlmFileFilter
from mr_guardian.rules.base import RuleImplementation, RuleParameters
from mr_guardian.rules.registry import DEFAULT_RULES


def word_lists(parameters: type[RuleParameters]) -> Iterator[list[str]]:
    """Yield the keys that lead to each list of words a rule reads from its policy."""
    for name, field in parameters.model_fields.items():
        if get_origin(field.annotation) is tuple:
            alias = field.validation_alias or name
            for choice in alias.choices if isinstance(alias, AliasChoices) else [alias]:
                yield [choice] if isinstance(choice, str) else [str(key) for key in choice.path]


@pytest.mark.parametrize(
    ("rule", "keys"),
    [
        pytest.param(rule, keys, id=f"{rule.name}-{'.'.join(keys)}")
        for rule in DEFAULT_RULES
        for keys in word_lists(rule.parameters)
    ],
)
def test_no_rule_accepts_an_empty_word(rule: RuleImplementation[Any], keys: list[str]) -> None:
    parameters: Any = [""]
    for key in reversed(keys):
        parameters = {key: parameters}

    with pytest.raises(ValidationError, match="at least 1 character"):
        rule.parameters.model_validate(parameters)


def test_an_ai_rule_refuses_an_empty_pattern_too() -> None:
    with pytest.raises(ValidationError, match="at least 1 character"):
        LlmFileFilter.model_validate({"changed_files": [""]})
