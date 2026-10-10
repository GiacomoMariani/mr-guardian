# PM Dashboard View

The PM dashboard view, the **Delivery Health** tab, summarizes review history in
terms of delivery status rather than raw merge request details. Below the status it
shows the [ETA note](api-eta-note.md) and the [weekly review](weekly-llm-review.md).

It groups stored reviews by `ticket_key` and treats the latest review for each
ticket as the current state.

The view covers the last 30 days. When the newest review is older than that, it covers
the 30 days up to the newest review, and the label shows that date.

## Status Model

| Status | Latest review risk |
|---|---|
| `fail` | `blocking` or `high` |
| `pass_with_warnings` | `warning` or `info` |
| `pass` | `none` |

Reviews without a ticket key do not count, except on the token card, which adds up
the AI calls of all merge request reviews in the window. Weekly and developer reviews
show their own tokens and cost.

Pass rate is the percentage of tickets that are not currently failing: `pass` plus
`pass_with_warnings`.

A ticket can be approved and still count as failing: approval is a separate decision. The
[lead view](lead-dashboard.md) shows for every ticket whether it is approved.

The PM view intentionally stays concise. The full report of a review, with its findings, is on
the **Agent Review** tab.
