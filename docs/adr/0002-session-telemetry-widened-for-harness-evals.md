# 0002: Session telemetry widened with tool calls and session labels, for harness evals

- Status: Proposed
- Date: 2026-11-29
- Amends: ADR 0001, decisions 5 and 6

## Context

The owner is building a second agent runner in Gantry: an open-weights coding model served from a Modal GPU behind the `AgentRunner` seam (gantry ADR 0004). The plan is to improve the harness, not the model, against an eval set of 20 to 40 replayable tasks mined from the owner's own Claude Code sessions. There is no routing between Claude and the local model.

Mining needs more than ADR 0001's session telemetry, which is token usage per model response. To pick eval tasks and to compare runs later, we also need what the agent did and how it ended:

- the order of tool calls,
- shell exit codes,
- how many files were read and modified,
- what kind of task the session was,
- how it ended.

Three constraints are fixed:

- **Only metadata goes to R2.** Prompts, code, tool output and full transcripts stay on the laptop. The bucket is readable by the CI and Modal secrets (ADR 0001).
- **Claude's outputs are never training data.** Nothing in this landing zone is a training example. It holds no text to train on.
- **The local session files are pruned.** At `cleanupPeriodDays: 365` the oldest session (2026-04-16) is gone in April 2027. A field not extracted by then is lost.

Nothing has been synced yet. `make sync-sessions` is not built (#6), the contract doc is not written (#4), and the landing zone is empty. Widening v1 now costs no migration and no version bump.

### What the local files hold (structure-only inspection, 2026-11-29)

This covers 40 session files and 6 subagent files, from Claude Code 2.1.111 to 2.1.332. Only keys, types and counts were read.

- **Tool calls** are `tool_use` blocks on `assistant` lines. **Tool results** are `tool_result` blocks on `user` lines, linked by tool-use ID. Every result matched a call.
- **Exit codes** have no field of their own.
  - A shell result (Bash, PowerShell) that is not an error means the command exited 0.
  - An error result whose text starts `Exit code N` carries N (23 of 30 shell errors).
  - The other errors are denials, interruptions and timeouts, and carry no code.
  - Backgrounded commands report `backgroundTaskId` and no final code.
- **Files** are named by `file_path` inputs to Read, Edit and Write (and `notebook_path` for NotebookEdit). Shell commands can change files too (`bashEditDiff` on 34 results). Those changes can't be counted without parsing the command.
- **Subagents** write to `<sessionId>/subagents/agent-<id>.jsonl`, next to the parent's `<sessionId>.jsonl`.
  - Their lines carry the parent's `sessionId`, `isSidechain: true` and an `agentId`.
  - Each has a `.meta.json` with an `agentType`.
  - Main-session lines have `isSidechain: false`.
  - This confirms the subagent marker left open in #4.
- **Task type and outcome are not in the files.** A `pr-link` line exists when a PR was opened, but it can't tell success from rework.
- **MCP tool names** contain the connector's server name, for example `mcp__<server>__<tool>`.

## Decision

1. **One landing object per session, grouping the main file and its subagent files.**
   - Each changed sync writes a new version, `session-telemetry/year=YYYY/month=MM/<sessionId>/<syncedAtUtc>.jsonl`. No version is overwritten, so pruned local files or a faulty sync can't damage what is saved. A version that would lack a response the newest one holds is not written, so readers need only the newest.
   - Year and month come from the session's earliest response timestamp across the group, and later versions stay under that month.
   - Grouping by session ID matters: keyed per file, a subagent's object would overwrite its parent's.
2. **Each line has a `kind`:**
   - one `session` line, first;
   - one `response` line per message ID (ADR 0001 decision 6);
   - one `model_call` line per metered model call in a response, from `usage.iterations`. Top-level usage omits advisor calls, so token totals come from these lines;
   - one `tool_call` line per tool use.
   A reader that knows only `response` lines can filter on `kind`.
3. **`response` lines** keep ADR 0001's fields and add `agent_id` (null in the main session). They also add the price-relevant usage split #4 found: 5-minute and 1-hour cache writes, `service_tier` and `speed`. These are metadata, cheap to keep, and unrecoverable after pruning.
4. **`tool_call` lines** carry the session ID, message ID, `agent_id`, `seq`, timestamp, tool name, `is_error` and `exit_code`.
   - `seq` numbers the calls of one agent (the main session, or one subagent) from 0. They are numbered in file order, then content-block order. File order is append order, which is the order calls were made. Timestamps within a file are not monotonic (#4).
   - **Tool names are an allowlist.** Claude Code's built-in tool names pass through. Any `mcp__…` name becomes `mcp`, and anything else becomes `other`. Connector and server names never leave the laptop.
   - **Exit code rule** for Bash and PowerShell, in this order:
     1. `null` if the result was interrupted, backgrounded or timed out;
     2. `0` if the result is not an error;
     3. N if the error text starts `Exit code N`;
     4. otherwise `null`.
     Other tools always have `null`. A call with no result has `is_error: null`.
5. **The `session` line** carries:
   - session ID, start and end time, project, Claude Code version;
   - response and tool-call counts;
   - **files-touched counts:** `files_read` is the distinct paths given to Read, and `files_modified` is the distinct paths given to Edit, MultiEdit, Write or NotebookEdit whose result was not an error. Paths are compared after normalising separators and, on Windows, case. Only counts leave the laptop: no paths, no path hashes. Shell edits are not counted.
   - `task_type` and `outcome`.
6. **Task type and outcome are labels, not inferred.**
   - They come from a local labels file the owner writes, keyed by session ID. The default is `~/.claude/session-labels.json`, overridable by argument, and it is never in a repo.
   - Both fields are closed enums. An unlabelled session uploads `null`.
   - An unknown value fails the sync. It is never uploaded as free text.
   - **`outcome`** uses Gantry's run outcomes (gantry design note 04), read for an interactive session:
     - `success`: the goal was met and the result kept;
     - `flawed`: it finished, but the result was wrong, reverted or needed rework;
     - `blocked`: it couldn't finish, because of environment, access or infrastructure;
     - `manual`: the owner took over or did it by hand.
     The same scale later scores local-runner runs on the eval set.
   - **`task_type`** is one of `feature`, `bugfix`, `refactor`, `test`, `docs`, `config`, `research`, `review`, `ops`.
   - Adding an enum value is a v1 change.
7. **The field allowlist is the whole contract.** The extraction writes only fields named in `docs/session-telemetry.md`. These never leave the laptop:
   - prompts, assistant text, thinking;
   - tool inputs (commands, paths, file content) and tool output;
   - full paths and account, organisation or email identifiers;
   - session titles, PR links, MCP server names.

## Alternatives considered

- **Infer outcome and task type with a heuristic** (a PR link means success, the first prompt's verbs give the task type). Rejected for v1. The eval set needs labels the owner trusts, and a wrong label is silent. A heuristic can suggest labels locally later, without changing the contract.
- **Send the first Bash token** (`git`, `npm`) **or a path hash with each tool call.** Both would help mining. Rejected: the first token can be a full path or a secret-bearing command, and a path hash invites a dictionary attack on known repo layouts. Mining that needs them reads the local files on the laptop.
- **Tool calls as a field on `response` lines.** It keeps one record kind. But a response can make several calls, and exit codes arrive on later lines. Separate lines keep the loader's columns flat.
- **One object per session file.** Simpler, but a subagent's object would collide with its parent's key.

## Consequences

- ADR 0001 decision 6 becomes "one row per Response", and the `session_telemetry` table gains three sibling tables: one row per session, per Model call and per tool call (#7). Cost is derived at query time from the Model call rows.
- The landing zone grows with every sync of a changed session.
- A session resumed after some of its local files were pruned is no longer synced. Keeping a local copy of the session files covers that.
- A session's outcome and task type are only as good as the labelling. Unlabelled sessions are still useful for tool order and exit codes, and can be labelled later by re-running the sync, which writes a new version.
- The tool allowlist must be updated when Claude Code adds a tool, or that tool shows up as `other`. Old objects keep `other`.
- `files_modified` undercounts sessions that edit through the shell.
- The session telemetry contract is owned here and is not the factory's telemetry contract. Gantry's `docs/telemetry.md` is unchanged. When the local runner's eval runs write task telemetry (Phase 3), any new fields, such as `outcome` from gantry #19, are a change to that contract, made in gantry.
- Claude Code's session file format is not a published contract. The extraction skips what it doesn't recognise, and `claude_code_version` is on every `session` and `response` line, so a format change can be found later.
