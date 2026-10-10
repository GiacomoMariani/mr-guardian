# API Review Feeds

MR Guardian exposes a dedicated write endpoint for **each item** persisted with a
review run, so a review and its component data can be fed into the history database
independently. This complements `POST /reviews/import`, which writes a whole review in
one verbatim bundle.

Every endpoint below that writes is admin-only and requires `MR_GUARDIAN_ADMIN_TOKEN` (see
[Admin Token](#admin-token)). The `GET` endpoints need no token: whoever reaches the service can
read them, also the developer reviews with their names. The dashboard reads this data; it does
not write it.

## Create a review run

```http
POST /reviews
```

Creates one `review_runs` row from a verbatim [`ReviewRunCreate`](review-history-schema.md)
payload and returns the assigned `review_id`. Child collections may be supplied inline
or left empty and fed afterward through the per-component endpoints below. A record as the
Python API returns it (`ReviewRunRecord`) is accepted too; its `review_id` is ignored and a
new one is assigned. Any other field that the model does not have is refused with `400`, so a
misspelt name cannot get lost.

Request body (minimal — child collections omitted):

```json
{
  "review_scope": "import-review",
  "branch_name": "feature/TK-900-import",
  "developer_id": "Import Bot",
  "ticket_key": "TK-900",
  "policy_version": 1,
  "risk": "none",
  "blocking_count": 0,
  "high_count": 0,
  "warning_count": 0,
  "info_count": 0,
  "changed_file_count": 1,
  "changed_line_count": 5,
  "triggered_rule_ids": [],
  "generated_review_report": "# Imported review\n\nVerbatim body."
}
```

Response:

```json
{
  "status": "created",
  "review_id": 1,
  "ticket_key": "TK-900",
  "risk": "none",
  "score": 100,
  "is_final": false
}
```

`POST /reviews/import` is the same operation, retained as the named entry point for
porting an existing history database into a fresh deployment (it responds with
`"status": "imported"`).

## Per-component feeds

Each endpoint targets an existing `review_id`. The schema of each body matches the
corresponding field on [`ReviewRunCreate`](review-history-schema.md).

| Endpoint | Method | Body | Response count field |
|---|---|---|---|
| `/reviews/{review_id}/findings` | `POST` | array of `Finding` | `finding_count` |
| `/reviews/{review_id}/triggered-rules` | `POST` | array of strings | `triggered_rule_count` |
| `/reviews/{review_id}/evaluations` | `POST` | array of `ReviewEvaluation` | `evaluation_count` |
| `/reviews/{review_id}/policies` | `POST` | array of `ReviewPolicySummary` | `policy_count` |
| `/reviews/{review_id}/llm-metrics` | `POST` | array of `LlmRuleMetric` | `llm_metric_count` |
| `/reviews/{review_id}/llm-summary` | `PUT` | one `LlmReviewSummary` object | — |
| `/reviews/{review_id}/developer-profile` | `PUT` | one `LlmDeveloperProfile` object | — |

### Example — findings

```http
POST /reviews/1/findings
```

```json
[
  {
    "rule_id": "RULE-1",
    "severity": "warning",
    "message": "Avoid GetComponent in Update.",
    "source": "import#RULE-1",
    "evaluation": "coding",
    "rule_type": "deterministic",
    "file_path": "Assets/Scripts/Player.cs",
    "line_number": 42
  }
]
```

```json
{ "status": "stored", "review_id": 1, "finding_count": 1 }
```

### Example — developer profile

```http
PUT /reviews/1/developer-profile
```

```json
{
  "status": "succeeded",
  "provider": "openai",
  "model": "gpt-4.1-mini",
  "duration_ms": 400,
  "lookback_days": 30,
  "text": "Strong, consistent contributor."
}
```

```json
{ "status": "updated", "review_id": 1, "developer_profile_status": "succeeded" }
```

## Semantics

- **Idempotent replace.** The `POST` list feeds (findings, triggered-rules,
  evaluations, policies, llm-metrics) replace the entire stored set for that review on
  each call — re-feeding the same review is safe and never duplicates rows. An empty
  array clears that item. The `PUT` feeds (llm-summary, developer-profile) overwrite the
  single stored value.
- **Caller owns the parent totals.** The denormalized counts (`blocking_count`,
  `high_count`, `warning_count`, `info_count`) and `review_score` on the `review_runs`
  row are set only when the review is created (`POST /reviews` / `/reviews/import`).
  Feeding findings or evaluations afterward does **not** recompute them — keep the
  parent totals consistent in the creation payload.
- **Replacing evaluations** also clears their `triggered_rule_ids` children.
- **LLM cost.** Each LLM component payload may carry an optional `estimated_cost_usd`: items
  in `llm-metrics`, and the `llm-summary` / `developer-profile` objects. The review-level
  `estimated_cost_usd` on `review_runs` is **derived** — recomputed as the sum of the stored
  per-call costs whenever any LLM component is fed — so it is not read from the `POST
  /reviews` body. `currency` (default `USD`) is stored at the review level. The dashboard's
  token cards, its Trends tab and the visual report show these costs. `cached_input_tokens` and `cache_savings_usd`
  are optional next to every `estimated_cost_usd` of an LLM call.

## Sync a whole history

```http
POST /admin/sync
```

Sends reviews, weekly reviews, developer reviews and ETA notes in one bundle, which is applied
completely or not at all. The same bundle can be sent again: what the server has already is
replaced and keeps its ID, and only the rest is added. A weekly or developer review without
`created_at` gets the time of the request. `GET /admin/sync/schema` returns the JSON schema of the
bundle.

A merge request can have several stored reviews. Of time, commit and report text, two must be
equal to make a review the same one; otherwise it is another attempt and gets its own row. Two
missing commits count as equal, so attempts without a commit stay apart only if both their times
and their report texts differ. A review without an MR number is only compared with reviews of the
same developer on the same branch, and with another time it is always another review. One that is
sent without a time keeps the time it has on the server.

## Developer reviews

`POST /developer-llm-reviews/manual` stores the AI review of one developer over two weeks.
`GET /developer-llm-reviews?developer=<id>` lists them, `GET /developer-llm-reviews/{id}` returns
one, and `GET /developer-llm-reviews/schema` describes the body.

## Status of a webhook review

`GET /webhook-jobs/{job_id}` tells how a review that a GitLab webhook started is getting on:
`queued`, `waiting`, `running`, `succeeded` or `failed`. The job ID is in the answer to the
webhook. The status needs no token, so it names no folder of the server. The last 200 finished
jobs are kept, until the service restarts.

## Errors

| Status | Condition |
|---|---|
| `400` | Invalid JSON; wrong container type (`Expected JSON array payload.` / `Expected JSON object payload.`); a body that fails model validation (`Invalid <item> structure: ...`); or a non-positive review ID (`Review ID must be a positive integer.`). |
| `401` | Missing or invalid admin token. |
| `503` | `MR_GUARDIAN_ADMIN_TOKEN` is not configured on the server, or the history file is locked or cannot be used. |
| `404` | The target review ID does not exist. |

## Admin Token

Set this value in `.env` to enable write endpoints:

```env
MR_GUARDIAN_ADMIN_TOKEN=replace_with_a_private_admin_token
```

Requests must include:

```text
X-MR-Guardian-Admin-Token: replace_with_a_private_admin_token
```

If `MR_GUARDIAN_ADMIN_TOKEN` is empty, these write endpoints refuse every request
with `503`.
