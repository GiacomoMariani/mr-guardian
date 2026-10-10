"""What the weekly and the developer LLM review have in common."""

from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from mr_guardian.models.review import Cost, Count

PeriodReviewResult = Literal["optimal", "on_track", "needs_attention", "at_risk", "blocked"]


def _non_empty(problem: str) -> AfterValidator:
    """Return a check that trims a text and refuses an empty one."""

    def check(value: str) -> str:
        clean_value = value.strip()
        if not clean_value:
            raise ValueError(problem)
        return clean_value

    return AfterValidator(check)


def _currency_code(value: str) -> str:
    clean_value = value.strip().upper()
    if len(clean_value) != 3 or not clean_value.isalpha():
        msg = "Currency must be a three-letter code."
        raise ValueError(msg)
    return clean_value


NonEmptyText = Annotated[str, _non_empty("Field must not be empty.")]
TextItems = list[Annotated[str, _non_empty("List items must not be empty.")]]
CurrencyCode = Annotated[str, AfterValidator(_currency_code)]


class PeriodReview(BaseModel):
    """An LLM's assessment of every review in one period."""

    model_config = ConfigDict(frozen=True)

    result: PeriodReviewResult
    score: int = Field(ge=1, le=100)
    summary: NonEmptyText
    ticket_count: Count
    approved_ticket_count: Count
    observed_ticket_count: Count
    blocking_review_count: Count
    high_risk_review_count: Count
    warning_review_count: Count
    info_review_count: Count
    top_risks: TextItems = Field(default_factory=list)
    recommended_actions: TextItems = Field(default_factory=list)
    provider: NonEmptyText
    model: NonEmptyText
    input_tokens: Count | None = None
    output_tokens: Count | None = None
    total_tokens: Count | None = None
    cached_input_tokens: Count | None = None  # part of input_tokens
    estimated_cost_usd: Cost | None = None
    cache_savings_usd: Cost | None = None  # already taken off the cost
    currency: CurrencyCode = "USD"

    @model_validator(mode="after")
    def _token_total_covers_both_directions(self) -> Self:
        if (
            self.input_tokens is not None
            and self.output_tokens is not None
            and self.total_tokens is not None
            and self.total_tokens < self.input_tokens + self.output_tokens
        ):
            msg = "total_tokens must be at least input_tokens plus output_tokens."
            raise ValueError(msg)
        return self
