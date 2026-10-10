"""SQLite-backed review history storage."""

import json
import sqlite3
import threading
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Self

from pydantic import BaseModel

from mr_guardian.models.dashboard import DashboardEtaNote
from mr_guardian.models.developer_review import DeveloperLlmReviewCreate, DeveloperLlmReviewRecord
from mr_guardian.models.history import (
    DailyActivity,
    ReviewAttempt,
    ReviewPolicySummary,
    ReviewRunCreate,
    ReviewRunRecord,
    StoredAttempt,
    TriggeredRuleStat,
    WeeklyCost,
)
from mr_guardian.models.review import (
    Finding,
    LlmDeveloperProfile,
    LlmReviewSummary,
    LlmRuleMetric,
    ReviewEvaluation,
)
from mr_guardian.models.weekly_review import WeeklyLlmReviewCreate, WeeklyLlmReviewRecord
from mr_guardian.storage import rows
from mr_guardian.storage.schema import migrate, table_columns

# SQLite's lock is not a queue: with many parallel requests one can wait past its time limit.
_WRITE_LOCK = threading.RLock()
WAIT_SECONDS = 30  # for another program that writes to the same file


class ReviewNotFoundError(LookupError):
    """Raised when no stored review has the requested ID."""

    def __init__(self, review_id: int) -> None:
        super().__init__(f"Review {review_id} was not found.")


class ReviewHistoryStore:
    """SQLite adapter for persisted review history."""

    def __init__(self, database_path: str | Path) -> None:
        self._connection = self._connect(database_path)
        try:
            self.initialize_schema()
        except BaseException:
            self._connection.close()
            raise

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def initialize_schema(self) -> None:
        """Create or upgrade the storage tables; does nothing on a current database."""
        migrate(self._connection)

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Commit every write in the block together, or none of them.

        Write methods open their own transaction; inside this block they join it. Let an
        error leave the block: only then is the part that was already written undone.
        """
        if self._connection.in_transaction:
            yield
            return
        if not _WRITE_LOCK.acquire(timeout=WAIT_SECONDS):
            msg = "database is locked"
            raise sqlite3.OperationalError(msg)
        try:
            with self._connection:
                self._connection.execute("BEGIN IMMEDIATE")
                yield
        finally:
            _WRITE_LOCK.release()

    @contextmanager
    def snapshot(self) -> Iterator[None]:
        """Read several tables from one state of the database.

        Without it another process can commit between two SELECTs, and a review comes back
        with the counts of one version and the findings of the next.
        """
        if self._connection.in_transaction:
            yield
            return
        self._connection.execute("PRAGMA query_only = ON")  # a write here would be lost unseen
        self._connection.execute("BEGIN")
        try:
            yield
        finally:
            self._connection.rollback()  # reads only: there is nothing to keep
            self._connection.execute("PRAGMA query_only = OFF")

    # --- review runs -----------------------------------------------------------------

    def store_review_run(
        self, run: ReviewRunCreate, *, replace_id: int | None = None
    ) -> ReviewRunRecord:
        """Persist one review run; ``replace_id`` replaces a stored run and keeps its ID."""
        values = {"review_id": replace_id, **rows.run_to_row(run)}
        if "project_name" in table_columns(self._connection, "review_runs"):
            values["project_name"] = run.review_scope  # NOT NULL in the oldest databases
        with self.transaction():
            if replace_id is not None:
                self._delete("review_runs", "review_id", replace_id)
            review_id = self._insert("review_runs", values)
            self._insert_rule_ids(review_id, run.triggered_rule_ids)
            self._insert_models("review_findings", review_id, run.findings)
            self._insert_models("review_policies", review_id, run.policy_summaries)
            self._insert_evaluations(review_id, run.evaluations)
            self._insert_models("review_llm_rule_metrics", review_id, run.llm_metrics)
            self._recompute_review_cost(review_id)
            if run.is_final:
                self._keep_newest_final(review_id)
        return self._record_for_review_id(review_id)

    def recent_review_runs(self, *, limit: int = 20) -> list[ReviewRunRecord]:
        """Return recent review runs newest first."""
        return self._runs("ORDER BY timestamp DESC, review_id DESC LIMIT ?", limit)

    def review_run(self, review_id: int) -> ReviewRunRecord | None:
        """Return one review run by ID, if it exists."""
        return next(iter(self._runs("WHERE review_id = ?", review_id)), None)

    def latest_review_at(self, *, until: datetime) -> datetime | None:
        """Return when the newest review up to a moment ran; a date in the future is a mistake."""
        row = self._connection.execute(
            "SELECT MAX(timestamp) FROM review_runs WHERE timestamp <= ?", (rows.to_sql(until),)
        ).fetchone()
        return rows.parse_datetime(row[0]) if row[0] else None

    def review_runs_between(self, *, start_at: datetime, end_at: datetime) -> list[ReviewRunRecord]:
        """Return review runs within a timestamp window."""
        return self._runs(
            "WHERE timestamp BETWEEN ? AND ? ORDER BY timestamp, review_id", start_at, end_at
        )

    def review_runs_for_developer(
        self, *, developer_id: str, start_at: datetime, end_at: datetime
    ) -> list[ReviewRunRecord]:
        """Return review runs for one developer within a timestamp window."""
        return self._runs(
            "WHERE developer_id = ? AND timestamp BETWEEN ? AND ? ORDER BY timestamp, review_id",
            developer_id,
            start_at,
            end_at,
        )

    def review_attempts(
        self, *, end_at: datetime, developer_id: str | None = None
    ) -> list[ReviewAttempt]:
        """Return every attempt up to ``end_at``, oldest first, without loading full records."""
        found = self._connection.execute(
            """
            SELECT review_id, timestamp, developer_id, ticket_key, is_final, risk, review_score
            FROM review_runs
            WHERE timestamp <= :end_at AND (:developer_id IS NULL OR developer_id = :developer_id)
            ORDER BY timestamp, review_id
            """,
            {"end_at": rows.to_sql(end_at), "developer_id": developer_id},
        )
        return [
            ReviewAttempt.model_validate(
                {**dict(row), "timestamp": rows.parse_datetime(row["timestamp"])}
            )
            for row in found
        ]

    def update_developer_profile(
        self, *, review_id: int, developer_profile: LlmDeveloperProfile
    ) -> ReviewRunRecord:
        """Attach an LLM developer profile snapshot to a stored review run."""
        columns = rows.artifact_to_row("developer_profile", LlmDeveloperProfile, developer_profile)
        return self._update_llm_columns(review_id, columns)

    def set_llm_summary(self, *, review_id: int, llm_summary: LlmReviewSummary) -> ReviewRunRecord:
        """Attach an LLM review summary to a stored review run."""
        columns = rows.artifact_to_row("llm_summary", LlmReviewSummary, llm_summary)
        return self._update_llm_columns(review_id, columns)

    def replace_findings(self, *, review_id: int, findings: Sequence[Finding]) -> ReviewRunRecord:
        """Replace all stored findings for one review run (idempotent feed)."""
        with self._replacing("review_findings", review_id):
            self._insert_models("review_findings", review_id, findings)
        return self._record_for_review_id(review_id)

    def replace_triggered_rules(
        self, *, review_id: int, rule_ids: Sequence[str]
    ) -> ReviewRunRecord:
        """Replace all stored triggered-rule IDs for one review run."""
        with self._replacing("triggered_rules", review_id):
            self._insert_rule_ids(review_id, rule_ids)
        return self._record_for_review_id(review_id)

    def replace_evaluations(
        self, *, review_id: int, evaluations: Sequence[ReviewEvaluation]
    ) -> ReviewRunRecord:
        """Replace all stored evaluation summaries for one review run.

        Deleting the parent ``review_evaluations`` rows cascades to their
        ``review_evaluation_triggered_rules`` children (foreign keys are on).
        """
        with self._replacing("review_evaluations", review_id):
            self._insert_evaluations(review_id, evaluations)
        return self._record_for_review_id(review_id)

    def replace_policy_summaries(
        self, *, review_id: int, policy_summaries: Sequence[ReviewPolicySummary]
    ) -> ReviewRunRecord:
        """Replace all stored policy summaries for one review run."""
        with self._replacing("review_policies", review_id):
            self._insert_models("review_policies", review_id, policy_summaries)
        return self._record_for_review_id(review_id)

    def replace_llm_metrics(
        self, *, review_id: int, metrics: Sequence[LlmRuleMetric]
    ) -> ReviewRunRecord:
        """Replace all stored LLM rule metrics for one review run."""
        with self._replacing("review_llm_rule_metrics", review_id):
            self._insert_models("review_llm_rule_metrics", review_id, metrics)
            self._recompute_review_cost(review_id)
        return self._record_for_review_id(review_id)

    def delete_review_run(self, review_id: int) -> bool:
        """Delete one review run and return whether a row was removed."""
        return self._delete("review_runs", "review_id", review_id)

    def attempts_like(self, run: ReviewRunCreate) -> list[StoredAttempt]:
        """Return the stored attempts at the merge request of ``run``, the first one first.

        Reviews without an MR number belong together when one developer made them on one branch.
        """
        found = self._connection.execute(
            """
            SELECT review_id, timestamp, commit_sha, generated_review_report FROM review_runs
            WHERE ticket_key IS ? AND mr_id IS ?
              AND (mr_id IS NOT NULL OR (developer_id = ? AND branch_name = ?))
            ORDER BY review_id
            """,
            (run.ticket_key, run.mr_id, run.developer_id, run.branch_name),
        )
        return [
            StoredAttempt(review_id, rows.parse_datetime(timestamp), commit_sha, report)
            for review_id, timestamp, commit_sha, report in found
        ]

    def set_review_finality(
        self, *, review_id: int, is_final: bool
    ) -> tuple[ReviewRunRecord, list[int]]:
        """Set one review's finality flag and clear prior finals for the ticket."""
        with self.transaction():
            self._require_review(review_id)
            cleared_review_ids = self._clear_other_finals(review_id) if is_final else []
            self._connection.execute(
                "UPDATE review_runs SET is_final = ? WHERE review_id = ?", (is_final, review_id)
            )
        return self._record_for_review_id(review_id), cleared_review_ids

    # --- dashboard ETA notes ---------------------------------------------------------

    def get_eta_note(self) -> DashboardEtaNote | None:
        """Return the most recent dashboard ETA note, if one has been stored."""
        return next(iter(self.recent_eta_notes(limit=1)), None)

    def recent_eta_notes(self, *, limit: int = 20) -> list[DashboardEtaNote]:
        """Return stored dashboard ETA notes, most recent first."""
        found = self._connection.execute(
            "SELECT * FROM dashboard_eta_notes ORDER BY eta_note_id DESC LIMIT ?", (limit,)
        )
        return [rows.eta_note_from_row(row) for row in found]

    def eta_note_exists(self, message: str, target_date: date | None) -> bool:
        """Return whether an ETA note with this (message, target_date) already exists."""
        query = "SELECT 1 FROM dashboard_eta_notes WHERE message = ? AND target_date IS ?"
        return self._first(query, (message.strip(), rows.to_sql(target_date))) is not None

    def set_eta_note(self, *, message: str, target_date: date | None = None) -> DashboardEtaNote:
        """Append a new dashboard ETA note (prior notes are retained as history)."""
        clean_message = message.strip()
        if not clean_message:
            msg = "ETA note message must not be empty."
            raise ValueError(msg)
        created_at = datetime.now(UTC)
        with self.transaction():
            self._insert(
                "dashboard_eta_notes",
                {"message": clean_message, "target_date": target_date, "created_at": created_at},
            )
        return DashboardEtaNote(
            message=clean_message, target_date=target_date, updated_at=created_at
        )

    # --- weekly LLM reviews ----------------------------------------------------------

    def store_weekly_llm_review(
        self, review: WeeklyLlmReviewCreate, *, replace_id: int | None = None
    ) -> WeeklyLlmReviewRecord:
        """Persist one weekly LLM review; ``replace_id`` replaces a stored one in place."""
        row = self._store_llm_review("weekly_llm_reviews", "weekly_review_id", review, replace_id)
        return rows.llm_review_from_row(WeeklyLlmReviewRecord, row)

    def latest_weekly_llm_review(self) -> WeeklyLlmReviewRecord | None:
        """Return the latest stored weekly LLM review, if one exists."""
        return next(iter(self.recent_weekly_llm_reviews(limit=1)), None)

    def recent_weekly_llm_reviews(self, *, limit: int = 20) -> list[WeeklyLlmReviewRecord]:
        """Return stored weekly LLM reviews, most recent first."""
        found = self._connection.execute(
            """
            SELECT * FROM weekly_llm_reviews
            ORDER BY week_start DESC, created_at DESC, weekly_review_id DESC LIMIT ?
            """,
            (limit,),
        )
        return [rows.llm_review_from_row(WeeklyLlmReviewRecord, row) for row in found]

    def find_weekly_llm_review(self, weekly_review_id: int) -> WeeklyLlmReviewRecord | None:
        """Return one stored weekly LLM review by ID, or None if it does not exist."""
        query = "SELECT * FROM weekly_llm_reviews WHERE weekly_review_id = ?"
        row = self._first(query, (weekly_review_id,))
        return rows.llm_review_from_row(WeeklyLlmReviewRecord, row) if row is not None else None

    def find_weekly_review_id(self, week_start: date, week_end: date) -> int | None:
        """Return the weekly_review_id for this (week_start, week_end), or None."""
        row = self._first(
            """
            SELECT weekly_review_id FROM weekly_llm_reviews
            WHERE week_start = ? AND week_end = ? ORDER BY weekly_review_id DESC
            """,
            (week_start.isoformat(), week_end.isoformat()),
        )
        return int(row[0]) if row is not None else None

    # --- biweekly developer LLM reviews ----------------------------------------------

    def store_developer_llm_review(
        self, review: DeveloperLlmReviewCreate, *, replace_id: int | None = None
    ) -> DeveloperLlmReviewRecord:
        """Persist one developer LLM review; ``replace_id`` replaces a stored one in place."""
        row = self._store_llm_review(
            "developer_llm_reviews", "developer_review_id", review, replace_id
        )
        return rows.llm_review_from_row(DeveloperLlmReviewRecord, row)

    def recent_developer_llm_reviews(
        self, *, developer_id: str | None = None, limit: int = 20
    ) -> list[DeveloperLlmReviewRecord]:
        """Return stored developer LLM reviews, most recent first (optionally one developer)."""
        found = self._connection.execute(
            """
            SELECT * FROM developer_llm_reviews
            WHERE :developer_id IS NULL OR developer_id = :developer_id
            ORDER BY period_start DESC, created_at DESC, developer_review_id DESC LIMIT :limit
            """,
            {"developer_id": developer_id, "limit": limit},
        )
        return [rows.llm_review_from_row(DeveloperLlmReviewRecord, row) for row in found]

    def find_developer_llm_review(
        self, developer_review_id: int
    ) -> DeveloperLlmReviewRecord | None:
        """Return one stored developer LLM review by ID, or None if it does not exist."""
        query = "SELECT * FROM developer_llm_reviews WHERE developer_review_id = ?"
        row = self._first(query, (developer_review_id,))
        return rows.llm_review_from_row(DeveloperLlmReviewRecord, row) if row is not None else None

    def find_developer_review_id(
        self, developer_id: str, period_start: date, period_end: date
    ) -> int | None:
        """Return the developer_review_id for this (developer, period), or None."""
        row = self._first(
            """
            SELECT developer_review_id FROM developer_llm_reviews
            WHERE developer_id = ? AND period_start = ? AND period_end = ?
            ORDER BY developer_review_id DESC
            """,
            (developer_id, period_start.isoformat(), period_end.isoformat()),
        )
        return int(row[0]) if row is not None else None

    # --- aggregates and maintenance --------------------------------------------------

    def review_count(self) -> int:
        """Return how many reviews are stored."""
        return int(self._connection.execute("SELECT COUNT(*) FROM review_runs").fetchone()[0])

    def most_triggered_rules(self, *, limit: int = 10) -> list[TriggeredRuleStat]:
        """Return rule IDs ordered by the number of reviews that triggered them."""
        found = self._connection.execute(
            """
            SELECT rule_id, COUNT(DISTINCT review_id) AS trigger_count
            FROM triggered_rules
            GROUP BY rule_id
            ORDER BY trigger_count DESC, rule_id
            LIMIT ?
            """,
            (limit,),
        )
        return [TriggeredRuleStat.model_validate(dict(row)) for row in found]

    def daily_activity(self, *, limit: int = 90) -> list[DailyActivity]:
        """Return findings and LLM cost per day, oldest first, for the newest days with reviews."""
        found = self._connection.execute(
            """
            SELECT substr(timestamp, 1, 10) AS date,
                   SUM(blocking_count) AS blocking_count, SUM(warning_count) AS warning_count,
                   round(SUM(estimated_cost_usd), 6) AS estimated_cost_usd
            FROM review_runs
            GROUP BY date
            ORDER BY date DESC
            LIMIT ?
            """,
            (limit,),
        )
        return [DailyActivity.model_validate(dict(row)) for row in found][::-1]

    def weekly_costs(self) -> list[WeeklyCost]:
        """Return the LLM cost of every week that has one, oldest first.

        A developer review covers two weeks; it counts once, in the week its period ends.
        """
        found = self._connection.execute(
            """
            WITH spent (day, purpose, cost, saved) AS (
                SELECT substr(timestamp, 1, 10), 'merge request', estimated_cost_usd, NULL
                FROM review_runs
                UNION ALL
                SELECT substr(timestamp, 1, 10), 'merge request', NULL,
                       llm_summary_cache_savings_usd
                FROM review_runs
                UNION ALL
                SELECT substr(timestamp, 1, 10), 'merge request', NULL,
                       developer_profile_cache_savings_usd
                FROM review_runs
                UNION ALL
                SELECT substr(timestamp, 1, 10), 'merge request', NULL, metric.cache_savings_usd
                FROM review_llm_rule_metrics AS metric JOIN review_runs USING (review_id)
                UNION ALL
                SELECT week_end, 'week', estimated_cost_usd, cache_savings_usd
                FROM weekly_llm_reviews
                UNION ALL
                SELECT period_end, 'developer', estimated_cost_usd, cache_savings_usd
                FROM developer_llm_reviews
            )
            SELECT date(day, '-6 days', 'weekday 1') AS week_start,
                   round(SUM(cost) FILTER (WHERE purpose = 'merge request'), 6)
                       AS merge_requests_usd,
                   round(SUM(cost) FILTER (WHERE purpose = 'week'), 6) AS weekly_reviews_usd,
                   round(SUM(cost) FILTER (WHERE purpose = 'developer'), 6)
                       AS developer_reviews_usd,
                   round(SUM(saved), 6) AS cache_savings_usd
            FROM spent
            GROUP BY week_start
            HAVING week_start IS NOT NULL AND COUNT(cost) > 0
            ORDER BY week_start
            """
        )
        return [WeeklyCost.model_validate(dict(row)) for row in found]

    def reset_all(self) -> dict[str, int]:
        """Delete all stored data and return per-group removed counts.

        This is the full "reset" used by the admin API and by :meth:`clear_history`.
        """
        with self.transaction():
            removed = {
                table: self._connection.execute(f"DELETE FROM {table}").rowcount
                for table in (
                    "triggered_rules",
                    "review_findings",
                    "review_policies",
                    "review_llm_rule_metrics",
                    "review_evaluation_triggered_rules",
                    "review_evaluations",
                    "review_runs",
                    "weekly_llm_reviews",
                    "developer_llm_reviews",
                    "dashboard_eta_notes",
                    "dashboard_eta_note",
                )
            }
        return {
            "reviews": removed["review_runs"],
            "weekly_reviews": removed["weekly_llm_reviews"],
            "developer_reviews": removed["developer_llm_reviews"],
            "eta_notes": removed["dashboard_eta_notes"],
        }

    def clear_history(self) -> int:
        """Delete all stored data (see :meth:`reset_all`); return the removed run count."""
        return self.reset_all()["reviews"]

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        self._connection.close()

    # --- reading ---------------------------------------------------------------------

    @staticmethod
    def _connect(database_path: str | Path) -> sqlite3.Connection:
        if database_path != ":memory:":
            try:
                Path(database_path).parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                msg = f"its folder cannot be created: {exc}"
                raise sqlite3.OperationalError(msg) from exc

        connection = sqlite3.connect(database_path, timeout=WAIT_SECONDS)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _first(
        self, query: str, parameters: Sequence[object] | Mapping[str, object]
    ) -> sqlite3.Row | None:
        row: sqlite3.Row | None = self._connection.execute(query, parameters).fetchone()
        return row

    def _runs(self, clause: str, *parameters: object) -> list[ReviewRunRecord]:
        """Load the runs a WHERE/ORDER clause selects, with one query per child table."""
        with self.snapshot():
            found = self._connection.execute(
                f"SELECT * FROM review_runs {clause}", [rows.to_sql(value) for value in parameters]
            ).fetchall()
            ids = [row["review_id"] for row in found]
            rule_ids = self._children("triggered_rules", "review_id", ids)
            findings = self._children("review_findings", "review_id", ids)
            policies = self._children("review_policies", "review_id", ids)
            metrics = self._children("review_llm_rule_metrics", "review_id", ids)
            evaluations = self._children("review_evaluations", "review_id", ids)
            evaluation_rule_ids = self._children(
                "review_evaluation_triggered_rules",
                "review_evaluation_id",
                [evaluation["id"] for group in evaluations.values() for evaluation in group],
            )
        return [
            ReviewRunRecord.model_validate(
                {
                    **run,
                    "timestamp": rows.parse_datetime(run["timestamp"]),
                    "currency": run["currency"] or "USD",
                    "triggered_rule_ids": [row["rule_id"] for row in rule_ids[run["review_id"]]],
                    "findings": [Finding.model_validate(row) for row in findings[run["review_id"]]],
                    "policy_summaries": [
                        ReviewPolicySummary.model_validate(row)
                        for row in policies[run["review_id"]]
                    ],
                    "llm_metrics": [
                        LlmRuleMetric.model_validate(row) for row in metrics[run["review_id"]]
                    ],
                    "evaluations": [
                        rows.evaluation_from_row(
                            evaluation,
                            [row["rule_id"] for row in evaluation_rule_ids[evaluation["id"]]],
                        )
                        for evaluation in evaluations[run["review_id"]]
                    ],
                    "llm_summary": rows.artifact_from_row("llm_summary", LlmReviewSummary, run),
                    "developer_profile": rows.artifact_from_row(
                        "developer_profile", LlmDeveloperProfile, run
                    ),
                }
            )
            for run in map(dict, found)
        ]

    def _children(
        self, table: str, parent_column: str, parent_ids: Sequence[int]
    ) -> defaultdict[int, list[rows.Row]]:
        """Return the table's rows grouped by parent ID, in insertion order."""
        grouped: defaultdict[int, list[rows.Row]] = defaultdict(list)
        for row in self._connection.execute(
            f"""
            SELECT * FROM {table}
            WHERE {parent_column} IN (SELECT value FROM json_each(?))
            ORDER BY rowid
            """,
            (json.dumps(parent_ids),),
        ):
            grouped[row[parent_column]].append(dict(row))
        return grouped

    def _record_for_review_id(self, review_id: int) -> ReviewRunRecord:
        record = self.review_run(review_id)
        if record is None:
            msg = f"Stored review run {review_id} could not be read."
            raise RuntimeError(msg)
        return record

    def _keep_newest_final(self, review_id: int) -> None:
        """Keep one final review per ticket: the newest attempt, not the last one to arrive."""
        newest = self._first(
            """
            SELECT review_id FROM review_runs
            WHERE is_final = 1
              AND ticket_key = (SELECT ticket_key FROM review_runs WHERE review_id = ?)
            ORDER BY timestamp DESC, review_id DESC
            """,
            (review_id,),
        )
        if newest is not None:  # None: the review has no ticket
            self._clear_other_finals(newest["review_id"])

    def _clear_other_finals(self, review_id: int) -> list[int]:
        """Keep one final review per ticket: unmark the others and return their IDs."""
        others = [
            int(row["review_id"])
            for row in self._connection.execute(
                """
                SELECT review_id FROM review_runs
                WHERE is_final = 1 AND review_id != ?
                  AND ticket_key = (SELECT ticket_key FROM review_runs WHERE review_id = ?)
                ORDER BY review_id
                """,
                (review_id, review_id),
            )
        ]
        self._connection.executemany(
            "UPDATE review_runs SET is_final = 0 WHERE review_id = ?",
            [(other,) for other in others],
        )
        return others

    def _require_review(self, review_id: int) -> None:
        if self._first("SELECT 1 FROM review_runs WHERE review_id = ?", (review_id,)) is None:
            raise ReviewNotFoundError(review_id)

    # --- writing ---------------------------------------------------------------------

    def _insert(self, table: str, values: Mapping[str, object]) -> int:
        """Insert one row from a column-to-value mapping and return its ID."""
        columns = ", ".join(values)
        placeholders = ", ".join(f":{column}" for column in values)
        cursor = self._connection.execute(
            f"INSERT INTO {table} ({columns}) VALUES ({placeholders})",
            {column: rows.to_sql(value) for column, value in values.items()},
        )
        if cursor.lastrowid is None:
            msg = f"SQLite did not return an ID for the row inserted into {table}."
            raise RuntimeError(msg)
        return cursor.lastrowid

    def _insert_models(self, table: str, review_id: int, models: Iterable[BaseModel]) -> None:
        """Insert child models whose fields match the table's columns by name."""
        for model in models:
            self._insert(table, {"review_id": review_id, **model.model_dump()})

    def _insert_rule_ids(self, review_id: int, rule_ids: Iterable[str]) -> None:
        for rule_id in rule_ids:
            self._insert("triggered_rules", {"review_id": review_id, "rule_id": rule_id})

    def _insert_evaluations(self, review_id: int, evaluations: Iterable[ReviewEvaluation]) -> None:
        for evaluation in evaluations:
            evaluation_id = self._insert(
                "review_evaluations",
                {"review_id": review_id, **rows.evaluation_to_row(evaluation)},
            )
            for rule_id in evaluation.triggered_rule_ids:
                self._insert(
                    "review_evaluation_triggered_rules",
                    {"review_evaluation_id": evaluation_id, "rule_id": rule_id},
                )

    def _store_llm_review(
        self,
        table: str,
        id_column: str,
        review: WeeklyLlmReviewCreate | DeveloperLlmReviewCreate,
        replace_id: int | None,
    ) -> sqlite3.Row:
        """Store a weekly or developer LLM review, whose fields match its columns by name."""
        created_at = review.created_at or datetime.now(UTC)
        with self.transaction():
            if replace_id is not None:
                self._delete(table, id_column, replace_id)
            row_id = self._insert(
                table, {id_column: replace_id, **review.model_dump(), "created_at": created_at}
            )
            stored: sqlite3.Row = self._connection.execute(
                f"SELECT * FROM {table} WHERE {id_column} = ?", (row_id,)
            ).fetchone()
        return stored

    def _delete(self, table: str, id_column: str, row_id: int) -> bool:
        with self.transaction():
            cursor = self._connection.execute(
                f"DELETE FROM {table} WHERE {id_column} = ?", (row_id,)
            )
        return cursor.rowcount > 0

    @contextmanager
    def _replacing(self, table: str, review_id: int) -> Iterator[None]:
        """Clear one review's rows in a child table; the block inserts the new ones."""
        with self.transaction():
            self._require_review(review_id)
            self._connection.execute(f"DELETE FROM {table} WHERE review_id = ?", (review_id,))
            yield

    def _update_llm_columns(self, review_id: int, columns: rows.Row) -> ReviewRunRecord:
        assignments = ", ".join(f"{column} = :{column}" for column in columns)
        with self.transaction():
            self._require_review(review_id)
            self._connection.execute(
                f"UPDATE review_runs SET {assignments} WHERE review_id = :review_id",
                {**columns, "review_id": review_id},
            )
            self._recompute_review_cost(review_id)
        return self._record_for_review_id(review_id)

    def _recompute_review_cost(self, review_id: int) -> None:
        """Refresh the review-level cost rollup from the stored per-call costs.

        The total is the sum of every non-null per-call cost, or ``None`` when nothing in
        the review is priced.
        """
        costs = self._connection.execute(
            """
            SELECT estimated_cost_usd FROM review_llm_rule_metrics WHERE review_id = :id
            UNION ALL
            SELECT llm_summary_estimated_cost_usd FROM review_runs WHERE review_id = :id
            UNION ALL
            SELECT developer_profile_estimated_cost_usd FROM review_runs WHERE review_id = :id
            """,
            {"id": review_id},
        )
        priced = [cost for (cost,) in costs if cost is not None]
        self._connection.execute(
            "UPDATE review_runs SET estimated_cost_usd = ? WHERE review_id = ?",
            (round(sum(priced), 6) if priced else None, review_id),
        )
