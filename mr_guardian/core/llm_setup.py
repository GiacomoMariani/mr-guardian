"""Build the configured LLM runners from the runtime settings."""

import logging
from dataclasses import dataclass

from mr_guardian.config import Settings
from mr_guardian.summarizer_ai import (
    DisabledLlmRuleRunner,
    LlmReviewSummaryRunner,
    LlmRuleRunner,
    OpenAiLlmReviewSummaryRunner,
    OpenAiLlmRuleRunner,
)

logger = logging.getLogger(__name__)


class OpenAiReviewRunner(OpenAiLlmRuleRunner, OpenAiLlmReviewSummaryRunner):
    """Rules and summary on one client, so the summary knows when the rules gave up on OpenAI."""


@dataclass(frozen=True)
class LlmRunners:
    """The LLM runners one review uses."""

    rules: LlmRuleRunner
    summary: LlmReviewSummaryRunner | None = None


def build_llm_runners(settings: Settings) -> LlmRunners:
    """Create the rule and summary runners that the settings ask for."""
    provider = settings.llm_provider.strip().lower()
    if provider in {"", "disabled", "none"}:
        return LlmRunners(DisabledLlmRuleRunner())
    if provider == "openai" and settings.openai_api_key:
        runner = OpenAiReviewRunner(
            api_key=settings.openai_api_key,
            model=settings.openai_model,
            timeout_seconds=settings.openai_timeout_seconds,
            max_retries=settings.openai_max_retries,
        )
        return LlmRunners(runner, runner if settings.llm_summary_enabled else None)
    reason = (
        "MR_GUARDIAN_OPENAI_API_KEY is not set."
        if provider == "openai"
        else f"Unknown LLM provider '{provider}'."
    )
    logger.warning("LLM rules are switched on but will be skipped: %s", reason)
    return LlmRunners(DisabledLlmRuleRunner(reason))
