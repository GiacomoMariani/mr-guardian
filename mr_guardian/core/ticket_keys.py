"""Ticket key extraction helpers."""

import logging
import re
from collections.abc import Iterable
from pathlib import Path

from pydantic import ValidationError

from mr_guardian.models.policy import PolicyRule
from mr_guardian.policies import PolicyLoadError
from mr_guardian.policies.catalog import load_rule_catalog
from mr_guardian.rules.mr_ticket_key import TicketKeyParameters

DEFAULT_TITLE_PATTERN = TicketKeyParameters().title_pattern

logger = logging.getLogger(__name__)


def ticket_key_pattern(rules: Iterable[PolicyRule]) -> re.Pattern[str]:
    """Return the title pattern the enabled ticket rule enforces, or the default one."""
    for rule in rules:
        if rule.enabled and rule.implementation == "mr_title_ticket_key":
            try:
                return TicketKeyParameters.model_validate(rule.parameters).title_pattern
            except ValidationError:  # the rule itself reports this in the review
                break
    return DEFAULT_TITLE_PATTERN


def configured_ticket_key_pattern(policy_directory: Path) -> re.Pattern[str]:
    """Return the ticket pattern of a policy folder, for reviews that load no policies."""
    try:
        return ticket_key_pattern(load_rule_catalog(policy_directory).values())
    except PolicyLoadError as exc:
        logger.warning("Using the default ticket pattern: %s", exc)
        return DEFAULT_TITLE_PATTERN


def extract_ticket_key_from_title(
    title: str,
    pattern: re.Pattern[str] = DEFAULT_TITLE_PATTERN,
) -> str | None:
    """Extract the first supported ticket key from an MR title."""
    match = pattern.search(title)
    return match.group() if match else None
