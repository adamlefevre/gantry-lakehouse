# Querying the lake tables

How an agent answers a question about factory or session usage. Terms are defined in [`GLOSSARY.md`](../../GLOSSARY.md): Session, Response, Model call, Tool call, task telemetry, session telemetry, landing zone.

## Where to look

Pick the source by the kind of question:

| Question | Source |
|---|---|
| Session tokens and cost (per Model call, per Session, per day and model) | The views `model_call_usage`, `session_usage` and `daily_usage` |
| Tool order, tool errors and exit codes | The `tool_calls` lake table (`lake/session_telemetry/tool_calls.parquet`). No view covers it. |
| Factory runs (one row per Task) | The `task_telemetry` lake table (`lake/task_telemetry.parquet`). No view covers it. |

Never read the landing zones (`telemetry/`, `session-telemetry/`) or `data/` to answer a usage question. Landing zones hold every version of every object and need the loader's rules to read correctly; `data/` is the NYC Taxi demo.

## How to query

Connect to the private bucket with `compact.init_duckdb()`, create the views with `create_views(con, root)`, then query a view:

```python
from pipelines.compact import BUCKET_NAME, init_duckdb
from pipelines.usage_views import create_views

con = init_duckdb()                    # R2 credentials from .env
root = f"r2://{BUCKET_NAME}"           # the private bucket, never gantry-demo
create_views(con, root)

con.sql("""
    SELECT session_id, started_at, task_type, outcome, total_tokens, cost_usd, priced_cost_usd
    FROM session_usage
    ORDER BY started_at DESC
    LIMIT 20
""").show()
```

Read a lake table with no view directly with `read_parquet`:

```python
con.sql(f"""
    SELECT session_id, agent_id, seq, tool, is_error, exit_code
    FROM read_parquet('{root}/lake/session_telemetry/tool_calls.parquet')
    ORDER BY session_id, agent_id NULLS FIRST, seq
""").show()

con.sql(f"""
    SELECT task_id, model, total_tokens, steps_count, verification, completed_at
    FROM read_parquet('{root}/lake/task_telemetry.parquet')
    ORDER BY completed_at DESC
""").show()
```

`create_views` also defines `sessions`, `responses` and `model_calls` as views over their lake tables. For a quick look at daily token and cost usage, `make usage` prints `daily_usage` for the private bucket.

## Reads only

Run only reads. Don't run `make load-tables`, `make compact`, `make sync-sessions`, `make modal-test` or anything else that writes, and never use `gantry-demo` (or the `DEMO_R2_*` key).

This is a rule you must keep yourself: nothing enforces it. The `R2_*` key that `init_duckdb()` uses can also write to the private bucket.

## Known traps

- **Token fields on `responses` leave out advisor calls.** Totals come from `model_calls`, which is what the views use. Never sum the token columns of `responses`. Source: [session telemetry contract, `response`](../session-telemetry.md#response-one-per-message-id), [ADR 0002, decision 2](../adr/0002-session-telemetry-widened-for-harness-evals.md#decision).
- **Success rate can't be computed from the lake.** Since 2026-12-23 the factory also writes task telemetry for Runs that fail after their agent config is resolved, but the loader doesn't load `error` or `redGreen`, so a failed Run looks like a finished one in `task_telemetry`. Runs that fail earlier leave no record at all. `verification` doesn't show success either. Source: [ADR 0001, Consequences](../adr/0001-plain-parquet-tables-rebuilt-from-landing-zones.md#consequences), [#27](https://github.com/adamlefevre/gantry-lakehouse/issues/27).
- **Factory cost can't be answered from the lake.** The task telemetry records have it, but the loader doesn't load it, so `task_telemetry` has no cost column. Source: [#27](https://github.com/adamlefevre/gantry-lakehouse/issues/27).
- **Session cost is API-equivalent, not what was billed.** It is priced from `pipelines/model_prices.csv` at standard, global-routing prices. Source: [ADR 0001, decision 6](../adr/0001-plain-parquet-tables-rebuilt-from-landing-zones.md#decision).
- **A null `cost_usd` is not zero.** It means at least one Model call has no price (`priced = false`) or, for a Session, that no Model calls were logged. `priced_cost_usd` sums only the priced calls; `unpriced_call_count` says how many were left out. Source: [ADR 0001, decision 6](../adr/0001-plain-parquet-tables-rebuilt-from-landing-zones.md#decision), `pipelines/usage_views.sql` header.
- **Only the latest Run per Task is kept.** `task_telemetry` has one row per `task_id`; earlier Runs are not in the lake. Source: [ADR 0001, decision 4](../adr/0001-plain-parquet-tables-rebuilt-from-landing-zones.md#decision).
- **Claude Code's own cost summary and the logged calls don't add up.** Don't expect `session_usage` to match the summary Claude Code shows. Source: [session telemetry contract, Known limits](../session-telemetry.md#known-limits).
- **A null `task_type` or `outcome` means unlabelled, not failed.** Both come from the owner's labels file. Source: [session telemetry contract, `session`](../session-telemetry.md#session-exactly-one), [ADR 0002, decision 6](../adr/0002-session-telemetry-widened-for-harness-evals.md#decision).
- **`files_modified` misses edits made through the shell.** Source: [session telemetry contract, Known limits](../session-telemetry.md#known-limits).
- **MCP tools show as `mcp` and unknown tools as `other`** in `tool_calls.tool`. Source: [session telemetry contract, `tool_call`](../session-telemetry.md#tool_call-one-per-tool-use), [ADR 0002, decision 4](../adr/0002-session-telemetry-widened-for-harness-evals.md#decision).
- **Order Tool calls by `seq` within `session_id` + `agent_id`, not by `timestamp`.** Timestamps within a file aren't in order. `seq` restarts from 0 for each agent, and `agent_id` is null in the main session, so group or partition on both columns (`agent_id NULLS FIRST` puts the main session first). Source: [session telemetry contract, `tool_call`](../session-telemetry.md#tool_call-one-per-tool-use), [ADR 0002, decision 4](../adr/0002-session-telemetry-widened-for-harness-evals.md#decision).

## Answers

Every answer names the view or lake table it used (for example "from `session_usage`" or "from the `tool_calls` lake table"), and says which of the traps above limit it.
