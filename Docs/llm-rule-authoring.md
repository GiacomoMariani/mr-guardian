# LLM Rule Authoring

MR Guardian LLM rules are YAML rules with `type: llm`. They are used for
advisory review checks that need judgment over the diff, such as unnecessary
abstraction, unclear scope, or risky design changes.

LLM rules are separate from the optional LLM review summary. Rules can create
advisory findings. The review summary only explains the completed review result
and never changes findings, risk, counts, or scores.

LLM rules are never allowed to create blocking findings. Use deterministic rules
for checks that must block a Merge Request.

In a review report, an LLM rule's finding can be expanded to show the exact prompt behind
it, so reviewers see the instruction that produced the advisory finding:

![Expanded LLM finding in a review report, showing the rule's LLM prompt](assets/llm-rule-expanded-finding.png)

Every LLM rule declares an evaluation dimension:

- `coding` for implementation, runtime, design, maintainability, and Unity/C#/Python
  code concerns.
- `mr_structure` for MR readiness, scope, metadata, validation evidence, and
  reviewer context.

## Minimal Rule

```yaml
- id: PYTHON-DESIGN-LLM-001
  type: llm
  evaluation: coding
  enabled: true
  severity: info
  source: python-policy.yml#PYTHON-DESIGN-LLM-001
  description: Check whether the Python change adds unnecessary abstraction.
  prompt: |
    Review the provided Python diff for unnecessary abstraction,
    over-engineering, or unrelated scope.
    Only report issues grounded in the diff.
  parameters:
    inputs:
      include_diff: true
      include_changed_files: true
    output_contract:
      max_findings: 3
      allow_blocking: false
```

## Prompt Shape

Write prompts as review instructions, not as general policy essays.

Good prompts:

```text
Review the provided Python diff for unnecessary abstraction,
over-engineering, or unrelated scope.
Only report issues grounded in the diff.
```

```text
Review the Unity C# diff for gameplay changes that are hard to validate
manually or lack a clear test path.
Only report concrete concerns visible in the changed lines.
```

Avoid prompts like:

```text
Find all possible problems in this Merge Request.
```

```text
Make sure this code follows all best practices.
```

Those prompts are too broad and produce noisy findings.

## Files

Say which changed files make the rule worth asking. A rule without this setting is
asked for every change, and every call costs time and money:

```yaml
parameters:
  match:
    changed_files:
      - "Assets/**/*.cs"
```

When no changed file matches, the rule is not called and nothing is stored for it.
When the Unity project is in a sub-folder, a pattern may start with the project or with the
repository: `Assets/**/*.cs` and `Client/Assets/**/*.cs` find the same files.

Deterministic rules select their files with the same patterns:

| Pattern | Meaning |
|---|---|
| `*` | any text, also across folders: `Assets/*.cs` finds `Assets/Game/Hero.cs` |
| `**/` | any folders, or none: `Assets/**/*.cs` finds `Assets/Hero.cs` too |
| `?` | one character |
| `[abc]` | one of these characters. For a folder called `[Tools]`, write `[[]Tools]` |

Upper and lower case count: `*.png` does not find `Hero.PNG`.

## Inputs

LLM rules can choose which review context they receive:

```yaml
parameters:
  inputs:
    include_diff: true
    include_changed_files: true
```

Use `include_diff: true` when the rule needs line-level evidence.

Use `include_changed_files: true` when the rule needs scope or file-pattern
context.

Do not disable both unless the rule can operate from only the title and
description. Today, most LLM rules should keep both enabled.

Every prompt also holds the merge request's title and description. They go to the AI
provider together with the diff.

The diff in one prompt is limited to 200,000 characters. When a change is larger, code comes
first and small files come before large ones. The first code file that no longer fits is cut, and
everything after it is left out. The prompt names up to 200 of these files and the report up to
ten, and both say how many more there are.

The content of files that often hold passwords or keys is never sent: `.env*`, `*.env`, `*.pem`,
`*.key`, `*.p8`, `*.p12`, `*.pfx`, `*.ppk`, `*.jks`, `*.keystore`, `id_rsa*`, `id_dsa*`,
`id_ecdsa*`, `id_ed25519*`, `google-services.json` and `GoogleService-Info.plist`. The model sees
only their names, and the report does not mention that their content was held back.

## Output Contract

MR Guardian asks the LLM to return structured JSON and validates the response.
The YAML rule can limit how much output is accepted:

```yaml
parameters:
  output_contract:
    max_findings: 3
    allow_blocking: false
```

`max_findings` keeps reports readable. A good default is `3`.

`allow_blocking` must remain `false`. With any other value the rule does not run.

LLM output may include an `evaluation` value per finding. When it is omitted,
MR Guardian uses the YAML rule's configured evaluation. Invalid evaluation
values are rejected during output validation.

## Severity

Allowed severities are:

```text
high
warning
info
```

Do not use `blocking` for LLM rules. Policy loading rejects blocking LLM rules.

The severity in the YAML is also the highest one a finding of this rule can get. The model may
call a finding less severe, never more. An LLM rule can therefore never block a merge request.

Suggested defaults:

- `info` for design, scope, readability, and maintainability prompts.
- `warning` for prompts that identify concrete review risk.
- `high` only when the prompt is narrow and the finding is likely actionable.

## Mistakes in a Rule

A misspelt name or a wrong value under `parameters` does not stop the review. The report shows
"Rule could not run" with the reason, at the severity of the rule. The model is not asked, and the
finding costs no points.

A mistake in the rest of the rule, such as a missing `prompt`, makes the whole policy invalid: the
review stops and says why.

## Source

Use the YAML rule ID as the source reference:

```yaml
source: python-policy.yml#PYTHON-DESIGN-LLM-001
```

Markdown documents are human guidance only. Runtime code does not load Markdown
for LLM rules.

## Runtime Configuration

LLM rules run only when OpenAI is enabled:

```env
MR_GUARDIAN_LLM_PROVIDER=openai
MR_GUARDIAN_OPENAI_API_KEY=your_openai_api_key_here
MR_GUARDIAN_OPENAI_MODEL=gpt-6-luna
MR_GUARDIAN_OPENAI_TIMEOUT_SECONDS=30
MR_GUARDIAN_OPENAI_MAX_RETRIES=2
MR_GUARDIAN_LLM_SUMMARY_ENABLED=false
MR_GUARDIAN_LLM_SUMMARY_MAX_CHARS=700
```

If the provider is disabled or the API key is missing, LLM rules are skipped.

If OpenAI times out, rate-limits, or returns malformed JSON, MR Guardian reports
an advisory `info` note for the affected LLM rule and continues deterministic
review execution. The note says that a check is missing. It is not a problem in the
merge request, so it costs no points and the rule does not count as triggered.

The remaining AI calls of a review are skipped after three calls in a row without an answer (a
timeout, a lost connection, a server error or a rate limit), and at once after a rejected API key,
an unknown model or a used-up quota. An answer that cannot be used does not count.

## Authoring Checklist

- Use `type: llm`.
- Set `evaluation` to `coding` or `mr_structure`.
- Keep the rule `enabled` only when the prompt is ready for normal reports.
- Keep severity advisory: `info`, `warning`, or `high`.
- Make the prompt narrow and evidence-based.
- Include `Only report issues grounded in the diff.`
- Set `max_findings` to a small number, usually `3`.
- Set `match.changed_files` unless the rule is about every change.
- Keep `allow_blocking: false`.
- Test the rule with `python -m mr_guardian.cli.main review --base main --no-store`.
