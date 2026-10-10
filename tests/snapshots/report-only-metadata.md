# MR Guardian Review

> **Verdict: `BLOCKED`** - 1 required action before merge
> Developer: `Dana \| Lead` | Files changed: **1** | Lines: **2** | Findings: **1**

| Blocking | High | Warning | Info |
|:--------:|:----:|:-------:|:----:|
| **1** | 0 | 0 | 0 |

## 01 - Why this is blocked

Every blocking and warning finding comes from **missing MR metadata sections** - not from the code itself. Add the required sections to the merge request description to clear the gate.

| Section | Rule | Severity | Source |
|---|---|---|---|
| Summary | `MR-META-001` | Blocking | `unity-policy.yml#MR-META-001` |
| Test Plan | `MR-META-001` | Blocking | `unity-policy.yml#MR-META-001` |
| Risk | `MR-META-001` | Blocking | `unity-policy.yml#MR-META-001` |

## 02 - All findings

| Severity | Rule | Detail | Type | Source |
|---|---|---|---|---|
| `Blocking` | `MR-META-001` | Missing required sections: the Summary, Test Plan, and Risk sections | deterministic | `unity-policy.yml#MR-META-001` |

## Next steps

1. Add the Summary, Test Plan, and Risk sections to the MR description to unblock the merge.

<sub>**Policies evaluated:** `unity-policy.yml` (30 rules enabled, 1 disabled)</sub>
