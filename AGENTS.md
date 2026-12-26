# Project Context: gantry-lakehouse

## Architecture & Goals
An open-source, serverless lakehouse reference implementation:
1. **Storage Layer:** Cloudflare R2 (S3-compatible via DuckDB `httpfs`). Zero egress, snappy Parquet files.
2. **Compute:** DuckDB querying Hive-partitioned Parquet directly over S3 range requests. (No catalog yet; DuckLake is a possible future addition.)
3. **Scheduled Maintenance:** Serverless containerized maintenance running on **Modal** (daily cron, zero idle cost). First step: rebuild the `lake/` tables (a failed table build is reported in the job result and does not stop the run). Second step: compaction of `data/`.
4. **CI/CD:** GitHub Actions running PyTest integration tests against ephemeral test namespaces (`data/test_runs/run_<uuid>`).
5. **Factory analytics store:** the [Gantry](https://github.com/adamlefevre/gantry) software factory writes task telemetry into this bucket under `telemetry/`, the task telemetry **landing zone**. The record shape and path layout are a contract owned by the factory repo (`docs/telemetry.md` there). This repo is also the factory's first target repo (see `.gantry.yml`).
   **Session telemetry** from the owner's own Claude Code sessions lands under `session-telemetry/`, uploaded from the laptop by `make sync-sessions`. It is metadata only (tokens, tool order, exit codes, files-touched counts, owner labels); prompts, code and tool output never leave the laptop. This repo owns that contract: `docs/session-telemetry.md` (ADR 0001, ADR 0002).
6. **Lake tables (ADR 0001):** a loader rebuilds each table in full from its landing zone as a single Parquet file under `lake/`, replaced whole on each build. `pipelines/load_tables.py` builds `lake/task_telemetry.parquet` from `telemetry/`, and four session telemetry tables (`lake/session_telemetry/{sessions,responses,model_calls,tool_calls}.parquet`) from the newest version of each session in `session-telemetry/`, by hand with `make load-tables` and nightly by the Modal job. Landing zones are read-only to this repo; `lake/` is owned by the loader. Vocabulary is in `GLOSSARY.md`: say "task telemetry" or "session telemetry", never "telemetry" unqualified.
7. **Public demo bucket:** `gantry-demo` holds only the NYC Taxi sample, with open CORS so a browser DuckDB-Wasm UI can read it. The main `gantry` bucket stays private. Each bucket has its own bucket-scoped API token.

## Repository Layout
```text
gantry-lakehouse/
├── pipelines/
│   ├── ingest.py                  # Ingests public NYC Taxi parquet to Cloudflare R2
│   ├── compact.py                 # Bin-packs small files into ~128MB Parquet
│   ├── load_tables.py             # Rebuilds lake/ tables from landing zones (task + session telemetry)
│   ├── usage_views.py/.sql        # create_views(con, root): token and cost views (model_call_usage, session_usage, daily_usage)
│   ├── model_prices.csv           # Checked-in model price table the cost views read
│   ├── session_extract.py         # Local Claude Code session files -> session telemetry landing objects (pure, offline)
│   └── sync_sessions.py           # make sync-sessions: extract, then upload to session-telemetry/
├── jobs/
│   └── scheduled_compaction.py    # Modal cron app: rebuild lake/ tables, then compaction
├── tests/
│   ├── offline/                   # No credentials, no network: loader on local dirs, session extraction on synthetic files, compaction, the nightly job and sync on moto (PR check, `make test-offline`)
│   └── live/                      # Ephemeral R2 integration test (approval-gated in CI)
├── docs/
│   ├── adr/                       # Architecture decisions (0001: lake tables from landing zones; 0002: session telemetry widened)
│   ├── design-notes/              # Historical design context
│   └── agents/                    # Issue tracker, triage labels, domain-doc conventions, query guide
├── .gantry.yml                    # Setup config for Gantry factory runs on this repo
├── GLOSSARY.md                    # Domain vocabulary (landing zone, task telemetry, ...)
├── Makefile                       # Central orchestrator
├── .env.example                   # Template for secrets
└── AGENTS.md                      # Agent context & instructions
```

## Safety & Compliance Rules
- NEVER hardcode secrets or corporate identifiers.
- Read credentials strictly from `.env` using `python-dotenv` locally and `modal.Secret` in remote jobs.
- All R2 writes must be confined to the configured bucket (`R2_BUCKET_NAME`), or to `gantry-demo` when using the `DEMO_R2_*` token.
- Never put task telemetry, session telemetry, `lake/` tables or other non-public data in `gantry-demo`, and never apply CORS or public access to the private `gantry` bucket.
- Always run tests against ephemeral prefixes (`data/test_runs/run_<uuid>`) or pytest temporary directories, and ensure fixtures clean up after themselves.
- Never rewrite or delete under any landing zone (`telemetry/`, `session-telemetry/`). Only `make sync-sessions` writes `session-telemetry/`, from the owner's laptop. Landing zones are owned by their source and are the only input a table can be rebuilt from. The loader writes only to its output location under `lake/`.
- Run the offline tests (`make test-offline`, i.e. `pytest tests/offline`) before finishing a change. They need no `.env` and no network.

## Roadmap

Read `roadmap.md` before starting work. In the pull request that finishes a task, move it to Done with the date and PR link. Don't set epics, sprint dates or priorities yourself; write a `**Question:**` for the owner.

## Agent skills

### Issue tracker

Issues are tracked in GitHub Issues for this repo via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Default five-role vocabulary (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`. Labelling an issue `ready-for-agent` is how the Gantry factory will pick it up.

### Domain docs

Single-context layout: one `GLOSSARY.md` and `docs/adr/` at the repo root (created lazily). See `docs/agents/domain.md`.

### Querying usage

For a question about factory or session usage, read `docs/agents/querying.md` first: where to look (the usage views, then the `lake/` tables, never the landing zones or `data/`), reads only, and the known traps.
