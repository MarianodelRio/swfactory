"""`swfactory agent-event`: silent, fast, never failing."""

import json
import subprocess
import sys
import time

import pytest
from launcher_support import fake_environment, make_run

from swfactory.app.agents import events as agent_events
from swfactory.store import runs


def hook(state, event, payload, run_id=None, stdin=None, **env):
    environment = fake_environment(state, **env)
    environment.pop("SWFACTORY_RUN", None)
    if run_id:
        environment["SWFACTORY_RUN"] = run_id
    data = stdin if stdin is not None else json.dumps(payload)
    return subprocess.run([sys.executable, "-m", "swfactory", "agent-event", event], env=environment, input=data,
                          capture_output=True, text=True, encoding="utf-8")


@pytest.mark.integration
def test_an_event_updates_the_run_and_prints_nothing(tmp_path):
    run = make_run(tmp_path, tmp_path)
    done = hook(tmp_path, "UserPromptSubmit", {"session_id": "s-1", "transcript_path": "/t.jsonl"}, run["id"])
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    record = runs.read(tmp_path, run["id"])
    assert record["agent_state"] == "working" and record["session_id"] == "s-1"
    done = hook(tmp_path, "Stop", {"last_assistant_message": "all done"}, run["id"])
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    assert runs.read(tmp_path, run["id"])["last_message"] == "all done"


@pytest.mark.integration
def test_it_never_fails_and_never_speaks(tmp_path):
    run = make_run(tmp_path, tmp_path)
    for done in (
        hook(tmp_path, "Stop", None, None),  # not inside a run
        hook(tmp_path, "Stop", None, "no-such-run-1"),
        hook(tmp_path, "Stop", None, "../../escape"),
        hook(tmp_path, "Stop", None, run["id"], stdin="{not json"),
        hook(tmp_path, "Stop", None, run["id"], stdin='["a list"]'),
        hook(tmp_path, "Stop", None, run["id"], stdin=""),
    ):
        assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    assert runs.read(tmp_path, run["id"])["last_event"] == "Stop"


@pytest.mark.integration
def test_the_payload_is_read_up_to_one_mebibyte(tmp_path):
    run = make_run(tmp_path, tmp_path)
    big = json.dumps({"session_id": "s", "pad": "x" * (2 << 20)})
    done = hook(tmp_path, "PreToolUse", {}, run["id"], stdin=big)
    assert done.returncode == 0 and done.stdout == ""  # cut JSON is bad JSON: the event still counts
    assert runs.read(tmp_path, run["id"])["last_event"] == "PreToolUse"
    assert agent_events.MAX_PAYLOAD == 1 << 20


@pytest.mark.integration
def test_it_starts_fast(tmp_path):
    """The hook runs on every tool call: it must not pay for importing the whole CLI."""
    run = make_run(tmp_path, tmp_path)
    environment = {**fake_environment(tmp_path), "SWFACTORY_RUN": run["id"]}
    times = []
    for _ in range(3):
        started = time.perf_counter()
        subprocess.run([sys.executable, "-c", "from swfactory.entry import run; run()", "agent-event", "PreToolUse"],
                       env=environment, input="{}", capture_output=True, text=True)
        times.append(time.perf_counter() - started)
    print(f"agent-event wall time (best of 3): {min(times) * 1000:.0f} ms")
    imported = subprocess.run([sys.executable, "-c", (
        "import sys; sys.argv=['swfactory','agent-event','Stop']\n"
        "from swfactory.entry import run\n"
        "try: run()\n"
        "except SystemExit: pass\n"
        "print('swfactory.cli' in sys.modules)")], env=environment, input="{}", capture_output=True, text=True)
    assert imported.stdout.strip() == "False"  # the heavy CLI module was never imported
    assert min(times) < 1.5  # generous: CI machines are slow; the real target is measured by hand


def test_outside_a_run_the_payload_is_not_read(tmp_path, monkeypatch):
    """No run: nothing to record, so stdin is never read (a hook started with an open stdin cannot block);
    only an event a provider answers outside a run (Antigravity's PreToolUse guard) reads it."""
    monkeypatch.delenv("SWFACTORY_RUN", raising=False)
    read = []
    monkeypatch.setattr(agent_events, "_read_payload", lambda: read.append(True) or {})
    agent_events.agent_event("Stop")
    agent_events.agent_event("antigravity.Title")
    assert read == []
    agent_events.agent_event("antigravity.PreToolUse")
    assert read == [True]
