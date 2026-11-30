"""Session telemetry extraction from synthetic Claude Code session files (ADR 0002).

Each test writes fake session files to a temporary projects directory, runs the extraction
into a temporary output directory, and asserts on the landing objects. No real session content
is used. Sentinel strings mark every value that must never leave the laptop.
"""
import json
from pathlib import Path

import pytest

from pipelines.session_extract import LabelError, extract_sessions, load_labels

SENTINELS = {
    "prompt": "SENTINEL_PROMPT_7f3a",
    "assistant_text": "SENTINEL_ASSISTANT_TEXT_91c2",
    "thinking": "SENTINEL_THINKING_44d0",
    "command": "SENTINEL_COMMAND_0b8e",
    "stdout": "SENTINEL_STDOUT_c61f",
    "stderr": "SENTINEL_STDERR_2a7d",
    "file_path": "SENTINEL_FILE_PATH_e5b9",
    "write_content": "SENTINEL_WRITE_CONTENT_83aa",
    "original_file": "SENTINEL_ORIGINAL_FILE_5d1c",
    "cwd_parent": "SENTINEL_CWD_PARENT_6e02",
    "title": "SENTINEL_TITLE_1f9b",
    "last_prompt": "SENTINEL_LAST_PROMPT_a3c7",
    "pr_link": "SENTINEL_PR_LINK_77e4",
    "mcp_server": "SENTINELMCPSERVER9d",
    "account": "SENTINEL_ACCOUNT_UUID_b2f6",
    "email": "sentinel.owner.c0d1@example.invalid",
}

SID = "11111111-2222-3333-4444-555555555555"
CWD = f"C:\\Users\\{SENTINELS['cwd_parent']}\\myproject"
VERSION = "2.1.332"


def _usage(inp=10, out=20, read=300, create=40, m5=0, h1=40):
    return {
        "input_tokens": inp, "output_tokens": out,
        "cache_read_input_tokens": read, "cache_creation_input_tokens": create,
        "cache_creation": {"ephemeral_5m_input_tokens": m5, "ephemeral_1h_input_tokens": h1},
        "service_tier": "standard", "speed": "standard",
        "iterations": [{"type": "message"}], "inference_geo": "SENTINEL_GEO_not_uploaded",
    }


def assistant(msg_id, ts, content, sid=SID, cwd=CWD, branch="main", sidechain=False,
              agent_id=None, usage=None):
    line = {
        "type": "assistant", "sessionId": sid, "timestamp": ts, "cwd": cwd,
        "gitBranch": branch, "version": VERSION, "isSidechain": sidechain,
        "uuid": "u-" + msg_id, "requestId": "req-" + msg_id,
        "message": {"id": msg_id, "role": "assistant", "model": "claude-opus-5-5",
                    "content": content, "usage": usage or _usage()},
    }
    if agent_id:
        line["agentId"] = agent_id
    return line


def tool_use(use_id, name, inp):
    return {"type": "tool_use", "id": use_id, "name": name, "input": inp}


def result(use_id, text, is_error=False, tur=None, sid=SID, sidechain=False):
    line = {"type": "user", "sessionId": sid, "isSidechain": sidechain, "timestamp": None,
            "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": use_id, "content": text, "is_error": is_error}]}}
    if tur is not None:
        line["toolUseResult"] = tur
    return line


def bash_tur(**extra):
    return {"stdout": SENTINELS["stdout"], "stderr": SENTINELS["stderr"],
            "interrupted": False, "isImage": False, "noOutputExpected": False, **extra}


def write_jsonl(path: Path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for line in lines:
            f.write(line if isinstance(line, str) else json.dumps(line))
            f.write("\n")


def main_session_lines():
    """A main session exercising every rule, with sentinels in every excluded field."""
    fp = f"C:\\Users\\{SENTINELS['cwd_parent']}\\myproject\\{SENTINELS['file_path']}.py"
    return [
        # First line has no timestamp; account identifiers live on non-response lines.
        {"type": "session-owner", "sessionId": SID, "accountUuid": SENTINELS["account"],
         "email": SENTINELS["email"]},
        {"type": "ai-title", "sessionId": SID, "title": SENTINELS["title"]},
        {"type": "last-prompt", "sessionId": SID, "prompt": SENTINELS["last_prompt"]},
        {"type": "pr-link", "sessionId": SID, "url": SENTINELS["pr_link"]},
        {"type": "user", "sessionId": SID, "timestamp": "2026-11-10T09:00:00.000Z", "cwd": CWD,
         "message": {"role": "user", "content": SENTINELS["prompt"]}},
        "this line is not JSON {",
        {"type": "some-future-line-type", "sessionId": SID, "payload": {"x": 1}},
        # One response written as three lines sharing a message ID.
        assistant("msg_A", "2026-11-10T09:00:05.000Z",
                  [{"type": "thinking", "thinking": SENTINELS["thinking"]}]),
        assistant("msg_A", "2026-11-10T09:00:06.000Z",
                  [{"type": "text", "text": SENTINELS["assistant_text"]}]),
        assistant("msg_A", "2026-11-10T09:00:07.000Z",
                  [tool_use("tu_read", "Read", {"file_path": fp})]),
        result("tu_read", "file body " + SENTINELS["write_content"],
               tur={"type": "text", "file": {"filePath": fp}}),
        # Same file, different separators and case: counts once.
        assistant("msg_B", "2026-11-10T09:01:00.000Z", [
            tool_use("tu_read2", "Read", {"file_path": fp.replace("\\", "/").upper()}),
            tool_use("tu_bash_ok", "Bash", {"command": SENTINELS["command"], "description": "x"}),
        ]),
        result("tu_read2", "again"),
        result("tu_bash_ok", SENTINELS["stdout"], tur=bash_tur()),
        assistant("msg_C", "2026-11-10T09:02:00.000Z", [
            tool_use("tu_bash_fail", "Bash", {"command": SENTINELS["command"]})]),
        result("tu_bash_fail", f"Exit code 2\n{SENTINELS['stderr']}", is_error=True, tur=bash_tur()),
        assistant("msg_D", "2026-11-10T09:03:00.000Z", [
            tool_use("tu_bash_denied", "Bash", {"command": SENTINELS["command"]})]),
        result("tu_bash_denied", "The user doesn't want to proceed with this tool use.",
               is_error=True, tur="Error: denied"),
        assistant("msg_E", "2026-11-10T09:04:00.000Z", [
            tool_use("tu_bash_bg", "Bash", {"command": SENTINELS["command"]})]),
        result("tu_bash_bg", "Command running in background",
               tur=bash_tur(backgroundTaskId="bg1", timedOutAfterMs=120000)),
        assistant("msg_F", "2026-11-10T09:05:00.000Z", [
            tool_use("tu_ps", "PowerShell", {"command": SENTINELS["command"]})]),
        result("tu_ps", "Exit code 1", is_error=True),
        assistant("msg_G", "2026-11-10T09:06:00.000Z", [
            tool_use("tu_write", "Write", {"file_path": fp, "content": SENTINELS["write_content"]}),
            tool_use("tu_edit_fail", "Edit", {"file_path": "/tmp/other.py", "old_string": "a",
                                              "new_string": "b", "replace_all": False}),
            tool_use("tu_mcp", f"mcp__{SENTINELS['mcp_server']}__send", {"to": SENTINELS["email"]}),
            tool_use("tu_custom", "SomeNewTool", {"q": SENTINELS["prompt"]}),
        ]),
        result("tu_write", "ok", tur={"type": "update", "filePath": fp,
                                      "content": SENTINELS["write_content"],
                                      "originalFile": SENTINELS["original_file"]}),
        result("tu_edit_fail", "String not found", is_error=True),
        result("tu_mcp", "mcp error", is_error=True),
        # tu_custom has no result.
        # Last response: on a different branch and directory, later timestamp.
        assistant("msg_H", "2026-11-10T09:30:00.000Z", [{"type": "text", "text": "done"}],
                  branch="feature/x", cwd="/home/someone/otherproject"),
        # An assistant line with no usage is not a response.
        {"type": "assistant", "sessionId": SID, "timestamp": "2026-11-10T09:31:00.000Z",
         "message": {"id": "msg_nousage", "content": []}},
    ]


def subagent_lines(agent_id="a1b2c3"):
    return [
        assistant("msg_S1", "2026-11-10T09:10:00.000Z",
                  [tool_use("tu_s_grep", "Grep", {"pattern": SENTINELS["prompt"]})],
                  sidechain=True, agent_id=agent_id),
        result("tu_s_grep", "matches", sidechain=True),
        assistant("msg_S2", "2026-11-10T09:11:00.000Z",
                  [tool_use("tu_s_bash", "Bash", {"command": SENTINELS["command"]})],
                  sidechain=True, agent_id=agent_id),
        result("tu_s_bash", "fine", tur=bash_tur(), sidechain=True),
    ]


@pytest.fixture
def projects(tmp_path):
    root = tmp_path / "projects"
    proj = root / "C--Users-someone-myproject"
    write_jsonl(proj / f"{SID}.jsonl", main_session_lines())
    write_jsonl(proj / SID / "subagents" / "agent-a1b2c3.jsonl", subagent_lines())
    (proj / SID / "subagents" / "agent-a1b2c3.meta.json").write_text(
        json.dumps({"agentType": "Explore", "description": SENTINELS["prompt"]}), encoding="utf-8")
    return root


def run(projects, tmp_path, labels=None):
    out = tmp_path / "out"
    keys = extract_sessions(projects, out, labels)
    return out, keys


def read_object(out, key):
    return [json.loads(l) for l in (out / key).read_text(encoding="utf-8").splitlines()]


def by_kind(lines, kind):
    return [l for l in lines if l["kind"] == kind]


SESSION_FIELDS = {"kind", "contract_version", "session_id", "started_at", "ended_at", "project",
                  "claude_code_version", "response_count", "tool_call_count", "files_read",
                  "files_modified", "task_type", "outcome"}
RESPONSE_FIELDS = {"kind", "session_id", "message_id", "agent_id", "is_subagent", "timestamp",
                   "model", "input_tokens", "output_tokens", "cache_read_tokens",
                   "cache_creation_tokens", "cache_creation_5m_tokens", "cache_creation_1h_tokens",
                   "service_tier", "speed", "project", "git_branch", "claude_code_version"}
MODEL_CALL_FIELDS = {"kind", "session_id", "message_id", "agent_id", "call_index", "type", "model",
                     "input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_tokens",
                     "cache_creation_5m_tokens", "cache_creation_1h_tokens"}
TOOL_CALL_FIELDS = {"kind", "session_id", "message_id", "agent_id", "seq", "timestamp", "tool",
                    "is_error", "exit_code"}


def test_one_object_per_session_grouping_subagent_files(projects, tmp_path):
    out, keys = run(projects, tmp_path)
    assert keys == [f"year=2026/month=11/{SID}.jsonl"]
    assert [p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()] == keys
    lines = read_object(out, keys[0])
    assert lines[0]["kind"] == "session"
    assert len(by_kind(lines, "session")) == 1
    assert {r["message_id"] for r in by_kind(lines, "response")} == {
        "msg_A", "msg_B", "msg_C", "msg_D", "msg_E", "msg_F", "msg_G", "msg_H", "msg_S1", "msg_S2"}


def test_lines_carry_exactly_the_contract_fields(projects, tmp_path):
    out, keys = run(projects, tmp_path)
    expected = {"session": SESSION_FIELDS, "response": RESPONSE_FIELDS,
                "model_call": MODEL_CALL_FIELDS, "tool_call": TOOL_CALL_FIELDS}
    for line in read_object(out, keys[0]):
        assert set(line) == expected[line["kind"]], line["kind"]


def test_repeated_message_id_yields_one_response_with_last_line(projects, tmp_path):
    out, keys = run(projects, tmp_path)
    responses = [r for r in by_kind(read_object(out, keys[0]), "response") if r["message_id"] == "msg_A"]
    assert len(responses) == 1
    r = responses[0]
    assert r["timestamp"] == "2026-11-10T09:00:07.000Z"
    assert (r["input_tokens"], r["output_tokens"], r["cache_read_tokens"], r["cache_creation_tokens"],
            r["cache_creation_5m_tokens"], r["cache_creation_1h_tokens"]) == (10, 20, 300, 40, 0, 40)
    assert (r["model"], r["service_tier"], r["speed"]) == ("claude-opus-5-5", "standard", "standard")
    assert (r["project"], r["git_branch"], r["claude_code_version"]) == ("myproject", "main", VERSION)


def test_response_without_counted_iterations_has_one_call_from_top_level_usage(projects, tmp_path):
    out, keys = run(projects, tmp_path)
    calls = [c for c in by_kind(read_object(out, keys[0]), "model_call") if c["message_id"] == "msg_A"]
    assert [(c["call_index"], c["type"], c["model"], c["input_tokens"], c["output_tokens"],
             c["cache_creation_1h_tokens"]) for c in calls] == [
        (0, "message", "claude-opus-5-5", 10, 20, 40)]


def _iteration(kind, inp, out, read, m5, h1, **extra):
    return {"type": kind, "input_tokens": inp, "output_tokens": out,
            "cache_read_input_tokens": read, "cache_creation_input_tokens": m5 + h1,
            "cache_creation": {"ephemeral_5m_input_tokens": m5, "ephemeral_1h_input_tokens": h1},
            **extra}


def test_advisor_call_and_each_cache_split_come_from_iterations(tmp_path):
    # Top-level usage sums the message iterations, omits the advisor, and its cache split
    # covers only the first iteration.
    usage = _usage(inp=4, out=500, read=900, create=90, m5=0, h1=70)
    usage["iterations"] = [
        _iteration("message", 2, 400, 400, 0, 70),
        _iteration("advisor_message", 8000, 300, 0, 0, 0, model="claude-fable-5-2",
                   extra_text=SENTINELS["prompt"]),
        _iteration("message", 2, 100, 500, 20, 0),
    ]
    root = tmp_path / "projects"
    write_jsonl(root / "p" / f"{SID}.jsonl", [
        assistant("msg_adv", "2026-11-10T09:00:00.000Z", [], usage=usage)])
    out, keys = run(root, tmp_path)
    calls = by_kind(read_object(out, keys[0]), "model_call")
    assert [(c["call_index"], c["type"], c["model"], c["input_tokens"], c["output_tokens"],
             c["cache_creation_5m_tokens"], c["cache_creation_1h_tokens"]) for c in calls] == [
        (0, "message", "claude-opus-5-5", 2, 400, 0, 70),
        (1, "advisor_message", "claude-fable-5-2", 8000, 300, 0, 0),
        (2, "message", "claude-opus-5-5", 2, 100, 20, 0),
    ]
    assert SENTINELS["prompt"].encode() not in (out / keys[0]).read_bytes()


def test_session_line_summarises_the_session(projects, tmp_path):
    out, keys = run(projects, tmp_path)
    s = read_object(out, keys[0])[0]
    assert s["contract_version"] == 1
    assert s["session_id"] == SID
    assert s["started_at"] == "2026-11-10T09:00:07.000Z"
    assert s["ended_at"] == "2026-11-10T09:30:00.000Z"
    assert s["project"] == "myproject"
    assert s["claude_code_version"] == VERSION
    assert s["response_count"] == 10
    assert s["tool_call_count"] == 13
    # One distinct path read (two spellings), one modified (the failed Edit doesn't count).
    assert (s["files_read"], s["files_modified"]) == (1, 1)
    assert (s["task_type"], s["outcome"]) == (None, None)


def test_project_and_branch_are_per_response(projects, tmp_path):
    out, keys = run(projects, tmp_path)
    last = [r for r in by_kind(read_object(out, keys[0]), "response") if r["message_id"] == "msg_H"][0]
    assert (last["project"], last["git_branch"]) == ("otherproject", "feature/x")


def test_tool_calls_in_order_with_exit_codes(projects, tmp_path):
    out, keys = run(projects, tmp_path)
    calls = [c for c in by_kind(read_object(out, keys[0]), "tool_call") if c["agent_id"] is None]
    assert [(c["seq"], c["tool"], c["is_error"], c["exit_code"]) for c in calls] == [
        (0, "Read", False, None),
        (1, "Read", False, None),
        (2, "Bash", False, 0),
        (3, "Bash", True, 2),
        (4, "Bash", True, None),     # denied
        (5, "Bash", False, None),    # backgrounded
        (6, "PowerShell", True, 1),
        (7, "Write", False, None),
        (8, "Edit", True, None),
        (9, "mcp", True, None),
        (10, "other", None, None),   # unknown tool, no result
    ]
    assert calls[3]["message_id"] == "msg_C"
    assert calls[3]["timestamp"] == "2026-11-10T09:02:00.000Z"


def test_subagent_responses_and_calls_carry_agent_id(projects, tmp_path):
    out, keys = run(projects, tmp_path)
    lines = read_object(out, keys[0])
    for r in by_kind(lines, "response"):
        sub = r["message_id"].startswith("msg_S")
        assert r["is_subagent"] is sub
        assert r["agent_id"] == ("a1b2c3" if sub else None)
    sub_calls = [c for c in by_kind(lines, "tool_call") if c["agent_id"] == "a1b2c3"]
    assert [(c["seq"], c["tool"], c["exit_code"]) for c in sub_calls] == [(0, "Grep", None), (1, "Bash", 0)]


def test_no_sentinel_reaches_the_output(projects, tmp_path):
    out, keys = run(projects, tmp_path, labels={SID: {"task_type": "bugfix", "outcome": "success"}})
    blob = b"".join(p.read_bytes() for p in out.rglob("*") if p.is_file())
    for name, sentinel in SENTINELS.items():
        assert sentinel.encode() not in blob, name
        assert sentinel.lower().encode() not in blob.lower(), name
    assert b"SENTINEL" not in blob.upper()


def test_resumed_session_keeps_the_key_of_its_earliest_response(tmp_path):
    root = tmp_path / "projects"
    lines = [
        # A resumed session: later-month lines first, as appended after a resume of an old file.
        assistant("msg_dec", "2026-12-02T10:00:00.000Z", [{"type": "text", "text": "x"}]),
        assistant("msg_nov", "2026-11-30T23:59:59.000Z", [{"type": "text", "text": "x"}]),
    ]
    write_jsonl(root / "p" / f"{SID}.jsonl", lines)
    out, keys = run(root, tmp_path)
    assert keys == [f"year=2026/month=11/{SID}.jsonl"]
    s = read_object(out, keys[0])[0]
    assert (s["started_at"], s["ended_at"]) == ("2026-11-30T23:59:59.000Z", "2026-12-02T10:00:00.000Z")


def test_two_files_with_one_session_id_keep_distinct_seq(tmp_path):
    root = tmp_path / "projects"
    write_jsonl(root / "a" / f"{SID}.jsonl", [
        assistant("msg_1", "2026-11-10T09:00:00.000Z", [tool_use("tu_1", "Read", {"file_path": "x"})])])
    write_jsonl(root / "b" / f"{SID}.jsonl", [
        assistant("msg_2", "2026-11-10T10:00:00.000Z", [tool_use("tu_2", "Glob", {"pattern": "*"})])])
    out, keys = run(root, tmp_path)
    assert keys == [f"year=2026/month=11/{SID}.jsonl"]
    calls = by_kind(read_object(out, keys[0]), "tool_call")
    assert [(c["seq"], c["tool"]) for c in calls] == [(0, "Read"), (1, "Glob")]


def test_session_without_responses_produces_no_object(tmp_path):
    root = tmp_path / "projects"
    write_jsonl(root / "p" / f"{SID}.jsonl", [
        {"type": "user", "sessionId": SID, "timestamp": "2026-11-10T09:00:00.000Z",
         "message": {"role": "user", "content": SENTINELS["prompt"]}},
        "not json",
    ])
    write_jsonl(root / "p" / "empty.jsonl", [])
    out, keys = run(root, tmp_path)
    assert keys == []
    assert not out.exists() or not any(out.rglob("*.jsonl"))


def test_labels_are_carried_on_the_session_line(projects, tmp_path):
    labels_file = tmp_path / "labels.json"
    labels_file.write_text(json.dumps({
        SID: {"task_type": "feature", "outcome": "flawed", "note": SENTINELS["prompt"]},
        "some-other-session": {"outcome": "blocked"},
    }), encoding="utf-8")
    out, keys = run(projects, tmp_path, labels=load_labels(labels_file))
    s = read_object(out, keys[0])[0]
    assert (s["task_type"], s["outcome"]) == ("feature", "flawed")
    assert SENTINELS["prompt"].encode() not in (out / keys[0]).read_bytes()


def test_missing_labels_file_means_no_labels(tmp_path):
    assert load_labels(tmp_path / "absent.json") == {}
    assert load_labels(None) == {}


@pytest.mark.parametrize("content", [
    {SID: {"outcome": "great"}},
    {SID: {"task_type": "chores"}},
    {SID: {"outcme": "success"}},
    {SID: "success"},
    ["not", "an", "object"],
    "{not json",
])
def test_bad_labels_fail_before_anything_is_written(tmp_path, content):
    labels_file = tmp_path / "labels.json"
    labels_file.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    with pytest.raises(LabelError):
        load_labels(labels_file)


def test_rerun_overwrites_with_identical_bytes(projects, tmp_path):
    out, keys = run(projects, tmp_path)
    first = (out / keys[0]).read_bytes()
    keys2 = extract_sessions(projects, out)
    assert keys2 == keys
    assert (out / keys[0]).read_bytes() == first
