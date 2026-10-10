"""What a review report says, independent of how it is drawn.

The Markdown and HTML renderers both read this model, so they cannot disagree about what
blocks a merge or which checks were skipped. Each one words its own next steps.
"""

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from functools import cached_property
from itertools import groupby
from typing import Final, Literal, NamedTuple, Self

from mr_guardian.models.policy import ACTIONABLE_SEVERITIES, SEVERITY_RANK
from mr_guardian.models.review import Finding, FindingCounts, LlmReviewSummary, LlmRuleMetric

Verdict = Literal["blocked", "needs-review", "passed"]

# GitLab refuses a comment above 1,000,000 characters, and nobody reads 6,000 rows of one rule.
MAX_ROWS_PER_RULE: Final = 25
MAX_ERROR_CHARS: Final = 300  # older versions stored the whole error page of a gateway
READ_IT_YOURSELF: Final = (
    "Read the code that no rule could read. To let the rules read it, save it as UTF-8 text, not "
    "in Git LFS, and run the review again."
)


class MissingSection(NamedTuple):
    """One MR description section the author still has to add."""

    name: str
    finding: Finding


@dataclass(frozen=True)
class ReviewOutcome:
    """Everything a report states about one review."""

    findings: Sequence[Finding]
    counts: FindingCounts
    llm_metrics: Sequence[LlmRuleMetric] = ()

    @classmethod
    def build(
        cls,
        findings: Iterable[Finding],
        counts: FindingCounts,
        llm_metrics: Sequence[LlmRuleMetric],
    ) -> Self:
        """Sort the findings most severe first and keep the inputs together."""
        return cls(sorted(findings, key=_sort_key), counts, llm_metrics)

    @cached_property
    def verdict(self) -> Verdict:
        """Whether the change is blocked, needs a person, or passed."""
        if self.counts.blocking:
            return "blocked"
        return "needs-review" if self.review_items else "passed"

    @property
    def review_items(self) -> int:
        """How many findings a person should look at before the merge."""
        return self.counts.high + self.counts.warning + len(self.unread_code)

    @cached_property
    def unread_code(self) -> list[Finding]:
        """Notes about code that no rule could read."""
        return [item for item in self.findings if item.is_unread_code]

    @cached_property
    def actionable(self) -> list[Finding]:
        """Findings that ask for a change or a decision: all but ``info``."""
        return [item for item in self.findings if item.severity in ACTIONABLE_SEVERITIES]

    @cached_property
    def missing_sections(self) -> list[MissingSection]:
        """Every missing section, with the finding that asks for it."""
        return [
            MissingSection(name, item) for item in self.actionable for name in item.missing_sections
        ]

    @cached_property
    def other_blockers(self) -> list[Finding]:
        """Blocking findings that adding an MR section will not clear."""
        return [
            item
            for item in self.findings
            if item.severity == "blocking" and not item.missing_sections
        ]

    @cached_property
    def only_metadata(self) -> bool:
        """Whether new MR sections clear everything, so nothing is wrong in the code."""
        only_sections = all(item.missing_sections for item in self.actionable)
        return bool(self.actionable) and only_sections and not self.unread_code

    @cached_property
    def listed(self) -> list[Finding]:
        """Findings that get their own row; skipped LLM checks are collapsed into one."""
        return [item for item in self.findings if not item.is_skipped_llm_check]

    @cached_property
    def skipped_findings(self) -> list[Finding]:
        """Notes of LLM checks that were asked but gave no usable answer."""
        return [item for item in self.findings if item.is_skipped_llm_check]

    @cached_property
    def skipped_metrics(self) -> list[LlmRuleMetric]:
        """LLM calls that were made and failed."""
        return [m for m in self.llm_metrics if m.status != "succeeded" and m.was_attempted]

    @cached_property
    def completed_metrics(self) -> list[LlmRuleMetric]:
        """LLM calls that were answered."""
        return [m for m in self.llm_metrics if m.status == "succeeded" and m.was_attempted]

    @cached_property
    def not_evaluated(self) -> str:
        """Say that LLM rules never ran, so that silence is not read as approval."""
        waiting = [metric for metric in self.llm_metrics if not metric.was_attempted]
        if not waiting or self.completed_metrics:
            return ""
        reasons = (metric.error_message for metric in waiting if metric.error_message)
        reason = next(reasons, "No LLM provider is configured.").removesuffix(".")
        return f"{reason}, so {len(waiting)} advisory LLM rule(s) were not evaluated."

    @cached_property
    def skipped_rule_ids(self) -> list[str]:
        """The LLM rules whose check is missing, each named once."""
        return sorted(
            {metric.rule_id for metric in self.skipped_metrics}
            | {item.rule_id for item in self.skipped_findings}
        )

    @cached_property
    def skipped_reason(self) -> str:
        """Why LLM checks are missing, in words that fit after "returned"."""
        statuses = {metric.status for metric in self.skipped_metrics}
        if not statuses:  # stored without metrics: only the text of the findings is left
            limited = any("rate limit" in item.message.lower() for item in self.skipped_findings)
            return "a rate limit" if limited else "an unavailable result"
        if "rate_limited" in statuses:
            return "a rate limit"
        return "an error" if "failed" in statuses else "a skipped result"


def _sort_key(item: Finding) -> tuple[int, str, str, int, str]:
    return (
        SEVERITY_RANK[item.severity],
        item.rule_id,
        item.file_path.as_posix() if item.file_path is not None else "",
        item.line_number or 0,
        item.message,
    )


def cut_long_lists(findings: Iterable[Finding]) -> Iterator[tuple[list[Finding], int]]:
    """Yield the first findings of each rule, most severe first, and how many are left out."""
    for _, group in groupby(findings, lambda item: (item.severity, item.rule_id)):
        items = list(group)
        yield items[:MAX_ROWS_PER_RULE], len(items[MAX_ROWS_PER_RULE:])


def missing_summary(summary: LlmReviewSummary | None) -> str:
    """Say why the AI summary that was asked for is not there."""
    if summary is None or (summary.status == "succeeded" and summary.text):
        return ""
    reason = "empty answer" if summary.status == "succeeded" else summary.status.replace("_", " ")
    detail = f" - {summary.error_message[:MAX_ERROR_CHARS]}" if summary.error_message else "."
    return f"LLM summary unavailable: {reason}{detail}"


def join_names(names: Iterable[str]) -> str:
    """Join unique names as English: ``A``, ``A and B``, ``A, B, and C``."""
    *head, last = dict.fromkeys(names)
    if not head:
        return last
    separator = ", and " if len(head) > 1 else " and "
    return ", ".join(head) + separator + last


def short_list(names: Sequence[str]) -> str:
    """Join the first two names and count the rest."""
    shown = ", ".join(names[:2])
    return f"{shown} +{len(names) - 2} more" if len(names) > 2 else shown
