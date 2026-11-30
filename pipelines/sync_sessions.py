"""Upload session telemetry from this laptop to the private bucket (ADR 0001, ADR 0002).

    python -m pipelines.sync_sessions [--source DIR] [--labels FILE] [--dry-run DIR]

Runs the extraction (`pipelines/session_extract.py`) into a temporary directory, then uploads
each landing object to `session-telemetry/<key>` in `R2_BUCKET_NAME`, overwriting by key, so
re-running is safe. `--dry-run DIR` writes the objects to DIR and uploads nothing.

Only the private bucket is allowed: the demo bucket is refused.
"""
import argparse
import os
import sys
import tempfile
from pathlib import Path
from typing import Iterable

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


def upload(client, bucket: str, local_dir: Path, keys: Iterable[str]) -> int:
    count = 0
    for key in keys:
        client.put_object(
            Bucket=bucket,
            Key=LANDING_PREFIX + key,
            Body=(Path(local_dir) / key).read_bytes(),
            ContentType="application/x-ndjson",
        )
        count += 1
    return count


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
        count = upload(get_s3_client(), bucket, Path(tmp), keys)
    print(f"Uploaded {count} sessions to r2://{bucket}/{LANDING_PREFIX}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
