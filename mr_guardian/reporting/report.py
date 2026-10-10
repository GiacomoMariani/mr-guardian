"""Markdown review report, printed by the CLI and posted to GitLab."""

from collections.abc import Iterable, Iterator, Sequence

from mr_guardian.models.policy import SEVERITIES, Severity
from mr_guardian.models.review import Finding, FindingCounts, LlmReviewSummary, LlmRuleMetric
from mr_guardian.models.review_result import ReviewResult
from mr_guardian.reporting.markdown import cell, code, inline, quote
from mr_guardian.reporting.outcome import (
    READ_IT_YOURSELF,
    MissingSection,
    ReviewOutcome,
    cut_long_lists,
    join_names,
    missing_summary,
)

FINDING_HEADER = ("| Severity | Rule | Detail | Type | Source |", "|---|---|---|---|---|")


def render_review_report(result: ReviewResult) -> str:
    """Render a completed review result as a concise Markdown report."""
    engine = result.engine_result
    outcome = ReviewOutcome.build(engine.findings, engine.counts, engine.llm_metrics)
    verdict, reason = _verdict(outcome)
    commit = f"Commit: {code(result.commit_sha[:12])} | " if result.commit_sha else ""

    lines = [
        "# MR Guardian Review",
        "",
        f"> **Verdict: `{verdict}`** - {reason}",
        (
            f"> Developer: {code(result.developer_id)} | {commit}"
            f"Files changed: **{len(result.review_input.changed_files)}** | "
            f"Lines: **{result.review_input.changed_line_count}** | "
            f"Findings: **{len(outcome.findings)}**"
        ),
        "",
        "| Blocking | High | Warning | Info |",
        "|:--------:|:----:|:-------:|:----:|",
        f"| {' | '.join(_count_cells(outcome.counts))} |",
    ]
    if result.llm_summary is not None:
        lines += ["", "## LLM Summary", "", *_llm_summary(result.llm_summary)]

    sections: list[tuple[str, list[str]]] = []
    if outcome.counts.blocking:
        sections.append(("Why this is blocked", _blocked_section(outcome)))
    if outcome.skipped_rule_ids:
        sections.append(("Code analysis was not completed", _skipped_section(outcome)))
    if outcome.completed_metrics:
        sections.append(("LLM usage", _metric_table(outcome.completed_metrics)))
    elif outcome.not_evaluated:
        sections.append(("LLM usage", [inline(outcome.not_evaluated)]))
    sections.append(("All findings", _all_findings(outcome)))
    for number, (title, body) in enumerate(sections, start=1):
        lines += ["", f"## {number:02} - {title}", "", *body]

    lines += ["", "## Next steps", "", *_next_steps(outcome), "", _policy_footer(result)]
    return "\n".join(lines).rstrip()


def _verdict(outcome: ReviewOutcome) -> tuple[str, str]:
    if outcome.verdict == "blocked":
        count = outcome.counts.blocking
        return "BLOCKED", f"{count} required {'action' if count == 1 else 'actions'} before merge"
    if outcome.verdict == "needs-review":
        count = outcome.review_items
        return "NEEDS REVIEW", f"{count} review {'item' if count == 1 else 'items'} before merge"
    return "PASSED", "no required actions before merge"


def _count_cells(counts: FindingCounts) -> Iterable[str]:
    for severity in SEVERITIES:
        count = getattr(counts, severity)
        yield f"**{count}**" if count else "0"


def _llm_summary(summary: LlmReviewSummary) -> list[str]:
    if summary.status == "succeeded" and summary.text:
        score = [f"**LLM score:** {summary.score}/100", ""] if summary.score is not None else []
        return [*score, quote("\n".join(map(inline, summary.text.splitlines())))]
    return [inline(missing_summary(summary))]


def _blocked_section(outcome: ReviewOutcome) -> list[str]:
    if outcome.only_metadata:
        lede = (
            "Every blocking and warning finding comes from **missing MR metadata "
            "sections** - not from the code itself. Add the required sections to "
            "the merge request description to clear the gate."
        )
    else:
        lede = "This merge request has blocking findings that must be resolved before merge."
    lines = [lede]
    if outcome.missing_sections:
        lines += ["", *_metadata_table(outcome.missing_sections)]
    if outcome.other_blockers:
        lines += ["", *FINDING_HEADER, *_finding_rows(outcome.other_blockers)]
    return lines


def _metadata_table(sections: Sequence[MissingSection]) -> list[str]:
    return [
        "| Section | Rule | Severity | Source |",
        "|---|---|---|---|",
        *(
            f"| {cell(name)} | {code(item.rule_id)} | {_label(item.severity)} | "
            f"{code(item.source)} |"
            for name, item in sections
        ),
    ]


def _skipped_section(outcome: ReviewOutcome) -> list[str]:
    ids = outcome.skipped_rule_ids
    lines = [
        f"> **{len(ids)} LLM-based check(s) did not complete.** "
        f"The provider ({_provider(outcome.skipped_metrics)}) returned {outcome.skipped_reason}. "
        "A clean code result here does **not** mean the changed code passed review - re-run these "
        "checks before merge.",
        "",
        "Skipped rules: " + ", ".join(map(code, ids)),
    ]
    if outcome.skipped_metrics:
        lines += ["", *_metric_table(outcome.skipped_metrics)]
    return lines


def _provider(metrics: Sequence[LlmRuleMetric]) -> str:
    if not metrics:
        return "LLM provider"
    provider = metrics[0].provider
    return f"{'OpenAI' if provider.lower() == 'openai' else provider} - {code(metrics[0].model)}"


def _all_findings(outcome: ReviewOutcome) -> list[str]:
    if not outcome.findings:
        return ["No findings were triggered."]
    rows = [*FINDING_HEADER, *_finding_rows(outcome.listed)]
    if outcome.skipped_findings:
        rows.append(
            f"| `Info x{len(outcome.skipped_findings)}` | `LLM skipped checks` | "
            f"LLM rules skipped - {outcome.skipped_reason} | llm | multiple |"
        )
    return rows


def _finding_rows(findings: Iterable[Finding]) -> Iterator[str]:
    """Yield the rows of sorted findings; a rule that fires very often is cut short."""
    for shown, hidden in cut_long_lists(findings):
        yield from map(_finding_row, shown)
        if hidden:
            severity, rule_id = _label(shown[0].severity), code(shown[0].rule_id)
            yield f"| `{severity}` | {rule_id} | and {hidden} more | - | - |"


def _finding_row(item: Finding) -> str:
    detail = _detail(item) + (f" ({item.location})" if item.location else "")
    return (
        f"| `{_label(item.severity)}` | {code(item.rule_id)} | {cell(detail)} | "
        f"{item.rule_type or 'unknown'} | {code(item.source)} |"
    )


def _detail(item: Finding) -> str:
    names = item.missing_sections
    if not names:
        return item.message
    if len(names) == 1:
        return f"Missing required section: {names[0]}"
    return f"Missing required sections: the {join_names(names)} sections"


def _metric_table(metrics: Sequence[LlmRuleMetric]) -> list[str]:
    return [
        "| Rule | Status | Duration | Tokens | Detail |",
        "|---|---:|---:|---:|---|",
        *(
            f"| {code(metric.rule_id)} | {metric.status} | {metric.duration_ms / 1000:.2f}s | "
            f"{_tokens(metric)} | {cell(metric.error_message or '-')} |"
            for metric in metrics
        ),
    ]


def _tokens(metric: LlmRuleMetric) -> str:
    if metric.total_tokens is not None:
        return str(metric.total_tokens)
    known = [count for count in (metric.input_tokens, metric.output_tokens) if count is not None]
    return str(sum(known)) if known else "-"


def _next_steps(outcome: ReviewOutcome) -> list[str]:
    blocking = [name for name, item in outcome.missing_sections if item.severity == "blocking"]
    advisory = [name for name, item in outcome.missing_sections if item.severity != "blocking"]
    other_items = [
        item
        for item in outcome.actionable
        if item.severity != "blocking" and not item.missing_sections
    ]

    steps: list[str] = []
    if blocking:
        goal = "." if outcome.other_blockers or outcome.unread_code else " to unblock the merge."
        steps.append(f"Add {_sections(blocking)} to the MR description{goal}")
    if outcome.other_blockers:
        steps.append(f"Resolve {len(outcome.other_blockers)} blocking finding(s) before merge.")
    if advisory:
        steps.append(f"Add {_sections(advisory)} to clear the metadata warnings.")
    if other_items:
        steps.append("Resolve or explicitly acknowledge the high and warning findings.")
    if outcome.unread_code:
        steps.append(READ_IT_YOURSELF)
    if outcome.skipped_rule_ids:
        steps.append(
            "Re-run the review once the LLM provider is available so skipped checks can complete."
        )
    return [
        f"{number}. {step}"
        for number, step in enumerate(steps or ["No immediate action required."], start=1)
    ]


def _sections(names: Sequence[str]) -> str:
    noun = "section" if len(set(names)) == 1 else "sections"
    return f"the {inline(join_names(names))} {noun}"


def _policy_footer(result: ReviewResult) -> str:
    policies = [
        f"{code(policy.policy_path.name)} ({policy.enabled_rule_count} rules enabled"
        + (f", {policy.disabled_rule_count} disabled)" if policy.disabled_rule_count else ")")
        for policy in result.policy_results
    ]
    return f"<sub>**Policies evaluated:** {' | '.join(policies) or 'none'}</sub>"


def _label(severity: Severity) -> str:
    return severity.capitalize()
