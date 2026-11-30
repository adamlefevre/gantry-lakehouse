"""The session sync's upload and bucket guard, against the local moto S3 server (conftest)."""
import json
import os
import re
import time

import pytest

from pipelines import sync_sessions
from test_session_extract_offline import SID, main_session_lines, subagent_lines, write_jsonl

# Set by conftest.py before any test module is imported. Importing conftest again under
# another module name would re-run it and move the endpoint to a new port.
BUCKET = os.environ["R2_BUCKET_NAME"]


@pytest.fixture(autouse=True)
def empty_landing_zone():
    from pipelines.compact import get_s3_client
    for key in landing_keys():
        get_s3_client().delete_object(Bucket=BUCKET, Key=key)


def landing_keys():
    from pipelines.compact import get_s3_client
    listed = get_s3_client().list_objects_v2(Bucket=BUCKET, Prefix="session-telemetry/")
    return [o["Key"] for o in listed.get("Contents", [])]


def sync(projects, tmp_path):
    args = ["--source", str(projects), "--labels", str(tmp_path / "labels.json")]
    assert sync_sessions.main(args) == 0


@pytest.fixture
def projects(tmp_path):
    root = tmp_path / "projects"
    write_jsonl(root / "p" / f"{SID}.jsonl", main_session_lines())
    return root


VERSION_KEY = rf"^session-telemetry/year=2026/month=11/{SID}/\d{{8}}T\d{{9}}Z\.jsonl$"


def test_unchanged_rerun_leaves_one_version(projects, tmp_path, capsys):
    from pipelines.compact import get_s3_client
    sync(projects, tmp_path)
    sync(projects, tmp_path)

    [key] = landing_keys()
    assert re.match(VERSION_KEY, key)
    body = get_s3_client().get_object(Bucket=BUCKET, Key=key)["Body"].read()
    assert json.loads(body.splitlines()[0])["kind"] == "session"
    out = capsys.readouterr().out
    assert "Uploaded 1 sessions" in out and "Uploaded 0 sessions" in out


def test_changed_session_adds_a_version_and_keeps_the_old_one(projects, tmp_path):
    from pipelines.compact import get_s3_client
    client = get_s3_client()
    sync(projects, tmp_path)
    [first] = landing_keys()
    before = client.get_object(Bucket=BUCKET, Key=first)["Body"].read()
    time.sleep(0.01)
    (tmp_path / "labels.json").write_text(json.dumps({SID: {"outcome": "success"}}), encoding="utf-8")
    sync(projects, tmp_path)

    keys = landing_keys()
    assert len(keys) == 2 and keys[0] == first
    assert client.get_object(Bucket=BUCKET, Key=first)["Body"].read() == before


def test_pruned_subagent_file_adds_no_version_and_warns(projects, tmp_path, capsys):
    subagent = projects / "p" / SID / "subagents" / "agent-a1b2c3.jsonl"
    write_jsonl(subagent, subagent_lines())
    sync(projects, tmp_path)
    before = landing_keys()
    subagent.unlink()
    sync(projects, tmp_path)

    assert landing_keys() == before
    captured = capsys.readouterr()
    assert "lack 2 responses" in captured.err
    assert "1 skipped" in captured.out


def test_unversioned_object_is_the_oldest_version_and_fixes_the_month(projects, tmp_path):
    from pipelines.compact import get_s3_client
    legacy = f"session-telemetry/year=2026/month=10/{SID}.jsonl"
    get_s3_client().put_object(Bucket=BUCKET, Key=legacy, Body=b'{"kind": "session"}\n')
    sync(projects, tmp_path)
    sync(projects, tmp_path)

    keys = landing_keys()
    assert len(keys) == 2 and legacy in keys
    assert all(k.startswith("session-telemetry/year=2026/month=10/") for k in keys)


def test_dry_run_writes_locally_and_uploads_nothing(projects, tmp_path, monkeypatch, capsys):
    def no_upload(*a, **k):
        raise AssertionError("dry run must not upload")
    monkeypatch.setattr(sync_sessions, "upload", no_upload)
    out = tmp_path / "dry"
    assert sync_sessions.main(["--source", str(projects), "--labels", str(tmp_path / "x.json"),
                               "--dry-run", str(out)]) == 0
    assert (out / f"year=2026/month=11/{SID}.jsonl").is_file()
    assert "Nothing uploaded" in capsys.readouterr().out


@pytest.mark.parametrize("bucket", ["gantry-demo", ""])
def test_refuses_demo_bucket_and_missing_bucket(projects, tmp_path, monkeypatch, bucket):
    monkeypatch.setenv("R2_BUCKET_NAME", bucket)
    with pytest.raises(SystemExit):
        sync_sessions.main(["--source", str(projects), "--labels", str(tmp_path / "x.json")])


def test_bad_labels_stop_the_sync_before_upload(projects, tmp_path, monkeypatch):
    labels = tmp_path / "labels.json"
    labels.write_text(json.dumps({SID: {"outcome": "great"}}), encoding="utf-8")
    monkeypatch.setattr(sync_sessions, "upload", lambda *a, **k: pytest.fail("uploaded"))
    with pytest.raises(SystemExit):
        sync_sessions.main(["--source", str(projects), "--labels", str(labels)])
