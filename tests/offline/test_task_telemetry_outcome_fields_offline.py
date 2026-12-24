"""Task telemetry failure, red-green, cost and run-detail fields (issue #27).

Each test writes landing objects to a temporary directory, calls the loader, and asserts on the
output Parquet read back with DuckDB.
"""
import copy
import json
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import pytest

from pipelines.load_tables import build_task_telemetry

FIXTURE = Path(__file__).parent / "fixtures" / "task_telemetry" / "task.json"

NEW_COLUMNS = {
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
    "started_at": "TIMESTAMP WITH TIME ZONE",
    "duration_ms": "BIGINT",
    "agents_md_sha256": "VARCHAR",
    "claude_md_sha256": "VARCHAR",
}

NEW_FIELDS = (
    "error", "redGreen", "costUsd", "priceTableVersion", "inputTokens", "outputTokens",
    "cacheWriteTokens", "cacheReadTokens", "effort", "agentConfigVersion", "agentConfigHash",
    "commitSha", "startedAt", "durationMs", "instructionFiles",
)

SENTINELS = {
    "message": "SENTINEL-ERROR-MESSAGE-7f3a",
    "reason": "SENTINEL-REDGREEN-REASON-91bc",
    "command": "SENTINEL-RED-TEST-COMMAND-44de",
    "file": "SENTINEL-RED-TEST-FILE-0a12",
}


@pytest.fixture
def con():
    c = duckdb.connect()
    c.execute("SET TimeZone = 'UTC'")
    yield c
    c.close()


@pytest.fixture
def landing(tmp_path):
    return tmp_path / "landing" / "telemetry"


@pytest.fixture
def output(tmp_path):
    return tmp_path / "lake" / "task_telemetry.parquet"


def full_record() -> dict:
    rec = json.loads(FIXTURE.read_text(encoding="utf-8"))
    rec.update({
        "error": {"kind": "agent_error", "message": SENTINELS["message"]},
        "redGreen": {
            "result": "failed",
            "reason": SENTINELS["reason"],
            "redTestCommand": SENTINELS["command"],
            "redTestFiles": [SENTINELS["file"]],
            "redExitCode": 1,
            "greenExitCode": 2,
            "suiteExitCode": 3,
            "fixRetries": 2,
            "redTestModified": True,
        },
        "instructionFiles": {"AGENTS.md": "a" * 64, "CLAUDE.md": "c" * 64},
    })
    return rec


def put(landing: Path, record: dict, name: str = None) -> None:
    path = landing / "year=2026" / "month=12" / f"{name or record['taskId']}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")


def build(con, landing, output) -> int:
    return build_task_telemetry(con, str(landing), str(output))


def schema(con, output) -> dict:
    return {
        r[0]: r[1]
        for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{output}')").fetchall()
    }


def rows(con, output):
    cur = con.execute(f"SELECT * FROM read_parquet('{output}') ORDER BY task_id")
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def utc(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def test_full_record_loads_every_new_column(con, landing, output):
    put(landing, full_record())

    assert build(con, landing, output) == 1

    cols = schema(con, output)
    for name, sql_type in NEW_COLUMNS.items():
        assert cols.get(name) == sql_type, name
    [row] = rows(con, output)
    assert {k: row[k] for k in NEW_COLUMNS} == {
        "error_kind": "agent_error",
        "red_green_result": "failed",
        "red_exit_code": 1,
        "green_exit_code": 2,
        "suite_exit_code": 3,
        "fix_retries": 2,
        "red_test_modified": True,
        "cost_usd": 1.23,
        "price_table_version": "1",
        "input_tokens": 1000,
        "output_tokens": 2456,
        "cache_write_tokens": 20000,
        "cache_read_tokens": 100000,
        "effort": "high",
        "agent_config_version": "3",
        "agent_config_hash": "0123456789abcdef",
        "commit_sha": "73443b0",
        "started_at": utc("2024-01-15T09:59:00.000Z"),
        "duration_ms": 1905500,
        "agents_md_sha256": "a" * 64,
        "claude_md_sha256": "c" * 64,
    }


def test_failed_and_finished_runs_are_distinguishable(con, landing, output):
    failed = full_record()
    failed["taskId"] = "failed"
    finished = copy.deepcopy(failed)
    finished["taskId"] = "finished"
    del finished["error"]

    put(landing, failed)
    put(landing, finished)
    build(con, landing, output)

    by_id = {r["task_id"]: r for r in rows(con, output)}
    assert by_id["failed"]["error_kind"] == "agent_error"
    assert by_id["finished"]["error_kind"] is None
    strip = lambda r: {k: v for k, v in r.items() if k != "task_id"}
    assert strip(by_id["failed"]) != strip(by_id["finished"])


def test_record_without_new_fields_loads_nulls(con, landing, output):
    rec = full_record()
    for field in NEW_FIELDS:
        rec.pop(field, None)
    put(landing, rec)

    assert build(con, landing, output) == 1

    [row] = rows(con, output)
    for name in NEW_COLUMNS:
        assert row[name] is None, name
    assert row["task_id"] == "task-0001"


@pytest.mark.parametrize("change", [
    {"redGreen": {"result": "passed"}},
    {"redGreen": None},
    {"instructionFiles": {}},
    {"instructionFiles": None},
    {"error": None},
    {"costUsd": None},
    {"redGreen": {"result": "passed", "brandNew": {"deep": [1, 2]}}},
    {"error": {"kind": "timeout", "extra": 5}},
    {"instructionFiles": {"AGENTS.md": "x", "OTHER.md": "y"}},
])
def test_partial_null_and_unknown_nested_fields_load(con, landing, output, change):
    rec = full_record()
    rec.update(change)
    rec["somethingNew"] = {"a": 1}
    put(landing, rec)

    assert build(con, landing, output) == 1

    [row] = rows(con, output)
    if change.get("redGreen", ...) is None:
        assert row["red_green_result"] is None and row["fix_retries"] is None
    if "redGreen" in change and change["redGreen"] is not None:
        assert row["red_green_result"] == "passed"
        assert row["red_exit_code"] is None
    if "costUsd" in change:
        assert row["cost_usd"] is None
    if change.get("instructionFiles") == {}:
        assert row["agents_md_sha256"] is None and row["claude_md_sha256"] is None
    if change.get("error") is None and "error" in change:
        assert row["error_kind"] is None


def test_free_text_fields_are_not_loaded(con, landing, output):
    put(landing, full_record())
    build(con, landing, output)

    names = set(schema(con, output))
    for banned in ("error_message", "message", "reason", "red_green_reason",
                   "red_test_command", "red_test_files"):
        assert banned not in names
    [row] = rows(con, output)
    dumped = repr(row)
    for sentinel in SENTINELS.values():
        assert sentinel not in dumped


def test_empty_landing_zone_has_every_column(con, landing, output):
    assert build(con, landing, output) == 0

    cols = schema(con, output)
    for name, sql_type in NEW_COLUMNS.items():
        assert cols.get(name) == sql_type, name
