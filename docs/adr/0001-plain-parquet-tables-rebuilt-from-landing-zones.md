# 0001: Plain Parquet tables rebuilt nightly from landing zones

- Status: Proposed
- Date: 2026-11-10

ADR numbers here are local to gantry-lakehouse. ADRs in the factory repo are cited as "gantry ADR NNNN". Terms in bold on first use are defined in `GLOSSARY.md`.

## Context

The lake today is Hive-partitioned Parquet in R2 with no catalog. A table is whatever `read_parquet('r2://<bucket>/data/**/*.parquet')` globs. Nothing runs except R2 and one daily Modal job, and any reader works (DuckDB, DuckDB-Wasm in the browser, Polars, Spark).

Two sources need to become queryable tables, and neither is in the lake yet:

1. **Task telemetry.** The factory writes one JSON object per Task to `telemetry/year=YYYY/month=MM/<taskId>.json` (telemetry contract v1, `docs/telemetry.md` in the gantry repo). Nothing reads it. A re-run overwrites the object, except when it finishes in a later month, which leaves two objects with the same `taskId`.
2. **Session telemetry.** Claude Code keeps one JSONL file per session on the owner's laptop. It holds token usage per model response, alongside prompts, code and tool output. Claude Code prunes old files, and nothing uploads them.

Both are small (tens of records a day) and both change after first write: a Task can be re-run, and a session file grows when it is resumed.

More personal sources (email, website metrics) may follow. They are out of scope here, but this design should not block them.

## Decision

1. **Every source writes to a landing zone, and only the nightly loader writes tables.** A **landing zone** is owned by its source. The lakehouse reads it and never rewrites or deletes it.
2. **Tables are plain Parquet with no catalog.** Each table is a single file outside `data/`, replaced whole each night: `lake/task_telemetry.parquet`, `lake/session_model_calls.parquet` and `lake/session_responses.parquet`. One PUT is atomic, so a reader sees the old file or the new one. The two session files are replaced one after the other, so a reader can briefly see one newer than the other. `compact.py` scans only `data/` and never touches them. Partition a table only when its file gets large.
3. **The loader rebuilds each table in full from its landing zone.** There is no change detection and no upsert. Rebuilding from everything is the upsert.
4. **Task telemetry table: one row per Task.** When two objects share a `taskId`, the latest `completedAt` wins. Earlier Runs are not kept. Every contract field is loaded except `patch`, which is replaced by `patch_bytes`. The full diff stays in the landing zone.
5. **Session telemetry is metadata only, extracted on the laptop.** A sync script in this repo (`make sync-sessions`, run by hand at first) reads the local session files, subagent files included, and uploads them as versioned objects: `session-telemetry/year=YYYY/month=MM/<sessionId>/<syncedAtUtc>.jsonl`, with year and month from the session's earliest Response. A changed session gets a new version, and no version is overwritten, so local pruning or a faulty sync can't damage what is already saved. Prompts, code, tool output, full paths and account IDs never leave the laptop. This repo owns the contract (`docs/session-telemetry.md`).
6. **Session telemetry tables, one per grain.** `session_model_calls` has one row per **Model call**, keyed by message ID and call position, with its type, model and token counts. `session_responses` has one row per **Response**, keyed by message ID, with session, time, project, branch, run settings, attribution, stop reason and tool counts. A Response can use more than one model (an advisor call), and top-level usage leaves that call out. Which copy of a Response wins, and the full field list, are in the contract. Its other line kinds (Claude Code's cost totals, turn durations, lineage) stay in the landing zone until a query needs them. Cost is derived from tokens at query time.
7. **The nightly Modal job rebuilds all the tables as its first step, before compaction.** It calls the loader functions directly. The loader takes paths, so it runs against a local directory as well as R2.
8. **`data/` is unchanged.** The taxi demo stays Hive-partitioned Parquet, compacted by `compact.py`, and is what the public demo bucket serves.

## Conflict with gantry ADR 0001

_Contradicts gantry ADR 0001, decision 5 and rollout step 5 ("telemetry is written to R2 as Parquet, compacted by the existing pipeline"), and the "Planned" section of the telemetry contract (v2 moves to Parquet)._ Worth reopening because:

- writing Parquet from a Worker needs a Parquet writer in the control plane and still produces one tiny file per Task;
- the existing compaction can't apply the overwrite-on-re-run rule;
- keeping v1 JSON means the factory needs no change.

This ADR stays Proposed until a paired gantry PR annotates decision 5 and rollout step 5 and rewrites "Planned" to say there is no v2 and conversion happens on the lakehouse side. Both merge together, and this ADR becomes Accepted in that merge.

## Alternatives considered

- **DuckLake for these tables.** It gives real `UPDATE`/`DELETE`/`MERGE`, snapshots, tracked schema changes and atomic built-in compaction, and its catalog can be a DuckDB file, so it doesn't require Postgres. Deferred: at this volume a nightly full rebuild already gives atomic replacement and upsert, and DuckLake adds a catalog file that every reader must fetch and that becomes state to protect. Because landing zones are never deleted, adopting it later is a replay, not a migration. Revisit when a table is too large to rebuild nightly (tens of GB) or when a source needs guaranteed row-level deletes.
- **Iceberg on R2 Data Catalog.** Managed catalog and many engines, but heavier metadata for tiny tables in a DuckDB-only project. The fallback if multi-engine reads become a goal.
- **Have the factory write Parquet (gantry ADR 0001 as written).** See the conflict section.
- **Upload raw session files.** Keeps every field for later, but puts prompts and code in a bucket that the CI secret and the Modal secret can read.

## Consequences

- The lake undercounts failures. The factory writes task telemetry only when the agent loop returns, and `status` is in R2 object metadata, not in the JSON body, so success rate can't be computed yet. Fix it in the factory with an additive v1 change (`status` in the body, a record on failure), not by reading object metadata here.
- No time travel and no schema enforcement. A new field is a loader change, and old landing objects without it load as null.
- The session telemetry landing zone is the only long-term copy once Claude Code prunes local files. A field that wasn't extracted is gone for old sessions, and sessions are lost if the sync isn't run within the pruning window. Versions accumulate, so the zone grows with every sync of a changed session.
- Session metadata (models, token counts, project, branch, skill, plugin, agent and tool names) sits in the private bucket, readable by anything holding the main R2 token.
- Rebuild time grows with the landing zones, since nothing is ever deleted from them. That is the main trigger for revisiting DuckLake or partitioning.
- The loader gets this repo's first offline test, including fixtures with a multi-line Response, a Response in two versions of a session, and a cross-month duplicate `taskId`. `.gantry.yml` can then have a `test:` command, which moves factory runs on this repo from draft-only PRs to verifiable ones.
- The Modal job gains a second responsibility. The new step calls shared functions; the existing compaction loop still duplicates `compact.main()`.

## Follow-ups

- Paired gantry PR for ADR 0001 and the telemetry contract (above).
- Factory issue: `status` in the task telemetry body, and a record for failed Tasks.
- Done: repeated lines for one message ID carried identical usage. The contract takes the last line.
- Run the session sync from a Claude Code session-end hook or a scheduled task.
- Fix the write-then-delete gap in `compact_partition_batch` for `data/`. It is independent of this decision.
- Add `lake/` and `session-telemetry/` to the layout notes in AGENTS.md and CLAUDE.md once the loader exists.
- Check that a session resumed in a later month keeps its file and session ID (open risk in the contract).
- Design a controlled model parity evaluation in the factory. Session telemetry can't establish parity.
