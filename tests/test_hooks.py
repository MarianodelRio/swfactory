"""Agent states from swfactory's own hooks: the fake agent fires the hooks the launcher configured."""

import json

import pytest
from launcher_support import agent_command, make_run, wait_for
from test_launcher import start_waiting_agent

from swfactory.store import runs


def play(state, run_id, folder, steps, wrapper=None):
    """Fire `steps` (event, payload) one by one and yield the run after each one's hook command ended."""
    folder.mkdir(exist_ok=True)
    for number, (event, payload) in enumerate(steps, 1):
        tmp = folder / f".fire-{number}.tmp"
        tmp.write_text(json.dumps([event, payload]), encoding="utf-8")
        tmp.replace(folder / f"fire-{number}.json")
        marker = folder / f"done-{number}"

        def ready(done=marker, proc=wrapper, name=event):
            if done.exists():
                return True
            if proc is not None and proc.poll() is not None:
                raise AssertionError(f"wrapper exited with {proc.returncode} while waiting for hook {name}")
            return False

        # A hook starts a shell and Python: a cold PowerShell on a busy Windows runner takes long. Longer
        # than the fake agent's own limit for a hook, so a hung one is reported as the wrapper's exit.
        wait_for(ready, timeout=150, what=f"hook {event}")
        yield runs.read(state, run_id)


@pytest.mark.integration
@pytest.mark.parametrize("provider", ["claude", "codex", "antigravity"])
def test_the_run_goes_from_starting_to_working_to_waiting_to_idle(tmp_path, provider):
    state = tmp_path / "state"
    run = make_run(state, tmp_path, provider)
    folder = tmp_path / "fire"
    wrapper = start_waiting_agent(state, run["id"], FAKE_AGENT_FIRE=str(folder))
    try:
        wait_for(lambda: (r := runs.read(state, run["id"])) and r["status"] == "running" and r, what="start")
        if provider == "antigravity":
            transcript = tmp_path / "agy.jsonl"
            transcript.write_text(json.dumps({"type": "PLANNER_RESPONSE", "content": "done, all green"}) + "\n")
            steps = [("SessionStart", {}), ("PreInvocation", {}),
                     ("Title", {"agent_state": "working", "tool_confirmation_pending": True}),
                     ("Title", {"agent_state": "tool_use"}),
                     ("Stop", {"transcriptPath": str(transcript), "terminationReason": "NO_TOOL_CALL"})]
        else:
            steps = [("SessionStart", {}), ("UserPromptSubmit", {}), ("PermissionRequest", {}), ("PostToolUse", {}),
                     ("Stop", {"last_assistant_message": "done, all green"})]
        seen = [r["agent_state"] for r in play(state, run["id"], folder, steps, wrapper=wrapper)]
        assert seen == ["starting", "working", "waiting", "working", "idle"]
        done = runs.read(state, run["id"])
        # Claude's id is the one the launcher chose (the hook's does not replace it); Codex and agy tell their own
        assert (done["session_id"] == "fake-session") == (provider in ("codex", "antigravity")) and done["session_id"]
        assert done["transcript_path"] == (str(tmp_path / "agy.jsonl") if provider == "antigravity"
                                           else "/fake/transcript.jsonl")
        assert done["last_message"] == "done, all green" and done["last_event"] == "Stop"
    finally:
        wrapper.terminate()  # not `kill`: the launcher then ends its agent too
        wrapper.wait(timeout=30)


@pytest.mark.integration
def test_claude_notifications_subagents_and_a_usage_limit_reach_the_record(tmp_path):
    state = tmp_path / "state"
    run = make_run(state, tmp_path, "claude")
    folder = tmp_path / "fire"
    wrapper = start_waiting_agent(state, run["id"], FAKE_AGENT_FIRE=str(folder))
    try:
        wait_for(lambda: (r := runs.read(state, run["id"])) and r["status"] == "running" and r, what="start")
        steps = [("UserPromptSubmit", {}),
                 ("Notification", {"notification_type": "permission_prompt", "message": "needs your OK"}),
                 ("SubagentStart", {"agent_id": "a1", "agent_type": "Explore"}),
                 ("SubagentStop", {"agent_id": "a1", "agent_type": "Explore", "last_assistant_message": "3 files"}),
                 ("StopFailure", {"error": "rate_limit", "last_assistant_message": "API Error: Rate limit reached"})]
        records = list(play(state, run["id"], folder, steps, wrapper=wrapper))
        assert records[1]["agent_state"] == "waiting" and records[1]["notification"] == "needs your OK"
        assert records[3]["subagents"][0]["type"] == "Explore" and records[3]["subagents"][0]["last"] == "3 files"
        assert records[4]["agent_state"] == "limited" and records[4]["error"] == "rate_limit"
    finally:
        wrapper.terminate()  # not `kill`: the launcher then ends its agent too
        wrapper.wait(timeout=30)


@pytest.mark.integration
def test_a_hook_that_cannot_record_stays_silent_and_succeeds(tmp_path):
    import os
    import subprocess

    from launcher_support import fake_environment

    done = subprocess.run([*agent_command("x")[:3], "agent-event", "Stop"], input=b"{broken",
                          env={**fake_environment(tmp_path), "SWFACTORY_RUN": "no-such-run"}, capture_output=True,
                          timeout=60)
    assert done.returncode == 0 and done.stdout == b"" and done.stderr == b"" and os.path.isdir(tmp_path)
