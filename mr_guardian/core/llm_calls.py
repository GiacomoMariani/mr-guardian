"""Run one LLM call and record how it went.

LLM work is advisory: whatever goes wrong here becomes a stored status, never a failed review.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from time import perf_counter

from mr_guardian.core.llm_pricing import estimate_cache_savings_usd, estimate_cost_usd
from mr_guardian.models.review import LlmCallRecord, LlmSummaryStatus
from mr_guardian.summarizer_ai.structured_output import (
    LlmAnswer,
    LlmError,
    LlmRateLimitError,
    LlmRunner,
    LlmTokenUsage,
    encodable,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LlmCall[ResultT]:
    """One finished LLM call: its result when it worked, and its telemetry either way."""

    result: ResultT | None
    status: LlmSummaryStatus
    record: LlmCallRecord


def record_llm_call[ResultT](
    runner: LlmRunner, call: Callable[[], LlmAnswer[ResultT]]
) -> LlmCall[ResultT]:
    """Run ``call``, time it, price it and turn any failure into a status."""
    started_at = perf_counter()
    result: ResultT | None = None
    usage: LlmTokenUsage | None = None
    status: LlmSummaryStatus = "succeeded"
    error_message: str | None = None
    try:
        answer = call()
        result, usage = answer.output, answer.usage
    except LlmRateLimitError as exc:
        status, error_message = "rate_limited", str(exc)
    except LlmError as exc:
        status, error_message, usage = "failed", str(exc), exc.usage
    except Exception as exc:
        # Not a provider problem but a bug of ours: the review goes on, the traceback is kept.
        logger.exception("Unexpected error during an LLM call.")
        status, error_message = "failed", str(exc)

    usage = usage or LlmTokenUsage()
    record = LlmCallRecord(
        provider=runner.provider_name,
        model=runner.model_name,
        duration_ms=max(0, round((perf_counter() - started_at) * 1000)),
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        total_tokens=usage.total_tokens,
        cached_input_tokens=usage.cached_input_tokens,
        estimated_cost_usd=estimate_cost_usd(
            provider=runner.provider_name,
            model=runner.model_name,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cached_input_tokens=usage.cached_input_tokens,
        ),
        cache_savings_usd=estimate_cache_savings_usd(
            provider=runner.provider_name,
            model=runner.model_name,
            input_tokens=usage.input_tokens,
            cached_input_tokens=usage.cached_input_tokens,
        ),
        error_message=None if error_message is None else encodable(error_message),
    )
    return LlmCall(result, status, record)
