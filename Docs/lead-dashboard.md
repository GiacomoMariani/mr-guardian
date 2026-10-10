# Lead Dashboard View

The lead dashboard view summarizes review iteration patterns by developer and
ticket.

It is intended for technical leads and senior reviewers who need to understand:

- how many review attempts each ticket needs
- whether review score is improving or declining
- which rules recur for each developer
- whether repeated review risk is coding-related or MR-structure-related

![Lead Review View — per-developer review requests, attempts, scores, and trend pills](assets/lead-dashboard-team-table.png)

## Time Window

The view covers the last days, 30 unless you choose another number. When the newest review is
older than that, the view covers the days up to that review, and the label shows its date. So a
project that is on hold still shows its last active days.

## Attempt Model

Each stored review run counts as one review attempt.

Attempts are grouped by:

- `developer_id`
- `ticket_key`

Reviews without a ticket key are excluded from per-ticket attempt averages and
reported separately as unlinked reviews.

## Approval Model

A ticket is `Approved` for a developer when one of their own reviews of it has been marked
final through the API. Otherwise it remains `Observed`. When two developers work on one
ticket, only the one with the final review sees it as `Approved`.

For approved tickets, the lead view reports:

- approved ticket count
- approved timestamp
- attempts to approval
- average attempts to approval across approved tickets

Attempts to approval counts the attempts with timestamps at or before the final
review. Observed tickets do not contribute to average attempts to approval.

A ticket that was reviewed in the window counts with all of its attempts, including those
from before the window.

## Trend Model

Trend direction is conservative. A developer's reviews are ordered oldest to newest and
split in half by count; the direction comes from the gap between the earlier-half and
later-half average scores. It is computed over the developer's **full review history**
(not the selected dashboard window), so a short window cannot flip it run to run.

| Condition | Direction |
|---|---|
| Fewer than 4 review runs | `insufficient_data` (shown as "Stable") |
| Later-half average more than **2.5** points above the earlier half | `improving` |
| Later-half average more than **2.5** points below the earlier half | `declining` |
| Gap within ±2.5 points | `stable` |

## Evaluation Dimensions

When review evaluations are stored, the view shows the average score and the
finding counts for:

- coding
- MR structure

These dimensions help leads separate implementation issues from review-process
issues.
