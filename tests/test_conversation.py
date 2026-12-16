"""Reading the recent conversation of a run from its recorded transcript."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from swfactory import conversation
from swfactory.output import EXIT_PRECONDITION, FactoryError


def write_jsonl(path: Path, lines: list[Any]) -> Path:
    with path.open("w", encoding="utf-8") as handle:
        for item in lines:
            handle.write((item if isinstance(item, str) else json.dumps(item)) + "\n")
    return path


def make_run(provider: str, path: Path | str | None, run_id: str = "CHG-1.1-lead-1") -> dict[str, Any]:
    return {"id": run_id, "provider": provider, "transcript_path": str(path) if path is not None else None}


def test_claude_sample_filters_noise_and_tool_output(tmp_path: Path) -> None:
    path = write_jsonl(tmp_path / "claude.jsonl", [
        {"type": "system", "timestamp": "2026-10-28T10:00:00Z", "subtype": "init"},
        {"type": "user", "timestamp": "2026-10-28T10:00:01Z", "isMeta": True,
         "message": {"role": "user", "content": "meta prompt"}},
        {"type": "user", "timestamp": "2026-10-28T10:00:02Z",
         "message": {"role": "user", "content": "<task-notification>done</task-notification>"}},
        {"type": "user", "timestamp": "2026-10-28T10:00:03Z",
         "message": {"role": "user", "content": "<local-command-caveat>ignored</local-command-caveat>"}},
        {"type": "user", "timestamp": "2026-10-28T10:00:04Z",
         "message": {"role": "user", "content": "<command-name>/clear</command-name>"}},
        {"type": "user", "timestamp": "2026-10-28T10:00:05Z",
         "message": {"role": "user", "content": "Fix the bug in app.py"}},
        {"type": "assistant", "timestamp": "2026-10-28T10:00:06Z",
         "message": {"role": "assistant", "model": "<synthetic>",
                     "content": [{"type": "text", "text": "synthetic noise"}]}},
        {"type": "assistant", "timestamp": "2026-10-28T10:00:07Z",
         "message": {"role": "assistant", "model": "claude-opus-4-6", "content": [
             {"type": "thinking", "thinking": "private chain of thought"},
             {"type": "text", "text": "Let me inspect the file."},
             {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "src/app.py"}},
             {"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "pytest -q\necho done"}},
         ]}},
        {"type": "user", "timestamp": "2026-10-28T10:00:08Z",
         "message": {"role": "user", "content": [
             {"type": "tool_result", "tool_use_id": "t1", "content": "SECRET TOOL OUTPUT SHOULD NEVER APPEAR"},
         ]}},
        {"type": "assistant", "timestamp": "2026-10-28T10:00:09Z",
         "message": {"role": "assistant", "model": "claude-opus-4-6",
                     "content": [{"type": "text", "text": "Fixed and tested."}]}},
    ])
    result = conversation.tail(make_run("claude", path))
    assert result["run"] == "CHG-1.1-lead-1"
    assert result["truncated"] is False
    assert result["entries"] == [
        {"who": "person", "text": "Fix the bug in app.py", "at": "2026-10-28T10:00:05Z"},
        {"who": "agent", "text": "Let me inspect the file.", "at": "2026-10-28T10:00:07Z"},
        {"who": "tool", "text": "Read: src/app.py", "at": "2026-10-28T10:00:07Z"},
        {"who": "tool", "text": "Bash: pytest -q echo done", "at": "2026-10-28T10:00:07Z"},
        {"who": "agent", "text": "Fixed and tested.", "at": "2026-10-28T10:00:09Z"},
    ]


def test_codex_sample_filters_noise_and_tool_output(tmp_path: Path) -> None:
    path = write_jsonl(tmp_path / "codex.jsonl", [
        {"type": "session_meta", "payload": {"id": "s1", "cwd": "/work"}},
        {"timestamp": "2026-10-28T10:00:00Z",
         "payload": {"type": "message", "role": "system", "content": [{"type": "input_text", "text": "sys"}]}},
        {"timestamp": "2026-10-28T10:00:01Z",
         "payload": {"type": "user_message", "message": "Run the test suite"}},
        {"timestamp": "2026-10-28T10:00:02Z",
         "payload": {"type": "reasoning", "summary": [{"text": "thinking"}]}},
        {"timestamp": "2026-10-28T10:00:03Z",
         "payload": {"type": "function_call", "name": "exec_command", "call_id": "c1",
                     "arguments": json.dumps({"cmd": "pytest tests/test_app.py"})}},
        {"timestamp": "2026-10-28T10:00:04Z",
         "payload": {"type": "function_call_output", "call_id": "c1", "output": "RAW TOOL OUTPUT"}},
        {"timestamp": "2026-10-28T10:00:05Z",
         "payload": {"type": "local_shell_call", "action": {"type": "exec", "command": ["git", "status"]}}},
        {"timestamp": "2026-10-28T10:00:06Z",
         "payload": {"type": "custom_tool_call", "name": "apply_patch", "input": "patch src/app.py"}},
        {"timestamp": "2026-10-28T10:00:07Z",
         "payload": {"type": "custom_tool_call_output", "call_id": "c2", "output": "PATCH OUTPUT"}},
        {"timestamp": "2026-10-28T10:00:08Z",
         "payload": {"type": "agent_message", "message": "All tests pass."}},
        {"timestamp": "2026-10-28T10:00:09Z",
         "payload": {"type": "token_count", "info": {"total_tokens": 100}}},
    ])
    result = conversation.tail(make_run("codex", path, "CHG-1.1-reviewer-1"))
    assert result["run"] == "CHG-1.1-reviewer-1"
    assert result["truncated"] is False
    assert result["entries"] == [
        {"who": "person", "text": "Run the test suite", "at": "2026-10-28T10:00:01Z"},
        {"who": "tool", "text": "exec_command: pytest tests/test_app.py", "at": "2026-10-28T10:00:03Z"},
        {"who": "tool", "text": "shell: git status", "at": "2026-10-28T10:00:05Z"},
        {"who": "tool", "text": "apply_patch: patch src/app.py", "at": "2026-10-28T10:00:06Z"},
        {"who": "agent", "text": "All tests pass.", "at": "2026-10-28T10:00:08Z"},
    ]


def test_a_secret_argument_of_an_unknown_tool_is_not_shown(tmp_path: Path) -> None:
    claude = write_jsonl(tmp_path / "a.jsonl", [{"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "name": "login", "input": {"password": "my-opaque-value"}}]}}])
    codex = write_jsonl(tmp_path / "b.jsonl", [{"payload": {
        "type": "function_call", "name": "login", "arguments": json.dumps({"token": "my-opaque-value"})}}])
    for provider, path in (("claude", claude), ("codex", codex)):
        assert [e["text"] for e in conversation.tail(make_run(provider, path))["entries"]] == ["login"]


def test_codex_messages_are_not_shown_twice(tmp_path: Path) -> None:
    def message(role: str, text: str) -> dict[str, Any]:
        return {"type": "response_item", "payload": {"type": "message", "role": role,
                                                     "content": [{"type": "input_text", "text": text}]}}
    told = [message("user", "<environment_context>x</environment_context>"), message("user", "Hi"),
            message("assistant", "Hello")]
    events = [{"type": "event_msg", "payload": {"type": "user_message", "message": "Hi"}},
              {"type": "event_msg", "payload": {"type": "agent_message", "message": "Hello"}},
              {"type": "event_msg", "payload": "odd"}]
    for lines in (told + events, told):  # older files may hold only one of the two
        found = conversation.tail(make_run("codex", write_jsonl(tmp_path / "c.jsonl", lines)))["entries"]
        assert [(e["who"], e["text"]) for e in found] == [("person", "Hi"), ("agent", "Hello")]


def test_secret_across_the_2000_char_cut_is_masked(tmp_path: Path) -> None:
    secret = "sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789"
    # Place the secret so it starts before 2000 chars and ends after 2000 chars.
    prefix = "a" * (conversation.MAX_TEXT - 16) + " "
    body = prefix + secret + " trailing"
    path = write_jsonl(tmp_path / "secret.jsonl", [
        {"type": "assistant", "timestamp": "2026-10-28T10:00:00Z",
         "message": {"role": "assistant", "model": "m", "content": [{"type": "text", "text": body}]}},
    ])
    [entry] = conversation.tail(make_run("claude", path))["entries"]
    assert len(entry["text"]) == conversation.MAX_TEXT
    assert entry["text"].endswith("…")
    assert "sk-ant-" not in entry["text"]
    assert "abcdef" not in entry["text"]


def test_entry_count_and_text_limits(tmp_path: Path) -> None:
    lines = [
        {"type": "user", "timestamp": f"2026-10-28T10:00:{i:02d}Z",
         "message": {"role": "user", "content": f"msg-{i} " + ("x" * 2500 if i == 49 else "")}}
        for i in range(50)
    ]
    path = write_jsonl(tmp_path / "many.jsonl", lines)
    result = conversation.tail(make_run("claude", path))
    assert result["truncated"] is True
    assert len(result["entries"]) == conversation.MAX_ENTRIES
    assert result["entries"][0]["text"] == "msg-10"
    assert result["entries"][-1]["text"].startswith("msg-49 ")
    assert len(result["entries"][-1]["text"]) == conversation.MAX_TEXT


def test_huge_file_reads_only_tail_and_marks_truncated(tmp_path: Path) -> None:
    path = tmp_path / "huge.jsonl"
    padding = json.dumps({"type": "user", "timestamp": "2026-10-28T09:00:00Z",
                          "message": {"role": "user", "content": "old " + "z" * 4000}}) + "\n"
    final = json.dumps({"type": "assistant", "timestamp": "2026-10-28T11:00:00Z",
                        "message": {"role": "assistant", "model": "m",
                                    "content": [{"type": "text", "text": "latest reply"}]}}) + "\n"
    with path.open("w", encoding="utf-8") as handle:
        for _ in range(80):  # ~320 KB > 256 KB
            handle.write(padding)
        handle.write(final)
    assert path.stat().st_size > conversation.MAX_BYTES
    result = conversation.tail(make_run("claude", path))
    assert result["truncated"] is True
    assert result["entries"][-1] == {"who": "agent", "text": "latest reply", "at": "2026-10-28T11:00:00Z"}


def test_malformed_and_unknown_lines_are_skipped(tmp_path: Path) -> None:
    path = write_jsonl(tmp_path / "broken.jsonl", [
        "{not json at all",
        "[]",
        "123",
        {"type": "weird", "foo": "bar"},
        {"type": "user", "message": "not-a-dict"},
        {"type": "user", "timestamp": "2026-10-28T10:00:00Z",
         "message": {"role": "user", "content": "still works"}},
    ])
    result = conversation.tail(make_run("claude", path))
    assert result["truncated"] is False
    assert result["entries"] == [{"who": "person", "text": "still works", "at": "2026-10-28T10:00:00Z"}]


@pytest.mark.parametrize("kind", ["unset", "missing", "wrong_suffix", "directory"])
def test_unavailable_transcript_never_leaks_path(tmp_path: Path, kind: str) -> None:
    secret_folder = tmp_path / "private-dir-name"
    secret_folder.mkdir()
    if kind == "unset":
        target: Path | None = None
    elif kind == "missing":
        target = secret_folder / "missing.jsonl"
    elif kind == "wrong_suffix":
        target = secret_folder / "notes.txt"
        target.write_text("hi\n", encoding="utf-8")
    else:
        target = secret_folder / "folder.jsonl"
        target.mkdir()
    with pytest.raises(FactoryError) as exc:
        conversation.tail(make_run("claude", target))
    assert exc.value.code == "conversation_unavailable"
    assert exc.value.exit_code == EXIT_PRECONDITION
    assert "private-dir-name" not in exc.value.message
    if target is not None:
        assert str(target) not in exc.value.message


@pytest.mark.skipif(sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="chmod 000 is not enforced for root or on Windows")
def test_unreadable_transcript_never_leaks_path(tmp_path: Path) -> None:
    target = write_jsonl(tmp_path / "secret-name.jsonl",
                         [{"type": "user", "message": {"role": "user", "content": "x"}}])
    target.chmod(0)
    try:
        with pytest.raises(FactoryError) as exc:
            conversation.tail(make_run("claude", target))
        assert exc.value.code == "conversation_unavailable"
        assert exc.value.exit_code == EXIT_PRECONDITION
        assert "secret-name" not in exc.value.message
    finally:
        target.chmod(0o600)


def test_antigravity_sample_filters_noise_and_extracts_user_request(tmp_path: Path) -> None:
    path = write_jsonl(tmp_path / "agy.jsonl", [
        {"type": "SYSTEM_MESSAGE", "created_at": "2026-12-16T10:00:00Z", "content": "sys"},
        {"type": "USER_INPUT", "created_at": "2026-12-16T10:00:01Z",
         "content": "<system>ctx</system>\n<USER_REQUEST>\nFix the bug\n</USER_REQUEST>"},
        {"type": "thinking", "created_at": "2026-12-16T10:00:02Z", "content": "secret thinking"},
        {"type": "PLANNER_RESPONSE", "created_at": "2026-12-16T10:00:03Z",
         "content": "Checking file.",
         "tool_calls": [
             {"name": "read_file", "args": {"Path": "src/app.py"}},
             {"name": "run_command", "args": {"CommandLine": "pytest -q"}},
             {"name": "search_web", "args": {"query": "python 3.12"}},
             {"name": "invoke_subagent", "args": {"Prompt": "check tests"}},
             {"name": "manage_task", "args": {"Action": "status"}},
         ]},
        {"type": "GENERIC", "created_at": "2026-12-16T10:00:04Z", "content": "RAW TOOL OUTPUT"},
        {"type": "ERROR_MESSAGE", "created_at": "2026-12-16T10:00:05Z", "error": "API error (attempt 1): 503"},
        {"type": "ERROR_MESSAGE", "created_at": "2026-12-16T10:00:06Z", "error": "API error (attempt 2): 503"},
    ])
    result = conversation.tail(make_run("antigravity", path, "CHG-1.1-lead-1"))
    assert result["entries"] == [
        {"who": "person", "text": "Fix the bug", "at": "2026-12-16T10:00:01Z"},
        {"who": "agent", "text": "Checking file.", "at": "2026-12-16T10:00:03Z"},
        {"who": "tool", "text": "read_file: src/app.py", "at": "2026-12-16T10:00:03Z"},
        {"who": "tool", "text": "run_command: pytest -q", "at": "2026-12-16T10:00:03Z"},
        {"who": "tool", "text": "search_web: python 3.12", "at": "2026-12-16T10:00:03Z"},
        {"who": "tool", "text": "invoke_subagent: check tests", "at": "2026-12-16T10:00:03Z"},
        {"who": "tool", "text": "manage_task: status", "at": "2026-12-16T10:00:03Z"},
        {"who": "agent", "text": "API error (attempt 2): 503", "at": "2026-12-16T10:00:06Z"},
    ]
