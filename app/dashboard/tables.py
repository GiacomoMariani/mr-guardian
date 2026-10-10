"""HTML table builders for the dashboard. Pure: models in, HTML out."""

from collections.abc import Mapping, Sequence
from types import MappingProxyType

from app.dashboard.formatting import (
    TREND_PILLS,
    cost_detail,
    developer_link,
    evaluation_label,
    format_amount,
    format_datetime,
    format_number,
    risk_tone,
    rule_source_url,
)
from app.streamlit_components import (
    Chip,
    TableCell,
    cell_chips,
    cell_link,
    cell_pill,
    cell_text,
    render_table,
)
from mr_guardian.models.history import (
    DailyActivity,
    ReviewRunRecord,
    TriggeredRuleStat,
    WeeklyCost,
)
from mr_guardian.models.lead_dashboard import LeadDeveloperSummary
from mr_guardian.models.policy import PolicyRule
from mr_guardian.models.review import RiskLevel

MAX_RULE_CHIPS = 4


def triggered_rules_table(stats: list[TriggeredRuleStat]) -> str:
    """List the rules with the number of times they fired."""
    return render_table(
        ["Rule", "Triggers"],
        [
            [
                cell_text(stat.rule_id, mono=True),
                cell_text(stat.trigger_count, align="right"),
            ]
            for stat in stats
        ],
        empty_message="No triggered rules have been stored yet.",
    )


def trend_table(points: Sequence[DailyActivity]) -> str:
    """List the findings and the LLM cost of each day."""
    return render_table(
        ["Date", "Blocking Findings", "Warning Findings", "Merge Request Cost"],
        [
            [
                cell_text(point.date, mono=True),
                cell_text(point.blocking_count, align="right"),
                cell_text(point.warning_count, align="right"),
                cell_text(cost_detail(point.estimated_cost_usd) or "-", align="right"),
            ]
            for point in points
        ],
        empty_message="No trend data is available yet.",
    )


def weekly_cost_table(weeks: Sequence[WeeklyCost]) -> str:
    """List what each week cost, split by what the LLM calls were for."""
    return render_table(
        [
            "Week From",
            "Merge Requests",
            "Weekly Review",
            "Developer Reviews",
            "Total (USD)",
            "Saved By Caching",
        ],
        [
            [
                cell_text(str(week.week_start), mono=True),
                *(
                    cell_text(format_amount(amount), align="right")
                    for amount in (
                        week.merge_requests_usd,
                        week.weekly_reviews_usd,
                        week.developer_reviews_usd,
                        week.total_usd,
                        week.cache_savings_usd,
                    )
                ),
            ]
            for week in weeks
        ],
        empty_message="No LLM cost is stored yet.",
    )


def recent_reviews_table(
    runs: list[ReviewRunRecord], place: Mapping[str, str] = MappingProxyType({})
) -> str:
    """List reviews of all developers; a name links to that developer's page."""
    return render_table(
        [
            "ID",
            "Timestamp",
            "Developer",
            "Ticket",
            "Final",
            "Score",
            "Risk",
            "Findings",
            "Scope",
        ],
        [
            [
                cell_text(run.review_id, align="right"),
                cell_text(format_datetime(run.timestamp), mono=True),
                cell_link(run.developer_id, developer_link(run.developer_id, place)),
                cell_text(run.ticket_key or "-", mono=True),
                _approval_pill(run.is_final),
                cell_text(run.review_score, align="right"),
                _risk_pill(run.risk),
                cell_text(
                    run.blocking_count + run.high_count + run.warning_count + run.info_count,
                    align="right",
                ),
                cell_text(run.review_scope),
            ]
            for run in runs
        ],
        empty_message="No review history has been stored yet.",
    )


def lead_developers_table(
    developers: list[LeadDeveloperSummary], place: Mapping[str, str] = MappingProxyType({})
) -> str:
    """Compare the developers; a name links to that developer's page."""
    return render_table(
        [
            "Developer",
            "Review Requests",
            "Tickets",
            "Avg Attempts",
            "Approved Tickets",
            "Avg Approval Attempts",
            "Avg Score",
            "Latest Review",
            "Trend",
            "Repeated Rules",
            "Unlinked Reviews",
        ],
        [
            [
                cell_link(developer.developer_id, developer_link(developer.developer_id, place)),
                cell_text(developer.review_request_count, align="right"),
                cell_text(developer.ticket_count, align="right"),
                cell_text(format_number(developer.average_attempts_per_ticket), align="right"),
                cell_text(developer.approved_ticket_count, align="right"),
                cell_text(
                    format_number(developer.average_attempts_to_approval),
                    align="right",
                ),
                cell_text(format_number(developer.average_score), align="right"),
                cell_text(format_datetime(developer.latest_review_at), mono=True),
                cell_pill(*TREND_PILLS[developer.trend_direction]),
                cell_text(developer.repeated_rule_count, align="right"),
                cell_text(developer.unlinked_review_count, align="right"),
            ]
            for developer in developers
        ],
        empty_message="No developer review history has been stored yet.",
    )


def lead_tickets_table(developer: LeadDeveloperSummary) -> str:
    """List one developer's tickets with the attempts each of them took."""
    return render_table(
        [
            "Ticket",
            "State",
            "Attempts",
            "Attempts To Approval",
            "First Review",
            "Latest Review",
            "Approved / Observed At",
            "Avg Score",
            "Latest Risk",
        ],
        [
            [
                cell_text(ticket.ticket_key, mono=True),
                _approval_pill(ticket.is_approved),
                cell_text(ticket.review_attempt_count, align="right"),
                cell_text(format_number(ticket.attempts_to_approval), align="right"),
                cell_text(format_datetime(ticket.first_review_at), mono=True),
                cell_text(format_datetime(ticket.latest_review_at), mono=True),
                cell_text(
                    format_datetime(ticket.approved_at or ticket.latest_review_at), mono=True
                ),
                cell_text(format_number(ticket.average_score), align="right"),
                _risk_pill(ticket.latest_risk),
            ]
            for ticket in developer.tickets
        ],
        empty_message="No ticket-linked reviews are available for this developer.",
    )


def lead_repeated_rules_table(developer: LeadDeveloperSummary) -> str:
    """List the rules that fired in more than one review of the developer."""
    return render_table(
        ["Rule", "Review Runs", "Latest Review"],
        [
            [
                cell_text(rule.rule_id, mono=True),
                cell_text(rule.review_run_count, align="right"),
                cell_text(format_datetime(rule.latest_review_at), mono=True),
            ]
            for rule in developer.repeated_rules
        ],
        empty_message="No repeated rules are visible for this developer.",
    )


def lead_evaluations_table(developer: LeadDeveloperSummary) -> str:
    """Compare the findings in a developer's code with those in the MR texts."""
    return render_table(
        [
            "Evaluation",
            "Reviews",
            "Avg Score",
            "Blocking",
            "High",
            "Warning",
            "Info",
        ],
        [
            [
                cell_text(evaluation_label(summary.evaluation)),
                cell_text(summary.review_count, align="right"),
                cell_text(format_number(summary.average_score), align="right"),
                cell_text(summary.counts.blocking, align="right"),
                cell_text(summary.counts.high, align="right"),
                cell_text(summary.counts.warning, align="right"),
                cell_text(summary.counts.info, align="right"),
            ]
            for summary in developer.evaluation_summaries
        ],
        empty_message="No coding or MR-structure evaluation data is available yet.",
    )


def developer_reviews_table(runs: list[ReviewRunRecord], catalog: Mapping[str, PolicyRule]) -> str:
    """List one developer's reviews; a rule the catalog knows links to its source."""
    return render_table(
        [
            "ID",
            "Timestamp",
            "Ticket",
            "Final",
            "Score",
            "Risk",
            "Blocking",
            "High",
            "Warnings",
            "Info",
            "Changed Files",
            "Changed Lines",
            "Rules",
        ],
        [
            [
                cell_text(run.review_id, align="right"),
                cell_text(format_datetime(run.timestamp), mono=True),
                cell_text(run.ticket_key or "-", mono=True),
                _approval_pill(run.is_final),
                cell_text(run.review_score, align="right"),
                _risk_pill(run.risk),
                cell_text(run.blocking_count, align="right"),
                cell_text(run.high_count, align="right"),
                cell_text(run.warning_count, align="right"),
                cell_text(run.info_count, align="right"),
                cell_text(run.changed_file_count, align="right"),
                cell_text(run.changed_line_count, align="right"),
                _rule_chips(run.triggered_rule_ids, catalog),
            ]
            for run in runs
        ],
        empty_message="No review runs are available for this developer.",
    )


def _rule_chips(rule_ids: list[str], catalog: Mapping[str, PolicyRule]) -> TableCell:
    """A rule the catalog knows links to its policy file and explains itself on hover."""
    chips = [
        Chip(rule_id, rule_source_url(rule.source), rule.description)
        if (rule := catalog.get(rule_id))
        else Chip(rule_id)
        for rule_id in rule_ids[:MAX_RULE_CHIPS]
    ]
    if hidden := len(rule_ids[MAX_RULE_CHIPS:]):
        chips.append(Chip(f"+{hidden} more"))
    return cell_chips(chips)


def _risk_pill(risk: RiskLevel) -> TableCell:
    return cell_pill(risk.title(), risk_tone(risk))


def _approval_pill(is_approved: bool) -> TableCell:
    if is_approved:
        return cell_pill("Approved", "pass")
    return cell_pill("Observed", "neutral")
