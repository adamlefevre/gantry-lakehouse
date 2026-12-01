"""Session telemetry tables, built from a local or moto landing zone (ADR 0001, ADR 0002).

Each test writes landing objects (`docs/session-telemetry.md`) to a temporary directory, or to
the moto bucket from conftest.py, runs the loader or the nightly job, and asserts on the output
Parquet read back with DuckDB. No real session content is used.
"""
import hashlib
import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import pytest

from pipelines import load_tables
from pipelines.load_tables import (
    SESSION_TELEMETRY_OUTPUTS,
    TASK_TELEMETRY_TABLE,
    build_model_calls,
    build_responses,
    build_sessions,
    build_tool_calls,
    rebuild_tables,
    table_builds,
)
from pipelines.session_extract import extract_sessions
from test_session_extract_offline import SENTINELS, SID, main_session_lines, subagent_lines, write_jsonl

BUILDERS = {
    "sessions": build_sessions,
    "responses": build_responses,
    "model_calls": build_model_calls,
    "tool_calls": build_tool_calls,
}

TOKENS = [
    ("input_tokens", "BIGINT"), ("output_tokens", "BIGINT"), ("cache_read_tokens", "BIGINT"),
    ("cache_creation_tokens", "BIGINT"), ("cache_creation_5m_tokens", "BIGINT"),
    ("cache_creation_1h_tokens", "BIGINT"),
]
TZ = "TIMESTAMP WITH TIME ZONE"
EXPECTED_SCHEMAS = {
    "sessions": [
        ("session_id", "VARCHAR"), ("contract_version", "BIGINT"), ("started_at", TZ),
        ("ended_at", TZ), ("project", "VARCHAR"), ("claude_code_version", "VARCHAR"),
        ("response_count", "BIGINT"), ("tool_call_count", "BIGINT"), ("files_read", "BIGINT"),
        ("files_modified", "BIGINT"), ("task_type", "VARCHAR"), ("outcome", "VARCHAR"),
        ("total_tokens", "BIGINT"),
    ],
    "responses": [
        ("session_id", "VARCHAR"), ("message_id", "VARCHAR"), ("agent_id", "VARCHAR"),
        ("is_subagent", "BOOLEAN"), ("timestamp", TZ), ("model", "VARCHAR"), *TOKENS,
        ("service_tier", "VARCHAR"), ("speed", "VARCHAR"), ("project", "VARCHAR"),
        ("git_branch", "VARCHAR"), ("claude_code_version", "VARCHAR"), ("total_tokens", "BIGINT"),
    ],
    "model_calls": [
        ("session_id", "VARCHAR"), ("message_id", "VARCHAR"), ("agent_id", "VARCHAR"),
        ("call_index", "BIGINT"), ("type", "VARCHAR"), ("model", "VARCHAR"), *TOKENS,
        ("total_tokens", "BIGINT"),
    ],
    "tool_calls": [
        ("session_id", "VARCHAR"), ("message_id", "VARCHAR"), ("agent_id", "VARCHAR"),
        ("seq", "BIGINT"), ("timestamp", TZ), ("tool", "VARCHAR"), ("is_error", "BOOLEAN"),
        ("exit_code", "BIGINT"),
    ],
}


# --- Landing objects -----------------------------------------------------------------------------

def session(sid, started_at, **extra):
    return {"kind": "session", "contract_version": 1, "session_id": sid, "started_at": started_at,
            "ended_at": started_at, "project": "proj", "claude_code_version": "2.1.332",
            "response_count": 1, "tool_call_count": 1, "files_read": 0, "files_modified": 0,
            "task_type": None, "outcome": None, **extra}


def response(sid, mid, ts, **extra):
    return {"kind": "response", "session_id": sid, "message_id": mid, "agent_id": None,
            "is_subagent": False, "timestamp": ts, "model": "claude-opus-5-5",
            "input_tokens": 1, "output_tokens": 2, "cache_read_tokens": 3,
            "cache_creation_tokens": 4, "cache_creation_5m_tokens": 0,
            "cache_creation_1h_tokens": 4, "service_tier": "standard", "speed": "standard",
            "project": "proj", "git_branch": "main", "claude_code_version": "2.1.332", **extra}


def model_call(sid, mid, index, inp=1, out=2, read=3, create=4, **extra):
    return {"kind": "model_call", "session_id": sid, "message_id": mid, "agent_id": None,
            "call_index": index, "type": "message", "model": "claude-opus-5-5",
            "input_tokens": inp, "output_tokens": out, "cache_read_tokens": read,
            "cache_creation_tokens": create, "cache_creation_5m_tokens": 0,
            "cache_creation_1h_tokens": create, **extra}


def tool_call(sid, mid, seq, **extra):
    return {"kind": "tool_call", "session_id": sid, "message_id": mid, "agent_id": None,
            "seq": seq, "timestamp": "2026-11-10T09:00:00.000Z", "tool": "Bash",
            "is_error": False, "exit_code": 0, **extra}


def simple(sid, started_at, mid, **session_extra):
    """One session with one response, one model call and one tool call."""
    return [session(sid, started_at, **session_extra), response(sid, mid, started_at),
            model_call(sid, mid, 0), tool_call(sid, mid, 0)]


def put(landing: Path, sid: str, lines, version: str = None, month: str = "year=2026/month=11"):
    name = f"{sid}/{version}.jsonl" if version else f"{sid}.jsonl"
    path = landing / month / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    return path


# --- Helpers -------------------------------------------------------------------------------------

@pytest.fixture
def con():
    c = duckdb.connect()
    c.execute("SET TimeZone = 'UTC'")
    yield c
    c.close()


@pytest.fixture
def landing(tmp_path):
    return tmp_path / "landing" / "session-telemetry"


@pytest.fixture
def lake(tmp_path):
    return tmp_path / "lake" / "session_telemetry"


def build(con, landing, lake, table):
    return BUILDERS[table](con, str(landing), str(lake / f"{table}.parquet"))


def read(con, location, order_by=None):
    cur = con.execute(f"SELECT * FROM read_parquet('{location}')"
                      + (f" ORDER BY {order_by}" if order_by else ""))
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def rows(con, landing, lake, table, order_by=None):
    build(con, landing, lake, table)
    return read(con, lake / f"{table}.parquet", order_by)


def schema(con, location):
    return [(r[0], r[1]) for r in
            con.execute(f"DESCRIBE SELECT * FROM read_parquet('{location}')").fetchall()]


def utc(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def snapshot(root: Path) -> dict:
    return {str(p.relative_to(root)): ((hashlib.sha256(p.read_bytes()).hexdigest(),
                                        p.stat().st_mtime_ns) if p.is_file() else "dir")
            for p in sorted(root.rglob("*"))}


# --- Tests ---------------------------------------------------------------------------------------

def test_extracted_session_loads_into_four_declared_tables(con, tmp_path, landing, lake):
    projects = tmp_path / "projects"
    write_jsonl(projects / "p" / f"{SID}.jsonl", main_session_lines())
    write_jsonl(projects / "p" / SID / "subagents" / "agent-a1b2c3.jsonl", subagent_lines())
    [key] = extract_sessions(projects, landing)
    objects = [json.loads(line) for line in (landing / key).read_text(encoding="utf-8").splitlines()]
    count = {kind: sum(o["kind"] == kind for o in objects)
             for kind in ("session", "response", "model_call", "tool_call")}

    built = {table: build(con, landing, lake, table) for table in BUILDERS}

    assert built == {"sessions": 1, "responses": count["response"],
                     "model_calls": count["model_call"], "tool_calls": count["tool_call"]}
    for table, expected in EXPECTED_SCHEMAS.items():
        assert schema(con, lake / f"{table}.parquet") == expected
        assert not any("cost" in name for name, _ in expected)
    [s] = read(con, lake / "sessions.parquet")
    assert s["session_id"] == SID and s["started_at"] == utc(objects[0]["started_at"])
    subagent = read(con, lake / "responses.parquet", "message_id")
    assert {r["agent_id"] for r in subagent if r["is_subagent"]} == {"a1b2c3"}
    dump = json.dumps([read(con, lake / f"{t}.parquet") for t in BUILDERS], default=str)
    assert not any(value in dump for value in SENTINELS.values())


def test_only_the_newest_version_of_a_session_is_read(con, landing, lake):
    put(landing, "s1", simple("s1", "2026-11-10T09:00:00.000Z", "m-old", outcome="flawed"))
    put(landing, "s1", simple("s1", "2026-11-10T09:00:00.000Z", "m-mid", outcome="blocked"),
        version="20261111T080000000Z")
    newest = simple("s1", "2026-11-10T09:00:00.000Z", "m-new", outcome="success")
    put(landing, "s1", newest, version="20261112T080000000Z")
    put(landing, "s2", simple("s2", "2026-11-11T09:00:00.000Z", "m-s2"))

    sessions = rows(con, landing, lake, "sessions", "session_id")
    assert [(s["session_id"], s["outcome"]) for s in sessions] == [("s1", "success"), ("s2", None)]
    for table in ("responses", "model_calls", "tool_calls"):
        assert [r["message_id"] for r in rows(con, landing, lake, table, "message_id")] == ["m-new", "m-s2"]


def test_unversioned_object_is_the_oldest_version_even_in_a_later_month(con, landing, lake):
    put(landing, "s1", simple("s1", "2026-10-31T09:00:00.000Z", "m-versioned"),
        version="20261031T100000000Z", month="year=2026/month=10")
    put(landing, "s1", simple("s1", "2026-10-31T09:00:00.000Z", "m-legacy"), month="year=2026/month=11")

    assert [r["message_id"] for r in rows(con, landing, lake, "responses")] == ["m-versioned"]


def test_unversioned_object_alone_is_read(con, landing, lake):
    put(landing, "s1", simple("s1", "2026-11-10T09:00:00.000Z", "m1"))

    assert [r["message_id"] for r in rows(con, landing, lake, "responses")] == ["m1"]


def test_message_in_two_sessions_is_kept_from_the_earlier_started_session(con, landing, lake):
    # The later session sorts first by ID and by path, so neither can decide the winner.
    later = [session("a-later", "2026-11-12T00:00:00.000Z"),
             response("a-later", "shared", "2026-11-12T00:00:00.000Z", model="later-model"),
             model_call("a-later", "shared", 0, inp=1000), model_call("a-later", "shared", 1, inp=1000),
             tool_call("a-later", "shared", 0, tool="Write"), tool_call("a-later", "shared", 1),
             response("a-later", "own", "2026-11-12T00:01:00.000Z"), model_call("a-later", "own", 0),
             tool_call("a-later", None, 2, tool="Grep")]
    earlier = [session("b-earlier", "2026-11-10T00:00:00.000Z"),
               response("b-earlier", "shared", "2026-11-10T00:00:00.000Z", model="earlier-model"),
               model_call("b-earlier", "shared", 0, inp=7), tool_call("b-earlier", "shared", 0, tool="Read")]
    put(landing, "a-later", later, version="20261112T000000000Z")
    put(landing, "b-earlier", earlier, version="20261110T000000000Z")

    responses = rows(con, landing, lake, "responses", "message_id")
    assert [(r["message_id"], r["session_id"], r["model"]) for r in responses] == [
        ("own", "a-later", "claude-opus-5-5"), ("shared", "b-earlier", "earlier-model")]
    calls = rows(con, landing, lake, "model_calls", "message_id, call_index")
    assert [(c["message_id"], c["session_id"], c["input_tokens"]) for c in calls] == [
        ("own", "a-later", 1), ("shared", "b-earlier", 7)]
    tools = rows(con, landing, lake, "tool_calls", "session_id, seq")
    assert [(t["session_id"], t["message_id"], t["tool"]) for t in tools] == [
        ("a-later", None, "Grep"), ("b-earlier", "shared", "Read")]
    # Both sessions stay; the shared message's tokens count once, in the earlier session.
    totals = {s["session_id"]: s["total_tokens"] for s in rows(con, landing, lake, "sessions")}
    assert totals == {"b-earlier": 7 + 2 + 3 + 4, "a-later": 1 + 2 + 3 + 4}


def test_tie_on_started_at_keeps_the_lower_session_id(con, landing, lake):
    put(landing, "s-b", simple("s-b", "2026-11-10T00:00:00.000Z", "shared"), version="20261110T000000000Z")
    put(landing, "s-a", simple("s-a", "2026-11-10T01:00:00.000+01:00", "shared"),
        version="20261111T000000000Z")

    for table in ("responses", "model_calls", "tool_calls"):
        assert [r["session_id"] for r in rows(con, landing, lake, table)] == ["s-a"]


def test_total_tokens_come_from_model_calls_never_from_response_fields(con, landing, lake):
    lines = [session("s1", "2026-11-10T09:00:00.000Z"),
             # Top-level usage leaves out the advisor call; these fields must not be totalled.
             response("s1", "m1", "2026-11-10T09:00:00.000Z", input_tokens=100, output_tokens=100,
                      cache_read_tokens=100, cache_creation_tokens=100),
             model_call("s1", "m1", 0, inp=10, out=20, read=30, create=40),
             model_call("s1", "m1", 1, inp=5, out=6, read=None, create=None, type="advisor_message",
                        model="advisor-model"),
             response("s1", "m2", "2026-11-10T09:01:00.000Z"),
             model_call("s1", "m2", 0, inp=None, out=None, read=None, create=None)]
    put(landing, "s1", lines, version="20261110T100000000Z")

    calls = rows(con, landing, lake, "model_calls", "message_id, call_index")
    assert [c["total_tokens"] for c in calls] == [100, 11, None]
    responses = rows(con, landing, lake, "responses", "message_id")
    assert [(r["input_tokens"], r["total_tokens"]) for r in responses] == [(100, 111), (1, None)]
    [s] = rows(con, landing, lake, "sessions")
    assert s["total_tokens"] == 111


def test_legacy_object_without_model_calls_has_null_total_tokens(con, landing, lake):
    put(landing, "s1", [session("s1", "2026-11-10T09:00:00.000Z"),
                        response("s1", "m1", "2026-11-10T09:00:00.000Z")])

    [r] = rows(con, landing, lake, "responses")
    assert r["input_tokens"] == 1 and r["total_tokens"] is None
    assert rows(con, landing, lake, "sessions")[0]["total_tokens"] is None
    assert rows(con, landing, lake, "model_calls") == []


def test_unknown_kinds_and_fields_are_ignored(con, landing, lake):
    lines = simple("s1", "2026-11-10T09:00:00.000Z", "m1")
    for line in lines:
        line["future_field"] = {"nested": [1, 2]}
    # A kind this loader doesn't know, reusing known field names with other types and the
    # same message ID: it must neither fail the build nor take part in ownership.
    lines.insert(1, {"kind": "future_kind", "seq": "not-a-number", "timestamp": {"x": 1},
                     "is_error": "maybe", "message_id": "m1", "session_id": 42})
    put(landing, "s1", lines, version="20261110T100000000Z")
    put(landing, "s0", [{"kind": "future_kind", "message_id": "m1"}], version="20261101T000000000Z")

    built = {table: build(con, landing, lake, table) for table in BUILDERS}

    assert built == {"sessions": 1, "responses": 1, "model_calls": 1, "tool_calls": 1}
    for table, expected in EXPECTED_SCHEMAS.items():
        assert schema(con, lake / f"{table}.parquet") == expected
    assert read(con, lake / "tool_calls.parquet")[0]["session_id"] == "s1"


@pytest.mark.parametrize("table,line_index,field", [
    ("sessions", 0, "started_at"),
    ("sessions", 0, "outcome"),
    ("sessions", 0, "files_modified"),
    ("responses", 1, "agent_id"),
    ("responses", 1, "timestamp"),
    ("responses", 1, "is_subagent"),
    ("model_calls", 2, "call_index"),
    ("model_calls", 2, "cache_creation_1h_tokens"),
    ("tool_calls", 3, "exit_code"),
    ("tool_calls", 3, "is_error"),
])
def test_missing_field_loads_as_null(con, landing, lake, table, line_index, field):
    lines = simple("s1", "2026-11-10T09:00:00.000Z", "m1")
    del lines[line_index][field]
    put(landing, "s1", lines, version="20261110T100000000Z")

    assert build(con, landing, lake, table) == 1
    assert schema(con, lake / f"{table}.parquet") == EXPECTED_SCHEMAS[table]
    [row] = read(con, lake / f"{table}.parquet")
    assert row[field] is None
    assert row["session_id"] == "s1"


@pytest.mark.parametrize("create_dir", [True, False])
def test_empty_or_missing_landing_zone_writes_zero_row_tables(con, landing, lake, create_dir):
    if create_dir:
        (landing / "year=2026" / "month=11").mkdir(parents=True)

    for table, expected in EXPECTED_SCHEMAS.items():
        assert build(con, landing, lake, table) == 0
        assert schema(con, lake / f"{table}.parquet") == expected
        assert read(con, lake / f"{table}.parquet") == []
    assert landing.exists() == create_dir


def test_landing_zone_is_unchanged_and_never_an_output(con, landing, lake):
    put(landing, "s1", simple("s1", "2026-11-10T09:00:00.000Z", "m1"))
    put(landing, "s1", simple("s1", "2026-11-10T09:00:00.000Z", "m2"), version="20261111T000000000Z")
    before = snapshot(landing)

    for table in BUILDERS:
        build(con, landing, lake, table)
        with pytest.raises(ValueError, match="landing zone"):
            BUILDERS[table](con, str(landing), str(landing / "year=2026" / f"{table}.parquet"))

    assert snapshot(landing) == before


# Every lake table's output, relative to the bucket root.
OUTPUTS = {"task_telemetry": TASK_TELEMETRY_TABLE,
           **{name: output for name, (_, output) in SESSION_TELEMETRY_OUTPUTS.items()}}


def test_rebuild_tables_keeps_going_when_one_table_fails(con, tmp_path):
    root = tmp_path / "bucket"
    put(root / "session-telemetry", "s1", simple("s1", "2026-11-10T09:00:00.000Z", "m1"))
    bad = root / "telemetry" / "year=2026" / "month=11" / "broken.json"
    bad.parent.mkdir(parents=True)
    bad.write_text("{ this is not json", encoding="utf-8")

    rows, errors = rebuild_tables(table_builds(con, str(root)))

    assert list(errors) == ["task_telemetry"]
    assert rows == {"task_telemetry": None, "sessions": 1, "responses": 1, "model_calls": 1,
                    "tool_calls": 1}
    assert not (root / "lake" / "task_telemetry.parquet").exists()
    for name in BUILDERS:
        assert (root / OUTPUTS[name]).is_file()


def test_every_table_is_in_the_nightly_registry(tmp_path):
    assert set(table_builds(duckdb.connect(), str(tmp_path))) == {"task_telemetry", *BUILDERS}
    assert set(OUTPUTS.values()) == {
        "lake/task_telemetry.parquet", *(f"lake/session_telemetry/{t}.parquet" for t in BUILDERS)}


# --- The nightly job, against the moto bucket ----------------------------------------------------

BUCKET = os.environ["R2_BUCKET_NAME"]  # set by conftest.py before import
PREFIXES = ("telemetry/", "session-telemetry/", "lake/")


@pytest.fixture
def bucket():
    from pipelines.compact import get_s3_client
    s3 = get_s3_client()

    def clear():
        for prefix in PREFIXES:
            for obj in s3.list_objects_v2(Bucket=BUCKET, Prefix=prefix).get("Contents", []):
                s3.delete_object(Bucket=BUCKET, Key=obj["Key"])

    clear()
    yield s3
    clear()


def put_s3(s3, key, lines):
    s3.put_object(Bucket=BUCKET, Key=key, Body="".join(json.dumps(l) + "\n" for l in lines).encode())


def seed(s3, task_body: bytes):
    from pipelines.compact import init_duckdb
    s3.put_object(Bucket=BUCKET, Key="telemetry/year=2026/month=11/t1.json", Body=task_body)
    put_s3(s3, "session-telemetry/year=2026/month=11/s1.jsonl",
           simple("s1", "2026-11-10T09:00:00.000Z", "m-legacy"))
    put_s3(s3, "session-telemetry/year=2026/month=11/s1/20261111T000000000Z.jsonl",
           simple("s1", "2026-11-10T09:00:00.000Z", "m-new"))
    data = f"data/test_runs/run_{uuid.uuid4().hex[:8]}"
    con = init_duckdb()
    for i in range(2):
        con.execute(f"COPY (SELECT {i} AS x) TO 'r2://{BUCKET}/{data}/f{i}.parquet' (FORMAT PARQUET)")
    landing = {o["Key"]: o["ETag"] for p in ("telemetry/", "session-telemetry/")
               for o in s3.list_objects_v2(Bucket=BUCKET, Prefix=p)["Contents"]}
    return data, landing


def keys(s3, prefix):
    return sorted(o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET, Prefix=prefix).get("Contents", []))


def test_nightly_job_builds_every_table_then_compacts(bucket):
    pytest.importorskip("modal")
    from jobs.scheduled_compaction import run_daily_compaction
    data, landing = seed(bucket, json.dumps({"taskId": "t1", "totalTokens": 5}).encode())

    result = run_daily_compaction.local()

    assert result["status"] == "success" and result["table_errors"] == {}
    assert result["table_rows"] == {"task_telemetry": 1, "sessions": 1, "responses": 1,
                                    "model_calls": 1, "tool_calls": 1}
    assert keys(bucket, "lake/") == sorted(OUTPUTS.values())
    [compacted] = keys(bucket, data)
    assert "compacted-" in compacted
    responses = duckdb_r2().execute(
        f"SELECT message_id FROM read_parquet('r2://{BUCKET}/lake/session_telemetry/responses.parquet')"
    ).fetchall()
    assert responses == [("m-new",)]
    after = {o["Key"]: o["ETag"] for p in ("telemetry/", "session-telemetry/")
             for o in bucket.list_objects_v2(Bucket=BUCKET, Prefix=p)["Contents"]}
    assert after == landing


def test_nightly_job_runs_other_tables_and_compaction_when_a_table_fails(bucket):
    pytest.importorskip("modal")
    from jobs.scheduled_compaction import run_daily_compaction
    data, landing = seed(bucket, b"{ broken")

    result = run_daily_compaction.local()

    assert result["status"] == "partial"
    assert list(result["table_errors"]) == ["task_telemetry"]
    assert result["table_rows"]["task_telemetry"] is None
    assert keys(bucket, "lake/") == sorted(
        output for name, output in OUTPUTS.items() if name != "task_telemetry")
    [compacted] = keys(bucket, data)
    assert "compacted-" in compacted


def test_load_tables_main_builds_every_table_and_exits_nonzero_on_failure(bucket, capsys):
    seed(bucket, b"{ broken")

    assert load_tables.main() == 1

    out, err = capsys.readouterr()
    assert "sessions: 1 rows" in out and "task_telemetry: FAILED" in err
    assert len(keys(bucket, "lake/")) == len(OUTPUTS) - 1


def test_load_tables_main_refuses_a_missing_bucket(monkeypatch, capsys):
    from pipelines import compact
    monkeypatch.setattr(compact, "BUCKET_NAME", "")

    assert load_tables.main() == 1
    assert "R2_BUCKET_NAME is not set" in capsys.readouterr().err


def duckdb_r2():
    from pipelines.compact import init_duckdb
    return init_duckdb()
