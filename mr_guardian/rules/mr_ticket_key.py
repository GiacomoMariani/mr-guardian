"""Ticket key check on the merge request title."""

import re
from collections.abc import Iterator

from pydantic import field_validator

from mr_guardian.models.policy import Word
from mr_guardian.rules.base import (
    RuleEvaluationContext,
    RuleParameters,
    Violation,
    implementation,
)


class TicketKeyParameters(RuleParameters):
    """What a ticket key looks like, and the review scopes that need one."""

    title_pattern: re.Pattern[str] = re.compile(r"\bTK-\d+\b")
    required_review_scopes: tuple[Word, ...] = ()

    @field_validator("title_pattern")
    @classmethod
    def _can_fail(cls, pattern: re.Pattern[str]) -> re.Pattern[str]:
        if pattern.search(""):
            msg = "accepts an empty title, so the rule could never report anything"
            raise ValueError(msg)
        return pattern


@implementation("mr_title_ticket_key", TicketKeyParameters)
def title_ticket_key(
    context: RuleEvaluationContext, parameters: TicketKeyParameters
) -> Iterator[Violation]:
    """Require a ticket key in the title, for the configured review scopes."""
    review_input = context.review_input
    scopes = parameters.required_review_scopes
    if scopes and review_input.review_scope not in scopes:
        return
    if not parameters.title_pattern.search(review_input.title):
        yield Violation(
            f"MR title must include a ticket key matching `{parameters.title_pattern.pattern}`."
        )
