# Roadmap

What this repo is working on, in what order. Read it before starting work and update it in the pull request that finishes the work.

- Issues hold the detail; this file holds one line per task, linked to its issue if it has one.
- Finished tasks move to **Done** with their date and pull request.
- Only the owner sets epics, sprint dates and priorities. Anything unknown is written as `**Question:**`, never guessed.

## Current epic

**Question:** What is the current epic, and what is its goal? The last one, nightly tables built from the landing zones ([#2](https://github.com/adamlefevre/gantry-lakehouse/issues/2)), is finished.

## Current sprint

**Dates:** **Question:** When does the sprint start and end?

**Question:** Which tasks belong in this sprint?

## Next

In no particular order.

- [ ] [#30](https://github.com/adamlefevre/gantry-lakehouse/issues/30) Compaction drops columns that only later files have, then deletes the sources (bug, ready for an agent)
- [ ] A browser query UI with DuckDB-Wasm, reading `gantry-demo` directly. This needs public access (r2.dev or a custom domain) turned on for that bucket. No issue yet.
- [ ] Possibly a catalog layer such as DuckLake. No issue yet.

## Done

Newest first. Keep about ten; older entries stay in git history.

- 2026-12-24: Load the failure, red-green and cost fields into the task telemetry table ([#27](https://github.com/adamlefevre/gantry-lakehouse/issues/27), [PR 29](https://github.com/adamlefevre/gantry-lakehouse/pull/29))
- 2026-12-23: Agent query guide for the lake tables ([#20](https://github.com/adamlefevre/gantry-lakehouse/issues/20), [PR 28](https://github.com/adamlefevre/gantry-lakehouse/pull/28))
- 2026-12-22: Count only the files the nightly job compacted ([#25](https://github.com/adamlefevre/gantry-lakehouse/issues/25), [PR 26](https://github.com/adamlefevre/gantry-lakehouse/pull/26))
- 2026-12-22: Install DuckDB's httpfs during Gantry setup ([PR 24](https://github.com/adamlefevre/gantry-lakehouse/pull/24))
- 2026-12-21: Token and cost views over the lake tables ([#19](https://github.com/adamlefevre/gantry-lakehouse/issues/19), [PR 22](https://github.com/adamlefevre/gantry-lakehouse/pull/22))
- 2026-12-09: Glossary: Session and Tool call terms, with each table's key and links ([#18](https://github.com/adamlefevre/gantry-lakehouse/issues/18), [PR 21](https://github.com/adamlefevre/gantry-lakehouse/pull/21))
- 2026-11-30: Session telemetry tables, offline and nightly ([#7](https://github.com/adamlefevre/gantry-lakehouse/issues/7), [PR 17](https://github.com/adamlefevre/gantry-lakehouse/pull/17))
- 2026-11-30: Task telemetry table rebuilt nightly in the private bucket ([#5](https://github.com/adamlefevre/gantry-lakehouse/issues/5), [PR 11](https://github.com/adamlefevre/gantry-lakehouse/pull/11))
- 2026-11-29: Refuse open CORS on any bucket but `gantry-demo` ([PR 16](https://github.com/adamlefevre/gantry-lakehouse/pull/16))
- 2026-11-29: Capture every model call and never overwrite saved sessions ([PR 15](https://github.com/adamlefevre/gantry-lakehouse/pull/15))
