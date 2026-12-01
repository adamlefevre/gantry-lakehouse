# Session telemetry contract (v1)

Session telemetry is metadata about the owner's own Claude Code sessions. It is extracted on the laptop and uploaded by `make sync-sessions`. This repo owns the contract (ADR 0001 decision 5, widened by ADR 0002). It is not the factory's task telemetry contract (`docs/telemetry.md` in the gantry repo).

Only the fields below leave the laptop. Prompts, code, tool output and transcripts never do.

## Where

- Bucket: the private bucket (`R2_BUCKET_NAME`). Never `gantry-demo`; the sync refuses it.
- Key: `session-telemetry/year=YYYY/month=MM/<sessionId>/<syncedAtUtc>.jsonl`.
  - One object is one **version** of one session. `<syncedAtUtc>` is `YYYYMMDDTHHMMSSsssZ` (milliseconds), so names sort in sync order.
  - Year and month are UTC, from the session's earliest response timestamp across the main file and its subagent files. Later versions stay under the first version's month.
  - Objects keyed `<sessionId>.jsonl`, written before versions existed, count as the oldest version and have no `model_call` lines.
- Versions are never overwritten. The sync and the loader never delete them. Only the owner may delete a version, and only to remove data this contract forbids.
- The sync writes a version only if its bytes differ from the newest version's, and only if it holds every `message_id` in the newest version. Otherwise (local files were pruned) it skips the session and warns. So a session resumed after part of it was pruned is not synced again.
- **Readers use the newest version of each session and ignore the others.**
- One object per session ID per version. Claude Code writes a session to `<project dir>/<sessionId>.jsonl`, and each of its subagents to `<project dir>/<sessionId>/subagents/agent-<id>.jsonl`. They are one object.
- A session with no model responses produces no object.

## Lines

JSON Lines. Every line has a `kind`:
- the `session` line comes first;
- then the `response` lines, ordered by timestamp, then message ID;
- then the `model_call` lines, in the order of their responses, then by `call_index`;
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

Its token fields are Claude Code's top-level usage. **Don't total them:** they leave out advisor calls, and their 5-minute/1-hour split can cover only part of the response. Sum `model_call` lines instead.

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

### `model_call` (one or more per response)

One separately metered use of a model, from `usage.iterations`. If no iteration carries token counts, one call is built from the top-level usage.

| Field | Type | Notes |
|---|---|---|
| `kind` | `"model_call"` | |
| `session_id` | string | |
| `message_id` | string | With `call_index`, the key. |
| `agent_id` | string \| null | As on `response`. |
| `call_index` | number | Position among the response's calls, from 0. |
| `type` | string | The iteration's type, for example `message` or `advisor_message`. |
| `model` | string \| null | The iteration's model, or the response's if it names none. |
| `input_tokens` | number \| null | Uncached input. |
| `output_tokens` | number \| null | |
| `cache_read_tokens` | number \| null | |
| `cache_creation_tokens` | number \| null | All cache writes. |
| `cache_creation_5m_tokens` | number \| null | |
| `cache_creation_1h_tokens` | number \| null | |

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

A value outside the enums, an unknown key, or a malformed file stops the sync before anything is written. Relabelling and re-running the sync writes a new version.

## Never written

- Prompts, assistant text, thinking.
- Tool inputs (commands, file paths, file content, search patterns) and tool output (stdout, stderr, results).
- Full or partial paths other than the project's last segment.
- Account and organisation IDs, email, session titles, last prompts, PR links.
- MCP server and tool names, and the names of unknown tools.
- Request IDs, inference geography, and any field not listed above.

## Evidence

Structure-only inspection on 2026-11-30 (UTC): keys, types and counts. The last count covered 39 sessions, Claude Code 2.1.111 to 2.1.332.

- **Repeated message IDs:** 533 of 707 had 2 to 10 lines. Token counts never differed between them. An earlier snapshot found no message ID spanning two files.
- **Subagents:** all 17 subagent lines had `isSidechain: true`, sat under `subagents/` and carried the parent's session ID.
- **Advisor calls:** in a later dry run of the extraction (41 sessions, 746 responses, 764 model calls, 9 of them `advisor_message`), every response's top-level token counts equalled the sum of its `message` calls, so advisor tokens were left out. Counting all calls added about 1.3 million tokens (1.6%). On the one advisor response examined in detail, the top-level cache split covered only the first iteration.

## Known limits

- Claude Code's own cost summary and the logged calls don't add up to each other. In one session the advisor calls matched the missing total for one model exactly. A small Haiku model appears in the summary but in no response. Other sessions differ in both directions, so the cause is only partly known.
- **Open risk: resume in a later month.** No inspected session crosses a month. It is assumed that resuming appends to the same file under the same session ID and keeps earlier lines. To check: after a month boundary (UTC), resume a session from the earlier month, send one message, and confirm those three things.
- `files_modified` misses edits made through shell commands.
- The session file format is not a published contract. Unknown line types and unparseable lines are skipped.

Adding a field or an enum value is a v1 change, and readers treat fields as optional. Renaming, removing or retyping one needs v2.
