"""One typed client for every OpenAI structured-output call.

The rule and summary features differ in their prompt and in the model they expect back.
Everything else lives here once: the lazy import, the shared client, the strict schema, the
outcome checks, the token usage and the error mapping.
"""

import json
import logging
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Protocol

from pydantic import AfterValidator, AliasPath, BaseModel, ConfigDict, Field, ValidationError
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaValue
from pydantic_core import core_schema

if TYPE_CHECKING:  # optional dependency, imported for real by the first call
    from openai import OpenAI
    from openai.types.responses import ResponseTextConfigParam

logger = logging.getLogger(__name__)

# One slow answer happens; three in a row mean the provider is down, or throttles for good.
MAX_FAILURES_IN_A_ROW = 3
MAX_ERROR_CHARS = 300


def encodable(text: str) -> str:
    """Replace half of a surrogate pair, which JSON may hold but SQLite and HTTP refuse."""
    return text.encode("utf-8", errors="replace").decode("utf-8")


ModelText = Annotated[str, AfterValidator(encodable)]
# No call has a billion tokens. A larger number is a mistake, and must not be priced.
TokenCount = Annotated[int, Field(ge=0, lt=10**9)]


class LlmTokenUsage(BaseModel):
    """Token usage reported by an LLM provider."""

    model_config = ConfigDict(frozen=True, validate_by_name=True, validate_by_alias=True)

    input_tokens: TokenCount | None = None
    output_tokens: TokenCount | None = None
    total_tokens: TokenCount | None = None
    cached_input_tokens: TokenCount | None = Field(  # already counted in input_tokens
        default=None,
        validation_alias=AliasPath("input_tokens_details", "cached_tokens"),
    )


class LlmError(Exception):
    """Base error for a failed LLM call. An unusable answer has cost tokens too."""

    usage: LlmTokenUsage | None = None


class LlmConfigurationError(LlmError):
    """Raised when the setup or the account must be fixed before any call can succeed."""


class LlmExecutionError(LlmError):
    """Raised when one provider request fails or its answer cannot be used."""


class LlmRateLimitError(LlmExecutionError):
    """Raised when the provider is throttling, so the same call can succeed later."""


class LlmUnavailableError(LlmExecutionError):
    """Raised when the provider gives no answer: a timeout, a lost connection or a 5xx."""


@dataclass(frozen=True)
class LlmAnswer[OutputT]:
    """A validated answer and the tokens it cost."""

    output: OutputT
    usage: LlmTokenUsage | None = None


class LlmRunner(Protocol):
    """What every LLM runner reports about itself."""

    @property
    def provider_name(self) -> str:
        """Return the configured provider name."""

    @property
    def model_name(self) -> str:
        """Return the configured model name."""


class StrictJsonSchema(GenerateJsonSchema):
    """JSON Schema dialect of OpenAI strict mode: every field is required, none has a default."""

    def field_is_required(
        self,
        field: core_schema.ModelField | core_schema.DataclassField | core_schema.TypedDictField,
        total: bool,
    ) -> bool:
        """Mark every field as required; optional values stay nullable."""
        return True

    def default_schema(self, schema: core_schema.WithDefaultSchema) -> JsonSchemaValue:
        """Describe the field without its default value."""
        return self.generate_inner(schema["schema"])


@dataclass(frozen=True)
class OutputContract[OutputT: BaseModel]:
    """What one feature tells the model, the typed answer it expects, and its name in errors."""

    model: type[OutputT]
    schema_name: str
    output_label: str
    request_label: str
    instructions: str | None = None

    def text_config(self) -> "ResponseTextConfigParam":
        """Return the Responses API setting that makes the provider enforce this contract."""
        return {
            "format": {
                "type": "json_schema",
                "name": self.schema_name,
                "schema": self.model.model_json_schema(schema_generator=StrictJsonSchema),
                "strict": True,
            }
        }

    def parse(self, raw_output: str) -> OutputT:
        """Validate raw model text, or raise ``ValueError`` with the reason it is unusable."""
        try:
            data = json.loads(raw_output)
        except json.JSONDecodeError as exc:
            msg = f"Invalid {self.output_label} JSON: {exc}"
            raise ValueError(msg) from exc

        try:
            return self.model.model_validate(data)
        except ValidationError as exc:
            msg = f"Invalid {self.output_label} structure: {exc}"
            raise ValueError(msg) from exc


class OpenAiStructuredRunner:
    """A configured OpenAI caller, shared between threads. Each feature adds one public method."""

    provider_name = "openai"
    max_concurrency = 4

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        timeout_seconds: float,
        max_retries: int,
    ) -> None:
        self.model_name = model
        self._api_key = api_key
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._client: OpenAI | None = None
        self._client_lock = threading.Lock()
        self._unusable: LlmError | None = None
        self._failures_in_a_row = 0

    def _complete[OutputT: BaseModel](
        self, contract: OutputContract[OutputT], *, prompt: str
    ) -> LlmAnswer[OutputT]:
        """Send one prompt and return the validated answer."""
        if self._unusable is not None:
            raise type(self._unusable)(str(self._unusable))
        try:
            response = self._openai_client().responses.create(
                model=self.model_name,
                instructions=contract.instructions,
                input=encodable(prompt),
                text=contract.text_config(),
                store=False,
            )
        except LlmConfigurationError:
            raise
        except Exception as exc:
            error = _provider_error(exc, request_label=contract.request_label, secret=self._api_key)
            self._stop_when_hopeless(error)
            raise error from exc

        self._failures_in_a_row = 0
        usage = _token_usage(response)
        try:
            return LlmAnswer(contract.parse(_answer_text(response)), usage)
        except Exception as exc:  # the SDK itself fails on some bodies, such as "output": null
            error = LlmExecutionError(_error_text(exc, self._api_key))
            error.usage = usage
            raise error from exc

    def _stop_when_hopeless(self, error: LlmError) -> None:
        """Skip the remaining calls once they can only fail, or only wait for a timeout."""
        if isinstance(error, LlmConfigurationError):
            self._unusable = error
        elif isinstance(error, (LlmUnavailableError, LlmRateLimitError)):
            self._failures_in_a_row += 1
            if self._failures_in_a_row >= MAX_FAILURES_IN_A_ROW:
                throttled = isinstance(error, LlmRateLimitError)
                reason = str(error) if throttled else "LLM provider is not answering."
                self._unusable = type(error)(f"{reason} The remaining calls were skipped.")
        else:
            self._failures_in_a_row = 0  # a refusal is an answer too

    def _openai_client(self) -> "OpenAI":
        """Create the SDK client once; every new one loads the CA certificates again."""
        with self._client_lock:
            if self._client is None:
                try:
                    from openai import OpenAI
                except ImportError as exc:
                    msg = "OpenAI support requires installing mr-guardian[ai]."
                    raise LlmConfigurationError(msg) from exc
                self._client = OpenAI(
                    api_key=self._api_key,
                    timeout=self._timeout_seconds,
                    max_retries=self._max_retries,
                )
            return self._client


def _token_usage(response: object) -> LlmTokenUsage | None:
    usage = getattr(response, "usage", None)
    if usage is None:
        return None
    try:
        return LlmTokenUsage.model_validate(usage, from_attributes=True)
    except ValidationError as exc:  # the answer is still good; only its price is unknown
        logger.warning("Ignoring the token usage an LLM provider reported: %s", exc)
        return None


def _answer_text(response: object) -> str:
    """Return the answer, or raise ``ValueError`` that says why the model gave none."""
    status = getattr(response, "status", None)
    if status not in {None, "completed"}:
        details = getattr(response, "incomplete_details", None) or getattr(response, "error", None)
        reason = getattr(details, "reason", None) or getattr(details, "message", None) or "unknown"
        msg = f"LLM answer is {status} (reason: {reason})."
        raise ValueError(msg)

    for item in getattr(response, "output", None) or ():
        for part in getattr(item, "content", None) or ():
            if getattr(part, "type", None) == "refusal":
                msg = f"LLM refused to answer: {part.refusal}"
                raise ValueError(msg)

    text = getattr(response, "output_text", None)
    if not isinstance(text, str) or not text.strip():
        msg = "LLM returned an empty answer."
        raise ValueError(msg)
    return text


def _provider_error(exc: Exception, *, request_label: str, secret: str) -> LlmError:
    """Translate an SDK exception into the error family callers handle."""
    status = getattr(exc, "status_code", None)
    if getattr(exc, "code", None) == "insufficient_quota":
        return LlmConfigurationError("LLM provider quota is used up; check the plan and billing.")
    detail = _error_text(exc, secret)
    if getattr(exc, "code", None) == "model_not_found":  # 404, or 403 without access to it
        return LlmConfigurationError(f"LLM model is not available: {detail}")
    if status in {401, 403}:
        return LlmConfigurationError("LLM provider rejected the API key.")
    if status == 429 or "ratelimit" in type(exc).__name__.lower():
        return LlmRateLimitError("LLM provider rate limit reached.")
    error_type = LlmUnavailableError if status is None or status >= 500 else LlmExecutionError
    return error_type(f"{request_label} provider request failed: {detail}")


def _error_text(exc: Exception, secret: str) -> str:
    """Return the reason; a gateway may send a whole web page, or repeat the key it was sent."""
    return truncate_text(str(exc).replace(secret, "[API key]"), MAX_ERROR_CHARS)


def truncate_text(text: str, max_chars: int) -> str:
    """Trim model text to a length limit, marking the cut with an ellipsis when it fits."""
    text = text.strip()
    if len(text) <= max_chars:
        return text
    if max_chars <= 3:
        return text[: max(0, max_chars)]
    return f"{text[: max_chars - 3].rstrip()}..."
