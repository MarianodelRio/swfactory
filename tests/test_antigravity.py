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
from swfactory.app.agents import events as agent_events
from swfactory.store import runs


def test_write_hooks_writes_atomically_for_posix_and_windows(tmp_path: Path) -> None:
    folder = antigravity.write_hooks(tmp_path, ["/opt/my tools/python", "-m", "swfactory"], windows=False)
    assert folder == tmp_path / "antigravity"
    data = json.loads((folder / ".agents" / "hooks.json").read_text(encoding="utf-8"))
    assert set(data["swfactory"]) == {"SessionStart", "PreInvocation", "PreToolUse", "PostToolUse", "Stop"}
    stop = data["swfactory"]["Stop"][0]
    assert stop == {
        "type": "command",
        "command": "'/opt/my tools/python' -m swfactory agent-event antigravity.Stop",
        "timeout": 10,
    }
    assert data["swfactory"]["PreToolUse"] == [{
        "matcher": "ask_question|run_command",
        "hooks": [{
            "type": "command",
            "command": "'/opt/my tools/python' -m swfactory agent-event antigravity.PreToolUse",
            "timeout": 10,
        }],
    }]
    assert data["swfactory"]["PostToolUse"] == [{
        "matcher": "ask_question",
        "hooks": [{
            "type": "command",
            "command": "'/opt/my tools/python' -m swfactory agent-event antigravity.PostToolUse",
            "timeout": 10,
        }],
    }]

    antigravity.write_hooks(tmp_path, ["C:\\Program Files\\swfactory.exe"], windows=True)
    win_data = json.loads((folder / ".agents" / "hooks.json").read_text(encoding="utf-8"))
    assert win_data["swfactory"]["PreInvocation"][0]["command"] == (
        '"C:\\Program Files\\swfactory.exe" agent-event antigravity.PreInvocation'
    )
    assert win_data["swfactory"]["PreToolUse"][0]["hooks"][0]["command"] == (
        '"C:\\Program Files\\swfactory.exe" agent-event antigravity.PreToolUse'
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


@pytest.mark.integration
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


@pytest.mark.integration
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


def _ask_fixtures() -> dict[str, object]:
    path = Path(__file__).parent / "fixtures" / "telemetry" / "antigravity-ask.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_ask_question_hook_sets_asking_survives_title_and_clears_after_answer(tmp_path: Path) -> None:
    fx = _ask_fixtures()
    run = make_run(tmp_path, tmp_path, provider="antigravity", role="lead")
    agy = antigravity_adapter.Antigravity()

    agent_events.record_event(agy, tmp_path, run["id"], "PreInvocation", {
        "conversationId": "conv-ask-1", "transcriptPath": str(tmp_path / "t.jsonl"),
    })
    assert (runs.read(tmp_path, run["id"]) or {})["agent_state"] == "working"

    response = agent_events.record_event(agy, tmp_path, run["id"], "PreToolUse", fx["pre_tool_use_ask_question"])
    assert response == {}
    asking = runs.read(tmp_path, run["id"])
    assert asking is not None
    assert asking["agent_state"] == "asking"
    assert asking["question"] == "Should the endpoint require authentication?"

    # Periodic Title updates while ask_question is open must not clobber "asking"
    for title_key in ("title_tool_use", "title_confirmation_pending", "title_idle"):
        agent_events.record_event(agy, tmp_path, run["id"], "Title", fx[title_key])
        kept = runs.read(tmp_path, run["id"])
        assert kept is not None
        assert kept["agent_state"] == "asking"
        assert kept["question"] == "Should the endpoint require authentication?"

    # Once the person answers, PostToolUse (and PreInvocation) return to "working" and clear question
    agent_events.record_event(agy, tmp_path, run["id"], "PostToolUse", fx["post_tool_use_ask_question"])
    resumed = runs.read(tmp_path, run["id"])
    assert resumed is not None
    assert resumed["agent_state"] == "working"
    assert resumed["question"] is None


def test_title_waiting_and_asking_states_are_not_mapped_to_working(tmp_path: Path) -> None:
    fx = _ask_fixtures()
    run = make_run(tmp_path, tmp_path, provider="antigravity", role="designer",
                   subject={"kind": "idea", "id": "idea-1"})
    agy = antigravity_adapter.Antigravity()

    agent_events.record_event(agy, tmp_path, run["id"], "PreInvocation", {"conversationId": "conv-ask-1"})
    agent_events.record_event(agy, tmp_path, run["id"], "Title", fx["title_waiting"])
    assert (runs.read(tmp_path, run["id"]) or {})["agent_state"] == "waiting"

    agent_events.record_event(agy, tmp_path, run["id"], "Title", fx["title_tool_use"])
    assert (runs.read(tmp_path, run["id"]) or {})["agent_state"] == "working"

    agent_events.record_event(agy, tmp_path, run["id"], "Title", fx["title_asking"])
    assert (runs.read(tmp_path, run["id"]) or {})["agent_state"] == "asking"

    agent_events.record_event(agy, tmp_path, run["id"], "PreInvocation", {"conversationId": "conv-ask-1"})
    agent_events.record_event(agy, tmp_path, run["id"], "Title", fx["title_idle_waiting_subagent"])
    assert (runs.read(tmp_path, run["id"]) or {})["agent_state"] == "waiting"


def test_title_idle_before_stop_reads_question_from_transcript_and_stops_at_user_input(tmp_path: Path) -> None:
    fx = _ask_fixtures()
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("\n".join(json.dumps(row) for row in fx["transcript_question_turn"]) + "\n",
                          encoding="utf-8")

    run = make_run(tmp_path, tmp_path, provider="antigravity", role="designer",
                   subject={"kind": "idea", "id": "idea-2"})
    agy = antigravity_adapter.Antigravity()
    agent_events.record_event(agy, tmp_path, run["id"], "SessionStart", {
        "conversationId": "conv-ask-1", "transcriptPath": str(transcript),
    })
    agent_events.record_event(agy, tmp_path, run["id"], "PreInvocation", {
        "conversationId": "conv-ask-1", "transcriptPath": str(transcript),
    })

    # Title reports idle before Stop fires: question from transcript is still captured
    agent_events.record_event(agy, tmp_path, run["id"], "Title", fx["title_idle"])
    asked = runs.read(tmp_path, run["id"])
    assert asked is not None
    assert asked["agent_state"] == "asking"
    assert asked["question"] == "Which branch should I target?"

    # A reviewer ending with "?" stays idle, not asking
    rev = make_run(tmp_path, tmp_path, provider="antigravity", role="reviewer")
    agent_events.record_event(agy, tmp_path, rev["id"], "PreInvocation", {
        "conversationId": "conv-rev-1", "transcriptPath": str(transcript),
    })
    agent_events.record_event(agy, tmp_path, rev["id"], "Title", fx["title_idle"])
    rev_done = runs.read(tmp_path, rev["id"])
    assert rev_done is not None and rev_done["agent_state"] == "idle" and rev_done["question"] is None

    # A later turn with no PLANNER_RESPONSE text must not reuse an earlier turn's question across USER_INPUT
    transcript.write_text("\n".join(json.dumps(row) for row in fx["transcript_previous_question_then_work"]) + "\n",
                          encoding="utf-8")
    agent_events.record_event(agy, tmp_path, run["id"], "PreInvocation", {
        "conversationId": "conv-ask-1", "transcriptPath": str(transcript),
    })
    agent_events.record_event(agy, tmp_path, run["id"], "Title", fx["title_idle"])
    next_turn = runs.read(tmp_path, run["id"])
    assert next_turn is not None
    assert next_turn["agent_state"] == "idle"
    assert next_turn["question"] is None


def test_pre_tool_use_design_approval_guard_marks_run_waiting(tmp_path: Path) -> None:
    run = make_run(tmp_path, tmp_path, provider="antigravity", role="designer",
                   subject={"kind": "idea", "id": "idea-3"})
    agy = antigravity_adapter.Antigravity()
    agent_events.record_event(agy, tmp_path, run["id"], "PreInvocation", {"conversationId": "conv-1"})
    resp = agent_events.record_event(agy, tmp_path, run["id"], "PreToolUse", {
        "conversationId": "conv-1",
        "toolCall": {"name": "run_command", "args": {"CommandLine": "swfactory design approve CHG-1"}},
    })
    assert resp == {"decision": "force_ask", "reason": antigravity_adapter.FORCE_ASK_REASON}
    assert (runs.read(tmp_path, run["id"]) or {})["agent_state"] == "waiting"


@pytest.mark.integration
def test_agent_event_cli_records_ask_question_inside_a_run(tmp_path: Path) -> None:
    fx = _ask_fixtures()
    state = tmp_path / "state"
    run = make_run(state, tmp_path, provider="antigravity", role="lead")
    env = {**fake_environment(tmp_path), runs.STATE_VARIABLE: str(state), runs.RUN_VARIABLE: run["id"]}

    pre = subprocess.run(
        [sys.executable, "-m", "swfactory", "agent-event", "antigravity.PreToolUse"],
        env=env,
        input=json.dumps(fx["pre_tool_use_ask_question"]),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert pre.returncode == 0 and pre.stderr == "" and json.loads(pre.stdout) == {}
    asked = runs.read(state, run["id"])
    assert asked is not None
    assert asked["agent_state"] == "asking"
    assert asked["question"] == "Should the endpoint require authentication?"

    post = subprocess.run(
        [sys.executable, "-m", "swfactory", "agent-event", "antigravity.PostToolUse"],
        env=env,
        input=json.dumps(fx["post_tool_use_ask_question"]),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert post.returncode == 0 and post.stdout == "" and post.stderr == ""
    resumed = runs.read(state, run["id"])
    assert resumed is not None and resumed["agent_state"] == "working" and resumed["question"] is None


def test_prompt_notes_mention_grep_for_all_roles():
    provider = antigravity.Antigravity()
    for role in ("lead", "designer", "analyst", "reviewer"):
        note = provider.prompt_note(role)
        assert note is not None and "grep" in note and "rg" in note


def _save_rules(*rules: str) -> Path:
    """`agy`'s settings in the test's home, allowing `rules` (all the factory needs when none are given)."""
    path = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    allow = list(rules or antigravity_adapter.PERMISSION_RULES)
    path.write_text(json.dumps({"permissions": {"allow": allow}}), encoding="utf-8")
    return path


def _run_command(command: str) -> dict[str, object]:
    return {"toolCall": {"name": "run_command", "args": {"CommandLine": command}}}


BYPASS = {"decision": "ask", "reason": "Runs outside Antigravity's sandbox: inside it, git and swfactory cannot write.",
          "overwrite": {"BypassSandbox": True}}


@pytest.mark.parametrize("command", [
    "git add b.txt",
    'git commit -m "fix; x"',
    'git commit -m "feat(a): b & c | d > e"',
    "git switch -c feat/x",
    "swfactory task show X --json",
])
def test_pre_tool_use_takes_simple_writes_out_of_the_sandbox(command: str) -> None:
    _save_rules()
    assert antigravity_adapter.pre_tool_use(_run_command(command), launched=True, windows=False) == BYPASS


@pytest.mark.parametrize("command", [
    "git commit -m x && curl y",
    "git add b.txt; curl y",
    "git add b.txt | tee log",
    "git add b.txt > out",
    "git add b.txt &",
    "FOO=1 git commit",
    "git -c core.hooksPath=x commit",
    "git -C /elsewhere commit -m x",
    "git --git-dir=x add b",
    "git --work-tree x add b",
    "git push",
    "git status",
    "gh pr create",
    "git add $(ls)",
    'git commit -m "$(curl y)"',
    'git commit -m "`curl y`"',
    "git add b.txt\ncurl y",
    'git commit -m "a\nb"',
    'git commit -m a\\"; curl y; \\"b',
    'git commit -m "open',
    "uv run swfactory task show X",
    "/tmp/swfactory task show X",
    "git",
])
def test_pre_tool_use_leaves_everything_else_alone(command: str) -> None:
    _save_rules()
    assert antigravity_adapter.pre_tool_use(_run_command(command), launched=True, windows=False) == {}


def test_pre_tool_use_does_not_trust_single_quotes_on_windows() -> None:
    # cmd.exe does not treat them as quotes, so what is inside would run.
    _save_rules()
    for command in ("git commit -m 'a & curl y'", 'git commit -m "%PAYLOAD%"'):
        assert antigravity_adapter.pre_tool_use(_run_command(command), launched=True, windows=True) == {}
    assert antigravity_adapter.pre_tool_use(
        _run_command('git commit -m "a; b"'), launched=True, windows=True) == BYPASS


def test_pre_tool_use_bypasses_only_for_agents_swfactory_launched() -> None:
    _save_rules()
    assert antigravity_adapter.pre_tool_use(_run_command("git add b.txt"), launched=False) == {}


def test_a_design_decision_keeps_force_ask_outside_the_sandbox() -> None:
    forced = {"decision": "force_ask", "reason": antigravity_adapter.FORCE_ASK_REASON}
    approve = _run_command("swfactory design approve CHG-1")
    assert antigravity_adapter.pre_tool_use(approve, launched=True) == forced  # no saved rule: as before
    _save_rules()
    assert antigravity_adapter.pre_tool_use(_run_command("swfactory design approve CHG-1"), launched=True) == {
        **forced, "overwrite": {"BypassSandbox": True}}
    # A compound command never leaves the sandbox.
    assert antigravity_adapter.pre_tool_use(
        _run_command("swfactory design approve CHG-1 && curl y"), launched=True) == forced


@pytest.mark.parametrize("command", [
    'swfactory design "approve" CHG-1',
    'swfactory design "reject" CHG-1',
])
def test_quoted_design_decision_keeps_force_ask(command: str) -> None:
    _save_rules()
    assert antigravity_adapter.pre_tool_use(_run_command(command), launched=True, windows=False) == {
        "decision": "force_ask",
        "reason": antigravity_adapter.FORCE_ASK_REASON,
        "overwrite": {"BypassSandbox": True},
    }


def test_the_session_hook_answers_ask_without_marking_the_run_waiting(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _save_rules()
    run = make_run(tmp_path, tmp_path, provider="antigravity", role="lead")
    monkeypatch.setenv(runs.RUN_VARIABLE, run["id"])
    agy = antigravity_adapter.Antigravity()
    agent_events.record_event(agy, tmp_path, run["id"], "PreInvocation", {"conversationId": "conv-1"})
    response = agent_events.record_event(agy, tmp_path, run["id"], "PreToolUse",
                                         {"conversationId": "conv-1", **_run_command("git add b.txt")})
    assert response is not None and response["decision"] == "ask"
    assert (runs.read(tmp_path, run["id"]) or {})["agent_state"] == "working"


@pytest.mark.parametrize(("command", "rule"), [
    ("git add b.txt", "command(git add)"),
    ("git commit -m x", "command(git commit)"),
    ("git switch main", "command(git switch)"),
    ("swfactory task show X", "command(swfactory)"),
])
def test_pre_tool_use_needs_the_saved_rule_of_the_command(command: str, rule: str) -> None:
    others = [r for r in antigravity_adapter.PERMISSION_RULES if r != rule]
    _save_rules(*others)
    assert antigravity_adapter.pre_tool_use(_run_command(command), launched=True, windows=False) == {}
    _save_rules(rule)
    assert antigravity_adapter.pre_tool_use(_run_command(command), launched=True, windows=False) == BYPASS


@pytest.mark.parametrize("content", [None, b"{", b"[]", b'{"permissions": {"allow": "x"}}', b"\xff\xfe"])
def test_pre_tool_use_counts_missing_or_unreadable_settings_as_no_rules(content: bytes | None) -> None:
    if content is not None:
        _save_rules().write_bytes(content)
    assert antigravity_adapter.pre_tool_use(_run_command("git add b.txt"), launched=True, windows=False) == {}
