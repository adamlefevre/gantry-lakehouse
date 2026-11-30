# Session telemetry contract (v1)

Session telemetry is metadata about the owner's own Claude Code sessions. It is extracted on the laptop and uploaded by `make sync-sessions`. This repo owns the contract (ADR 0001 decision 5, widened by ADR 0002). It is not the factory's task telemetry contract (`docs/telemetry.md` in the gantry repo).

Only the fields below leave the laptop. Prompts, code, tool output and transcripts never do.

## Where

- Bucket: the private bucket (`R2_BUCKET_NAME`). Never `gantry-demo`; the sync refuses it.
- Key: `session-telemetry/year=YYYY/month=MM/<sessionId>.jsonl`.
  - Year and month are UTC, from the session's earliest response timestamp across the main file and its subagent files.
  - A resumed session keeps its key, and a re-run of the sync overwrites it.
- One object per session ID. Claude Code writes a session to `<project dir>/<sessionId>.jsonl`, and each of its subagents to `<project dir>/<sessionId>/subagents/agent-<id>.jsonl`. They are one object.
- A session with no model responses produces no object.

## Lines

JSON Lines. Every line has a `kind`:
- the `session` line comes first;
- then the `response` lines, ordered by timestamp, then message ID;
- then the `tool_call` lines, main session first, then each subagent by `agent_id`, each in `seq` order.

Readers must ignore kinds and fields they don't know.

### `session` (exactly one)

| Field | Type | Notes |
|---|---|---|
| `kind` | `"session"` | |
| `contract_version` | number | `1` |
| `session_id` | string | |
| `started_at` | string | ISO-8601 UTC, milliseconds, `Z`. The earliest response timestamp. |
| `ended_at` | string | The latest response timestamp. |
| `project` | string \| null | Last path segment of the working directory at the earliest response. |
| `claude_code_version` | string \| null | At the latest response. |
| `response_count` | number | `response` lines in this object. |
| `tool_call_count` | number | `tool_call` lines in this object. |
| `files_read` | number | Distinct paths given to Read. |
| `files_modified` | number | Distinct paths given to Edit, MultiEdit, Write (`file_path`) or NotebookEdit (`notebook_path`) whose result was not an error. Shell edits are not counted. |
| `task_type` | string \| null | From the labels file. One of `feature`, `bugfix`, `refactor`, `test`, `docs`, `config`, `research`, `review`, `ops`. Null if unlabelled. |
| `outcome` | string \| null | From the labels file. One of `success`, `flawed`, `blocked`, `manual` (meanings in ADR 0002). Null if unlabelled. |

Paths are compared after turning `\` into `/`, collapsing repeated `/`, and lower-casing Windows drive paths. Only the counts are written.

### `response` (one per message ID)

| Field | Type | Notes |
|---|---|---|
| `kind` | `"response"` | |
| `session_id` | string | |
| `message_id` | string | The key. Claude Code writes one response as several lines with the same message ID and identical usage; the last line wins. |
| `agent_id` | string \| null | The subagent's ID; null in the main session. |
| `is_subagent` | boolean | `agent_id` is not null. Subagent lines also carry `isSidechain: true` locally. |
| `timestamp` | string \| null | ISO-8601 UTC. |
| `model` | string \| null | |
| `input_tokens` | number \| null | Uncached input. |
| `output_tokens` | number \| null | |
| `cache_read_tokens` | number \| null | |
| `cache_creation_tokens` | number \| null | All cache writes. |
| `cache_creation_5m_tokens` | number \| null | 5-minute cache writes. |
| `cache_creation_1h_tokens` | number \| null | 1-hour cache writes. |
| `service_tier` | string \| null | |
| `speed` | string \| null | |
| `project` | string \| null | Per response: the working directory can change within a session. |
| `git_branch` | string \| null | Per response. |
| `claude_code_version` | string \| null | |

### `tool_call` (one per tool use)

| Field | Type | Notes |
|---|---|---|
| `kind` | `"tool_call"` | |
| `session_id` | string | |
| `message_id` | string \| null | The response that made the call. |
| `agent_id` | string \| null | As on `response`. |
| `seq` | number | Order of the call within its agent (the main session, or one subagent), from 0: file order, then content-block order. File order is the order calls were made; timestamps within a file are not monotonic. |
| `timestamp` | string \| null | Of the line that carried the call. |
| `tool` | string | A Claude Code built-in tool name (the list is `BUILTIN_TOOLS` in `pipelines/session_extract.py`), `mcp` for any MCP tool, or `other`. |
| `is_error` | boolean \| null | The result's error flag. Null if the call has no result. |
| `exit_code` | number \| null | Bash and PowerShell only; see the rule below. |

**Exit code rule**, in order:
1. `null` if the result was interrupted, backgrounded or timed out;
2. `0` if the result is not an error;
3. N if the error text starts `Exit code N`;
4. otherwise `null` (a denied call, for example).

Other tools always have `null`.

## Labels

`task_type` and `outcome` come from a local file, `~/.claude/session-labels.json` by default (`--labels` overrides it). It is never in a repo:

```json
{
  "<sessionId>": {"task_type": "bugfix", "outcome": "success", "note": "local only, never uploaded"}
}
```

A value outside the enums, an unknown key, or a malformed file stops the sync before anything is written. Relabelling and re-running the sync overwrites the object.

## Never written

- Prompts, assistant text, thinking.
- Tool inputs (commands, file paths, file content, search patterns) and tool output (stdout, stderr, results).
- Full or partial paths other than the project's last segment.
- Account and organisation IDs, email, session titles, last prompts, PR links.
- MCP server and tool names, and the names of unknown tools.
- Request IDs, inference geography, and any field not listed above.

## Known limits

- Claude Code's own cost summary counts more tokens than the response lines add up to. Some background calls are never written as responses (#4).
- `files_modified` misses edits made through shell commands.
- The session file format is not a published contract. Unknown line types and unparseable lines are skipped.

Adding a field or an enum value is a v1 change, and readers treat fields as optional. Renaming, removing or retyping one needs v2.
