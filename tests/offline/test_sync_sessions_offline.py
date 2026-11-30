"""The session sync's upload and bucket guard, against the local moto S3 server (conftest)."""
import json
import os

import pytest

from pipelines import sync_sessions
from test_session_extract_offline import SID, main_session_lines, write_jsonl

# Set by conftest.py before any test module is imported. Importing conftest again under
# another module name would re-run it and move the endpoint to a new port.
BUCKET = os.environ["R2_BUCKET_NAME"]


@pytest.fixture
def projects(tmp_path):
    root = tmp_path / "projects"
    write_jsonl(root / "p" / f"{SID}.jsonl", main_session_lines())
    return root


def test_sync_uploads_one_object_per_session_and_rerun_is_safe(projects, tmp_path, capsys):
    from pipelines.compact import get_s3_client
    client = get_s3_client()
    args = ["--source", str(projects), "--labels", str(tmp_path / "none.json")]

    assert sync_sessions.main(args) == 0
    assert sync_sessions.main(args) == 0

    listed = client.list_objects_v2(Bucket=BUCKET, Prefix="session-telemetry/")
    assert [o["Key"] for o in listed["Contents"]] == [
        f"session-telemetry/year=2026/month=11/{SID}.jsonl"]
    body = client.get_object(Bucket=BUCKET, Key=listed["Contents"][0]["Key"])["Body"].read()
    assert json.loads(body.splitlines()[0])["kind"] == "session"
    assert "Uploaded 1 sessions" in capsys.readouterr().out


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
