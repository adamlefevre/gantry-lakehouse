"""Rebuild lake tables from landing zones (ADR 0001, ADR 0002).

Each table is one Parquet file, rebuilt in full from its landing zone and written with a single
`COPY ... TO`, so on R2 the replacement is one atomic PUT. Locations are plain path or URL
strings: a local directory works the same as `r2://<bucket>/telemetry`. The caller supplies the
DuckDB connection (with the R2 secret when reading or writing R2). The library functions read
no environment variables, and nothing is ever written, rewritten or deleted in a landing zone.

`python -m pipelines.load_tables` (`make load-tables`) rebuilds every table in the configured
private bucket; only that entrypoint reads the bucket config, through `pipelines.compact`.

Tables (`table_builds`), relative to the bucket root:
- `lake/task_telemetry.parquet` from `telemetry/`: one row per Task.
- `lake/session_telemetry/{sessions,responses,model_calls,tool_calls}.parquet` from
  `session-telemetry/`: one row per `session`, `response`, `model_call` and `tool_call` line of
  the newest version of each session (contract: `docs/session-telemetry.md`).
"""
import os
import re
import sys
from typing import Callable, Dict, List, Optional, Tuple

import duckdb

# Task telemetry landing object (factory telemetry contract v1) -> table column.
# Columns are declared, not inferred: types stay stable, unknown fields are ignored and
# missing fields load as null. `patch` is read only to compute `patch_bytes`. Nested objects
# are declared as STRUCTs holding only the members that are loaded: a missing or null object
# loads as null and unknown members are ignored. The free text in `error.message`,
# `redGreen.reason`, `redGreen.redTestCommand` and `redGreen.redTestFiles` is never declared,
# so it stays in the landing zone: it can hold target-repo output or agent-written text, and
# agents read this table.
TASK_TELEMETRY_LANDING_FIELDS: Dict[str, str] = {
    "taskId": "VARCHAR",
    "model": "VARCHAR",
    "totalTokens": "BIGINT",
    "stepsCount": "BIGINT",
    "patch": "VARCHAR",
    "verification": "VARCHAR",
    "testCommand": "VARCHAR",
    "completedAt": "VARCHAR",
    "error": "STRUCT(kind VARCHAR)",
    "redGreen": (
        "STRUCT(result VARCHAR, redExitCode BIGINT, greenExitCode BIGINT, "
        "suiteExitCode BIGINT, fixRetries BIGINT, redTestModified BOOLEAN)"
    ),
    "costUsd": "DOUBLE",
    "priceTableVersion": "VARCHAR",
    "inputTokens": "BIGINT",
    "outputTokens": "BIGINT",
    "cacheWriteTokens": "BIGINT",
    "cacheReadTokens": "BIGINT",
    "effort": "VARCHAR",
    "agentConfigVersion": "VARCHAR",
    "agentConfigHash": "VARCHAR",
    "commitSha": "VARCHAR",
    "startedAt": "VARCHAR",
    "durationMs": "BIGINT",
    "instructionFiles": 'STRUCT("AGENTS.md" VARCHAR, "CLAUDE.md" VARCHAR)',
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
    "error_kind": "VARCHAR",
    "red_green_result": "VARCHAR",
    "red_exit_code": "BIGINT",
    "green_exit_code": "BIGINT",
    "suite_exit_code": "BIGINT",
    "fix_retries": "BIGINT",
    "red_test_modified": "BOOLEAN",
    "cost_usd": "DOUBLE",
    "price_table_version": "VARCHAR",
    "input_tokens": "BIGINT",
    "output_tokens": "BIGINT",
    "cache_write_tokens": "BIGINT",
    "cache_read_tokens": "BIGINT",
    "effort": "VARCHAR",
    "agent_config_version": "VARCHAR",
    "agent_config_hash": "VARCHAR",
    "commit_sha": "VARCHAR",
    "started_at": "TIMESTAMPTZ",
    "duration_ms": "BIGINT",
    "agents_md_sha256": "VARCHAR",
    "claude_md_sha256": "VARCHAR",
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


def _empty_select(columns: Dict[str, str]) -> str:
    empty = ", ".join(f'CAST(NULL AS {sql_type}) AS "{name}"' for name, sql_type in columns.items())
    return f"SELECT {empty} WHERE false"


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
    not loaded; `patch_bytes` is its UTF-8 byte length. The nested `error`, `redGreen` and
    `instructionFiles` objects are flattened into declared columns, without their free text.
    An empty or missing landing zone writes a zero-row table with the full column set.
    `output` is replaced whole.
    """
    _check_output_outside_landing(landing_zone, output)
    pattern = landing_zone.rstrip("/") + "/**/*.json"

    if not _has_files(con, pattern):
        return _write_parquet(con, _empty_select(TASK_TELEMETRY_COLUMNS), output)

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
            CAST(completedAt AS TIMESTAMPTZ)       AS completed_at,
            CAST(error.kind AS VARCHAR)            AS error_kind,
            CAST(redGreen.result AS VARCHAR)       AS red_green_result,
            CAST(redGreen.redExitCode AS BIGINT)   AS red_exit_code,
            CAST(redGreen.greenExitCode AS BIGINT) AS green_exit_code,
            CAST(redGreen.suiteExitCode AS BIGINT) AS suite_exit_code,
            CAST(redGreen.fixRetries AS BIGINT)    AS fix_retries,
            CAST(redGreen.redTestModified AS BOOLEAN) AS red_test_modified,
            CAST(costUsd AS DOUBLE)                AS cost_usd,
            CAST(priceTableVersion AS VARCHAR)     AS price_table_version,
            CAST(inputTokens AS BIGINT)            AS input_tokens,
            CAST(outputTokens AS BIGINT)           AS output_tokens,
            CAST(cacheWriteTokens AS BIGINT)       AS cache_write_tokens,
            CAST(cacheReadTokens AS BIGINT)        AS cache_read_tokens,
            CAST(effort AS VARCHAR)                AS effort,
            CAST(agentConfigVersion AS VARCHAR)    AS agent_config_version,
            CAST(agentConfigHash AS VARCHAR)       AS agent_config_hash,
            CAST(commitSha AS VARCHAR)             AS commit_sha,
            CAST(startedAt AS TIMESTAMPTZ)         AS started_at,
            CAST(durationMs AS BIGINT)             AS duration_ms,
            CAST(instructionFiles."AGENTS.md" AS VARCHAR) AS agents_md_sha256,
            CAST(instructionFiles."CLAUDE.md" AS VARCHAR) AS claude_md_sha256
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


# --- Session telemetry (contract v1, docs/session-telemetry.md) --------------------------------

# `.../year=YYYY/month=MM/<sessionId>/<syncedAtUtc>.jsonl` is one version of a session.
# `.../year=YYYY/month=MM/<sessionId>.jsonl` predates versions and is the oldest one.
SESSION_OBJECT_RE = re.compile(
    r"/year=\d{4}/month=\d{2}/(?P<session>[^/]+?)(?:/(?P<version>\d{8}T\d{9}Z))?\.jsonl$")

_TOKEN_COLUMNS: Dict[str, str] = {
    "input_tokens": "BIGINT",
    "output_tokens": "BIGINT",
    "cache_read_tokens": "BIGINT",
    "cache_creation_tokens": "BIGINT",
    "cache_creation_5m_tokens": "BIGINT",
    "cache_creation_1h_tokens": "BIGINT",
}

# Table columns, declared, not inferred. Every column but `total_tokens` is the contract field
# of the same name; `kind` is implied by the table. `total_tokens` is input + output +
# cache-read + cache-creation tokens summed over `model_call` lines only: the token fields on
# `response` lines leave out advisor calls and are never totalled. No cost column: cost is
# derived at query time by the views in `pipelines/usage_views.sql`.
SESSION_COLUMNS: Dict[str, str] = {
    "session_id": "VARCHAR",
    "contract_version": "BIGINT",
    "started_at": "TIMESTAMPTZ",
    "ended_at": "TIMESTAMPTZ",
    "project": "VARCHAR",
    "claude_code_version": "VARCHAR",
    "response_count": "BIGINT",
    "tool_call_count": "BIGINT",
    "files_read": "BIGINT",
    "files_modified": "BIGINT",
    "task_type": "VARCHAR",
    "outcome": "VARCHAR",
    "total_tokens": "BIGINT",
}

RESPONSE_COLUMNS: Dict[str, str] = {
    "session_id": "VARCHAR",
    "message_id": "VARCHAR",
    "agent_id": "VARCHAR",
    "is_subagent": "BOOLEAN",
    "timestamp": "TIMESTAMPTZ",
    "model": "VARCHAR",
    **_TOKEN_COLUMNS,
    "service_tier": "VARCHAR",
    "speed": "VARCHAR",
    "project": "VARCHAR",
    "git_branch": "VARCHAR",
    "claude_code_version": "VARCHAR",
    "total_tokens": "BIGINT",
}

MODEL_CALL_COLUMNS: Dict[str, str] = {
    "session_id": "VARCHAR",
    "message_id": "VARCHAR",
    "agent_id": "VARCHAR",
    "call_index": "BIGINT",
    "type": "VARCHAR",
    "model": "VARCHAR",
    **_TOKEN_COLUMNS,
    "total_tokens": "BIGINT",
}

TOOL_CALL_COLUMNS: Dict[str, str] = {
    "session_id": "VARCHAR",
    "message_id": "VARCHAR",
    "agent_id": "VARCHAR",
    "seq": "BIGINT",
    "timestamp": "TIMESTAMPTZ",
    "tool": "VARCHAR",
    "is_error": "BOOLEAN",
    "exit_code": "BIGINT",
}

DERIVED_COLUMNS = {"total_tokens"}

# Every landing field any table reads. They are read as JSON and cast per kind, so a line of an
# unknown kind is never cast, and a field of the same name with another type there can't fail
# the build. Fields not listed here are ignored.
SESSION_TELEMETRY_LANDING_FIELDS: List[str] = sorted(
    {"kind"} | {name for columns in (SESSION_COLUMNS, RESPONSE_COLUMNS, MODEL_CALL_COLUMNS,
                                     TOOL_CALL_COLUMNS) for name in columns} - DERIVED_COLUMNS)

# kind -> (columns, ORDER BY)
SESSION_TELEMETRY_TABLES: Dict[str, Tuple[Dict[str, str], str]] = {
    "session": (SESSION_COLUMNS, '"started_at", "session_id"'),
    "response": (RESPONSE_COLUMNS, '"timestamp", "message_id"'),
    "model_call": (MODEL_CALL_COLUMNS, '"session_id", "message_id", "call_index"'),
    "tool_call": (TOOL_CALL_COLUMNS, '"session_id", "agent_id" NULLS FIRST, "seq"'),
}


def newest_session_versions(con: duckdb.DuckDBPyConnection, landing_zone: str) -> List[str]:
    """The newest version of each session in the landing zone, as a sorted list of locations.

    Versions are compared by their `<syncedAtUtc>` name; an unversioned `<sessionId>.jsonl` is
    older than any version. Objects whose key doesn't follow the contract are ignored.
    """
    pattern = landing_zone.rstrip("/") + "/**/*.jsonl"
    newest: Dict[str, Tuple[str, str]] = {}
    for (location,) in con.execute(f"SELECT file FROM glob({_sql_str(pattern)})").fetchall():
        m = SESSION_OBJECT_RE.search(location.replace("\\", "/"))
        if not m:
            continue
        rank = (m["version"] or "", location)
        if m["session"] not in newest or rank > newest[m["session"]]:
            newest[m["session"]] = rank
    return sorted(location for _, location in newest.values())


def _field(name: str, sql_type: str) -> str:
    """Cast one JSON landing field to its declared type. JSON null and a missing field are NULL."""
    if sql_type in ("VARCHAR", "TIMESTAMPTZ"):
        # ->> unquotes strings; TIMESTAMPTZ applies the ISO-8601 'Z'.
        return f"CAST(\"{name}\" ->> '$' AS {sql_type})"
    return f'CAST("{name}" AS {sql_type})'


def _typed(columns: Dict[str, str]) -> str:
    return ", ".join(f'{_field(name, t)} AS "{name}"'
                     for name, t in columns.items() if name not in DERIVED_COLUMNS)


def _session_telemetry_select(files: List[str], kind: str) -> str:
    columns, order_by = SESSION_TELEMETRY_TABLES[kind]
    landing_columns = ", ".join(f"{_sql_str(name)}: 'JSON'" for name in SESSION_TELEMETRY_LANDING_FIELDS)
    file_list = "[" + ", ".join(_sql_str(f) for f in files) + "]"
    tokens = [f'"{name}"' for name in ("input_tokens", "output_tokens", "cache_read_tokens",
                                         "cache_creation_tokens")]
    call_total = (f"CASE WHEN {' AND '.join(t + ' IS NULL' for t in tokens)} THEN NULL "
                  f"ELSE {' + '.join(f'coalesce({t}, 0)' for t in tokens)} END")

    if kind == "session":
        body = f"""
            SELECT {_typed(SESSION_COLUMNS)}, t.total_tokens AS "total_tokens"
            FROM kept s
            LEFT JOIN (SELECT _object, sum(total_tokens) AS total_tokens
                       FROM model_calls GROUP BY _object) t ON t._object = s.filename
            WHERE s._kind = 'session'
        """
    elif kind == "response":
        body = f"""
            SELECT {_typed(RESPONSE_COLUMNS)}, t.total_tokens AS "total_tokens"
            FROM kept r
            LEFT JOIN (SELECT _object, message_id AS _message_id, sum(total_tokens) AS total_tokens
                       FROM model_calls GROUP BY _object, message_id) t
              ON t._object = r.filename AND t._message_id = r._message_id
            WHERE r._kind = 'response'
        """
    elif kind == "model_call":
        body = "SELECT * FROM model_calls"
    else:
        body = f"SELECT {_typed(columns)} FROM kept WHERE _kind = {_sql_str(kind)}"

    final = ", ".join(f'CAST("{name}" AS {t}) AS "{name}"' for name, t in columns.items())
    return f"""
        WITH lines AS (
            SELECT *, "kind" ->> '$' AS _kind, "message_id" ->> '$' AS _message_id
            FROM read_json(
                {file_list},
                columns = {{{landing_columns}}},
                format = 'newline_delimited',
                hive_partitioning = false,
                filename = true
            )
        ),
        -- One object is one session (its newest version), identified by its session line.
        objects AS (
            SELECT filename AS _object,
                   CAST("started_at" ->> '$' AS TIMESTAMPTZ) AS _started_at,
                   "session_id" ->> '$' AS _session_id
            FROM lines
            WHERE _kind = 'session'
            QUALIFY row_number() OVER (PARTITION BY filename ORDER BY _started_at NULLS LAST) = 1
        ),
        -- A message ID found in several sessions belongs to the one that started first
        -- (tie: lower session ID). Its response, model calls and tool calls come from there.
        owners AS (
            SELECT DISTINCT ON (l._message_id) l._message_id AS message_id, l.filename AS _object
            FROM lines l LEFT JOIN objects o ON o._object = l.filename
            WHERE l._kind IN ('response', 'model_call', 'tool_call') AND l._message_id IS NOT NULL
            ORDER BY l._message_id, o._started_at ASC NULLS LAST, o._session_id ASC NULLS LAST,
                     l.filename
        ),
        kept AS (
            SELECT l.* FROM lines l LEFT JOIN owners w ON w.message_id = l._message_id
            WHERE l._message_id IS NULL OR w._object = l.filename
        ),
        model_calls AS (
            SELECT *, {call_total} AS total_tokens
            FROM (
                SELECT filename AS _object, {_typed(MODEL_CALL_COLUMNS)}
                FROM kept WHERE _kind = 'model_call'
            )
        )
        SELECT {final} FROM ({body}) ORDER BY {order_by}
    """


def _build_session_telemetry(con: duckdb.DuckDBPyConnection, landing_zone: str, output: str,
                             kind: str) -> int:
    _check_output_outside_landing(landing_zone, output)
    files = newest_session_versions(con, landing_zone)
    if not files:
        return _write_parquet(con, _empty_select(SESSION_TELEMETRY_TABLES[kind][0]), output)
    return _write_parquet(con, _session_telemetry_select(files, kind), output)


def build_sessions(con: duckdb.DuckDBPyConnection, landing_zone: str, output: str) -> int:
    """Rebuild the sessions table (one row per `session` line) and return the rows written.

    Like every session telemetry table, it reads only the newest version of each session in
    `landing_zone` (`year=YYYY/month=MM/<sessionId>/<syncedAtUtc>.jsonl`; an unversioned
    `<sessionId>.jsonl` is the oldest). An empty or missing landing zone writes a zero-row
    table with the full column set. `output` is replaced whole.
    """
    return _build_session_telemetry(con, landing_zone, output, "session")


def build_responses(con: duckdb.DuckDBPyConnection, landing_zone: str, output: str) -> int:
    """Rebuild the responses table (one row per message ID). See `build_sessions`.

    A message ID in several sessions is kept from the session with the earliest `started_at`
    (tie: lower session ID), and so are its model calls and tool calls.
    """
    return _build_session_telemetry(con, landing_zone, output, "response")


def build_model_calls(con: duckdb.DuckDBPyConnection, landing_zone: str, output: str) -> int:
    """Rebuild the model calls table (one row per `model_call` line). See `build_responses`."""
    return _build_session_telemetry(con, landing_zone, output, "model_call")


def build_tool_calls(con: duckdb.DuckDBPyConnection, landing_zone: str, output: str) -> int:
    """Rebuild the tool calls table (one row per `tool_call` line). See `build_responses`."""
    return _build_session_telemetry(con, landing_zone, output, "tool_call")


# --- All tables --------------------------------------------------------------------------------

# Locations relative to a bucket root. Tables live under `lake/`, outside the `data/` prefix
# compaction scans.
TASK_TELEMETRY_LANDING_ZONE = "telemetry"
TASK_TELEMETRY_TABLE = "lake/task_telemetry.parquet"
SESSION_TELEMETRY_LANDING_ZONE = "session-telemetry"
# Table name -> (builder, output), one per session telemetry line kind.
SESSION_TELEMETRY_OUTPUTS: Dict[str, Tuple[Callable[..., int], str]] = {
    "sessions": (build_sessions, "lake/session_telemetry/sessions.parquet"),
    "responses": (build_responses, "lake/session_telemetry/responses.parquet"),
    "model_calls": (build_model_calls, "lake/session_telemetry/model_calls.parquet"),
    "tool_calls": (build_tool_calls, "lake/session_telemetry/tool_calls.parquet"),
}
# The public bucket. `main()` also refuses whatever `DEMO_BUCKET_NAME` names.
DEFAULT_DEMO_BUCKET_NAME = "gantry-demo"


def table_builds(
    con: duckdb.DuckDBPyConnection, root: str
) -> Dict[str, Callable[[], int]]:
    """Every lake table, keyed by name, as a zero-argument build returning the rows written.

    `root` is the bucket root (`r2://<bucket>`) or a local directory. Add a table here and both
    `make load-tables` and the nightly job rebuild it.
    """
    root = root.rstrip("/")
    builds: Dict[str, Callable[[], int]] = {
        "task_telemetry": lambda: build_task_telemetry(
            con, f"{root}/{TASK_TELEMETRY_LANDING_ZONE}", f"{root}/{TASK_TELEMETRY_TABLE}"
        ),
    }
    for name, (builder, output) in SESSION_TELEMETRY_OUTPUTS.items():
        builds[name] = (
            lambda builder=builder, output=output: builder(
                con, f"{root}/{SESSION_TELEMETRY_LANDING_ZONE}", f"{root}/{output}"
            )
        )
    return builds


def rebuild_tables(
    builds: Dict[str, Callable[[], int]]
) -> Tuple[Dict[str, Optional[int]], Dict[str, str]]:
    """Run each build in turn, isolating failures.

    Returns `(rows, errors)`: `rows` has every table, with `None` for one that failed, and
    `errors` maps each failed table to its error message. A failed build never stops the
    builds after it, nor whatever the caller runs next (the nightly compaction).
    """
    rows: Dict[str, Optional[int]] = {}
    errors: Dict[str, str] = {}
    for name, build in builds.items():
        try:
            rows[name] = build()
        except Exception as exc:  # noqa: BLE001 - reported to the caller, not swallowed
            rows[name] = None
            errors[name] = f"{type(exc).__name__}: {exc}"
    return rows, errors


def main() -> int:
    """Rebuild every lake table in the configured private bucket (`R2_BUCKET_NAME`)."""
    from pipelines.compact import BUCKET_NAME, init_duckdb

    if not BUCKET_NAME:
        print("R2_BUCKET_NAME is not set", file=sys.stderr)
        return 1
    if BUCKET_NAME in (DEFAULT_DEMO_BUCKET_NAME, os.environ.get("DEMO_BUCKET_NAME")):
        print(
            f"Refusing to build lake/ tables in the public demo bucket {BUCKET_NAME}",
            file=sys.stderr,
        )
        return 1
    root = f"r2://{BUCKET_NAME}"
    rows, errors = rebuild_tables(table_builds(init_duckdb(), root))
    for name, count in rows.items():
        if name in errors:
            print(f"{name}: FAILED: {errors[name]}", file=sys.stderr)
        else:
            print(f"{name}: {count} rows")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
