"""Extract session telemetry from local Claude Code session files (ADR 0001, ADR 0002).

`extract_sessions(source, output, labels)` turns a Claude Code projects directory into one
landing object per session under `output`, at `year=YYYY/month=MM/<sessionId>.jsonl`. It reads
local files and writes local files only: no network, no environment variables. The upload is
`pipelines/sync_sessions.py`.

The contract is `docs/session-telemetry.md`. Every output field is named there; this module
writes nothing else. Prompts, assistant text, thinking, tool inputs and output, paths, titles,
PR links, MCP server names and account identifiers are read only to the extent needed to
compute the allowlisted fields, and never written.
"""
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

CONTRACT_VERSION = 1

TASK_TYPES = ("feature", "bugfix", "refactor", "test", "docs", "config", "research", "review", "ops")
OUTCOMES = ("success", "flawed", "blocked", "manual")
LABEL_FIELDS = {"task_type": TASK_TYPES, "outcome": OUTCOMES}
# Keys a labels entry may carry that are never uploaded.
LOCAL_ONLY_LABEL_KEYS = {"note"}

# Claude Code's built-in tool names pass through as-is. `mcp__...` becomes `mcp`, so connector
# and server names never leave the laptop; anything else becomes `other`.
BUILTIN_TOOLS = frozenset({
    "Agent", "AskUserQuestion", "Bash", "BashOutput", "Edit", "EnterPlanMode", "EnterWorktree",
    "ExitPlanMode", "ExitWorktree", "Glob", "Grep", "KillBash", "KillShell",
    "ListMcpResourcesTool", "Monitor", "MultiEdit", "NotebookEdit", "NotebookRead",
    "PowerShell", "Read", "ReadMcpResourceTool", "ReadNotifications", "SendMessage", "Skill",
    "SlashCommand", "SubagentHandback", "Task", "TaskOutput", "TaskStop", "TodoWrite",
    "ToolSearch", "WebFetch", "WebSearch", "Write",
})
SHELL_TOOLS = frozenset({"Bash", "PowerShell"})
READ_TOOLS = {"Read": "file_path"}
MODIFY_TOOLS = {"Edit": "file_path", "MultiEdit": "file_path", "Write": "file_path",
                "NotebookEdit": "notebook_path"}

EXIT_CODE_RE = re.compile(r"\s*Exit code (-?\d+)")
WINDOWS_PATH_RE = re.compile(r"^[A-Za-z]:/")


class LabelError(ValueError):
    """The labels file is malformed or holds a value outside the contract's enums."""


def load_labels(path: Optional[Path]) -> Dict[str, Dict[str, Optional[str]]]:
    """Read and validate the owner's labels file. A missing file means no labels.

    The file is a JSON object keyed by session ID. Each value is an object with optional
    `task_type` and `outcome` (closed enums) and an optional local-only `note`. Anything else
    raises `LabelError`, so a typo is never uploaded or silently dropped.
    """
    if path is None or not Path(path).exists():
        return {}
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise LabelError(f"labels file is not valid JSON: {e}") from None
    if not isinstance(raw, dict):
        raise LabelError("labels file must be a JSON object keyed by session ID")
    labels: Dict[str, Dict[str, Optional[str]]] = {}
    for session_id, entry in raw.items():
        if not isinstance(entry, dict):
            raise LabelError(f"session {session_id}: label must be an object")
        unknown = set(entry) - set(LABEL_FIELDS) - LOCAL_ONLY_LABEL_KEYS
        if unknown:
            raise LabelError(f"session {session_id}: unknown label keys {sorted(unknown)}")
        clean: Dict[str, Optional[str]] = {}
        for field, allowed in LABEL_FIELDS.items():
            value = entry.get(field)
            if value is not None and value not in allowed:
                raise LabelError(
                    f"session {session_id}: {field} must be one of {list(allowed)}, got {value!r}")
            clean[field] = value
        labels[session_id] = clean
    return labels


def _parse_ts(value: Any) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(timezone.utc)


def _fmt_ts(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _int(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _str(value: Any) -> Optional[str]:
    return value if isinstance(value, str) else None


def _project(cwd: Any) -> Optional[str]:
    if not isinstance(cwd, str):
        return None
    last = re.split(r"[\\/]", cwd.rstrip("\\/"))[-1]
    return last or None


def _tool_name(name: Any) -> str:
    if isinstance(name, str) and name in BUILTIN_TOOLS:
        return name
    if isinstance(name, str) and name.startswith("mcp__"):
        return "mcp"
    return "other"


def _norm_path(path: Any) -> Optional[str]:
    if not isinstance(path, str) or not path:
        return None
    p = re.sub(r"/+", "/", path.replace("\\", "/"))
    return p.lower() if WINDOWS_PATH_RE.match(p) else p


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(b.get("text", "") for b in content
                       if isinstance(b, dict) and isinstance(b.get("text"), str))
    return ""


def _lines(path: Path) -> Iterator[dict]:
    with path.open(encoding="utf-8", errors="replace") as f:
        for raw in f:
            try:
                obj = json.loads(raw)
            except ValueError:
                continue
            if isinstance(obj, dict):
                yield obj


def _exit_code(tool: str, result: Optional[dict]) -> Optional[int]:
    if tool not in SHELL_TOOLS or result is None:
        return None
    tur = result["tool_use_result"]
    if isinstance(tur, dict) and (tur.get("interrupted") is True or tur.get("backgroundTaskId")
                                  or tur.get("timedOutAfterMs")):
        return None
    if not result["is_error"]:
        return 0
    m = EXIT_CODE_RE.match(result["text"])
    return int(m.group(1)) if m else None


class _FileScan:
    """What one session file (main or subagent) contributes to its session."""

    def __init__(self, path: Path):
        self.path = path
        self.is_subagent = path.parent.name == "subagents"
        self.session_id: Optional[str] = None
        self.agent_id: Optional[str] = None
        self.responses: Dict[str, dict] = {}       # message ID -> response line (last wins)
        self.calls: List[dict] = []                # tool_use blocks in file order
        self.results: Dict[str, dict] = {}         # tool_use ID -> result facts
        self._scan()

    def _scan(self) -> None:
        seen_calls = set()
        for line in _lines(self.path):
            kind = line.get("type")
            message = line.get("message") if isinstance(line.get("message"), dict) else {}
            content = message.get("content") if isinstance(message.get("content"), list) else []
            if kind == "assistant":
                self._take_response(line, message)
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        use_id = block.get("id")
                        if not isinstance(use_id, str) or use_id in seen_calls:
                            continue
                        seen_calls.add(use_id)
                        self.calls.append({
                            "use_id": use_id,
                            "message_id": _str(message.get("id")),
                            "timestamp": _parse_ts(line.get("timestamp")),
                            "raw_name": block.get("name"),
                            "input": block.get("input") if isinstance(block.get("input"), dict) else {},
                        })
            elif kind == "user":
                results = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"]
                # toolUseResult belongs to the line; trust it only when the line has one result.
                tur = line.get("toolUseResult") if len(results) == 1 else None
                for block in results:
                    use_id = block.get("tool_use_id")
                    if isinstance(use_id, str):
                        self.results[use_id] = {
                            "is_error": block.get("is_error") is True,
                            "text": _result_text(block.get("content")),
                            "tool_use_result": tur,
                        }

    def _take_response(self, line: dict, message: dict) -> None:
        message_id = message.get("id")
        usage = message.get("usage")
        if not isinstance(message_id, str) or not isinstance(usage, dict):
            return
        if self.session_id is None:
            self.session_id = _str(line.get("sessionId"))
        if self.is_subagent and self.agent_id is None:
            self.agent_id = _str(line.get("agentId")) or self.path.stem.removeprefix("agent-")
        # Repeated lines for one message ID carry identical usage (#4), so the last line wins.
        self.responses[message_id] = {
            "message_id": message_id,
            "timestamp": _parse_ts(line.get("timestamp")),
            "model": _str(message.get("model")),
            **_token_counts(usage),
            "calls": _model_calls(usage, _str(message.get("model"))),
            "service_tier": _str(usage.get("service_tier")),
            "speed": _str(usage.get("speed")),
            "project": _project(line.get("cwd")),
            "git_branch": _str(line.get("gitBranch")),
            "claude_code_version": _str(line.get("version")),
        }


def _token_counts(usage: dict) -> Dict[str, Optional[int]]:
    cache = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), dict) else {}
    return {
        "input_tokens": _int(usage.get("input_tokens")),
        "output_tokens": _int(usage.get("output_tokens")),
        "cache_read_tokens": _int(usage.get("cache_read_input_tokens")),
        "cache_creation_tokens": _int(usage.get("cache_creation_input_tokens")),
        "cache_creation_5m_tokens": _int(cache.get("ephemeral_5m_input_tokens")),
        "cache_creation_1h_tokens": _int(cache.get("ephemeral_1h_input_tokens")),
    }


def _model_calls(usage: dict, response_model: Optional[str]) -> List[dict]:
    """The metered model calls behind one response, from `usage.iterations`.

    Top-level usage leaves out advisor calls, so the iterations are the full record. If no
    iteration carries token counts, the top-level block is the one call.
    """
    iterations = usage.get("iterations")
    counted = [i for i in iterations
               if isinstance(i, dict) and ("input_tokens" in i or "output_tokens" in i)
               ] if isinstance(iterations, list) else []
    return [{
        "call_index": index,
        "type": (_str(call.get("type")) if counted else None) or "message",
        "model": (_str(call.get("model")) if counted else None) or response_model,
        **_token_counts(call),
    } for index, call in enumerate(counted or [usage])]


def _build_session(session_id: str, scans: List[_FileScan],
                   label: Dict[str, Optional[str]]) -> Optional[Tuple[str, List[dict]]]:
    responses: List[dict] = []
    tool_calls: List[dict] = []
    files_read, files_modified = set(), set()
    # `seq` runs per agent across files (in path order), so two files that carry the same
    # session and agent never produce colliding sequence numbers.
    next_seq: Dict[Optional[str], int] = {}

    for scan in scans:
        agent_id = scan.agent_id if scan.is_subagent else None
        for r in scan.responses.values():
            responses.append({"agent_id": agent_id, **r})
        for call in scan.calls:
            seq = next_seq.get(agent_id, 0)
            next_seq[agent_id] = seq + 1
            tool = _tool_name(call["raw_name"])
            result = scan.results.get(call["use_id"])
            tool_calls.append({
                "kind": "tool_call",
                "session_id": session_id,
                "message_id": call["message_id"],
                "agent_id": agent_id,
                "seq": seq,
                "timestamp": _fmt_ts(call["timestamp"]),
                "tool": tool,
                "is_error": None if result is None else result["is_error"],
                "exit_code": _exit_code(tool, result),
            })
            if tool in READ_TOOLS:
                p = _norm_path(call["input"].get(READ_TOOLS[tool]))
                if p:
                    files_read.add(p)
            if tool in MODIFY_TOOLS and result is not None and not result["is_error"]:
                p = _norm_path(call["input"].get(MODIFY_TOOLS[tool]))
                if p:
                    files_modified.add(p)

    timed = [r for r in responses if r["timestamp"] is not None]
    if not timed:
        return None
    first = min(timed, key=lambda r: r["timestamp"])
    last = max(timed, key=lambda r: r["timestamp"])
    started = first["timestamp"]

    _epoch = datetime.min.replace(tzinfo=timezone.utc)
    responses.sort(key=lambda r: (r["timestamp"] or _epoch, r["message_id"]))
    tool_calls.sort(key=lambda c: (c["agent_id"] or "", c["seq"]))

    session_line = {
        "kind": "session",
        "contract_version": CONTRACT_VERSION,
        "session_id": session_id,
        "started_at": _fmt_ts(started),
        "ended_at": _fmt_ts(last["timestamp"]),
        "project": first["project"],
        "claude_code_version": last["claude_code_version"],
        "response_count": len(responses),
        "tool_call_count": len(tool_calls),
        "files_read": len(files_read),
        "files_modified": len(files_modified),
        "task_type": label.get("task_type"),
        "outcome": label.get("outcome"),
    }
    response_lines = [{
        "kind": "response",
        "session_id": session_id,
        "message_id": r["message_id"],
        "agent_id": r["agent_id"],
        "is_subagent": r["agent_id"] is not None,
        "timestamp": _fmt_ts(r["timestamp"]),
        "model": r["model"],
        "input_tokens": r["input_tokens"],
        "output_tokens": r["output_tokens"],
        "cache_read_tokens": r["cache_read_tokens"],
        "cache_creation_tokens": r["cache_creation_tokens"],
        "cache_creation_5m_tokens": r["cache_creation_5m_tokens"],
        "cache_creation_1h_tokens": r["cache_creation_1h_tokens"],
        "service_tier": r["service_tier"],
        "speed": r["speed"],
        "project": r["project"],
        "git_branch": r["git_branch"],
        "claude_code_version": r["claude_code_version"],
    } for r in responses]

    model_call_lines = [{
        "kind": "model_call",
        "session_id": session_id,
        "message_id": r["message_id"],
        "agent_id": r["agent_id"],
        **call,
    } for r in responses for call in r["calls"]]

    key = f"year={started.year:04d}/month={started.month:02d}/{session_id}.jsonl"
    return key, [session_line, *response_lines, *model_call_lines, *tool_calls]


SAFE_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def extract_sessions(source: Path, output: Path,
                     labels: Optional[Dict[str, Dict[str, Optional[str]]]] = None) -> List[str]:
    """Write one landing object per session found under `source` into `output`.

    Returns the keys written, relative to `output`. A session with no timestamped model
    responses produces no object. Session files are grouped by session ID, so a main file and
    its `subagents/` files become one object.
    """
    labels = labels or {}
    by_session: Dict[str, List[_FileScan]] = {}
    for path in sorted(Path(source).rglob("*.jsonl")):
        scan = _FileScan(path)
        if scan.session_id is None or not SAFE_SESSION_ID_RE.match(scan.session_id):
            continue
        by_session.setdefault(scan.session_id, []).append(scan)

    written: List[str] = []
    for session_id in sorted(by_session):
        built = _build_session(session_id, by_session[session_id], labels.get(session_id, {}))
        if built is None:
            continue
        key, lines = built
        target = Path(output) / key
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8", newline="\n") as f:
            for line in lines:
                f.write(json.dumps(line) + "\n")
        written.append(key)
    return written
