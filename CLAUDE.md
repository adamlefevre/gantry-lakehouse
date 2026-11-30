# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

@AGENTS.md

AGENTS.md (imported above) holds the architecture summary, safety rules, and issue-tracker/triage/domain-doc conventions. This file adds what you need to work in the code.

## Commands

Run from repo root; `pytest.ini` sets `pythonpath = .` so `from pipelines.compact import ...` works. A local `.venv` is used; deps are in `requirements.txt`. The Makefile uses `SHELL := /bin/bash` and `-include .env`, so on Windows run it from Git Bash.

- `make test-offline` → `pytest tests/offline -v`. Runs the task telemetry loader against local temporary directories and compaction against a local moto S3 server. Needs no `.env` and no credentials, and no network beyond DuckDB's one-time `httpfs` install for the compaction tests (the loader tests need none). This is the PR check and the factory's `test:` command.
- `make test` → `pytest tests/live -v -s`. **This hits real Cloudflare R2**: it needs `.env` populated (`CLOUDFLARE_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET_NAME`).
- Run `tests/offline` and `tests/live` in separate pytest processes: `compact.py` reads env at import, and the offline conftest overwrites it.
- Single test: `pytest tests/offline/test_compaction_offline.py::<test_name> -v` (or `tests/offline/test_load_tables_offline.py` for the loader).
- `make ingest` / `make compact` run `pipelines/ingest.py` / `pipelines/compact.py` against the real bucket. `compact` **deletes** source files after it compacts them.
- `make sync-sessions` runs on the owner's laptop: it extracts session telemetry from `~/.claude/projects` and uploads it to `session-telemetry/` in `R2_BUCKET_NAME` (refuses `gantry-demo`). `make sync-sessions-dry` writes the objects to `.session-telemetry-dry-run/` (git-ignored) and uploads nothing. `SYNC_ARGS="--source DIR --labels FILE"` overrides the inputs. Labels for task type and outcome come from `~/.claude/session-labels.json`, never from the repo.
- `make modal-test` runs the cron job once on Modal (`modal run`). `make modal-deploy` deploys it.
- `make init-bucket`, `make cors`, `make clean` (deletes the bucket) go through `npx wrangler r2 ...`. All three act on `R2_BUCKET_NAME`. `make cors` exits with an error unless `R2_BUCKET_NAME` is `DEMO_BUCKET_NAME`, so the default `.env` can't open the private bucket.
- `make demo-init` creates `gantry-demo` and applies CORS; `make demo-ingest` loads the taxi sample into it with the `DEMO_R2_*` token (see Buckets below).

CI (`.github/workflows/ci.yml`) has two jobs on Python 3.11. `offline-tests` runs on every push and PR with no secrets. `live-r2-tests` runs the live test only on push to `main` or manual dispatch, bound to the `r2-live` GitHub environment, which holds the R2 secrets and requires owner approval. PRs never reach it. No linter, formatter or type checker is configured.

`.gantry.yml` has `test: pytest tests/offline`, so Gantry factory runs here can open regular PRs.

## Architecture

- R2 is accessed two ways: **DuckDB** `httpfs` with a `TYPE R2` secret, reading and writing `r2://<bucket>/...` URLs, and **boto3** against `https://<account>.r2.cloudflarestorage.com` for listing and deletes. `pipelines/compact.py` exposes `get_s3_client()` and `init_duckdb()`, and the Modal job and the tests both reuse them.
- Data layout: Hive-style partitions under `data/` (e.g. `data/year=2024/month=01/`). Task telemetry from the Gantry control plane lands in the `telemetry/` landing zone as `telemetry/year=YYYY/month=MM/<taskId>.json` (contract: `docs/telemetry.md` in the gantry repo). Tables built from landing zones live under `lake/` as single unpartitioned Parquet files (`lake/task_telemetry.parquet`), outside the `data/` prefix compaction scans.
- Loader (`pipelines/load_tables.py`, ADR 0001): `build_task_telemetry(con, landing_zone, output) -> int` rebuilds the task telemetry table in full and returns the rows written. Locations are plain path or URL strings, so it works the same on a local directory and on `r2://<bucket>/telemetry` → `r2://<bucket>/lake/task_telemetry.parquet`. The caller passes the DuckDB connection (use `compact.init_duckdb()` for R2). It reads no env vars, globs `**/*.json` with explicitly declared columns (unknown fields are ignored, missing ones load as null), keeps one row per `task_id` (latest `completed_at` wins), replaces `patch` with `patch_bytes` (UTF-8 byte length), writes an empty landing zone as a zero-row table with the full column set, and writes with a single SNAPPY `COPY ... TO`, which on R2 is one atomic PUT. It refuses an output location inside the landing zone and never writes, rewrites or deletes there. Columns: `task_id`, `model`, `total_tokens`, `steps_count`, `patch_bytes`, `verification`, `test_command`, `completed_at` (`TIMESTAMPTZ`, UTC). Nothing calls it on a schedule yet.
- Compaction flow: `discover_small_files` (parquet files <32MB, grouped by directory, skipping `compacted-*` files) → `pack_batches` (greedy, up to 128MB) → `compact_partition_batch`. That last step writes `compacted-<id>.parquet` with SNAPPY compression and ~120k-row row groups, checks that row counts match, and then deletes the source files. It skips batches with fewer than 2 files.
- Compaction scope: `discover_small_files` defaults to `prefix="data/"` and only considers `.parquet`, so `telemetry/` JSON and `lake/` tables are never touched. `data/` includes `data/test_runs/`, so `make compact` also compacts any test prefix left behind by a failed teardown. `ingest.py` writes a single file (`data/year=2024/month=01/yellow_trips.parquet`), so on its own it gives compaction nothing to do.
- `compact.py` reads env vars into module-level globals **at import time**, after `load_dotenv()`. Set env before importing it.
- `jobs/scheduled_compaction.py` is a Modal app (`gantry-maintenance`) with a daily cron at 02:00 UTC. It bundles `pipelines/` through `add_local_python_source` and reads credentials from the Modal secret `r2-credentials`. It repeats the `compact.main()` loop instead of calling it, so keep the two in sync.
- `tests/live/test_compaction_live.py` uses a module-scoped autouse fixture. It writes 5 synthetic micro-files to `data/test_runs/run_<uuid>`, runs compaction, checks parity, and deletes the prefix on teardown. It calls `compact_partition_batch` on one batch directly.
- `tests/offline/test_load_tables_offline.py` writes task telemetry landing objects (based on `tests/offline/fixtures/task_telemetry/task.json`) to a pytest temp directory, runs the loader, and asserts on the output Parquet read back with DuckDB, never on SQL text.
- Session extraction (`pipelines/session_extract.py`, ADR 0002, contract `docs/session-telemetry.md`): `extract_sessions(source, output, labels) -> keys` groups a session's main file with its `<sessionId>/subagents/` files and writes one JSONL object per session (`session`, `response` and `tool_call` lines) keyed by the earliest response's month. It is an allowlist: a field is written only if the contract names it. It reads no env vars and does no network I/O. `pipelines/sync_sessions.py` is the thin upload wrapper; it imports `compact` only when it uploads, because `compact.py` reads env at import.
- `tests/offline/test_session_extract_offline.py` builds synthetic session files with sentinel strings in every excluded field (prompts, commands, output, paths, titles, PR links, MCP names, account IDs) and asserts none reaches the output. `tests/offline/test_sync_sessions_offline.py` uploads to moto and checks the demo-bucket guard. Never commit real session content as a fixture.
- `tests/offline/test_compaction_offline.py` runs the compaction pipeline against moto. Its `conftest.py` sets the four R2 env vars and `R2_ENDPOINT_OVERRIDE` before `compact` is imported; `compact.py` uses that override for both boto3 and the DuckDB R2 secret (path-style, no SSL). It also covers `compact.main()` and checks that `telemetry/` is untouched. The Modal job's loop is still untested.
- `make cors` opens a bucket to cross-origin `GET`/`HEAD` so a future browser DuckDB-Wasm UI can query it directly (see `docs/design-notes/01-lakehouse-and-factory-origins.md`). Only `gantry-demo` has this policy.

## Buckets

- **`gantry`** (`R2_BUCKET_NAME`): private, with no CORS policy. Holds the task telemetry landing zone `telemetry/`, the session telemetry landing zone `session-telemetry/` and the `lake/` tables. It is what CI, the Modal secret `r2-credentials` and `make test`/`compact` use. Keys: `R2_ACCESS_KEY_ID`/`R2_SECRET_ACCESS_KEY`.
- **`gantry-demo`** (`DEMO_BUCKET_NAME` in the Makefile): public demo, with open CORS for `GET`/`HEAD`. The policy exposes `Content-Range`, `Content-Length`, `Accept-Ranges` and `ETag` so DuckDB-Wasm range reads work, and caches preflights for 1h. Holds only the NYC Taxi sample (`make demo-ingest` rebuilds it), never task telemetry, session telemetry or `lake/` tables. Keys: `DEMO_R2_ACCESS_KEY_ID`/`DEMO_R2_SECRET_ACCESS_KEY`, an Object Read & Write token scoped to this bucket only, so it can't read `gantry`.
- The pipelines read only `R2_*` vars. To target the demo bucket, override `R2_BUCKET_NAME` and both key vars with the demo values, as `demo-ingest` does. Overriding only the bucket name gets `AccessDenied`, because the main token is scoped to `gantry`.
- The CORS file format for wrangler 4.x is `{"rules":[{"allowed":{...}}]}`, passed with `--file`. The older S3-style array is rejected.
