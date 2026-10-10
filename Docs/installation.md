# Installation

Use Python 3.12 or newer.

## Install

From the repository root, install with the extras you need. Extras are additive — combine
them with commas (e.g. `".[dashboard,ai]"`).

| Extra | Command | Adds |
|---|---|---|
| _(none)_ | `python -m pip install -e .` | CLI runtime only |
| `dashboard` | `python -m pip install -e ".[dashboard]"` | Streamlit dashboard |
| `server` | `python -m pip install -e ".[server]"` | FastAPI / Uvicorn webhook + manual-review service |
| `ai` | `python -m pip install -e ".[ai]"` | OpenAI-backed LLM rules |
| `dev` | `python -m pip install -e ".[dev]"` | Everything above, plus test, lint, and type-check tools |
| `all` | `python -m pip install -e ".[all]"` | Everything except `dev` tools |

**Recommended for local development** (everything):

```bash
python -m pip install -c constraints.txt -e ".[dev]"
```

The minimal install also exposes the `mr-guardian` console script:

```bash
python -m pip install -e .
mr-guardian review --base main
```

Installed packages include default YAML policies. When `sources/yaml` exists in the
current project MR Guardian uses those repo-local policies; when it is missing or empty it
falls back to packaged defaults. Set `MR_GUARDIAN_POLICY_DIR` or pass `--policy-dir` to use
team-specific policies.

On Windows, if `mr-guardian` is not found after installation, add the Python Scripts
directory shown by pip to your user `PATH`:

```powershell
[Environment]::SetEnvironmentVariable(
  "Path",
  [Environment]::GetEnvironmentVariable("Path", "User") + ";$env:APPDATA\Python\Python314\Scripts",
  "User"
)
```

Then close and reopen PowerShell.

## Requirements Files

Editable extras are preferred while developing. For environments that use
`pip install -r`, each extra has a requirements file that points to it:

| Requirements file | Matches |
|---|---|
| `requirements.txt` | base CLI |
| `requirements-dev.txt` | `dev` |
| `requirements-dashboard.txt` | `dashboard` |
| `requirements-server.txt` | `server` |
| `requirements-ai.txt` | `ai` |
| `requirements-all.txt` | `dev`, which includes all extras |

```bash
python -m pip install -r requirements-all.txt
```

`constraints.txt` holds the exact versions the test suite passes with. The Docker image and the
CI use it too, so a new release of a dependency cannot reach the server untested. To update:
raise the versions, run the tests, then deploy.

## Environment Setup

Copy the template:

```bash
cp .env.example .env
```

On Windows PowerShell:

```powershell
Copy-Item .env.example .env
```

As in Docker Compose, a space followed by `#` starts a comment, so put a value that contains it in
quotes: `GITLAB_WEBHOOK_SECRET="my secret #1"`. Put a value that contains a `$` in single quotes:
Compose replaces `$NAME` in all other values, MR Guardian never does. When a name appears twice,
the last line counts, and a real environment variable wins over the file. Save the file as UTF-8.
Only names that begin with `MR_GUARDIAN_` or `GITLAB_` are read from it; set others, such as
`HTTPS_PROXY`, in the environment.

A call to the GitLab API may take 10 seconds; `GITLAB_API_TIMEOUT_SECONDS` sets another limit.

For deterministic-only review, no API key is required.

For OpenAI-backed LLM rules:

```env
MR_GUARDIAN_LLM_PROVIDER=openai
MR_GUARDIAN_OPENAI_API_KEY=your_openai_api_key_here
MR_GUARDIAN_OPENAI_MODEL=gpt-6-luna
MR_GUARDIAN_LLM_SUMMARY_ENABLED=false
MR_GUARDIAN_LLM_SUMMARY_MAX_CHARS=700
```

If the OpenAI package is missing, the report lists the AI checks that did not complete, with this
reason:

```text
OpenAI support requires installing mr-guardian[ai].
```

Fix it with:

```bash
python -m pip install -e ".[ai]"
```

## Run Commands

CLI review:

```bash
python -m mr_guardian.cli.main review --base main --no-store
```

The command exits with 0 whatever it finds. To stop a CI pipeline, add `--fail-on blocking`
(or `high`, `warning`, `info`):

| Exit code | Meaning |
|---|---|
| 0 | The review ran. With `--fail-on`: no deterministic rule found anything that severe. |
| 1 | A deterministic rule that is at least as severe as `--fail-on` found something or could not run. Also: no rule could read a script, because it is not UTF-8 text or is stored in Git LFS. |
| 2 | The review could not run, for example because of a wrong branch name or a broken policy, or its result could not be stored. |

LLM rules never change the exit code: they only advise. The review covers your working tree, but
not a new file before its first `git add`. The report then names new code, but no new scene, prefab
or other asset. Code in a Git submodule is not reviewed.

A job for GitLab CI. Its image needs Git and MR Guardian, for example installed from a
[wheel](packaging.md):

```yaml
mr-guardian:
  rules:
    - if: $CI_PIPELINE_SOURCE == "merge_request_event"
  variables:
    GIT_DEPTH: "0" # the whole history, to find the commit where the branch started
  script:
    - git fetch origin "$CI_MERGE_REQUEST_TARGET_BRANCH_NAME"
    - >
      mr-guardian review --no-store --fail-on blocking
      --base "origin/$CI_MERGE_REQUEST_TARGET_BRANCH_NAME"
      --title "$CI_MERGE_REQUEST_TITLE"
      --description "$CI_MERGE_REQUEST_DESCRIPTION"
```

Pass the title and the description. Without them the shipped policy blocks every merge request,
because it asks for a test plan (`MR-META-001`). GitLab cuts this description after 2,700
characters, so keep the test plan near its top. `--description-file` reads it from a file.

Stored review history:

```bash
python -m mr_guardian.cli.main logs
python -m mr_guardian.cli.main log-report 1
python -m mr_guardian.cli.main clear-logs --yes
```

Manual review import:

```bash
python -m mr_guardian.cli.main submit-manual-review --file personal-notes/review.json
```

Dashboard:

```bash
python -m streamlit run app/streamlit_app.py
```

When running from an installed wheel outside the source checkout:

```powershell
$dashboard = python -c "from pathlib import Path; import app.streamlit_app; print(Path(app.streamlit_app.__file__))"
python -m streamlit run $dashboard
```

FastAPI webhook service:

```bash
python -m uvicorn app.api:app --host 0.0.0.0 --port 8000
```

Docker:

```bash
docker build -t mr-guardian .
docker run --rm -p 8000:8000 mr-guardian
```

Wheel packaging:

```bash
python -m pip wheel . --no-deps -w dist
```

See [packaging.md](packaging.md) for package contents and smoke checks.

## Verification

Run the project checks:

```bash
python -m pytest
python -m ruff check .
python -m mypy
```
