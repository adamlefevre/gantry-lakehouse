"""Task telemetry table built from a local landing zone. No bucket, credentials or network.

Each test writes landing objects to a temporary directory, calls the loader, and asserts on the
output Parquet read back with DuckDB.
"""
import copy
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import pytest

from pipelines.load_tables import build_task_telemetry

FIXTURE = Path(__file__).parent / "fixtures" / "task_telemetry" / "task.json"

EXPECTED_SCHEMA = [
    ("task_id", "VARCHAR"),
    ("model", "VARCHAR"),
    ("total_tokens", "BIGINT"),
    ("steps_count", "BIGINT"),
    ("patch_bytes", "BIGINT"),
    ("verification", "VARCHAR"),
    ("test_command", "VARCHAR"),
    ("completed_at", "TIMESTAMP WITH TIME ZONE"),
    ("error_kind", "VARCHAR"),
    ("red_green_result", "VARCHAR"),
    ("red_exit_code", "BIGINT"),
    ("green_exit_code", "BIGINT"),
    ("suite_exit_code", "BIGINT"),
    ("fix_retries", "BIGINT"),
    ("red_test_modified", "BOOLEAN"),
    ("cost_usd", "DOUBLE"),
    ("price_table_version", "VARCHAR"),
    ("input_tokens", "BIGINT"),
    ("output_tokens", "BIGINT"),
    ("cache_write_tokens", "BIGINT"),
    ("cache_read_tokens", "BIGINT"),
    ("effort", "VARCHAR"),
    ("agent_config_version", "VARCHAR"),
    ("agent_config_hash", "VARCHAR"),
    ("commit_sha", "VARCHAR"),
    ("started_at", "TIMESTAMP WITH TIME ZONE"),
    ("duration_ms", "BIGINT"),
    ("agents_md_sha256", "VARCHAR"),
    ("claude_md_sha256", "VARCHAR"),
]


@pytest.fixture
def con():
    c = duckdb.connect()
    # Read timestamps back in UTC regardless of the machine's zone.
    c.execute("SET TimeZone = 'UTC'")
    yield c
    c.close()


@pytest.fixture
def landing(tmp_path):
    return tmp_path / "landing" / "telemetry"


@pytest.fixture
def output(tmp_path):
    return tmp_path / "lake" / "task_telemetry.parquet"


@pytest.fixture
def record():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def put(landing: Path, record: dict, year: int, month: int, name: str = None) -> Path:
    path = landing / f"year={year}" / f"month={month:02d}" / f"{name or record['taskId']}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def build(con, landing, output) -> int:
    return build_task_telemetry(con, str(landing), str(output))


def schema(con, output):
    return [
        (r[0], r[1])
        for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{output}')").fetchall()
    ]


def rows(con, output):
    cur = con.execute(f"SELECT * FROM read_parquet('{output}') ORDER BY task_id")
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def utc(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def test_one_object_produces_one_typed_row(con, landing, output, record):
    put(landing, record, 2024, 1)

    assert build(con, landing, output) == 1

    assert schema(con, output) == EXPECTED_SCHEMA
    assert rows(con, output) == [{
        "task_id": "task-0001",
        "model": "claude-opus-5-5",
        "total_tokens": 123456,
        "steps_count": 17,
        "patch_bytes": len(record["patch"].encode("utf-8")),
        "verification": "pending",
        "test_command": "pytest tests/offline",
        "completed_at": utc("2024-01-15T10:30:45.500Z"),
        "error_kind": None,
        "red_green_result": None,
        "red_exit_code": None,
        "green_exit_code": None,
        "suite_exit_code": None,
        "fix_retries": None,
        "red_test_modified": None,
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
        "agents_md_sha256": None,
        "claude_md_sha256": None,
    }]


def test_patch_is_replaced_by_its_utf8_byte_length(con, landing, output, record):
    ascii_rec = dict(record, taskId="ascii", patch="diff --git a/x b/x\n+hello\n")
    non_ascii = dict(record, taskId="non-ascii", patch="+Café ✓ 日本語 🚀\n")
    put(landing, ascii_rec, 2024, 1)
    put(landing, non_ascii, 2024, 1)

    build(con, landing, output)

    assert "patch" not in [name for name, _ in schema(con, output)]
    by_id = {r["task_id"]: r["patch_bytes"] for r in rows(con, output)}
    assert by_id["ascii"] == len(ascii_rec["patch"].encode("utf-8"))
    assert by_id["non-ascii"] == len(non_ascii["patch"].encode("utf-8"))
    assert by_id["non-ascii"] != len(non_ascii["patch"])  # bytes, not characters


def test_same_task_in_two_months_keeps_latest_completed_at(con, landing, output, record):
    first = dict(record, completedAt="2024-01-31T23:50:00Z", stepsCount=5)
    rerun = dict(record, completedAt="2024-02-01T00:10:00Z", stepsCount=9)
    # Write the later run first so file order can't decide the winner.
    put(landing, rerun, 2024, 2)
    put(landing, first, 2024, 1)

    assert build(con, landing, output) == 1

    [row] = rows(con, output)
    assert row["task_id"] == record["taskId"]
    assert row["completed_at"] == utc("2024-02-01T00:10:00Z")
    assert row["steps_count"] == 9


def test_latest_completed_at_wins_even_from_an_earlier_partition(con, landing, output, record):
    # Compare completedAt values, not partition names.
    put(landing, dict(record, completedAt="2024-03-01T00:00:00Z", model="new"), 2024, 1)
    put(landing, dict(record, completedAt="2024-02-01T00:00:00Z", model="old"), 2024, 2)

    build(con, landing, output)

    [row] = rows(con, output)
    assert row["model"] == "new"


def test_completed_at_offset_is_converted_to_utc(con, landing, output, record):
    put(landing, dict(record, completedAt="2024-02-01T01:00:00+02:00"), 2024, 1)

    build(con, landing, output)

    assert rows(con, output)[0]["completed_at"] == utc("2024-01-31T23:00:00Z")


@pytest.mark.parametrize("field,column", [
    ("model", "model"),
    ("totalTokens", "total_tokens"),
    ("stepsCount", "steps_count"),
    ("patch", "patch_bytes"),
    ("verification", "verification"),
    ("testCommand", "test_command"),
    ("completedAt", "completed_at"),
])
def test_missing_field_loads_as_null(con, landing, output, record, field, column):
    incomplete = copy.deepcopy(record)
    del incomplete[field]
    put(landing, incomplete, 2024, 1)

    assert build(con, landing, output) == 1

    assert schema(con, output) == EXPECTED_SCHEMA
    [row] = rows(con, output)
    assert row[column] is None
    assert row["task_id"] == record["taskId"]


def test_objects_without_task_id_are_not_merged(con, landing, output, record):
    a, b = dict(record), dict(record)
    del a["taskId"], b["taskId"]
    put(landing, a, 2024, 1, name="a")
    put(landing, b, 2024, 1, name="b")

    assert build(con, landing, output) == 2
    assert [r["task_id"] for r in rows(con, output)] == [None, None]


def test_empty_landing_zone_writes_zero_row_table(con, landing, output):
    (landing / "year=2024" / "month=01").mkdir(parents=True)

    assert build(con, landing, output) == 0

    assert schema(con, output) == EXPECTED_SCHEMA
    assert rows(con, output) == []


def test_missing_landing_zone_writes_zero_row_table(con, landing, output):
    assert not landing.exists()

    assert build(con, landing, output) == 0

    assert schema(con, output) == EXPECTED_SCHEMA
    assert rows(con, output) == []
    assert not landing.exists()


def test_rebuild_replaces_existing_output(con, landing, output, record):
    stale = put(landing, dict(record, taskId="stale"), 2024, 1)
    put(landing, dict(record, taskId="kept"), 2024, 1)
    assert build(con, landing, output) == 2

    # Simulate a different landing zone state; the rebuild must not carry old rows over.
    stale.unlink()
    put(landing, dict(record, taskId="new"), 2024, 2)
    assert build(con, landing, output) == 2

    assert [r["task_id"] for r in rows(con, output)] == ["kept", "new"]


def snapshot(root: Path) -> dict:
    """Every path under root, with each file's content hash and mtime."""
    return {
        str(p.relative_to(root)): (
            (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
            if p.is_file() else "dir"
        )
        for p in sorted(root.rglob("*"))
    }


def test_landing_zone_is_unchanged_by_a_build(con, landing, output, record):
    put(landing, record, 2024, 1)
    put(landing, dict(record, completedAt="2024-02-02T00:00:00Z"), 2024, 2)
    put(landing, dict(record, taskId="other"), 2024, 2)
    before = snapshot(landing)

    build(con, landing, output)
    build(con, landing, output)

    assert snapshot(landing) == before


def test_refuses_to_write_inside_the_landing_zone(con, landing, record):
    put(landing, record, 2024, 1)
    before = snapshot(landing)

    with pytest.raises(ValueError, match="landing zone"):
        build(con, landing, landing / "task_telemetry.parquet")

    assert snapshot(landing) == before
