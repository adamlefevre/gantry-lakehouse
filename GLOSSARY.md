# Gantry Lakehouse

A serverless lake on object storage that holds a public demo dataset and the private analytics data its owner collects. Terms owned by the factory (Task, Run, Verification) are defined in the gantry repo's `GLOSSARY.md`.

This file is vocabulary only. How rows are built, deduplicated and counted is in [ADR 0001](docs/adr/0001-plain-parquet-tables-rebuilt-from-landing-zones.md), [ADR 0002](docs/adr/0002-session-telemetry-widened-for-harness-evals.md) and the [session telemetry contract](docs/session-telemetry.md); the task telemetry contract is `docs/telemetry.md` in the gantry repo.

## Language

**Landing zone**:
A prefix where one source writes its raw objects. The source owns it; the lakehouse only reads it, and it is always enough to rebuild the table made from it.
_Avoid_: Raw layer, bronze, staging, inbox

**Task telemetry**:
The record the factory writes when a Task finishes: one per Task, with the latest Run replacing earlier ones.
_Table_: `lake/task_telemetry.parquet`, key `task_id`
_Avoid_: Telemetry (unqualified), factory logs

**Session telemetry**:
Usage metadata from the owner's own Claude Code sessions: models, token counts and timing, never prompts, code or tool output. Its tables are under `lake/session_telemetry/`, one each for Session, Response, Model call and Tool call.
_Avoid_: Telemetry (unqualified), transcripts, chat history

**Session**:
One Claude Code session together with its subagents, identified by its session ID. Subagents carry their parent's session ID, so they belong to its Session rather than being Sessions of their own ([ADR 0002](docs/adr/0002-session-telemetry-widened-for-harness-evals.md), decision 1).
_Table_: `lake/session_telemetry/sessions.parquet`, key `session_id`
_Avoid_: Conversation, chat, transcript, Run

**Response**:
One reply in a Claude Code session, identified by its message ID. It is made of one or more Model calls.
_Table_: `lake/session_telemetry/responses.parquet`, key `message_id`
_Avoid_: Model response, message, turn

**Model call**:
One separately metered use of a model within a Response, with its own model and token counts. An advisor consultation is a Model call.
_Table_: `lake/session_telemetry/model_calls.parquet`, key `message_id` + `call_index`
_Avoid_: Iteration, request

**Tool call**:
One tool use by the main session or a subagent. Its `seq` orders it among the Tool calls of the same agent (the main session, or one subagent).
_Table_: `lake/session_telemetry/tool_calls.parquet`, key `session_id` + `agent_id` + `seq` (`agent_id` is null in the main session)
_Avoid_: Action, step, function call, tool result

## Relationships

- A **Session** has many **Responses** and many **Tool calls**, joined on `session_id`.
- A **Response** has one or more **Model calls** and makes zero or more **Tool calls**, joined on `message_id`.
- Nothing joins **Task telemetry** to **Session telemetry**: they come from different sources and share no key.
