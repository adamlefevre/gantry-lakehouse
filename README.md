# gantry-lakehouse

[![Lakehouse CI](https://github.com/adamlefevre/gantry-lakehouse/actions/workflows/ci.yml/badge.svg)](https://github.com/adamlefevre/gantry-lakehouse/actions/workflows/ci.yml)
![Python 3.11](https://img.shields.io/badge/python-3.11-3776AB?logo=python&logoColor=white)
![DuckDB](https://img.shields.io/badge/DuckDB-httpfs-FFF000?logo=duckdb&logoColor=black)
![Cloudflare R2](https://img.shields.io/badge/Cloudflare-R2-F38020?logo=cloudflare&logoColor=white)
![Modal](https://img.shields.io/badge/Modal-cron-7FEE64)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

**A serverless lakehouse with no servers to run and nothing to pay for while it's idle.** Parquet sits in Cloudflare R2, DuckDB queries it in place over HTTP range requests, and a daily Modal job keeps the files a healthy size.

It's also the analytics store and first target repo for [Gantry](https://github.com/adamlefevre/gantry), a software factory that turns labelled GitHub issues into pull requests.

---

## Architecture

```mermaid
flowchart LR
    subgraph sources[Sources]
        taxi[NYC Taxi<br/>public Parquet]
        factory[Gantry<br/>control plane]
    end

    subgraph r2[Cloudflare R2]
        direction TB
        subgraph priv["gantry (private)"]
            data[data/year=…/month=…/<br/>*.parquet]
            tel[telemetry/year=…/month=…/<br/>taskId.json]
            lake[lake/<br/>task_telemetry.parquet]
        end
        subgraph demo["gantry-demo (public, CORS)"]
            demodata[data/year=2024/month=01/<br/>yellow_trips.parquet]
        end
    end

    subgraph compute[Compute]
        ingest[pipelines/ingest.py<br/>DuckDB COPY]
        compact[pipelines/compact.py<br/>bin-pack + rewrite]
        loader[pipelines/load_tables.py<br/>full rebuild]
        modal[Modal cron<br/>02:00 UTC daily]
        ci[GitHub Actions<br/>integration test]
    end

    browser[Browser<br/>DuckDB-Wasm<br/><i>planned</i>]

    taxi --> ingest --> data
    ingest -. make demo-ingest .-> demodata
    factory --> tel
    tel -. read only .-> loader --> lake
    modal -->|1| loader
    modal -->|2| compact
    compact <--> data
    ci -->|data/test_runs/run_uuid| data
    demodata -. range GETs .-> browser
```

| Layer | Technology | Why |
|---|---|---|
| **Storage** | Cloudflare R2 | S3-compatible with **zero egress fees**, so you can query as often as you like at no extra cost. |
| **Format** | Hive-partitioned Parquet (SNAPPY) | Columnar storage with partition pruning, readable by any engine. |
| **Compute** | DuckDB + `httpfs` | Queries `r2://` URLs directly with range requests. No cluster and no catalog. |
| **Maintenance** | Modal | A real cron that scales to $0 between runs and starts quickly. |
| **CI** | GitHub Actions + PyTest | An end-to-end test against real R2, isolated in a throwaway prefix. |

R2 is accessed two ways:
- **DuckDB** (`TYPE R2` secret) reads and writes Parquet.
- **boto3** lists and deletes objects through the S3 API.

Both clients are built in `pipelines/compact.py` (`init_duckdb()` and `get_s3_client()`), and the Modal job and the tests reuse them.

## Buckets

| Bucket | Visibility | Contents | Credentials |
|---|---|---|---|
| `gantry` | Private, no CORS | Lakehouse `data/` and factory `telemetry/` | `R2_ACCESS_KEY_ID` / `R2_SECRET_ACCESS_KEY` |
| `gantry-demo` | Open CORS (`GET`/`HEAD`) | NYC Taxi sample only, rebuilt with `make demo-ingest` | `DEMO_R2_ACCESS_KEY_ID` / `DEMO_R2_SECRET_ACCESS_KEY` |

Each bucket has its own **API token that only works on that bucket**, so the public demo's keys can't read factory telemetry. The demo bucket's CORS policy exposes `Content-Range`, `Content-Length`, `Accept-Ranges` and `ETag`, so DuckDB-Wasm in a browser can make range reads.

## Compaction

Small files are the main cause of slow object-store queries, because every file costs a round trip. `compact.py` merges them:

```text
discover_small_files ──► pack_batches ──► compact_partition_batch
  .parquet < 32 MB        greedy bins       write compacted-<id>.parquet
  grouped by directory    up to 128 MB      SNAPPY, ~120k-row row groups
  skips compacted-*                         verify row counts match
                                            then delete the source files
```

- Batches with fewer than 2 files are skipped.
- Scope is `data/`, `.parquet` only. The `telemetry/` landing zone and the `lake/` tables are never touched.
- The source files are deleted only after the row count of the new file matches theirs.

`jobs/scheduled_compaction.py` runs on Modal every day at **02:00 UTC** (2 CPU, 4 GB, 15-minute timeout). It reads credentials from the Modal secret `r2-credentials`. It first rebuilds the `lake/` tables, then runs the same compaction loop. A failed table build is reported in the result (`table_rows`, `table_errors`), printed to the Modal logs, and does not stop compaction.

## Testing

`tests/offline/` runs the task telemetry loader against local temporary directories and compaction against a local moto S3 server. It needs no `.env` and no credentials (`make test-offline`). It is the PR check and the Gantry factory's `test:` command.

`tests/live/test_compaction_live.py` is an integration test against real R2:

1. Writes 5 synthetic micro-files to a unique prefix, `data/test_runs/run_<uuid>`.
2. Runs compaction on them.
3. Checks that the row counts match and the source files are gone.
4. Deletes the prefix on teardown.

CI runs the offline tests on every push and PR to `main`, with no secrets. The live test runs only on push to `main` or manual dispatch, in a job bound to the `r2-live` GitHub environment, which holds the R2 secrets and requires owner approval.

## Quick start

```bash
cp .env.example .env              # fill in Cloudflare account ID + R2 keys
python -m venv .venv
source .venv/bin/activate         # Windows Git Bash: source .venv/Scripts/activate
pip install -r requirements.txt

make init-bucket                  # create the private bucket
make ingest                       # load the NYC Taxi sample
make test                         # run the integration test
```

The Makefile uses bash, so on Windows run it from Git Bash.

## Commands

| Command | What it does |
|---|---|
| `make init-bucket` | Create `R2_BUCKET_NAME` with wrangler |
| `make ingest` | Stream 500k NYC Taxi rows from the public source into R2 |
| `make compact` | Run compaction locally. ⚠️ **Deletes** the source files it compacts |
| `make load-tables` | Rebuild the `lake/` tables (task and session telemetry) in the private bucket and print row counts |
| `make test-offline` | Run the offline tests (loader + compaction), no credentials |
| `make test` | Run the R2 integration test |
| `make modal-test` | Run the nightly job (tables, then compaction) once on Modal against the real bucket |
| `make modal-deploy` | Deploy the daily cron to Modal |
| `make demo-init` | Create `gantry-demo` and apply the open CORS policy |
| `make demo-ingest` | Load the taxi sample into `gantry-demo` with the demo token |
| `make cors` | Apply the open CORS policy to `R2_BUCKET_NAME`. Refuses any bucket but `gantry-demo` |
| `make clean` | ⚠️ Delete the bucket |

## Repository layout

```text
gantry-lakehouse/
├── pipelines/
│   ├── ingest.py                  # NYC Taxi parquet → R2 via DuckDB
│   ├── compact.py                 # small-file bin-packing + shared R2 clients
│   └── load_tables.py             # rebuilds lake/ tables from landing zones
├── jobs/
│   └── scheduled_compaction.py    # Modal app "gantry-maintenance", daily cron
├── tests/
│   ├── offline/                   # loader + moto-backed compaction tests, no credentials
│   └── live/                      # ephemeral-prefix test against real R2
├── docs/
│   ├── design-notes/              # historical design context
│   └── agents/                    # issue tracker, triage labels, domain-doc conventions
├── .github/workflows/ci.yml       # integration test on push/PR
├── .gantry.yml                    # setup config for Gantry factory runs
├── Makefile
└── .env.example
```

## Gantry integration

- **Task telemetry:** the Gantry control plane writes one JSON record per task to the `telemetry/` landing zone in the private bucket, at `telemetry/year=YYYY/month=MM/<taskId>.json`. The record shape is a contract owned by the factory repo (`docs/telemetry.md` there). This repo never rewrites or deletes it.
- **Task telemetry table:** `pipelines/load_tables.py` (`build_task_telemetry`) rebuilds `lake/task_telemetry.parquet` in full from the landing zone (ADR 0001): one row per task with the latest `completed_at` winning, `patch` replaced by `patch_bytes`. It takes plain path or URL strings, so it runs against a local directory as well as R2. `make load-tables` runs it against the private bucket, and the nightly Modal job runs it before compaction.
- **Session telemetry tables:** the same module rebuilds `lake/session_telemetry/{sessions,responses,model_calls,tool_calls}.parquet` from the newest version of each session in `session-telemetry/` (ADR 0002, `docs/session-telemetry.md`). Token totals come from Model call rows only.
- **Target repo:** issues here labelled `ready-for-agent` are picked up by the factory. `.gantry.yml` runs the offline tests, which need no credentials, so factory runs here open regular PRs.

## Roadmap

- A browser query UI with DuckDB-Wasm, reading `gantry-demo` directly. This needs public access (r2.dev or a custom domain) turned on for that bucket.
- Possibly a catalog layer such as DuckLake.

## License

[MIT](LICENSE) © 2026 Adam LeFevre

---

Contributors and coding agents: see [`CLAUDE.md`](CLAUDE.md) for working in the code and [`AGENTS.md`](AGENTS.md) for the safety rules.
