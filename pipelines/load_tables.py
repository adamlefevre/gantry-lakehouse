"""Rebuild lake tables from landing zones (ADR 0001).

Each table is one Parquet file, rebuilt in full from its landing zone and written with a single
`COPY ... TO`, so on R2 the replacement is one atomic PUT. Locations are plain path or URL
strings: a local directory works the same as `r2://<bucket>/telemetry`. The caller supplies the
DuckDB connection (with the R2 secret when reading or writing R2). Nothing here reads
environment variables, and nothing is ever written, rewritten or deleted in a landing zone.
"""
import os
from typing import Dict

import duckdb

# Task telemetry landing object (factory telemetry contract v1) -> table column.
# Columns are declared, not inferred: types stay stable, unknown fields are ignored and
# missing fields load as null. `patch` is read only to compute `patch_bytes`.
TASK_TELEMETRY_LANDING_FIELDS: Dict[str, str] = {
    "taskId": "VARCHAR",
    "model": "VARCHAR",
    "totalTokens": "BIGINT",
    "stepsCount": "BIGINT",
    "patch": "VARCHAR",
    "verification": "VARCHAR",
    "testCommand": "VARCHAR",
    "completedAt": "VARCHAR",
}

TASK_TELEMETRY_COLUMNS: Dict[str, str] = {
    "task_id": "VARCHAR",
    "model": "VARCHAR",
    "total_tokens": "BIGINT",
    "steps_count": "BIGINT",
    "patch_bytes": "BIGINT",
    "verification": "VARCHAR",
    "test_command": "VARCHAR",
    "completed_at": "TIMESTAMPTZ",
}


def _sql_str(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _is_url(location: str) -> bool:
    return "://" in location


def _normalise(location: str) -> str:
    return location.rstrip("/") if _is_url(location) else os.path.abspath(location)


def _check_output_outside_landing(landing_zone: str, output: str) -> None:
    landing, out = _normalise(landing_zone), _normalise(output)
    sep = "/" if _is_url(landing) else os.sep
    if out == landing or out.startswith(landing + sep):
        raise ValueError(
            f"Refusing to write {output!r} inside landing zone {landing_zone!r}: "
            "landing zones are never written by the lakehouse."
        )


def _has_files(con: duckdb.DuckDBPyConnection, pattern: str) -> bool:
    return con.execute(f"SELECT count(*) FROM glob({_sql_str(pattern)})").fetchone()[0] > 0


def _write_parquet(con: duckdb.DuckDBPyConnection, select_sql: str, output: str) -> int:
    if not _is_url(output):
        parent = os.path.dirname(os.path.abspath(output))
        os.makedirs(parent, exist_ok=True)
    return con.execute(f"""
        COPY ({select_sql}) TO {_sql_str(output)} (FORMAT PARQUET, COMPRESSION 'SNAPPY')
    """).fetchone()[0]


def build_task_telemetry(
    con: duckdb.DuckDBPyConnection, landing_zone: str, output: str
) -> int:
    """Rebuild the task telemetry table from its landing zone and return the rows written.

    `landing_zone` holds `year=YYYY/month=MM/<taskId>.json` objects. The table has one row
    per Task: when several objects share a task ID, the latest `completed_at` wins. `patch` is
    not loaded; `patch_bytes` is its UTF-8 byte length. An empty or missing landing zone
    writes a zero-row table with the full column set. `output` is replaced whole.
    """
    _check_output_outside_landing(landing_zone, output)
    pattern = landing_zone.rstrip("/") + "/**/*.json"

    if not _has_files(con, pattern):
        empty = ", ".join(
            f"CAST(NULL AS {sql_type}) AS {name}"
            for name, sql_type in TASK_TELEMETRY_COLUMNS.items()
        )
        return _write_parquet(con, f"SELECT {empty} WHERE false", output)

    landing_columns = ", ".join(
        f"{name}: {_sql_str(sql_type)}" for name, sql_type in TASK_TELEMETRY_LANDING_FIELDS.items()
    )
    select_sql = f"""
        SELECT
            CAST(taskId AS VARCHAR)                AS task_id,
            CAST(model AS VARCHAR)                 AS model,
            CAST(totalTokens AS BIGINT)            AS total_tokens,
            CAST(stepsCount AS BIGINT)             AS steps_count,
            CAST(strlen(patch) AS BIGINT)          AS patch_bytes,
            CAST(verification AS VARCHAR)          AS verification,
            CAST(testCommand AS VARCHAR)           AS test_command,
            -- TIMESTAMPTZ applies the ISO-8601 offset ('Z' in contract v1); a plain
            -- TIMESTAMP cast would silently drop it.
            CAST(completedAt AS TIMESTAMPTZ)       AS completed_at
        FROM read_json(
            {_sql_str(pattern)},
            columns = {{{landing_columns}}},
            format = 'auto',
            hive_partitioning = false,
            filename = true
        )
        -- One row per Task. Objects without a task ID are never merged with each other.
        QUALIFY row_number() OVER (
            PARTITION BY coalesce(taskId, filename)
            ORDER BY completed_at DESC NULLS LAST, filename DESC
        ) = 1
        ORDER BY completed_at, task_id
    """
    return _write_parquet(con, select_sql, output)
