"""HTML rendering for Streamlit review reports."""

from collections.abc import Iterable, Iterator, Mapping, Sequence
from functools import cache
from html import escape
from importlib.resources import files
from pathlib import Path

from mr_guardian.models.history import ReviewRunRecord
from mr_guardian.models.policy import PolicyRule, Severity
from mr_guardian.models.review import Finding, FindingCounts, LlmReviewSummary, LlmRuleMetric
from mr_guardian.reporting.design_system import DesignTheme, css_variable_block, font_face_css
from mr_guardian.reporting.outcome import (
    MAX_ERROR_CHARS,
    READ_IT_YOURSELF,
    ReviewOutcome,
    cut_long_lists,
    join_names,
    missing_summary,
    short_list,
)

type RuleDetails = Mapping[str, PolicyRule]

TONES: dict[Severity, str] = {
    "blocking": "block",
    "high": "warn",
    "warning": "warn",
    "info": "info",
}
_NOT_STORED = '<p class="lede">The individual findings were not stored with this review.</p>'


def render_visual_review_report(
    run: ReviewRunRecord,
    *,
    theme: DesignTheme = "light",
    embedded: bool = False,
    rule_details: RuleDetails | None = None,
    developer_url: str | None = None,
) -> str:
    """Render one stored review run as a self-contained HTML report.

    ``embedded`` tightens the padding for the dashboard iframe. ``rule_details`` (rule ID to
    policy rule) makes each finding row expand to its rule's description and prompt; without
    it the rows stay static, as in standalone exports. ``developer_url`` links the name."""
    rules = rule_details or {}
    outcome = ReviewOutcome.build(run.findings, run.counts, run.llm_metrics)
    body = [
        _header(run, developer_url),
        _verdict(outcome),
        _llm_note(run),
        _stats(outcome.counts),
        _scope(run),
        _usage(run),
        _line(escape(outcome.not_evaluated)) if outcome.not_evaluated else "",
        "<main>",
        _blocked_section(outcome, rules) if outcome.counts.blocking else "",
        _skipped_section(outcome) if outcome.skipped_rule_ids else "",
        _findings_section(outcome, rules),
        "</main>",
        _footer(run, outcome),
    ]
    expandable = any(item.rule_id in rules for item in outcome.findings)
    return "\n".join(
        [
            "<!DOCTYPE html>",
            '<html lang="en">',
            "<head>",
            '<meta charset="UTF-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1.0">',
            "<title>MR Guardian Review</title>",
            f"<style>{_styles(theme)}</style>",
            "</head>",
            f'<body class="mg-{theme}{" mg-embedded" if embedded else ""}">',
            '<div class="sheet">',
            *body,
            "</div>",
            _FINDING_TOGGLE_SCRIPT if expandable else "",
            "</body>",
            "</html>",
        ]
    )


# One delegated listener, however many rows there are.
_FINDING_TOGGLE_SCRIPT = """<script>
(function () {
  document.addEventListener("click", function (event) {
    if (!event.target.closest) return;
    var row = event.target.closest("tr.frow[data-expandable]");
    if (!row) return;
    var open = row.classList.toggle("open");
    row.querySelector("button").setAttribute("aria-expanded", open);
  });
})();
</script>"""


@cache
def _styles(theme: DesignTheme) -> str:
    sheet = files("mr_guardian.reporting").joinpath("assets/report.css").read_text("utf-8")
    return "\n".join(
        [font_face_css(), css_variable_block(theme, selector=f"body.mg-{theme}"), sheet]
    )


def _header(run: ReviewRunRecord, developer_url: str | None) -> str:
    name = escape(run.developer_id)
    if developer_url:
        name = (
            f'<a class="dev-link" href="{escape(developer_url)}" '
            f'target="_blank" rel="noopener">{name}</a>'
        )
    total = len(run.findings) or sum(run.counts.model_dump().values())
    subject = "&nbsp;/&nbsp;".join(
        f"{label}&nbsp;-&nbsp;<b>{escape(value)}</b>"
        for label, value in (("Ticket", run.ticket_key), ("MR", run.mr_id))
        if value
    )
    return f"""
<header>
  <div class="brand">
    <div class="shield">MR</div>
    <div>
      <h1>MR Guardian Review</h1>
      <div class="sub">Automated Merge Request Gate</div>
    </div>
  </div>
  <div class="meta">
    {subject + "<br>" if subject else ""}
    Developer&nbsp;-&nbsp;<b>{name}</b><br>
    Files changed&nbsp;-&nbsp;<b>{run.changed_file_count}</b>
    &nbsp;/&nbsp;Lines&nbsp;-&nbsp;<b>{run.changed_line_count}</b><br>
    Findings&nbsp;-&nbsp;<b>{total}</b>
  </div>
</header>
"""


def _verdict(outcome: ReviewOutcome) -> str:
    if outcome.verdict == "blocked":
        count = outcome.counts.blocking
        headline = f"Merge blocked - {count} required {'action' if count == 1 else 'actions'}"
        tag = "BLOCKED"
    elif outcome.verdict == "needs-review":
        count = outcome.review_items
        headline = f"Needs review - {count} review {'item' if count == 1 else 'items'}"
        tag = "REVIEW"
    else:
        headline, tag = "Review passed - no required actions", "PASSED"
    return f"""
<div class="verdict {outcome.verdict}">
  <span class="dot"></span>
  <div class="v-text">
    <div class="v-label">Outcome</div>
    <div class="v-headline">{headline}</div>
  </div>
  <span class="v-tag">{tag}</span>
</div>
"""


def _llm_note(run: ReviewRunRecord) -> str:
    """The LLM-written summary, or why the one that was asked for is missing."""
    summary = run.llm_summary
    if problem := missing_summary(summary):
        return _line(escape(problem))
    if summary is None or not summary.text:
        return ""
    label = "AI summary" + (f" · {escape(summary.model)}" if summary.model else "")
    return f"""
<div class="llm-note">
  <div class="llm-note-label">{label}</div>
  <p class="llm-note-text">{escape(summary.text)}</p>
</div>
"""


def _stats(counts: FindingCounts) -> str:
    cells = "".join(
        f'<div class="stat {tone if getattr(counts, severity) else "muted"}">'
        f'<div class="n">{getattr(counts, severity)}</div>'
        f'<div class="l">{severity.capitalize()}</div></div>'
        for severity, tone in TONES.items()
    )
    return f'<div class="stats">{cells}</div>'


def _scope(run: ReviewRunRecord) -> str:
    names = [Path(policy.policy_path).name for policy in run.policy_summaries]
    policies = ", ".join(names) or f"policy version {run.policy_version}"
    return _line(
        f"Scope&nbsp;&nbsp;<b>{run.changed_file_count} file(s) changed</b>",
        f"{run.changed_line_count} line(s)",
        f"Policies: {escape(policies)}",
    )


def _usage(run: ReviewRunRecord) -> str:
    """Tokens and cost of reviewing this MR: LLM rules plus the AI summary.

    The developer profile describes a developer, not this MR, so it is left out."""
    summary = [run.llm_summary] if run.llm_summary else []
    calls: list[tuple[str, Sequence[LlmRuleMetric | LlmReviewSummary]]] = [
        ("LLM rules", run.llm_metrics),
        ("AI summary", summary),
    ]
    tokens = {label: sum(call.used_tokens for call in group) for label, group in calls}
    total = sum(tokens.values())
    if not total:
        return ""
    cost = round(sum(c.estimated_cost_usd or 0.0 for _, group in calls for c in group), 6)
    saved = round(sum(c.cache_savings_usd or 0.0 for _, group in calls for c in group), 6)
    currency = escape(run.currency)
    parts = " &middot; ".join(f"{label} {count:,}" for label, count in tokens.items() if count)
    return _line(
        f"Token usage&nbsp;&nbsp;<b>{total:,} tokens</b>",
        parts,
        *([f"{cost:.4f} {currency}"] if cost else []),
        *([f"{saved:.4f} {currency} saved by prompt caching"] if saved else []),
    )


def _line(*parts: str) -> str:
    return f'<div class="diffline">{"&nbsp;&nbsp;-&nbsp;&nbsp;".join(parts)}</div>'


def _section(title: str, body: str, tag: str = "") -> str:
    tag_html = f'<span class="rule-tag">{escape(tag)}</span>' if tag else ""
    return f"""
<section>
  <div class="s-head"><h2>{escape(title)}</h2>{tag_html}</div>
  {body}
</section>
"""


def _blocked_section(outcome: ReviewOutcome, rules: RuleDetails) -> str:
    if outcome.only_metadata:
        lede = (
            "Every blocking and warning finding comes from missing MR metadata "
            "sections - not from the code itself. Add the required sections to "
            "the merge request description to clear the gate."
        )
    else:
        lede = "This merge request has blocking findings that must be resolved before merge."
    body = f'<p class="lede">{lede}</p>' + _metadata_checklist(outcome)
    if outcome.other_blockers:
        body += _table(_finding_rows(outcome.other_blockers, rules))
    elif not outcome.missing_sections:
        body += _NOT_STORED
    blockers = dict.fromkeys(f.rule_id for f in outcome.findings if f.severity == "blocking")
    return _section("Why this is blocked", body, short_list(list(blockers)) or "Blocking")


def _metadata_checklist(outcome: ReviewOutcome) -> str:
    rows = "".join(
        f'<li class="{"x" if item.severity == "blocking" else "w"}">'
        f'<span class="mk">{"X" if item.severity == "blocking" else "!"}</span>'
        f'<span class="name">{escape(name)}</span>'
        f'<span class="code">{escape(item.rule_id)}</span>'
        f'<span class="sev">{item.severity.capitalize()}</span></li>'
        for name, item in outcome.missing_sections
    )
    return f'<ul class="check">{rows}</ul>' if rows else ""


def _skipped_section(outcome: ReviewOutcome) -> str:
    chips = "".join(f"<span>{escape(rule_id)}</span>" for rule_id in outcome.skipped_rule_ids)
    return _section(
        "Code analysis was not completed",
        f"""<div class="callout">
    <div class="ic">i</div>
    <div>
      <p>
        {len(outcome.skipped_rule_ids)} LLM-based check(s) did not complete because the
        provider (<b>{escape(_provider(outcome.skipped_metrics))}</b>) returned
        {outcome.skipped_reason}. A clean result here does <b>not</b> mean the changed
        code passed review; these rules should be re-run before merge.
      </p>
      <div class="skipped">{chips}</div>
    </div>
  </div>""",
    )


def _provider(metrics: Sequence[LlmRuleMetric]) -> str:
    if not metrics:
        return "LLM provider"
    provider = metrics[0].provider
    return f"{'OpenAI' if provider.lower() == 'openai' else provider} - {metrics[0].model}"


def _findings_section(outcome: ReviewOutcome, rules: RuleDetails) -> str:
    # Blocking rows already listed under "Why this is blocked" are not repeated. Metadata
    # blockers appear there as a checklist, so the full table still adds their detail.
    listed, title = outcome.listed, "All findings"
    if outcome.counts.blocking and not outcome.missing_sections:
        listed, title = [item for item in listed if item.severity != "blocking"], "Other findings"
        if not listed and not outcome.skipped_findings:
            return ""
    elif not outcome.findings and outcome.counts.risk != "none":
        return _section(title, _NOT_STORED)
    rows = list(_finding_rows(listed, rules))
    if outcome.skipped_findings:
        rows.append(
            f'<tr><td class="sevcol"><span class="pill info">Info x{len(outcome.skipped_findings)}'
            '</span></td><td><span class="rid">LLM skipped checks</span></td>'
            f"<td>LLM rules skipped - {_skipped_reason(outcome)}</td>"
            '<td><span class="type">llm</span></td><td><span class="type">multiple</span></td></tr>'
        )
    body = _table(rows) if rows else '<p class="lede">No findings were triggered.</p>'
    return _section(title, body, f"{len(listed) + len(outcome.skipped_findings)} total")


def _skipped_reason(outcome: ReviewOutcome) -> str:
    if outcome.skipped_reason == "a rate limit":
        return "provider rate limit reached"
    reason = outcome.skipped_findings[0].message.partition(": ")[2]
    return escape(reason[:MAX_ERROR_CHARS] or "provider unavailable")


def _table(rows: Iterable[str]) -> str:
    return f"""
<table>
  <thead>
    <tr><th>Severity</th><th>Rule</th><th>Detail</th><th>Type</th><th>Source</th></tr>
  </thead>
  <tbody>{"".join(rows)}</tbody>
</table>
"""


def _finding_rows(findings: Iterable[Finding], rules: RuleDetails) -> Iterator[str]:
    """Yield the rows of sorted findings; a rule that fires very often is cut short."""
    for shown, hidden in cut_long_lists(findings):
        yield from (_finding_row(item, rules) for item in shown)
        if hidden:
            text = f"and {hidden} more {escape(shown[0].rule_id)}"
            yield f'<tr><td></td><td colspan="4">{text}</td></tr>'


def _finding_row(item: Finding, rules: RuleDetails) -> str:
    rule = rules.get(item.rule_id)
    detail = _detail(item) + (f" ({item.location})" if item.location else "")
    rule_id = escape(item.rule_id)
    rid = (
        f'<button type="button" class="rid" aria-expanded="false">{rule_id}</button>'
        if rule
        else f'<span class="rid">{rule_id}</span>'
    )
    row = f"""
<tr{' class="frow" data-expandable="1"' if rule else ""}>
  <td class="sevcol">
    <span class="pill {TONES[item.severity]}">{item.severity.capitalize()}</span>
  </td>
  <td>{rid}</td>
  <td>{escape(detail)}</td>
  <td><span class="type">{item.rule_type or "unknown"}</span></td>
  <td><span class="type">{escape(item.source)}</span></td>
</tr>
"""
    return row + _rule_detail_row(rule) if rule else row


def _rule_detail_row(rule: PolicyRule) -> str:
    body = f'<p class="fd-desc">{escape(rule.description)}</p>'
    if rule.prompt:
        body += (
            '<div class="fd-prompt"><span class="fd-plabel">LLM prompt</span>'
            f"<pre>{escape(rule.prompt.strip())}</pre></div>"
        )
    return f'<tr class="fdetail"><td colspan="5"><div class="fd-body">{body}</div></td></tr>'


def _detail(item: Finding) -> str:
    names = item.missing_sections
    if not names:
        return item.message
    return f"Missing required {'section' if len(names) == 1 else 'sections'}: {join_names(names)}"


def _footer(run: ReviewRunRecord, outcome: ReviewOutcome) -> str:
    policies = [
        f"{Path(policy.policy_path).name} - {policy.enabled_rule_count} rules enabled"
        for policy in run.policy_summaries
    ] or [f"Policy version {run.policy_version}"]
    return f"""
<footer>
  <div class="pol">
    <b>POLICIES EVALUATED</b><br>
    {"<br>".join(map(escape, policies))}
  </div>
  <div class="pol right">
    <b>NEXT STEP</b><br>
    {"<br>".join(map(escape, _next_steps(outcome)))}
  </div>
</footer>
"""


def _next_steps(outcome: ReviewOutcome) -> Iterable[str]:
    """Say what to do about the worst findings, then about what was not checked.

    These are only words: no workflow routes or approves anything.
    """
    blocking = [name for name, item in outcome.missing_sections if item.severity == "blocking"]
    if blocking and outcome.other_blockers:
        yield (
            f"Add {join_names(blocking)} and resolve the other blocking finding(s) before this "
            "is assigned for review."
        )
    elif blocking:
        goal = "" if outcome.unread_code else " to unblock"
        yield f"Add {join_names(blocking)}{goal} before this is assigned for review."
    elif outcome.counts.blocking:
        yield "Resolve the blocking finding(s) before this is assigned for review."
    elif outcome.counts.high or outcome.counts.warning:
        yield "High and warning findings will be routed to the lead developer for sign-off."
    elif not (outcome.unread_code or outcome.skipped_rule_ids):
        yield "No immediate action required."
    if outcome.unread_code:
        yield READ_IT_YOURSELF
    if outcome.skipped_rule_ids:
        yield "Re-run when the LLM provider is available."
