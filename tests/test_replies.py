"""The person's text to a lead or designer: `launcher.reply` through a real wrapper and the fake agent, and
`replies.send` for a run that is not alive."""

import json
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest
from launcher_support import (
    fake_environment,
    make_run,
    resumed_argv,
    set_liveness,
    start_waiting_agent,
    wait_for,
    without_hooks,
)

from swfactory.adapters import terminals
from swfactory.app import task_context
from swfactory.app.agents import replies, run_control
from swfactory.core import system
from swfactory.core.output import FactoryError
from swfactory.store import runs
from swfactory.supervisor import launcher

SECRET = "password=hunter2xyz"


def started(tmp_path, role="lead", state_name="asking", **env):
    """A wrapper with the fake agent running; the run asks (or is in `state_name`) since `at`."""
    state = tmp_path / "state"
    run = make_run(state, tmp_path)
    wrapper = start_waiting_agent(state, run["id"], **env)
    first = wait_for(lambda: (r := runs.read(state, run["id"])) and r["child"] and r["control"] and r, what="start")
    first = runs.update(state, run["id"], lambda r: r.update(role=role, agent_state=state_name,
                                                              last_event_at="2026-12-19T10:00:00Z"))
    return state, wrapper, first


def stop(state, wrapper, run_id):
    try:
        run_control.control(runs.read(state, run_id), "stop")
    finally:
        wrapper.kill()
        wrapper.wait()


@pytest.mark.integration
@pytest.mark.parametrize("role", ["lead", "designer"])
@pytest.mark.parametrize("state_name", ["asking", "idle"])
def test_the_text_resumes_the_same_session_in_the_same_terminal(tmp_path, role, state_name):
    seen = tmp_path / "seen.json"
    state, wrapper, first = started(tmp_path, role, state_name, FAKE_AGENT_OUT=str(seen))
    try:
        run_control.reply(state, first["id"], "use the second option\nplease", expect="2026-12-19T10:00:00Z")
        second = runs.read(state, first["id"])
        assert second["id"] == first["id"] and second["restarts"] == 1 and second["status"] == "running"
        assert second["agent_state"] == "starting" and second["child"]["pid"] != first["child"]["pid"]
        assert not system.process_alive(first["child"]["pid"], first["child"]["start"])
        argv = without_hooks(wait_for(lambda: resumed_argv(seen), what="the resumed agent"))
        assert argv[:2] == ["--resume", first["session_id"]]
        assert "use the second option\nplease" in argv[-1]
        assert "The person answers from the board" in argv[-1] and "not an approval" in argv[-1]
        assert [(r["kind"], r["by"], r["chars"], r["outcome"]) for r in second["replies"]] == [
            ("answer", "cli", len("use the second option\nplease"), "resumed")]
        assert second["last_reply_at"] == second["replies"][0]["at"]
    finally:
        stop(state, wrapper, first["id"])


@pytest.mark.integration
@pytest.mark.parametrize(("state_name", "code"), [
    ("working", "agent_busy"), ("starting", "agent_busy"), (None, "agent_busy"),
    ("waiting", "needs_terminal"), ("limited", "needs_terminal"), ("error", "needs_terminal"),
])
def test_a_busy_or_blocked_agent_is_left_alone(tmp_path, state_name, code):
    state, wrapper, first = started(tmp_path, state_name=state_name)
    try:
        with pytest.raises(FactoryError) as refused:
            run_control.reply(state, first["id"], "hello")
        assert refused.value.code == code
        after = runs.read(state, first["id"])
        assert after["restarts"] == 0 and after["child"]["pid"] == first["child"]["pid"] and not after["replies"]
        assert system.process_alive(first["child"]["pid"], first["child"]["start"])
    finally:
        stop(state, wrapper, first["id"])


@pytest.mark.integration
def test_a_reviewer_cannot_be_answered(tmp_path):
    state, wrapper, first = started(tmp_path, role="reviewer")
    try:
        with pytest.raises(FactoryError) as refused:
            run_control.reply(state, first["id"], "hello")
        assert refused.value.code == "role_not_replyable"
        assert runs.read(state, first["id"])["restarts"] == 0
    finally:
        stop(state, wrapper, first["id"])


@pytest.mark.integration
def test_an_old_question_is_stale_even_if_the_agent_still_asks(tmp_path):
    state, wrapper, first = started(tmp_path)
    try:
        with pytest.raises(FactoryError) as refused:
            run_control.reply(state, first["id"], "hello", expect="2026-12-19T09:00:00Z")
        assert refused.value.code == "reply_stale"
        # the launcher decides too, whatever the client checked
        answer = run_control.control(runs.read(state, first["id"]), "reply", "hello", expect={"event_at": "x"})
        assert answer["ok"] is False and answer["error"] == "reply_stale"
        after = runs.read(state, first["id"])
        assert after["restarts"] == 0 and after["child"]["pid"] == first["child"]["pid"]
    finally:
        stop(state, wrapper, first["id"])


@pytest.mark.integration
def test_of_two_simultaneous_replies_one_is_delivered(tmp_path):
    state, wrapper, first = started(tmp_path)
    outcomes, barrier = [], threading.Barrier(2)

    def send(text):
        barrier.wait()
        try:
            run_control.reply(state, first["id"], text, expect="2026-12-19T10:00:00Z")
            outcomes.append("sent")
        except FactoryError as exc:
            outcomes.append(exc.code)

    try:
        threads = [threading.Thread(target=send, args=(f"answer {n}",)) for n in (1, 2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        assert sorted(outcomes) == ["agent_busy", "sent"]
        after = runs.read(state, first["id"])
        assert after["restarts"] == 1 and len(after["replies"]) == 1
    finally:
        stop(state, wrapper, first["id"])


@pytest.mark.integration
@pytest.mark.parametrize("text", ["", "   \n", "x" * 4001, "bell\x07here", "esc\x1b[31m", "nul\x00"])
def test_text_that_cannot_be_sent_is_a_usage_error(tmp_path, text):
    state, wrapper, first = started(tmp_path)
    try:
        with pytest.raises(FactoryError) as refused:
            run_control.reply(state, first["id"], text)
        assert refused.value.code == "usage_error"
        assert text.strip() == "" or text not in refused.value.message
        answer = run_control.control(runs.read(state, first["id"]), "reply", text)  # the launcher says no as well
        assert answer["ok"] is False and answer["error"] == "usage_error"
        assert runs.read(state, first["id"])["restarts"] == 0
    finally:
        stop(state, wrapper, first["id"])


@pytest.mark.integration
def test_the_text_is_never_kept_only_a_masked_excerpt(tmp_path):
    state, wrapper, first = started(tmp_path)
    text = f"{SECRET} " + "long " * 60
    try:
        run_control.reply(state, first["id"], text, by="board")
        file = state / "runs" / f"{first['id']}.json"
        wait_for(lambda: runs.read(state, first["id"])["child"], what="the resumed agent")
        kept = file.read_text(encoding="utf-8")
        assert "hunter2xyz" not in kept and "long " * 30 not in kept
        reply = json.loads(kept)["replies"][0]
        assert reply["by"] == "board" and reply["chars"] == len(text)
        assert len(reply["excerpt"]) <= runs.REPLY_EXCERPT and reply["excerpt"].startswith("password=[redacted]")
        with pytest.raises(FactoryError) as refused:  # the agent is starting now: a refusal never repeats the text
            run_control.reply(state, first["id"], text)
        assert "hunter2xyz" not in refused.value.message and "long" not in refused.value.message
    finally:
        stop(state, wrapper, first["id"])


@pytest.mark.integration
def test_a_batch_program_with_unsafe_characters_is_refused_before_anything_stops(tmp_path, monkeypatch):
    state = tmp_path / "state"
    run = make_run(state, tmp_path, agent_state="asking", session_id="s-1", last_event_at="t1")
    supervisor = launcher.Supervisor(state, run, 1.0)
    supervisor.child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    monkeypatch.setattr(launcher.agents, "program", lambda provider: ["C:\\tools\\claude.cmd"])
    try:
        ask = launcher.Request("reply", "do this & that", expect="t1")
        supervisor.reply(ask)
        assert ask.error == "reply_unsafe"
        assert supervisor.child.poll() is None  # untouched
        after = runs.read(state, run["id"])
        assert after["restarts"] == 0 and after["agent_state"] == "asking" and not after["replies"]
    finally:
        supervisor.child.kill()
        supervisor.child.wait()


@pytest.mark.integration
def test_an_agent_without_a_known_session_is_refused(tmp_path):
    state = tmp_path / "state"
    run = make_run(state, tmp_path, "codex")  # Codex tells its session id later, from a hook
    wrapper = start_waiting_agent(state, run["id"])
    try:
        wait_for(lambda: (r := runs.read(state, run["id"])) and r["child"] and r["control"] and r, what="start")
        runs.update(state, run["id"], lambda r: r.update(agent_state="asking"))
        with pytest.raises(FactoryError) as refused:
            run_control.reply(state, run["id"], "hello")
        assert refused.value.code == "session_unknown"
        answer = run_control.control(runs.read(state, run["id"]), "reply", "hello")
        assert answer["error"] == "session_unknown" and runs.read(state, run["id"])["restarts"] == 0
    finally:
        stop(state, wrapper, run["id"])


def test_a_launcher_that_does_not_know_reply_is_reported_as_unsupported(tmp_path, monkeypatch):
    state = tmp_path / "state"
    run = make_run(state, tmp_path, agent_state="asking", session_id="s-1", role="lead")
    set_liveness(state, run["id"], "alive")
    runs.update(state, run["id"], lambda r: r.update(control={"port": 1, "token": "t"}))
    monkeypatch.setattr(run_control, "control", lambda *a, **k: {"ok": False, "error": "unknown command 'reply'"})
    with pytest.raises(FactoryError) as refused:
        run_control.reply(state, run["id"], "hello")
    assert refused.value.code == "reply_unsupported"


def context(state):
    return lambda: SimpleNamespace(store=SimpleNamespace(root=state))


def test_a_run_that_is_not_alive_is_resumed_in_a_new_run_in_the_old_opener(tmp_path, monkeypatch):
    state = tmp_path / "state"
    run = make_run(state, tmp_path, agent_state="idle", session_id="s-1", last_event_at="t1",
                   terminal={"opener": "manual", "ref": None})
    set_liveness(state, run["id"], "finished")
    openers = []
    monkeypatch.setattr(task_context, "opener", lambda ctx, prefer=None: openers.append(prefer) or terminals.Manual())
    answer = replies.send(state, context(state), run["id"], f"{SECRET} change it", "answer", "board", "t1")
    assert openers == ["manual"]
    assert answer["mode"] == "new_run" and answer["new_run"] != run["id"] and answer["opener"] == "manual"
    assert answer["command"] and answer["new_run"] in answer["command"]
    new = runs.read(state, answer["new_run"])
    assert new["resume_session"] == "s-1" and new["role"] == "lead"
    assert "hunter2xyz" not in json.dumps(new) and "change it" in new["prompt"]
    old = runs.read(state, run["id"])
    assert [(r["by"], r["outcome"]) for r in old["replies"]] == [("board", "new_run")]
    assert "hunter2xyz" not in json.dumps(old)
    # the real prompt waits in the launcher's private side file, as for every run
    assert "hunter2xyz" in (runs.take_prompt(state, answer["new_run"]) or "")


def test_changes_asked_of_a_designer_that_is_not_alive_are_framed_and_not_an_approval(tmp_path, monkeypatch):
    state = tmp_path / "state"
    run = make_run(state, tmp_path, agent_state="idle", session_id="s-1", last_event_at="t1", role="designer")
    set_liveness(state, run["id"], "finished")
    monkeypatch.setattr(task_context, "opener", lambda ctx, prefer=None: terminals.Manual())
    answer = replies.send(state, context(state), run["id"], f"fewer tasks {SECRET}", "changes", "board", "t1")
    new = runs.read(state, answer["new_run"])
    real = runs.take_prompt(state, answer["new_run"]) or ""
    assert "asks for changes from the board" in real and "not an approval" in real and "fewer tasks" in real
    assert "hunter2xyz" not in json.dumps(new) and "fewer tasks" in new["prompt"]
    assert [(r["kind"], r["by"]) for r in runs.read(state, run["id"])["replies"]] == [("changes", "board")]


def test_a_run_that_is_not_alive_needs_a_session_and_still_obeys_the_guards(tmp_path):
    state = tmp_path / "state"
    run = make_run(state, tmp_path, agent_state="ended")
    set_liveness(state, run["id"], "finished")
    with pytest.raises(FactoryError) as refused:
        replies.send(state, context(state), run["id"], "hello")
    assert refused.value.code == "session_unknown"
    runs.update(state, run["id"], lambda r: r.update(session_id="s-1", agent_state="limited"))
    with pytest.raises(FactoryError) as refused:
        replies.send(state, context(state), run["id"], "hello")
    assert refused.value.code == "needs_terminal"
    runs.update(state, run["id"], lambda r: r.update(agent_state="idle", last_event_at="t2"))
    with pytest.raises(FactoryError) as refused:
        replies.send(state, context(state), run["id"], "hello", expect="t1")
    assert refused.value.code == "reply_stale"
    runs.update(state, run["id"], lambda r: r.update(role="reviewer"))
    with pytest.raises(FactoryError) as refused:
        replies.send(state, context(state), run["id"], "hello")
    assert refused.value.code == "role_not_replyable"
    with pytest.raises(FactoryError) as missing:
        replies.send(state, context(state), "nope", "hello")
    assert missing.value.code == "run_not_found"


@pytest.mark.integration
def test_the_cli_reads_the_text_from_stdin_only(tmp_path):
    state = tmp_path / "state"
    run = make_run(state, tmp_path, agent_state="working", session_id="s-1")
    set_liveness(state, run["id"], "alive")
    env = fake_environment(state)
    base = [sys.executable, "-m", "swfactory", "agent", "reply", run["id"], "--json"]
    refused = subprocess.run([*base, "--stdin"], env=env, input="hello", capture_output=True, text=True,
                             encoding="utf-8", timeout=60)
    assert refused.returncode != 0 and json.loads(refused.stdout)["error"]["code"] == "agent_busy"
    assert "hello" not in refused.stdout + refused.stderr
    without = subprocess.run(base, env=env, input="hello", capture_output=True, text=True, encoding="utf-8",
                             timeout=60)
    assert without.returncode == 2
    empty = subprocess.run([*base, "--stdin"], env=env, input="", capture_output=True, text=True, encoding="utf-8",
                           timeout=60)
    assert json.loads(empty.stdout)["error"]["code"] == "usage_error"
