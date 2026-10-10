"""SQLite schema of the review history, and the steps that bring older files up to date."""

import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import datetime

from mr_guardian.models.review import MAX_NUMBER
from mr_guardian.models.review_score import calculate_review_score
from mr_guardian.models.timestamps import as_utc

TABLES: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS review_runs (
        review_id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TEXT NOT NULL,
        review_scope TEXT NOT NULL DEFAULT 'local-all-policies',
        branch_name TEXT NOT NULL,
        developer_id TEXT NOT NULL DEFAULT 'unknown',
        ticket_key TEXT,
        is_final INTEGER NOT NULL DEFAULT 0,
        mr_id TEXT,
        commit_sha TEXT,
        policy_version INTEGER NOT NULL,
        risk TEXT NOT NULL,
        blocking_count INTEGER NOT NULL,
        high_count INTEGER NOT NULL,
        warning_count INTEGER NOT NULL,
        info_count INTEGER NOT NULL,
        changed_file_count INTEGER NOT NULL,
        changed_line_count INTEGER NOT NULL,
        review_score INTEGER NOT NULL DEFAULT 100,
        estimated_cost_usd REAL,
        currency TEXT NOT NULL DEFAULT 'USD',
        llm_summary TEXT,
        llm_summary_score INTEGER,
        llm_summary_status TEXT,
        llm_summary_provider TEXT,
        llm_summary_model TEXT,
        llm_summary_duration_ms INTEGER,
        llm_summary_input_tokens INTEGER,
        llm_summary_output_tokens INTEGER,
        llm_summary_total_tokens INTEGER,
        llm_summary_cached_input_tokens INTEGER,
        llm_summary_estimated_cost_usd REAL,
        llm_summary_cache_savings_usd REAL,
        llm_summary_error_message TEXT,
        developer_profile TEXT,
        developer_profile_status TEXT,
        developer_profile_provider TEXT,
        developer_profile_model TEXT,
        developer_profile_duration_ms INTEGER,
        developer_profile_input_tokens INTEGER,
        developer_profile_output_tokens INTEGER,
        developer_profile_total_tokens INTEGER,
        developer_profile_cached_input_tokens INTEGER,
        developer_profile_estimated_cost_usd REAL,
        developer_profile_cache_savings_usd REAL,
        developer_profile_error_message TEXT,
        developer_profile_lookback_days INTEGER,
        generated_review_report TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS triggered_rules (
        review_id INTEGER NOT NULL,
        rule_id TEXT NOT NULL,
        FOREIGN KEY (review_id) REFERENCES review_runs(review_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS review_findings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        review_id INTEGER NOT NULL,
        rule_id TEXT NOT NULL,
        severity TEXT NOT NULL,
        message TEXT NOT NULL,
        source TEXT NOT NULL,
        evaluation TEXT NOT NULL,
        rule_type TEXT,
        file_path TEXT,
        line_number INTEGER,
        FOREIGN KEY (review_id) REFERENCES review_runs(review_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS review_policies (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        review_id INTEGER NOT NULL,
        policy_path TEXT NOT NULL,
        policy_version INTEGER NOT NULL,
        enabled_rule_count INTEGER NOT NULL,
        disabled_rule_count INTEGER NOT NULL,
        FOREIGN KEY (review_id) REFERENCES review_runs(review_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS review_llm_rule_metrics (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        review_id INTEGER NOT NULL,
        rule_id TEXT NOT NULL,
        provider TEXT NOT NULL,
        model TEXT NOT NULL,
        status TEXT NOT NULL,
        duration_ms INTEGER NOT NULL,
        input_tokens INTEGER,
        output_tokens INTEGER,
        total_tokens INTEGER,
        cached_input_tokens INTEGER,
        estimated_cost_usd REAL,
        cache_savings_usd REAL,
        error_message TEXT,
        FOREIGN KEY (review_id) REFERENCES review_runs(review_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS review_evaluations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        review_id INTEGER NOT NULL,
        evaluation TEXT NOT NULL,
        risk TEXT NOT NULL,
        blocking_count INTEGER NOT NULL,
        high_count INTEGER NOT NULL,
        warning_count INTEGER NOT NULL,
        info_count INTEGER NOT NULL,
        FOREIGN KEY (review_id) REFERENCES review_runs(review_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS review_evaluation_triggered_rules (
        review_evaluation_id INTEGER NOT NULL,
        rule_id TEXT NOT NULL,
        FOREIGN KEY (review_evaluation_id)
            REFERENCES review_evaluations(id)
            ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS dashboard_eta_note (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        message TEXT NOT NULL,
        target_date TEXT,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS dashboard_eta_notes (
        eta_note_id INTEGER PRIMARY KEY AUTOINCREMENT,
        message TEXT NOT NULL,
        target_date TEXT,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS weekly_llm_reviews (
        weekly_review_id INTEGER PRIMARY KEY AUTOINCREMENT,
        week_start TEXT NOT NULL,
        week_end TEXT NOT NULL,
        created_at TEXT NOT NULL,
        result TEXT NOT NULL,
        score INTEGER NOT NULL,
        summary TEXT NOT NULL,
        phase TEXT NOT NULL DEFAULT 'Beta Phase',
        mr_count INTEGER NOT NULL,
        developer_count INTEGER NOT NULL,
        ticket_count INTEGER NOT NULL,
        approved_ticket_count INTEGER NOT NULL,
        observed_ticket_count INTEGER NOT NULL,
        blocking_review_count INTEGER NOT NULL,
        high_risk_review_count INTEGER NOT NULL,
        warning_review_count INTEGER NOT NULL,
        info_review_count INTEGER NOT NULL,
        top_risks TEXT NOT NULL DEFAULT '[]',
        recommended_actions TEXT NOT NULL DEFAULT '[]',
        provider TEXT NOT NULL,
        model TEXT NOT NULL,
        input_tokens INTEGER,
        output_tokens INTEGER,
        total_tokens INTEGER,
        cached_input_tokens INTEGER,
        estimated_cost_usd REAL,
        cache_savings_usd REAL,
        currency TEXT NOT NULL DEFAULT 'USD'
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS developer_llm_reviews (
        developer_review_id INTEGER PRIMARY KEY AUTOINCREMENT,
        developer_id TEXT NOT NULL,
        period_start TEXT NOT NULL,
        period_end TEXT NOT NULL,
        created_at TEXT NOT NULL,
        result TEXT NOT NULL,
        score INTEGER NOT NULL,
        summary TEXT NOT NULL,
        review_request_count INTEGER NOT NULL,
        ticket_count INTEGER NOT NULL,
        approved_ticket_count INTEGER NOT NULL,
        observed_ticket_count INTEGER NOT NULL,
        blocking_review_count INTEGER NOT NULL,
        high_risk_review_count INTEGER NOT NULL,
        warning_review_count INTEGER NOT NULL,
        info_review_count INTEGER NOT NULL,
        top_risks TEXT NOT NULL DEFAULT '[]',
        recommended_actions TEXT NOT NULL DEFAULT '[]',
        provider TEXT NOT NULL,
        model TEXT NOT NULL,
        input_tokens INTEGER,
        output_tokens INTEGER,
        total_tokens INTEGER,
        cached_input_tokens INTEGER,
        estimated_cost_usd REAL,
        cache_savings_usd REAL,
        currency TEXT NOT NULL DEFAULT 'USD'
    )
    """,
)

INDEXES: tuple[str, ...] = (
    """
    CREATE INDEX IF NOT EXISTS idx_review_runs_timestamp
    ON review_runs(timestamp DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_triggered_rules_rule_id
    ON triggered_rules(rule_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_review_findings_review_id
    ON review_findings(review_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_review_policies_review_id
    ON review_policies(review_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_review_llm_rule_metrics_review_id
    ON review_llm_rule_metrics(review_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_review_evaluations_review_id
    ON review_evaluations(review_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_review_evaluation_triggered_rules_rule_id
    ON review_evaluation_triggered_rules(rule_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_weekly_llm_reviews_week_start
    ON weekly_llm_reviews(week_start DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_developer_llm_reviews_developer_period
    ON developer_llm_reviews(developer_id, period_start DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_review_runs_developer_timestamp
    ON review_runs(developer_id, timestamp DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_review_runs_ticket_key
    ON review_runs(ticket_key)
    """,
)


OLD_INDEX = "idx_review_evaluation_triggered_rules_rule_id"  # dropped by step 2


def migrate(connection: sqlite3.Connection) -> None:
    """Create the schema, or bring an older file up to date, in one transaction.

    ``PRAGMA user_version`` records how many steps a file has been through, so opening a
    current database costs one read and takes no write lock.
    """
    if _steps_done(connection) >= len(MIGRATIONS):
        return
    with connection:  # commits on success, rolls every step back on error
        connection.execute("BEGIN IMMEDIATE")
        # Read the version again: another process may have upgraded while this one waited.
        for step in MIGRATIONS[_steps_done(connection) :]:
            step(connection)
        connection.execute(f"PRAGMA user_version = {len(MIGRATIONS)}")


def _steps_done(connection: sqlite3.Connection) -> int:
    """Return how many steps this file has been through; 0 if an older version used it since.

    An older version creates its index again and stores times and numbers unchecked.
    """
    recreated = "SELECT 1 FROM sqlite_master WHERE name = ?"
    if connection.execute(recreated, (OLD_INDEX,)).fetchone() is not None:
        return 0
    return int(connection.execute("PRAGMA user_version").fetchone()[0])


def _create_or_complete(connection: sqlite3.Connection) -> None:
    """Create missing tables and add the columns that pre-versioning databases lack."""
    for statement in TABLES:
        connection.execute(statement)

    added = _add_missing_columns(connection, "review_runs")
    _add_missing_columns(connection, "review_llm_rule_metrics")
    _add_missing_columns(connection, "weekly_llm_reviews")
    if "review_scope" in added and "project_name" in table_columns(connection, "review_runs"):
        connection.execute("UPDATE review_runs SET review_scope = project_name")
    if "review_score" in added:
        connection.create_function("review_score", 4, _score, deterministic=True)
        connection.execute(
            "UPDATE review_runs SET review_score = "
            "review_score(blocking_count, high_count, warning_count, info_count)"
        )
    connection.execute(
        """
        INSERT INTO dashboard_eta_notes (message, target_date, created_at)
        SELECT message, target_date, updated_at
        FROM dashboard_eta_note
        WHERE NOT EXISTS (SELECT 1 FROM dashboard_eta_notes)
        """
    )
    for statement in INDEXES:
        connection.execute(statement)


def _index_rule_lookups(connection: sqlite3.Connection) -> None:
    """Index both rule-ID tables by parent, and drop an index no query uses."""
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_triggered_rules_review_id ON triggered_rules(review_id)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_review_evaluation_triggered_rules_evaluation_id "
        "ON review_evaluation_triggered_rules(review_evaluation_id)"
    )
    connection.execute("DROP INDEX IF EXISTS idx_review_evaluation_triggered_rules_rule_id")


def _store_times_in_utc(connection: sqlite3.Connection) -> None:
    """Rewrite review times stored in another time zone: SQL compares and sorts them as text."""
    connection.create_function("in_utc", 1, _in_utc, deterministic=True)
    for table, column in (
        ("review_runs", "timestamp"),
        ("weekly_llm_reviews", "created_at"),
        ("developer_llm_reviews", "created_at"),
    ):
        connection.execute(
            f"UPDATE {table} SET {column} = in_utc({column}) WHERE {column} NOT LIKE '%+00:00'"
        )


def _repair_impossible_values(connection: sqlite3.Connection) -> None:
    """Clear blank references and senseless numbers, which older versions stored unchecked."""
    for name in ("ticket_key", "mr_id", "commit_sha"):
        connection.execute(f"UPDATE review_runs SET {name} = NULL WHERE trim({name}) = ''")
    for table in (
        "review_runs",
        "review_findings",
        "review_evaluations",
        "review_policies",
        "review_llm_rule_metrics",
        "weekly_llm_reviews",
        "developer_llm_reviews",
    ):
        for _, name, sql_type, not_null, _, is_key in connection.execute(
            f"PRAGMA table_info({table})"
        ).fetchall():
            if sql_type in {"INTEGER", "REAL"} and not is_key and name != "review_id":
                # The version of a policy is a name, such as 20260601123000, not an amount.
                too_large = "FALSE" if name == "policy_version" else f"{name} > {MAX_NUMBER}"
                connection.execute(
                    f"UPDATE {table} SET {name} = {'0' if not_null else 'NULL'} "
                    f"WHERE {name} < 0 OR {too_large}"
                )
    # A total that was senseless because of one call is the sum of the calls that are left.
    connection.execute(
        """
        UPDATE review_runs SET estimated_cost_usd = (
            SELECT round(SUM(cost), 6) FROM (
                SELECT estimated_cost_usd AS cost FROM review_llm_rule_metrics AS metric
                WHERE metric.review_id = review_runs.review_id
                UNION ALL SELECT review_runs.llm_summary_estimated_cost_usd
                UNION ALL SELECT review_runs.developer_profile_estimated_cost_usd
            )
        )
        WHERE estimated_cost_usd IS NULL
        """
    )


def _add_cache_columns(connection: sqlite3.Connection) -> None:
    """Make room for the cached tokens of every LLM call, and for what they saved."""
    for table in (
        "review_runs",
        "review_llm_rule_metrics",
        "weekly_llm_reviews",
        "developer_llm_reviews",
    ):
        _add_missing_columns(connection, table)


# Append only: a file at version N has been through the first N steps.
MIGRATIONS: tuple[Callable[[sqlite3.Connection], None], ...] = (
    _create_or_complete,
    _index_rule_lookups,
    _store_times_in_utc,
    _repair_impossible_values,
    _add_cache_columns,
)


def _add_missing_columns(connection: sqlite3.Connection, table: str) -> set[str]:
    """Add every column TABLES declares that this file lacks; return the added names."""
    with closing(sqlite3.connect(":memory:")) as reference:
        for statement in TABLES:
            reference.execute(statement)
        declared = reference.execute(f"PRAGMA table_info({table})").fetchall()
    present = table_columns(connection, table)
    missing = [column for column in declared if column[1] not in present]
    for _, name, sql_type, not_null, default, _ in missing:
        constraint = f" NOT NULL DEFAULT {default}" if not_null else ""
        connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}{constraint}")
    return {column[1] for column in missing}


def table_columns(connection: sqlite3.Connection, table: str) -> set[str]:
    """Return the column names a table has in this file."""
    return {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}


def _in_utc(text: str) -> str:
    try:
        return as_utc(datetime.fromisoformat(text)).isoformat()
    except ValueError:  # not a time: one odd row must not keep the whole file from opening
        return text


def _score(blocking: int, high: int, warning: int, info: int) -> int:
    return calculate_review_score(
        blocking_count=blocking, high_count=high, warning_count=warning, info_count=info
    )
