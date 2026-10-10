# MR Guardian Review

> **Verdict: `BLOCKED`** - 1 required action before merge
> Developer: `Dana \| Lead` | Files changed: **1** | Lines: **2** | Findings: **2**

| Blocking | High | Warning | Info |
|:--------:|:----:|:-------:|:----:|
| **1** | 0 | **1** | 0 |

## LLM Summary

**LLM score:** 40/100

> Fix it.

## 01 - Why this is blocked

This merge request has blocking findings that must be resolved before merge.

| Section | Rule | Severity | Source |
|---|---|---|---|
| Summary | `MR-META-001` | Warning | `unity-policy.yml#MR-META-001` |
| Test Plan | `MR-META-001` | Warning | `unity-policy.yml#MR-META-001` |
| Risk | `MR-META-001` | Warning | `unity-policy.yml#MR-META-001` |

| Severity | Rule | Detail | Type | Source |
|---|---|---|---|---|
| `Blocking` | `UNITY-INPUT-001` | Added line contains discouraged token: Input.GetKey(KeyCode.Space) (Assets/Hero.cs:12) | deterministic | `unity-policy.yml#UNITY-INPUT-001` |

## 02 - LLM usage

| Rule | Status | Duration | Tokens | Detail |
|---|---:|---:|---:|---|
| `UNITY-UI-LLM-001` | succeeded | 1.25s | 900 | - |

## 03 - All findings

| Severity | Rule | Detail | Type | Source |
|---|---|---|---|---|
| `Blocking` | `UNITY-INPUT-001` | Added line contains discouraged token: Input.GetKey(KeyCode.Space) (Assets/Hero.cs:12) | deterministic | `unity-policy.yml#UNITY-INPUT-001` |
| `Warning` | `MR-META-001` | Missing required sections: the Summary, Test Plan, and Risk sections | deterministic | `unity-policy.yml#MR-META-001` |

## Next steps

1. Resolve 1 blocking finding(s) before merge.
2. Add the Summary, Test Plan, and Risk sections to clear the metadata warnings.

<sub>**Policies evaluated:** `unity-policy.yml` (30 rules enabled, 1 disabled)</sub>
