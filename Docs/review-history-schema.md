# Review History JSON Schema

MR Guardian stores review history in SQLite and exposes it through typed Python models. The main application shape is `ReviewRunRecord`.

SQLite may store nested values across related tables or columns, while application code exposes them as one typed object. Use `GET /reviews/schema` to read the generated JSON schema for the current stored review record model.

## Current Stored Review Shape

```json
{
  "review_id": 12,
  "timestamp": "2026-05-29T10:57:04+00:00",
  "review_scope": "gitlab-webhook",
  "branch_name": "main",
  "developer_id": "Jane Developer",
  "ticket_key": "TK-234",
  "is_final": true,
  "policy_version": 1,
  "risk": "blocking",
  "review_score": 43,
  "blocking_count": 1,
  "high_count": 0,
  "warning_count": 4,
  "info_count": 2,
  "changed_file_count": 6,
  "changed_line_count": 229,
  "triggered_rule_ids": ["MR-META-001"],
  "findings": [
    {
      "rule_id": "MR-META-001",
      "severity": "blocking",
      "message": "MR metadata is missing required section(s): Test Plan.",
      "source": "unity-policy.yml#MR-META-001",
      "evaluation": "mr_structure",
      "rule_type": "deterministic",
      "file_path": null,
      "line_number": null
    }
  ],
  "generated_review_report": "# MR Guardian Review\n\n...",
  "mr_id": "42",
  "commit_sha": "abc123"
}
```

Trimmed for brevity: the nested `evaluations`, `llm_metrics`, `llm_summary`,
`developer_profile`, and `policy_summaries` blocks are described in the Field Reference
below. Call `GET /reviews/schema` for the full generated JSON schema.

## Field Reference

| Field | Type | Nullable | Source | Meaning |
|---|---:|:---:|---|---|
| `review_id` | integer | no | derived | SQLite primary key for the stored run. |
| `timestamp` | datetime string | no | derived or supplied | Review storage timestamp. Manual reviews may supply it; otherwise storage sets it. |
| `review_scope` | string | no | supplied | Origin or target of the review, such as `local-all-policies`, `gitlab-webhook`, or `manual-review`. |
| `project_name` | string | legacy | migrated | Older SQLite databases may contain `project_name`; current typed records use `review_scope`. |
| `branch_name` | string | no | supplied | Base branch or branch reference reviewed against. |
| `mr_id` | string | yes | supplied | Merge request ID or IID when available. A blank text here, in `commit_sha` or in `ticket_key` is stored as `null`. |
| `commit_sha` | string | yes | supplied | Commit SHA when available. |
| `developer_id` | string | no | supplied | Developer identity associated with the review. GitLab reviews use MR author data. |
| `ticket_key` | string | yes | derived | Ticket key extracted from title, for example `TK-234`. |
| `is_final` | boolean | no | supplied or API-updated | Whether this stored review is the final review for its ticket. At most one ticket-linked review per ticket should be final. |
| `policy_version` | integer | no | supplied | Policy version from the evaluated YAML policy set. It may be a date and time, such as `20260601123000`. |
| `risk` | enum | no | derived or validated | Overall review risk: `none`, `info`, `warning`, `high`, or `blocking`. |
| `review_score` | integer | no | derived | Deterministic score from review counts, constrained to `0..100`. A check that did not happen takes no points. |
| `estimated_cost_usd` | number | yes | derived | Rolled-up estimated USD cost of all LLM calls in the run (sum of per-call costs); `null` when nothing is priced. Shown on the dashboard's token cards, in Trends, and in the visual report. |
| `currency` | string | no | derived | Currency for the cost fields; defaults to `USD`. |
| `blocking_count` | integer | no | derived or validated | Count of blocking findings. |
| `high_count` | integer | no | derived or validated | Count of high findings. |
| `warning_count` | integer | no | derived or validated | Count of warning findings. |
| `info_count` | integer | no | derived or validated | Count of info findings. |
| `changed_file_count` | integer | no | derived or supplied | Number of changed files in scope. |
| `changed_line_count` | integer | no | derived or supplied | Number of changed diff lines in scope. |
| `findings` | array | no | derived or supplied | Structured findings with rule ID, severity, message, source, evaluation, type, and optional location. |
| `triggered_rule_ids` | string array | no | derived | Rule IDs that found a problem. A check that did not happen (a rule that could not run, a skipped LLM rule, a "Not checked" note) is listed in `findings` only. |
| `evaluations` | array | no | derived or validated | MR-level summaries for `coding` and `mr_structure`. |
| `llm_metrics` | array | no | LLM-generated metadata | Per-LLM-rule status, duration, token usage, estimated cost, and error details. |
| `llm_summary` | object | yes | LLM-generated | Optional per-review LLM note and score. |
| `llm_summary.score` | integer | yes | LLM-generated | Advisory LLM score for the review, stored in SQLite as `llm_summary_score`. |
| `developer_profile` | object | yes | LLM-generated | Optional profile snapshot for the review's developer over its own `lookback_days`. |
| `policy_summaries` | array | no | derived | Evaluated policy files and enabled/disabled rule counts. |
| `generated_review_report` | string | no | generated or supplied | Rendered Markdown report stored verbatim. |

## SQLite Mapping Notes

The typed model is the integration contract. SQLite storage uses tables and columns optimized for querying:

- `review_runs` stores scalar review fields, the `is_final` marker, generated report text, LLM summary columns, developer profile columns, and cost columns (`estimated_cost_usd` rollup + `currency`, plus `llm_summary_estimated_cost_usd` and `developer_profile_estimated_cost_usd`). Every LLM call also has `cached_input_tokens` and `cache_savings_usd` (with the same prefix in `review_runs`): the input tokens read from the provider's prompt cache, and what they would have cost on top. Both are `null` when the provider did not report them, and the saving is already taken off the cost. A surcharge for writing to the cache is not counted.
- `triggered_rules` stores top-level triggered rule IDs.
- `review_findings` stores structured findings.
- `review_policies` stores evaluated policy summaries.
- `review_llm_rule_metrics` stores per-rule LLM runtime, token, and estimated-cost metadata.
- `review_evaluations` stores coding and MR-structure summary rows.
- `review_evaluation_triggered_rules` stores rule IDs attached to each evaluation summary.
- `weekly_llm_reviews` stores externally supplied weekly LLM dashboard summaries,
  including result, score, weekly counts, risks, actions, tokens, and estimated cost.
- `developer_llm_reviews` stores the same for one developer and two weeks.
- `dashboard_eta_notes` stores every ETA note; the newest one is shown.

Nested values returned by the application are reconstructed from those tables.

A history file from an older version is upgraded once, when it is opened: times are rewritten in
UTC, and negative or impossible numbers and blank ticket keys are cleared. The upgrade is applied
completely or not at all.

## Notes About What A Review Did Not See

These findings are stored with severity `info`. They cost no points and are no triggered rules.
Their message starts with "Not checked". Files with the same cause share one finding, which names
the first ten:

| Rule ID | Meaning |
|---|---|
| `UNREAD-CODE` | No rule could read this code: it is not saved as UTF-8 text, or it is stored in Git LFS. The review needs a human reader, and `--fail-on` fails. |
| `NOT-ADDED` | There is new code that was not added to Git yet, so no diff shows it. |
| `BRANCH-POINT` | The checkout does not hold the commit where the branch started, so the review also contains what others changed. |
| `AI-PARTLY-READ` | The change is too large, so the AI did not read all of it. |

A rule that could not check one file, for example a mesh in Git LFS, adds such a note under its
own rule ID.

## Schema Endpoint

```text
GET /reviews/schema
```

This endpoint returns the generated JSON schema for `ReviewRunRecord`.

Manual review submission uses a different schema:

```text
GET /reviews/manual/schema
```

Weekly LLM dashboard review ingestion uses its own schema:

```text
GET /weekly-llm-reviews/schema
POST /weekly-llm-reviews/manual
```

See `Docs/weekly-llm-review.md` for the weekly payload shape and validation rules.
