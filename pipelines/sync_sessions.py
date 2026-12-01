"""Upload session telemetry from this laptop to the private bucket (ADR 0001, ADR 0002).

    python -m pipelines.sync_sessions [--source DIR] [--labels FILE] [--dry-run DIR]

Runs the extraction (`pipelines/session_extract.py`) into a temporary directory, then uploads
each changed session to `R2_BUCKET_NAME` as a new version,
`session-telemetry/year=YYYY/month=MM/<sessionId>/<syncedAtUtc>.jsonl`. Nothing is overwritten
or deleted, and re-running is safe: an unchanged session uploads nothing. A session whose local
files no longer hold every response in its newest version is skipped with a warning, so the
newest version is always the most complete. `--dry-run DIR` writes the objects to DIR and
uploads nothing.

Only the private bucket is allowed: the demo bucket is refused.
"""
import argparse
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, Optional, Set, Tuple

from pipelines.session_extract import LabelError, extract_sessions, load_labels

LANDING_PREFIX = "session-telemetry/"
DEFAULT_SOURCE = Path.home() / ".claude" / "projects"
DEFAULT_LABELS = Path.home() / ".claude" / "session-labels.json"


def check_bucket(bucket: str) -> None:
    demo = {"gantry-demo", os.environ.get("DEMO_BUCKET_NAME") or "gantry-demo"}
    if not bucket:
        raise SystemExit("R2_BUCKET_NAME is not set.")
    if bucket in demo:
        raise SystemExit(f"Refusing to upload session telemetry to the public demo bucket {bucket!r}.")


# A version, or an object written before versions existed (`<sessionId>.jsonl`).
KEY_RE = re.compile(
    r"^session-telemetry/(?P<month>year=\d{4}/month=\d{2})/(?P<session>[^/]+?)"
    r"(?:/(?P<version>\d{8}T\d{9}Z))?\.jsonl$")


def newest_versions(client, bucket: str) -> Dict[str, Tuple[str, str]]:
    """Map each session ID in the landing zone to its newest version's (key, month prefix)."""
    newest: Dict[str, Tuple[str, str, str]] = {}
    pages = client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=LANDING_PREFIX)
    for page in pages:
        for obj in page.get("Contents", []):
            m = KEY_RE.match(obj["Key"])
            if not m:
                continue
            version = m["version"] or ""  # an unversioned object sorts oldest
            if m["session"] not in newest or version > newest[m["session"]][0]:
                newest[m["session"]] = (version, obj["Key"], m["month"])
    return {session: (key, month) for session, (_, key, month) in newest.items()}


def message_ids(body: bytes) -> Set[str]:
    lines = (json.loads(line) for line in body.splitlines() if line.strip())
    return {line["message_id"] for line in lines if line.get("kind") == "response"}


def version_name(now: Optional[datetime] = None) -> str:
    now = now or datetime.now(timezone.utc)
    return now.strftime("%Y%m%dT%H%M%S") + f"{now.microsecond // 1000:03d}Z"


def upload(client, bucket: str, local_dir: Path, keys: Iterable[str]) -> Tuple[int, int]:
    """Upload each changed session as a new version. Returns (uploaded, skipped as incomplete)."""
    existing = newest_versions(client, bucket)
    uploaded = skipped = 0
    for key in keys:
        month, name = key.rsplit("/", 1)
        session_id = name[: -len(".jsonl")]
        body = (Path(local_dir) / key).read_bytes()
        if session_id in existing:
            old_key, month = existing[session_id]  # a session stays under its first month
            old = client.get_object(Bucket=bucket, Key=old_key)["Body"].read()
            if old == body:
                continue
            missing = message_ids(old) - message_ids(body)
            if missing:
                print(f"Warning: skipped session {session_id}: the local files lack "
                      f"{len(missing)} responses that {old_key} holds.", file=sys.stderr)
                skipped += 1
                continue
        client.put_object(
            Bucket=bucket,
            Key=f"{LANDING_PREFIX}{month}/{session_id}/{version_name()}.jsonl",
            Body=body,
            ContentType="application/x-ndjson",
        )
        uploaded += 1
    return uploaded, skipped


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE,
                        help="Claude Code projects directory (default: ~/.claude/projects)")
    parser.add_argument("--labels", type=Path, default=DEFAULT_LABELS,
                        help="labels file (default: ~/.claude/session-labels.json; missing = no labels)")
    parser.add_argument("--dry-run", type=Path, metavar="DIR",
                        help="write landing objects to DIR and upload nothing")
    args = parser.parse_args(argv)

    if not args.source.is_dir():
        raise SystemExit(f"No session directory at {args.source}.")
    try:
        labels = load_labels(args.labels)
    except LabelError as e:
        raise SystemExit(f"Labels file {args.labels}: {e}")

    if args.dry_run:
        keys = extract_sessions(args.source, args.dry_run, labels)
        print(f"Dry run: wrote {len(keys)} session objects to {args.dry_run} "
              f"({len(labels)} labelled sessions in the labels file). Nothing uploaded.")
        return 0

    bucket = os.environ.get("R2_BUCKET_NAME", "")
    check_bucket(bucket)
    # compact.py reads its env at import time, so import it only once we know we upload.
    from pipelines.compact import get_s3_client

    with tempfile.TemporaryDirectory() as tmp:
        keys = extract_sessions(args.source, Path(tmp), labels)
        uploaded, skipped = upload(get_s3_client(), bucket, Path(tmp), keys)
    print(f"Uploaded {uploaded} sessions to r2://{bucket}/{LANDING_PREFIX} "
          f"({len(keys) - uploaded - skipped} unchanged, {skipped} skipped)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
