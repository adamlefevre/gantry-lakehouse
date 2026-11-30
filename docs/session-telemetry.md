# Session telemetry contract (v1)

Session telemetry is usage metadata from the owner's own Claude Code sessions. This file defines what the session sync writes to R2 and what the loader may expect. Change it on purpose: adding a field or a line kind is a v1 change, and renaming, removing or retyping one needs v2. Fields added later are optional for readers. Vocabulary (Response, Model call, landing zone) is in `GLOSSARY.md`.

The landing zone becomes the only long-term copy once Claude Code prunes local files. A field that isn't listed here is lost for pruned sessions.

## Where

- Bucket: the private bucket (`R2_BUCKET_NAME`). Never `gantry-demo`.
- Key: `session-telemetry/year=YYYY/month=MM/<sessionId>/<syncedAtUtc>.jsonl`
  - One object is one **version** of one session. `<syncedAtUtc>` is `YYYYMMDDTHHMMSSsssZ` (milliseconds), so names sort in sync order.
  - Year and month are UTC, from the earliest timestamp on any response line of the session, subagent files included. Lines are not in timestamp order, so the first line can't be used.
  - If the session already has a version under any month, later versions go under that same month.
- Writer: the session sync (`make sync-sessions`), run on the owner's laptop. It reads every month for the session ID, and writes a new version only if the extracted bytes differ from the newest version's.
- Versions are never overwritten. The sync and the loader never delete them. Only the owner may delete a version, and only to remove data this contract forbids. Readers must tolerate a missing version.
- A session with no Responses produces no object.

## Object format

UTF-8 JSON Lines: compact JSON, one object per line, `\n` line endings, a final newline. The same input must always produce the same bytes:

- Lines are grouped by `kind` in this order: `response`, `cost_state`, `turn_duration`, `lineage`.
- Within a group: `response` by (`timestamp`, `message_id`); `cost_state` by its serialized text; `turn_duration` by (`timestamp`, `turn_id`); `lineage` by (`source_session_id`, `type`, `via`).
- Keys are written in the order of the tables below. Every key is written, with `null` where the source has no value.
- Arrays are sorted as stated per field.

These fields are everything that is written. Nothing else is.

### `response`: one per message ID

Source: lines of type `assistant`.

| Field | Type | Source and notes |
|---|---|---|
| `kind` | string | `"response"` |
| `message_id` | string | `message.id` |
| `session_id` | string | `sessionId` (not `session_id`, which often differs) |
| `timestamp` | string | ISO-8601 UTC with milliseconds |
| `model` | string | `message.model` |
| `project` | string \| null | Last segment of `cwd`, splitting on both `/` and `\` |
| `git_branch` | string \| null | `gitBranch` |
| `claude_code_version` | string \| null | `version` |
| `is_subagent` | boolean | `isSidechain` |
| `agent_id` | string \| null | `agentId` |
| `request_id` | string \| null | `requestId` |
| `effort` | string \| null | `effort` |
| `entrypoint` | string \| null | `entrypoint` |
| `advisor_model` | string \| null | `advisorModel` |
| `attribution_skill` | string \| null | `attributionSkill` |
| `attribution_plugin` | string \| null | `attributionPlugin` |
| `attribution_agent` | string \| null | `attributionAgent` (subagent type) |
| `attribution_mcp_server` | string \| null | `attributionMcpServer` |
| `attribution_mcp_tool` | string \| null | `attributionMcpTool` |
| `stop_reason` | string \| null | `message.stop_reason` |
| `service_tier` | string \| null | `usage.service_tier` |
| `speed` | string \| null | `usage.speed` |
| `inference_geo` | string \| null | `usage.inference_geo` |
| `thinking_tokens` | integer \| null | `usage.output_tokens_details.thinking_tokens`, for the whole Response |
| `thinking_durations_ms` | array of integer | Every `thinkingDurationMs` on the Response's lines, in file order; empty if none |
| `web_search_requests` | integer \| null | `usage.server_tool_use.web_search_requests` |
| `web_fetch_requests` | integer \| null | `usage.server_tool_use.web_fetch_requests` |
| `tools` | array | One entry per tool name, sorted by `name`; see below |
| `interrupted` | boolean | True if any line's `interruptedMessageId` is this message ID |
| `calls` | array | Model calls in source order; see below |

Entry in `tools`:

| Field | Type | Notes |
|---|---|---|
| `name` | string | `name` of a `tool_use` block. MCP tool names include the server name. |
| `calls` | integer | Distinct `tool_use` block IDs |
| `errors` | integer | Calls whose `tool_result` has `is_error: true`. A missing flag or missing result is not an error. |
| `denials` | array of `{"kind": string, "count": integer}` | Calls whose result line carries `toolDenialKind`, sorted by `kind`. Denied calls also count as errors. |

Entry in `calls`:

| Field | Type | Notes |
|---|---|---|
| `type` | string | Iteration `type`, for example `message` or `advisor_message`. Unknown types are kept. |
| `model` | string | The iteration's `model`, or the Response's `model` if it has none |
| `input_tokens` | integer \| null | Uncached input |
| `output_tokens` | integer \| null | |
| `cache_read_tokens` | integer \| null | `cache_read_input_tokens` |
| `cache_write_tokens` | integer \| null | `cache_creation_input_tokens` |
| `cache_write_5m_tokens` | integer \| null | `cache_creation.ephemeral_5m_input_tokens` |
| `cache_write_1h_tokens` | integer \| null | `cache_creation.ephemeral_1h_input_tokens` |

`calls` comes from `usage.iterations`. If that is missing or empty, write one call of type `message` from the top-level `usage` block. Token counts appear only here. The top-level block is not stored, because it leaves out advisor calls and its cache split can cover only the first iteration.

### `cost_state`: Claude Code's own totals

Source: lines of type `cost-state`. One line per distinct record. These are stored as reported and are **not** authoritative totals.

| Field | Type | Source |
|---|---|---|
| `kind` | string | `"cost_state"` |
| `session_id` | string | `sessionId` |
| `start_time_ms` | integer \| null | `startTime` |
| `total_cost_usd` | number \| null | `totalCostUSD` |
| `has_unknown_model_cost` | boolean \| null | `hasUnknownModelCost` |
| `total_api_duration_ms` | integer \| null | `totalAPIDuration` |
| `total_api_duration_without_retries_ms` | integer \| null | `totalAPIDurationWithoutRetries` |
| `total_duration_ms` | integer \| null | `totalDuration` |
| `total_tool_duration_ms` | integer \| null | `totalToolDuration` |
| `total_lines_added` | integer \| null | `totalLinesAdded` |
| `total_lines_removed` | integer \| null | `totalLinesRemoved` |
| `models` | array | One entry per key of `modelUsage`, sorted by `model` |

Entry in `models`: `model` (string, the key as reported), then integers or null `input_tokens`, `output_tokens`, `cache_read_tokens` (`cacheReadInputTokens`), `cache_write_tokens` (`cacheCreationInputTokens`), `cache_write_5m_tokens` (`cacheCreationEphemeral5mInputTokens`), `cache_write_1h_tokens` (`cacheCreationEphemeral1hInputTokens`), `thinking_tokens`, `web_search_requests`, and `cost_usd` (number or null, `costUSD`).

### `turn_duration`

Source: lines of type `system` with subtype `turn_duration`. One line per `uuid`.

| Field | Type | Source |
|---|---|---|
| `kind` | string | `"turn_duration"` |
| `session_id` | string | `sessionId` |
| `turn_id` | string | `uuid` |
| `timestamp` | string \| null | `timestamp` |
| `duration_ms` | integer \| null | `durationMs` |

### `lineage`: where a session came from

Source: each item of `sessions` on a `derived-from` line. An item whose `id` isn't a UUID is skipped.

| Field | Type | Source |
|---|---|---|
| `kind` | string | `"lineage"` |
| `session_id` | string | `sessionId` of the line |
| `source_session_id` | string | `id` |
| `type` | string \| null | `type` |
| `via` | string \| null | `via` |

## Never written

- Prompts, replies, thinking text, code, and tool inputs or results.
- Full paths, including the working directory.
- Account IDs, organisation IDs and email addresses.
- Session titles (`ai-title`), last prompts (`last-prompt`) and subagent descriptions.
- Error text on any line, including `error` and `apiError`.
- Request records (`api-request`, `api-request-blob`, `api-request-shape`). The `api-request` lines inspected had no usage fields.
- Session-owner, bridge-session, attachment and file-history lines, and every other line type not named above.

Extraction is an allowlist: a value is written only if this file names it. Project, branch, skill, plugin, agent and tool names are written, and a custom name could reveal what the work was about. That is accepted for the private bucket.

## Extraction rules

1. **Files.** A session is its main file (`<project>/<sessionId>.jsonl`) plus any `<project>/<sessionId>/subagents/agent-<id>.jsonl`. All of them go into the same object. Writing one object per file would be wrong, because subagent lines carry the parent's session ID.
2. **Subagent flag.** `is_subagent` is the line's `isSidechain`. The file location corroborates it.
3. **Skipping.** Unknown line types and unparseable lines are skipped without failing.
4. **Repeated message IDs.** A Response is written as several lines, one content block each. Single values, including `timestamp` and `calls`, come from the last line in file order. `thinking_durations_ms` and `tools` combine all its lines.
5. **Placeholders.** A Response with model `<synthetic>` and zero in every token count is dropped.
6. **Linking.** Tool results and denials are matched to calls by `tool_use_id` within the session. An `interruptedMessageId` that matches no Response is ignored.

## Reading rules

A landing object is one version, and local pruning can make a newer version smaller than an older one. Readers must combine all versions of a session:

- **`response`:** take each `message_id` whole from the newest version that has it.
- **Across sessions:** if a `message_id` appears in more than one session, keep the copy from the session with the earliest Response timestamp (ties: lower `session_id`).
- **`cost_state`:** keep distinct records. **`turn_duration`:** newest per `turn_id`. **`lineage`:** distinct rows.

## Evidence

Structure-only inspection on 2026-11-30 (UTC): keys, types and counts. At the last count: 39 sessions, 46 files (6 of them subagent files), 1527 response lines, 707 message IDs, Claude Code 2.1.111 to 2.1.332. Some checks ran on slightly earlier snapshots as the files grew.

- **Repeats:** 533 message IDs had 2 to 10 lines. Token counts never differed between them, and `stop_reason` and `model` didn't either. `thinkingDurationMs` appears on only some lines and can take several values. No message ID spanned two files or two sessions.
- **Subagents:** all 17 sidechain lines had `isSidechain` true, sat under `subagents/`, carried `agentId`, and had the parent's session ID.
- **Advisor calls:** 7 Responses had an `advisor_message` iteration on a different model. On the one examined in detail, the top-level counts were the sum of the `message` iterations only, and the top-level cache split covered only the first.
- **Cache writes:** both 5-minute (seen in subagent files) and 1-hour buckets occur.
- **Tools:** in an earlier snapshot, 655 of 656 tool calls had a matching result and 39 were errors. All 6 denial lines carried one matching result marked as an error.
- **Interruptions:** 3 of 4 `interruptedMessageId` values matched a Response. 5 text interruption markers were seen, and they are not used.
- **Cost totals:** 36 sessions had `cost-state` lines. In the 18 with more than one, the total cost never decreased, and each session had a single `startTime`.
- **Lineage:** one `derived-from` line, with a UUID source ID.

## Known limitations

- **Undercount.** Response lines don't add up to Claude Code's own totals, and the cause is only partly known. In one session the advisor calls matched the missing total for one model exactly. A small Haiku model appears only in `cost_state` lines. Other sessions differ by model, and in at least one the Response lines exceed Claude Code's total.
- **Open risk: resume in a later month.** No session inspected crosses a month. It is assumed that resuming appends to the same file under the same session ID and keeps earlier lines. To check: after a month boundary (UTC), resume a session from the earlier month, send one message, and confirm those three things.
- **Interruptions** may be undercounted, since only the field is used.
- **File format.** Claude Code's session files are not a published contract and can change between versions.

## Out of scope

Judging the quality of work, or parity between models. Tool errors, denials and interruptions are clues, not evidence of either. Parity needs a controlled evaluation, designed separately.
