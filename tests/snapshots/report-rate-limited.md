# MR Guardian Review

> **Verdict: `PASSED`** - no required actions before merge
> Developer: `Dana \| Lead` | Files changed: **1** | Lines: **2** | Findings: **1**

| Blocking | High | Warning | Info |
|:--------:|:----:|:-------:|:----:|
| 0 | 0 | 0 | **1** |

## 01 - Code analysis was not completed

> **1 LLM-based check(s) did not complete.** The provider (OpenAI - `m`) returned a rate limit. A clean code result here does **not** mean the changed code passed review - re-run these checks before merge.

Skipped rules: `UNITY-UI-LLM-001`

| Rule | Status | Duration | Tokens | Detail |
|---|---:|---:|---:|---|
| `UNITY-UI-LLM-001` | rate_limited | 1.25s | - | 429 |

## 02 - All findings

| Severity | Rule | Detail | Type | Source |
|---|---|---|---|---|
| `Info x1` | `LLM skipped checks` | LLM rules skipped - a rate limit | llm | multiple |

## Next steps

1. Re-run the review once the LLM provider is available so skipped checks can complete.

<sub>**Policies evaluated:** `unity-policy.yml` (30 rules enabled, 1 disabled)</sub>
