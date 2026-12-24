"""Nightly maintenance job: lake tables first, then compaction, on the local moto S3 server.

The job body is called with Modal's `.local()`, so nothing reaches Modal or R2. The Modal
wiring itself (image, secret, schedule) is not exercised here.
"""
import json
import uuid
from pathlib import Path

import pytest

pytest.importorskip("modal")

from pipelines import compact, load_tables
from pipelines.compact import get_s3_client, init_duckdb
from pipelines.load_tables import (
    TASK_TELEMETRY_TABLE,
    rebuild_tables,
    table_builds,
)

FIXTURE = Path(__file__).parent / "fixtures" / "task_telemetry" / "task.json"
ROWS_PER_FILE = 1_000


@pytest.fixture(scope="module")
def s3():
    return get_s3_client()


@pytest.fixture(scope="module")
def con():
    return init_duckdb()


@pytest.fixture(scope="module")
def job():
    from jobs.scheduled_compaction import run_daily_compaction

    return run_daily_compaction


def objects(s3, prefix):
    resp = s3.list_objects_v2(Bucket=compact.BUCKET_NAME, Prefix=prefix)
    return {o["Key"]: o["ETag"] for o in resp.get("Contents", [])}


def write_micro_files(con, directory, count):
    for i in range(count):
        con.execute(f"""
            COPY (SELECT ({i} * {ROWS_PER_FILE} + range)::INT AS trip_id FROM range({ROWS_PER_FILE}))
            TO 'r2://{compact.BUCKET_NAME}/{directory}/micro_{i:02d}.parquet'
            (FORMAT PARQUET, COMPRESSION 'SNAPPY');
        """)


def put_task_telemetry(s3) -> str:
    record = json.loads(FIXTURE.read_text(encoding="utf-8"))
    record["taskId"] = f"task-{uuid.uuid4().hex[:8]}"
    s3.put_object(
        Bucket=compact.BUCKET_NAME,
        Key=f"telemetry/year=2026/month=11/{record['taskId']}.json",
        Body=json.dumps(record).encode("utf-8"),
    )
    return record["taskId"]


def test_rebuild_tables_isolates_a_failed_build():
    calls = []

    def boom():
        calls.append("boom")
        raise RuntimeError("landing zone unreadable")

    def ok():
        calls.append("ok")
        return 3

    rows, errors = rebuild_tables({"broken": boom, "fine": ok})

    assert calls == ["boom", "ok"]
    assert rows == {"broken": None, "fine": 3}
    assert errors == {"broken": "RuntimeError: landing zone unreadable"}


def test_table_builds_writes_under_lake_on_a_local_root(tmp_path):
    import duckdb

    c = duckdb.connect()
    rows, errors = rebuild_tables(table_builds(c, str(tmp_path)))

    assert errors == {}
    assert rows == {"task_telemetry": 0, "sessions": 0, "responses": 0, "model_calls": 0,
                    "tool_calls": 0}
    out = tmp_path / TASK_TELEMETRY_TABLE
    assert out.exists()
    assert len(c.execute(f"DESCRIBE SELECT * FROM read_parquet('{out}')").fetchall()) == len(load_tables.TASK_TELEMETRY_COLUMNS)
    assert sorted(p.name for p in (tmp_path / "lake" / "session_telemetry").iterdir()) == [
        "model_calls.parquet", "responses.parquet", "sessions.parquet", "tool_calls.parquet"]
    assert not (tmp_path / "telemetry").exists()
    assert not (tmp_path / "session-telemetry").exists()


def test_job_builds_table_then_compacts_without_touching_landing_zone(s3, con, job):
    task_id = put_task_telemetry(s3)
    part = f"data/test_runs/run_{uuid.uuid4().hex[:8]}/year=2024/month=01"
    write_micro_files(con, part, 3)
    landing_before = objects(s3, "telemetry/")

    result = job.local()

    assert result["status"] == "success"
    assert result["table_errors"] == {}
    assert result["processed_partitions"] >= 1 and result["files_compacted"] >= 3

    table_url = f"r2://{compact.BUCKET_NAME}/{TASK_TELEMETRY_TABLE}"
    assert result["table_rows"]["task_telemetry"] == con.execute(
        f"SELECT count(*) FROM read_parquet('{table_url}')"
    ).fetchone()[0]
    columns = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{table_url}')").fetchall()]
    assert "patch_bytes" in columns and "patch" not in columns
    assert con.execute(
        f"SELECT patch_bytes FROM read_parquet('{table_url}') WHERE task_id = ?", [task_id]
    ).fetchone()[0] > 0

    assert objects(s3, "telemetry/") == landing_before
    remaining = list(objects(s3, part))
    assert len(remaining) == 1 and "compacted-" in remaining[0]
    # Compaction scope is unchanged: the table under lake/ survives it.
    assert TASK_TELEMETRY_TABLE in objects(s3, "lake/")


def test_failed_table_build_is_reported_and_does_not_stop_compaction(
    s3, con, job, monkeypatch, capsys
):
    def broken_builds(_con, _root):
        def boom():
            raise RuntimeError("simulated loader failure")

        return {"task_telemetry": boom}

    monkeypatch.setattr(load_tables, "table_builds", broken_builds)
    part = f"data/test_runs/run_{uuid.uuid4().hex[:8]}/year=2024/month=02"
    write_micro_files(con, part, 2)

    result = job.local()

    assert result["status"] == "partial"
    assert result["table_rows"] == {"task_telemetry": None}
    assert result["table_errors"] == {"task_telemetry": "RuntimeError: simulated loader failure"}
    assert result["files_compacted"] >= 2
    remaining = list(objects(s3, part))
    assert len(remaining) == 1 and "compacted-" in remaining[0]
    assert (
        "Table build failed: task_telemetry: RuntimeError: simulated loader failure"
        in capsys.readouterr().err
    )


def test_table_error_is_logged_even_when_compaction_then_fails(job, monkeypatch, capsys):
    def broken_builds(_con, _root):
        def boom():
            raise RuntimeError("simulated loader failure")

        return {"task_telemetry": boom}

    def broken_discovery(_s3_client):
        raise RuntimeError("simulated compaction failure")

    monkeypatch.setattr(load_tables, "table_builds", broken_builds)
    monkeypatch.setattr(compact, "discover_small_files", broken_discovery)

    with pytest.raises(RuntimeError, match="simulated compaction failure"):
        job.local()

    assert "Table build failed: task_telemetry" in capsys.readouterr().err


@pytest.mark.parametrize(
    "bucket, demo_env",
    [("gantry-demo", None), ("gantry-demo", "other-demo"), ("other-demo", "other-demo")],
)
def test_main_refuses_the_demo_bucket(bucket, demo_env, monkeypatch, capsys):
    def must_not_connect():
        raise AssertionError("connected despite targeting the demo bucket")

    monkeypatch.setattr(compact, "BUCKET_NAME", bucket)
    monkeypatch.setattr(compact, "init_duckdb", must_not_connect)
    if demo_env is None:
        monkeypatch.delenv("DEMO_BUCKET_NAME", raising=False)
    else:
        monkeypatch.setenv("DEMO_BUCKET_NAME", demo_env)

    assert load_tables.main() == 1
    assert "public demo bucket" in capsys.readouterr().err


def test_lone_small_file_is_not_counted_as_compacted(s3, con, job, monkeypatch):
    part = f"data/test_runs/run_{uuid.uuid4().hex[:8]}/year=2024/month=03"
    write_micro_files(con, part, 1)
    before = objects(s3, part)
    original_discovery = compact.discover_small_files

    # Only this test's partition is visible, so other tests' leftovers can't be counted.
    def scoped_discovery(s3_client):
        return original_discovery(s3_client, prefix=f"{part}/")

    monkeypatch.setattr(compact, "discover_small_files", scoped_discovery)

    result = job.local()

    assert result["processed_partitions"] == 1
    assert result["files_compacted"] == 0
    assert objects(s3, part) == before
