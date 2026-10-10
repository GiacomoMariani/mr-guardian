"""Typer command wiring for MR Guardian."""

import sqlite3
import sys
import traceback
from io import TextIOWrapper
from pathlib import Path
from typing import Annotated, Any, override

import typer
from typer.core import TyperGroup

from mr_guardian import __version__
from mr_guardian.config import SettingsFileError, get_settings
from mr_guardian.core.llm_setup import build_llm_runners
from mr_guardian.core.manual_review import (
    ManualReviewError,
    manual_review_error_report,
    manual_review_success_report,
    store_manual_review_file,
)
from mr_guardian.core.metadata import resolve_description
from mr_guardian.core.review import ReviewRequest, review_merge_request
from mr_guardian.core.review_history import store_review_result
from mr_guardian.core.ticket_keys import configured_ticket_key_pattern
from mr_guardian.models.policy import Severity
from mr_guardian.policies import PolicyLoadError, policy_paths_from_directory
from mr_guardian.providers import GitProviderError
from mr_guardian.reporting.history import render_reset_result, render_review_history
from mr_guardian.reporting.report import render_review_report
from mr_guardian.storage import LARGEST_INTEGER, ReviewHistoryStore


class _Commands(TyperGroup):
    """All commands. A crash ends with 2: Python's own 1 means "a rule found something"."""

    @override
    def invoke(self, ctx: Any) -> Any:
        """Run the chosen command and turn an unexpected error into exit code 2."""
        try:
            return super().invoke(ctx)
        except SettingsFileError as exc:
            typer.echo(exc, err=True)
            raise typer.Exit(code=2) from exc
        except sqlite3.DatabaseError as exc:
            typer.echo(f"The review history cannot be used: {exc}", err=True)
            raise typer.Exit(code=2) from exc
        except Exception as exc:
            # How a command ends early or refuses an option; or `| head` has closed the pipe.
            if hasattr(exc, "exit_code") or isinstance(exc, BrokenPipeError):
                raise
            traceback.print_exc()
            raise typer.Exit(code=2) from exc


app = typer.Typer(cls=_Commands, no_args_is_help=True)


def _print_version(requested: bool) -> None:
    if requested:
        typer.echo(__version__)
        raise typer.Exit


HistoryDatabase = Annotated[
    Path | None,
    typer.Option("--db", help="Path to the SQLite review history database."),
]


def _open_history(db: Path | None) -> ReviewHistoryStore:
    """Open stored history. A database named on the command line must exist."""
    if db is not None and not db.is_file():
        raise typer.BadParameter(f"There is no review history database at '{db}'.")
    return ReviewHistoryStore(db or get_settings().history_db_path)


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option("--version", callback=_print_version, is_eager=True, help="Show the version."),
    ] = False,
) -> None:
    """MR Guardian command-line interface."""
    # A redirected stream on Windows uses a legacy code page that lacks many characters.
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, TextIOWrapper):
            stream.reconfigure(errors="replace")


@app.command()
def review(
    base: Annotated[str, typer.Option("--base", help="Base branch to review against.")],
    policy_dir: Annotated[
        Path | None,
        typer.Option("--policy-dir", help="Directory containing YAML policy files."),
    ] = None,
    no_store: Annotated[
        bool,
        typer.Option("--no-store", help="Print the report without storing review history."),
    ] = False,
    title: Annotated[str, typer.Option("--title", help="Merge request title.")] = "",
    description: Annotated[
        str | None,
        typer.Option("--description", help="Merge request description text."),
    ] = None,
    description_file: Annotated[
        Path | None,
        typer.Option(
            "--description-file",
            help="Path to a merge request description file.",
            exists=True,
            dir_okay=False,
        ),
    ] = None,
    fail_on: Annotated[
        Severity | None,
        typer.Option(
            "--fail-on",
            help="Exit with code 1 when a deterministic rule finds something at least this severe "
            "or cannot read the code.",
        ),
    ] = None,
) -> None:
    """Generate a review report for the current merge request."""
    settings = get_settings()
    try:
        resolved_description = resolve_description(
            description=description,
            description_file=description_file,
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc

    request = ReviewRequest(
        base=base,
        policy_directory=policy_dir or settings.policy_dir,
        title=title,
        description=resolved_description,
    )
    try:
        if policy_dir is not None and not policy_paths_from_directory(policy_dir):
            # Only the default folder may fall back to the packaged policies.
            msg = f"No YAML policy files found in '{policy_dir}'."
            raise PolicyLoadError(msg)
        llm_runners = build_llm_runners(settings)
        result = review_merge_request(
            request,
            repo_path=settings.repo_path,
            llm_rule_runner=llm_runners.rules,
            llm_summary_runner=llm_runners.summary,
            llm_summary_max_chars=settings.llm_summary_max_chars,
        )
        report = render_review_report(result)
    except (GitProviderError, PolicyLoadError) as exc:
        typer.echo(f"Review failed: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    try:
        if not no_store:
            store_review_result(result, report=report, database_path=settings.history_db_path)
    finally:
        typer.echo(report)  # also when it could not be stored
    if fail_on is not None and result.fails_at(fail_on):
        raise typer.Exit(code=1)


@app.command("submit-manual-review")
def submit_manual_review(
    file: Annotated[Path, typer.Option("--file", help="Manual review JSON payload.")],
    db: HistoryDatabase = None,
) -> None:
    """Validate and store a manually written review."""
    settings = get_settings()
    try:
        record = store_manual_review_file(
            file,
            database_path=db or settings.history_db_path,
            title_pattern=configured_ticket_key_pattern(settings.policy_dir),
        )
    except ManualReviewError as exc:
        raise typer.BadParameter(manual_review_error_report(exc)) from exc

    typer.echo(manual_review_success_report(record))


@app.command()
def logs(
    db: HistoryDatabase = None,
    limit: Annotated[
        int,
        typer.Option("--limit", min=1, max=LARGEST_INTEGER, help="Number of recent runs to show."),
    ] = 20,
) -> None:
    """Show stored review history in a readable table."""
    with _open_history(db) as store:
        typer.echo(
            render_review_history(
                store.recent_review_runs(limit=limit),
                most_triggered_rules=store.most_triggered_rules(limit=10),
            )
        )


@app.command("log-report")
def log_report(
    review_id: Annotated[
        int, typer.Argument(min=1, max=LARGEST_INTEGER, help="Stored review ID to display.")
    ],
    db: HistoryDatabase = None,
) -> None:
    """Show the generated report for a stored review run."""
    with _open_history(db) as store:
        run = store.review_run(review_id)

    if run is None:
        raise typer.BadParameter(f"No review run found with ID {review_id}.")

    typer.echo(run.generated_review_report)


@app.command("clear-logs")
def clear_logs(
    db: HistoryDatabase = None,
    yes: Annotated[bool, typer.Option("--yes", help="Confirm deleting all stored data.")] = False,
) -> None:
    """Delete ALL stored data: reviews, weekly and developer LLM reviews, and ETA notes."""
    if not yes:
        raise typer.BadParameter("Pass --yes to confirm deleting all stored data.")

    with _open_history(db) as store:
        typer.echo(render_reset_result(store.reset_all()))


if __name__ == "__main__":
    app()
