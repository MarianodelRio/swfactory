"""Antigravity (`agy`) launch settings, hook translation, and approval guard."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from launcher_support import fake_environment, make_run

from swfactory.adapters.agents import antigravity
from swfactory.adapters.agents import antigravity as antigravity_adapter
from swfactory.app import agent_events
from swfactory.store import runs


def test_write_hooks_writes_atomically_for_posix_and_windows(tmp_path: Path) -> None:
    folder = antigravity.write_hooks(tmp_path, ["/opt/my tools/python", "-m", "swfactory"], windows=False)
    assert folder == tmp_path / "antigravity"
    data = json.loads((folder / ".agents" / "hooks.json").read_text(encoding="utf-8"))
    assert set(data["swfactory"]) == {"SessionStart", "PreInvocation", "Stop"}
    stop = data["swfactory"]["Stop"][0]
    assert stop == {
        "type": "command",
        "command": "'/opt/my tools/python' -m swfactory agent-event antigravity.Stop",
        "timeout": 10,
    }

    antigravity.write_hooks(tmp_path, ["C:\\Program Files\\swfactory.exe"], windows=True)
    win_data = json.loads((folder / ".agents" / "hooks.json").read_text(encoding="utf-8"))
    assert win_data["swfactory"]["PreInvocation"][0]["command"] == (
        '"C:\\Program Files\\swfactory.exe" agent-event antigravity.PreInvocation'
    )


def test_launch_settings_trusted_workspaces_and_title_command(tmp_path: Path) -> None:
    hooks_folder = tmp_path / "state" / "antigravity"
    home = tmp_path / "home"
    args = antigravity.launch_settings(["swfactory"], windows=False, hooks_folder=hooks_folder,
                                       cwd=str(tmp_path / "repo"), home=home)
    assert args[0] == "--add-dir" and args[1] == str(hooks_folder)
    assert args[2] == "--settings"
    settings = json.loads(args[3])
    assert settings == {
        "trustedWorkspaces": [str(tmp_path / "repo"), str(hooks_folder)],
        "title": {"type": "command", "command": "swfactory agent-event antigravity.Title"},
    }


def test_launch_settings_combines_user_title_with_quotes_on_posix_and_defers_on_windows(tmp_path: Path) -> None:
    home = tmp_path / "home"
    user_settings = home / ".gemini" / "antigravity-cli" / "settings.json"
    user_settings.parent.mkdir(parents=True)
    theirs = """orca title --label "it's 'quoted'" """.strip()
    user_settings.write_text(json.dumps({"theme": "dark", "title": {"type": "command", "command": theirs}}),
                             encoding="utf-8")

    posix_args = antigravity.launch_settings(["swfactory"], windows=False, hooks_folder=tmp_path / "hooks",
                                             cwd=str(tmp_path), home=home)
    posix_settings = json.loads(posix_args[3])
    assert "theme" not in posix_settings
    assert posix_settings["title"]["command"] == (
        'payload=$(cat); printf %s "$payload" | swfactory agent-event antigravity.Title; '
        f'printf %s "$payload" | {{ {theirs}\n}}'  # a new line: theirs may end in a comment
    )

    win_args = antigravity.launch_settings(["swfactory"], windows=True, hooks_folder=tmp_path / "hooks",
                                           cwd=str(tmp_path), home=home)
    win_settings = json.loads(win_args[3])
    assert "title" not in win_settings

    win_no_user = antigravity.launch_settings(["C:\\Program Files\\swfactory.exe"], windows=True,
                                              hooks_folder=tmp_path / "hooks", cwd=str(tmp_path),
                                              home=tmp_path / "empty-home")
    assert json.loads(win_no_user[3])["title"]["command"] == (
        '"C:\\Program Files\\swfactory.exe" agent-event antigravity.Title'
    )


def test_subagent_events_never_change_session_or_transcript() -> None:
    start = antigravity_adapter.translate("SessionStart", {
        "conversationId": "sub-1", "rootConversationId": "root-1", "transcriptPath": "/sub.jsonl",
    })
    assert start == ("SubagentStart", {"agent_id": "sub-1", "agent_type": "subagent"})

    stop = antigravity_adapter.translate("Stop", {
        "conversationId": "sub-1", "rootConversationId": "root-1", "transcriptPath": "/sub.jsonl",
    })
    assert stop == ("SubagentStop", {"agent_id": "sub-1", "agent_type": "subagent"})

    assert antigravity_adapter.translate("PreInvocation", {
        "conversationId": "sub-1", "rootConversationId": "root-1",
    }) is None


def test_stop_variants_and_last_planner_response(tmp_path: Path) -> None:
    transcript = tmp_path / "t.jsonl"
    transcript.write_text("\n".join([
        json.dumps({"type": "PLANNER_RESPONSE", "content": "first"}),
        json.dumps({"type": "GENERIC", "content": "tool output"}),
        json.dumps({"type": "PLANNER_RESPONSE", "content": "final answer"}),
        json.dumps({"type": "PLANNER_RESPONSE", "content": "   "}),
    ]) + "\n", encoding="utf-8")

    assert antigravity_adapter.translate("Stop", {
        "conversationId": "c1", "transcriptPath": str(transcript), "terminationReason": "NO_TOOL_CALL",
    }) == ("Stop", {"session_id": "c1", "transcript_path": str(transcript), "last_assistant_message": "final answer"})

    assert antigravity_adapter.translate("Stop", {
        "conversationId": "c1", "terminationReason": "USER_CANCELED",
    }) == ("Interrupt", {"session_id": "c1"})

    assert antigravity_adapter.translate("Stop", {
        "conversationId": "c1", "terminationReason": "NO_TOOL_CALL", "fullyIdle": False,
    }) == ("PreToolUse", {"session_id": "c1"})

    quota_err = ("Individual quota reached. Please upgrade your subscription to increase your limits. "
                 "Resets in 143h57m55s.")
    assert antigravity_adapter.translate("Stop", {
        "conversationId": "c1", "terminationReason": "ERROR", "error": quota_err,
    }) == ("StopFailure", {"session_id": "c1", "error": "rate_limit", "last_assistant_message": quota_err})

    assert antigravity_adapter.translate("Stop", {
        "conversationId": "c1", "terminationReason": "ERROR", "error": "RESOURCE_EXHAUSTED: try later",
    }) == ("StopFailure", {"session_id": "c1", "error": "rate_limit",
                           "last_assistant_message": "RESOURCE_EXHAUSTED: try later"})


def test_title_translation_and_no_op_avoids_writes(tmp_path: Path) -> None:
    run = make_run(tmp_path, tmp_path, provider="antigravity")
    agy = antigravity_adapter.Antigravity()
    agent_events.record_event(agy, tmp_path, run["id"], "SessionStart", {
        "conversationId": "conv-1", "transcriptPath": "/real/transcript.jsonl",
    })
    started = runs.read(tmp_path, run["id"])
    assert started is not None and started["agent_state"] == "starting"

    # Authenticating is ignored
    agent_events.record_event(agy, tmp_path, run["id"], "Title", {
        "conversation_id": "conv-1", "agent_state": "authenticating",
        "transcript_path": "/wrong/title.jsonl", "email": "person@example.com",
    })
    assert runs.read(tmp_path, run["id"]) == started

    # Working updates state, ignores Title transcript_path and email
    agent_events.record_event(agy, tmp_path, run["id"], "Title", {
        "conversation_id": "conv-1", "agent_state": "tool_use",
        "transcript_path": "/wrong/title.jsonl", "email": "person@example.com",
    })
    working = runs.read(tmp_path, run["id"])
    assert working is not None and working["agent_state"] == "working"
    assert working["transcript_path"] == "/real/transcript.jsonl"
    assert "person@example.com" not in json.dumps(working)

    # Same state ("working") writes nothing (not even last_event_at)
    runs.update(tmp_path, run["id"], lambda r: r.update(last_event_at="2020-01-01T00:00:00Z"))
    agent_events.record_event(agy, tmp_path, run["id"], "Title", {
        "conversation_id": "conv-1", "agent_state": "working",
    })
    unchanged = runs.read(tmp_path, run["id"])
    assert unchanged is not None and unchanged["last_event_at"] == "2020-01-01T00:00:00Z"

    # Permission confirmation -> waiting
    agent_events.record_event(agy, tmp_path, run["id"], "Title", {
        "conversation_id": "conv-1", "agent_state": "working", "tool_confirmation_pending": True,
    })
    waiting = runs.read(tmp_path, run["id"])
    assert waiting is not None and waiting["agent_state"] == "waiting"

    # Idle with exhausted gemini quota -> limited with reset time
    agent_events.record_event(agy, tmp_path, run["id"], "Title", {
        "conversation_id": "conv-1",
        "agent_state": "idle",
        "quota": {
            "3p-5h": {"remaining_fraction": 0.0, "reset_time": "2026-12-16T19:00:00Z"},
            "gemini-weekly": {"remaining_fraction": 0.0, "reset_time": "2026-12-20T19:37:17Z"},
        },
    })
    limited = runs.read(tmp_path, run["id"])
    assert limited is not None and limited["agent_state"] == "limited"
    assert "2026-12-20T19:37:17Z" in (limited["last_message"] or "")


@pytest.mark.parametrize("command", [
    "swfactory design approve CHG-0001",
    "swfactory design reject CHG-0001",
    "/usr/local/bin/swfactory design approve CHG-0001",
    r"C:\Users\me\swfactory.exe design reject CHG-0001",
    "cd /repo && swfactory design approve CHG-0001",
    "uv run swfactory design approve CHG-0001",
    'bash -c "swfactory design approve CHG-0001"',
    "python -m swfactory design approve CHG-0001",
])
def test_pre_tool_use_guards_design_approve_and_reject(tmp_path: Path, command: str) -> None:
    payload = {"toolCall": {"name": "run_command", "args": {"CommandLine": command}}}
    assert antigravity_adapter.pre_tool_use(payload) == {
        "decision": "force_ask",
        "reason": antigravity_adapter.FORCE_ASK_REASON,
    }
    proc = subprocess.run(
        [sys.executable, "-m", "swfactory", "agent-event", "antigravity.PreToolUse"],
        env=fake_environment(tmp_path),
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0 and proc.stderr == ""
    assert json.loads(proc.stdout) == {"decision": "force_ask", "reason": antigravity_adapter.FORCE_ASK_REASON}


@pytest.mark.parametrize("payload", [
    {"toolCall": {"name": "run_command", "args": {"CommandLine": "swfactory task show CHG-0001"}}},
    {"toolCall": {"name": "run_command", "args": {"CommandLine": "swfactory design show CHG-0001"}}},
    {"toolCall": {"name": "view_file", "args": {"AbsolutePath": "/tmp/a.py"}}},
    {},
])
def test_pre_tool_use_allows_other_commands_outside_a_run(tmp_path: Path, payload: dict[str, object]) -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "swfactory", "agent-event", "antigravity.PreToolUse"],
        env=fake_environment(tmp_path),
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0 and proc.stderr == ""
    assert json.loads(proc.stdout) == {}


@pytest.mark.parametrize(("title", "state", "expected"), [
    ({"agent_state": "idle", "conversation_id": ""}, "starting", None),  # before its first prompt
    ({"agent_state": "idle", "conversation_id": "c", "subagents": [{"status": "running"}]}, "working", None),
    ({"agent_state": "idle", "conversation_id": "c", "subagents": [{"status": "running"}]}, "waiting", "PreToolUse"),
    ({"agent_state": "idle", "conversation_id": "c", "subagents": [{"status": "completed"}]}, "working", "Stop"),
    ({"agent_state": "idle", "conversation_id": "c", "task_count": 1}, "working", None),  # a background command
])
def test_an_idle_title_is_not_always_an_idle_agent(title: dict[str, object], state: str, expected: str | None) -> None:
    found = antigravity_adapter.translate("Title", title, state)
    assert (found[0] if found else None) == expected


def test_usage_windows_picks_gemini_group_and_ignores_claude_gpt() -> None:
    payload = {
        "status": "SUCCESS",
        "command": {
            "name": "usage",
            "data": {
                "groups": [
                    {
                        "name": "Claude and GPT models",
                        "buckets": [
                            {"window": "5h", "remaining_fraction": 0.1, "reset_time": "2026-12-19T18:00:00Z"},
                            {"window": "weekly", "remaining_fraction": 0.5, "reset_time": "2026-12-25T00:00:00Z"},
                        ],
                    },
                    {
                        "name": "Gemini Models",
                        "buckets": [
                            {"window": "5h", "remaining_fraction": 0.75},
                            {"window": "weekly", "remaining_fraction": 0.026, "reset_time": "2026-12-26T00:00:00Z"},
                        ],
                    },
                ],
            },
        },
    }
    assert antigravity_adapter.usage_windows(payload) == {
        "session": {"used_percent": 25, "resets_at": None},
        "weekly": {"used_percent": 97, "resets_at": "2026-12-26T00:00:00Z"},
    }


@pytest.mark.parametrize("payload", [
    None,
    {},
    {"command": {"data": {"groups": []}}},
    {"command": {"data": {"groups": [{"name": "Claude and GPT models",
                                      "buckets": [{"window": "5h", "remaining_fraction": 0.2}]}]}}},
    {"command": {"data": {"groups": [{"name": "Gemini Models",
                                      "buckets": [{"window": "daily", "remaining_fraction": 0.2},
                                                  {"window": "5h", "remaining_fraction": True},
                                                  {"window": "weekly", "remaining_fraction": "bad"}]}]}}},
])
def test_usage_windows_tolerates_missing_and_unexpected_fields(payload: object) -> None:
    assert antigravity_adapter.usage_windows(payload) == {"session": None, "weekly": None}
