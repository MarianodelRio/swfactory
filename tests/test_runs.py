"""Run records: ids, atomic masked writes, private mode, liveness and the hook events."""

import json
import os
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta

import pytest

from swfactory.core import system
from swfactory.core.output import FactoryError
from swfactory.store import runs

SUBJECT = {"kind": "task", "id": "CHG-0012-01"}


def create(root, **kw):
    args = {"subject": SUBJECT, "role": "lead", "provider": "claude", "prompt": "go", "cwd": "/w", "title": "t"}
    return runs.create(root, **{**args, **kw})


def test_create_writes_every_field_and_numbers_ids_per_subject_and_role(tmp_path):
    first = create(tmp_path)
    assert first["id"] == "CHG-0012-01-lead-1" and first["schema_version"] == 1
    assert first["status"] == "created" and first["wrapper"] is None and first["restarts"] == 0
    assert {"review_id", "attempt", "model", "effort", "control", "session_id", "transcript_path", "agent_state",
            "last_event", "last_event_at", "last_message", "notification", "error", "terminal", "exit_code",
            "signal", "end_reason", "started_at", "ended_at", "child"} <= set(first)
    assert create(tmp_path)["id"] == "CHG-0012-01-lead-2"
    assert create(tmp_path, role="reviewer")["id"] == "CHG-0012-01-reviewer-1"
    idea = create(tmp_path, subject={"kind": "idea", "id": "idea-3"}, role="designer")
    assert idea["id"] == "idea-3-designer-1"
    assert [r["id"] for r in runs.list_runs(tmp_path)] == [
        "CHG-0012-01-lead-1", "CHG-0012-01-lead-2", "CHG-0012-01-reviewer-1", "idea-3-designer-1"]
    assert [r["id"] for r in runs.list_runs(tmp_path, {"kind": "idea", "id": "idea-3"})] == ["idea-3-designer-1"]


def test_parallel_creates_never_share_an_id(tmp_path):
    made: list[str] = []
    threads = [threading.Thread(target=lambda: made.append(create(tmp_path)["id"])) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(set(made)) == 6


def test_read_missing_and_invalid_ids(tmp_path):
    assert runs.read(tmp_path, "nope-1") is None
    with pytest.raises(FactoryError) as exc:
        runs.read(tmp_path, "../escape")
    assert exc.value.code == "invalid_run_id"
    with pytest.raises(FactoryError) as exc:
        runs.update(tmp_path, "nope-1", lambda run: None)
    assert exc.value.code == "run_not_found"


def test_update_applies_the_function_and_failure_changes_nothing(tmp_path):
    run = create(tmp_path)

    def boom(r):
        r["status"] = "running"
        raise RuntimeError("no")

    with pytest.raises(RuntimeError):
        runs.update(tmp_path, run["id"], boom)
    assert runs.read(tmp_path, run["id"])["status"] == "created"
    assert runs.update(tmp_path, run["id"], lambda r: r.update(status="starting"))["status"] == "starting"


def test_every_string_is_masked_but_the_control_token_is_kept(tmp_path):
    secret = "ghp_" + "a" * 36
    run = create(tmp_path, prompt=f"use token {secret}")
    assert secret not in (tmp_path / "runs" / f"{run['id']}.json").read_text()
    token = "0123456789abcdef0123456789abcdef"
    done = runs.update(tmp_path, run["id"], lambda r: r.update(control={"port": 1, "token": token},
                                                                last_message=f"key {secret}"))
    assert done["control"]["token"] == token and secret not in json.dumps(done)


@pytest.mark.skipif(os.name == "nt", reason="Windows has no file modes")
def test_the_record_is_private(tmp_path):
    run = create(tmp_path)
    runs.update(tmp_path, run["id"], lambda r: r.update(status="starting"))
    assert (tmp_path / "runs" / f"{run['id']}.json").stat().st_mode & 0o777 == 0o600


def test_updates_from_many_threads_do_not_lose_any(tmp_path):
    run = create(tmp_path)
    threads = [threading.Thread(target=lambda: runs.update(tmp_path, run["id"], lambda r: r.update(
        restarts=r["restarts"] + 1))) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert runs.read(tmp_path, run["id"])["restarts"] == 8


def alive_wrapper():
    return {"pid": os.getpid(), "start": system.process_start(os.getpid())}


@pytest.mark.integration
@pytest.mark.parametrize(("status", "wrapper", "age", "expected"), [
    ("finished", "alive", 0, "finished"),
    ("running", "alive", 0, "alive"),
    ("starting", "alive", 0, "alive"),
    ("running", "reused", 0, "finished"),  # the pid runs, but it is another process now
    ("running", "dead", 0, "finished"),
    ("created", None, 5, "unknown"),
    ("created", None, 121, "finished"),  # nobody ever started it
    ("starting", None, 5, "unknown"),
])
def test_liveness_table(tmp_path, status, wrapper, age, expected):
    run = create(tmp_path)
    run["status"] = status
    run["created_at"] = (datetime.now(UTC) - timedelta(seconds=age)).strftime("%Y-%m-%dT%H:%M:%SZ")
    if wrapper == "alive":
        run["wrapper"] = alive_wrapper()
    elif wrapper == "reused":
        run["wrapper"] = {"pid": os.getpid(), "start": "1"}
    elif wrapper == "dead":
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        start = system.process_start(dead.pid) or "1"
        dead.wait()
        run["wrapper"] = {"pid": dead.pid, "start": start}
    assert runs.liveness(run) == expected


def test_liveness_never_writes(tmp_path):
    run = create(tmp_path)
    run["status"], run["wrapper"] = "running", {"pid": 2**22 + 5, "start": "1"}
    assert runs.liveness(run) == "finished"


@pytest.mark.parametrize(("event", "payload", "state"), [
    ("SessionStart", {}, "starting"),
    ("UserPromptSubmit", {}, "working"), ("PreToolUse", {}, "working"), ("PostToolUse", {}, "working"),
    ("SubagentStart", {"agent_type": "Explore"}, "working"), ("SubagentStop", {"agent_type": "Plan"}, "working"),
    ("PermissionRequest", {}, "waiting"),
    ("Notification", {"notification_type": "permission_prompt"}, "waiting"),
    ("Notification", {"notification_type": "elicitation_dialog"}, "waiting"),
    ("Notification", {"notification_type": "agent_needs_input"}, "waiting"),
    ("Notification", {"notification_type": "idle_prompt"}, "idle"),
    ("Stop", {}, "idle"), ("Interrupt", {}, "idle"),
    ("StopFailure", {"error": "rate_limit"}, "limited"), ("StopFailure", {"error": "server_error"}, "error"),
    ("StopFailure", {}, "error"), ("Notification", {"notification_type": "quota_auto_resume_fired"}, "working"),
    ("SessionEnd", {}, "idle"),
])
def test_event_states(tmp_path, event, payload, state):
    run = create(tmp_path)
    runs.record_event(tmp_path, run["id"], event, payload)
    done = runs.read(tmp_path, run["id"])
    assert done["agent_state"] == state and done["last_event"] == event and done["last_event_at"]


def test_event_details(tmp_path):
    run = create(tmp_path)
    runs.record_event(tmp_path, run["id"], "UserPromptSubmit", {"session_id": "abc", "transcript_path": "/t.jsonl"})
    runs.record_event(tmp_path, run["id"], "PreToolUse", {"session_id": "other"})
    done = runs.read(tmp_path, run["id"])
    assert done["session_id"] == "abc" and done["transcript_path"] == "/t.jsonl"  # the first session id stays
    runs.record_event(tmp_path, run["id"], "Notification", {"notification_type": "other", "message": "hello"})
    done = runs.read(tmp_path, run["id"])
    assert done["agent_state"] == "working" and done["notification"] == "hello"  # unknown kinds keep the state
    secret = "ghp_" + "b" * 36
    runs.record_event(tmp_path, run["id"], "Stop", {"last_assistant_message": f"{secret} " + "x" * 400})
    done = runs.read(tmp_path, run["id"])
    assert secret not in done["last_message"] and len(done["last_message"]) <= 300
    runs.record_event(tmp_path, run["id"], "StopFailure", {"error": "rate_limit"})
    assert runs.read(tmp_path, run["id"])["error"] == "rate_limit"
    runs.record_event(tmp_path, run["id"], "UserPromptSubmit", {})
    assert runs.read(tmp_path, run["id"])["error"] is None
    runs.record_event(tmp_path, run["id"], "SomethingNew", {})
    done = runs.read(tmp_path, run["id"])
    assert done["last_event"] == "SomethingNew" and done["agent_state"] == "working"


def test_subagents_are_recorded_and_capped(tmp_path):
    run = create(tmp_path)
    runs.record_event(tmp_path, run["id"], "SubagentStart", {"agent_id": "a1", "agent_type": "Explore"})
    started = runs.read(tmp_path, run["id"])["subagents"]
    assert [(s["id"], s["type"], s["ended"], s["last"]) for s in started] == [("a1", "Explore", None, None)]
    assert started[0]["started"]
    secret = "ghp_" + "c" * 36
    runs.record_event(tmp_path, run["id"], "SubagentStop", {"agent_id": "a1", "agent_type": "Explore",
                                                            "last_assistant_message": f"found {secret}"})
    done = runs.read(tmp_path, run["id"])["subagents"]
    assert len(done) == 1 and done[0]["ended"] and "found" in done[0]["last"] and secret not in done[0]["last"]
    runs.record_event(tmp_path, run["id"], "SubagentStart", {"agent_id": "", "agent_type": "Explore"})
    runs.record_event(tmp_path, run["id"], "SubagentStart", {"agent_id": "own", "agent_type": ""})
    assert len(runs.read(tmp_path, run["id"])["subagents"]) == 1  # no id or no type: not a subagent of ours
    for number in range(runs.SUBAGENT_LIMIT + 5):
        runs.record_event(tmp_path, run["id"], "SubagentStart", {"agent_id": f"n{number}", "agent_type": "Plan"})
    kept = runs.read(tmp_path, run["id"])["subagents"]
    assert len(kept) == runs.SUBAGENT_LIMIT and kept[-1]["id"] == f"n{runs.SUBAGENT_LIMIT + 4}"


def test_a_helper_without_a_type_does_not_wake_an_idle_agent(tmp_path):
    run = create(tmp_path)
    runs.record_event(tmp_path, run["id"], "Stop", {})
    runs.record_event(tmp_path, run["id"], "SubagentStop", {"agent_id": "x", "agent_type": ""})
    assert runs.read(tmp_path, run["id"])["agent_state"] == "idle"


def test_a_usage_limit_is_limited_and_keeps_the_error_text(tmp_path):
    run = create(tmp_path)
    runs.record_event(tmp_path, run["id"], "StopFailure",
                      {"error": "rate_limit", "last_assistant_message": "API Error: Rate limit reached"})
    done = runs.read(tmp_path, run["id"])
    assert (done["agent_state"], done["error"], done["last_message"]) == (
        "limited", "rate_limit", "API Error: Rate limit reached")


def test_for_subject_lists_the_runs_of_one_task(tmp_path):
    mine = create(tmp_path)
    runs.create(tmp_path, {"kind": "task", "id": "CHG-9999-01"}, "lead", "claude", "p", str(tmp_path), "t")
    assert [r["id"] for r in runs.for_subject(tmp_path, "task", mine["subject"]["id"])] == [mine["id"]]


def test_a_hook_after_the_end_does_not_revive_the_agent(tmp_path):
    run = create(tmp_path)
    runs.update(tmp_path, run["id"], lambda r: r.update(status="finished", agent_state="ended"))
    before = runs.read(tmp_path, run["id"])
    runs.record_event(tmp_path, run["id"], "PostToolUse", {"transcript_path": "/t.jsonl", "session_id": "other"})
    assert runs.read(tmp_path, run["id"]) == before


def test_old_prompt_files_of_runs_that_will_never_start_are_swept(tmp_path):
    import os
    import time

    from swfactory.store import runs

    state = tmp_path / "state"
    subject = {"kind": "task", "id": "CHG-0012-01"}
    done = runs.create(state, subject, "lead", "claude", "p", str(tmp_path), "t")
    waiting = runs.create(state, subject, "lead", "claude", "p", str(tmp_path), "t")
    fresh = runs.create(state, subject, "lead", "claude", "p", str(tmp_path), "t")
    runs.update(state, done["id"], lambda r: r.update(status="finished"))
    old = time.time() - runs.CREATED_GRACE_SECONDS - 5
    for run in (done, fresh):
        runs.put_prompt(state, run["id"], "secret prompt")
        runs.put_long_prompt(state, run["id"], "long prompt")
    runs.put_prompt(state, "ghost-lead-1", "secret prompt")
    runs.put_long_prompt(state, "ghost-lead-1", "long prompt")
    runs.put_prompt(state, waiting["id"], "secret prompt")
    runs.put_long_prompt(state, waiting["id"], "long prompt")
    for name in (done["id"], "ghost-lead-1", waiting["id"]):
        os.utime(state / "runs" / f"{name}.prompt", (old, old))
        os.utime(state / "runs" / f"{name}.prompt.md", (old, old))
    runs.create(state, subject, "reviewer", "claude", "p", str(tmp_path), "t")  # any new run sweeps
    left = sorted(p.stem for p in (state / "runs").glob("*.prompt"))
    left_long = sorted(p.name.removesuffix(".prompt.md") for p in (state / "runs").glob("*.prompt.md"))
    # a finished run's and a missing run's file went; a run still within its grace keeps its file
    assert left == sorted([waiting["id"], fresh["id"]])
    assert left_long == sorted([waiting["id"], fresh["id"]])


def test_abandon_ends_a_run_that_never_started_and_leaves_others(tmp_path):
    from swfactory.store import runs

    state = tmp_path / "state"
    subject = {"kind": "task", "id": "CHG-0012-01"}
    waiting = runs.create(state, subject, "lead", "claude", "p", str(tmp_path), "t")
    runs.put_prompt(state, waiting["id"], "x")
    runs.abandon(state, waiting["id"])
    ended = runs.read(state, waiting["id"])
    assert (ended["status"], ended["end_reason"]) == ("finished", "launch_failed")
    assert not (state / "runs" / f"{waiting['id']}.prompt").exists()
    running = runs.create(state, subject, "lead", "claude", "p", str(tmp_path), "t")
    runs.update(state, running["id"], lambda r: r.update(status="running"))
    runs.abandon(state, running["id"])
    assert runs.read(state, running["id"])["status"] == "running"


def state_after(tmp_path, before, event, payload=None):
    run = create(tmp_path)
    runs.update(tmp_path, run["id"], lambda r: r.update(agent_state=before))
    runs.record_event(tmp_path, run["id"], event, payload or {})
    return runs.read(tmp_path, run["id"])["agent_state"]


@pytest.mark.parametrize("before", ["waiting", "asking", "limited", "error"])
def test_idle_reminders_and_subagent_events_leave_a_person_state_alone(tmp_path, before):
    assert state_after(tmp_path, before, "Notification", {"notification_type": "idle_prompt"}) == before
    assert state_after(tmp_path, before, "SubagentStart", {"agent_type": "Explore", "agent_id": "a"}) == before
    assert state_after(tmp_path, before, "SubagentStop", {"agent_type": "Explore", "agent_id": "a"}) == before


@pytest.mark.parametrize("before", [None, "starting", "working", "idle"])
def test_idle_prompt_and_subagents_still_move_the_other_states(tmp_path, before):
    assert state_after(tmp_path, before, "Notification", {"notification_type": "idle_prompt"}) == "idle"
    assert state_after(tmp_path, before, "SubagentStart", {"agent_type": "Explore", "agent_id": "a"}) == "working"


def test_session_end_of_a_running_agent_is_idle_not_ended(tmp_path):
    assert state_after(tmp_path, "working", "SessionEnd") == "idle"
    run = create(tmp_path)
    runs.update(tmp_path, run["id"], lambda r: r.update(status="finished", agent_state="ended"))
    runs.record_event(tmp_path, run["id"], "SessionEnd", {})
    assert runs.read(tmp_path, run["id"])["agent_state"] == "ended"


@pytest.mark.parametrize("error, state", [("server_error", "error"), ("rate_limit", "limited")])
def test_session_end_keeps_a_failed_agent_failed_until_it_works_again(tmp_path, error, state):
    run = create(tmp_path)
    runs.record_event(tmp_path, run["id"], "StopFailure", {"error": error})
    runs.record_event(tmp_path, run["id"], "SessionEnd", {})
    ended = runs.read(tmp_path, run["id"])
    assert (ended["agent_state"], ended["error"], ended["last_event"]) == (state, error, "SessionEnd")
    runs.record_event(tmp_path, run["id"], "UserPromptSubmit", {})
    again = runs.read(tmp_path, run["id"])
    assert (again["agent_state"], again["error"]) == ("working", None)


@pytest.mark.parametrize("message, asks", [
    ("Which database do you want?", True),
    ("I changed the parser.\n\nShall I also update the docs? Tell me.", True),
    ("¿Quieres que siga con el segundo cambio", True),
    ("Which one?\n\n1. Postgres\n2. SQLite", True),
    ("Done. The tests pass and the parser is fixed.", False),
    ("Why did it fail? Because the lock was stale.\n\nI fixed it and all tests pass.", False),
    ("", False), (None, False),
])
def test_a_question_is_told_from_a_statement(message, asks):
    assert runs.asks_question(message) is asks


def test_a_turn_that_ends_with_a_question_asks_you_and_one_that_ends_with_work_finished(tmp_path):
    run = create(tmp_path)
    runs.record_event(tmp_path, run["id"], "Stop", {"last_assistant_message": "All done. Tests pass."})
    done = runs.read(tmp_path, run["id"])
    assert (done["agent_state"], done["question"]) == ("idle", None)
    runs.record_event(tmp_path, run["id"], "UserPromptSubmit", {})
    secret = "ghp_" + "c" * 36
    runs.record_event(tmp_path, run["id"], "Stop", {"last_assistant_message": f"Notes.\n\nUse {secret} or the key? "})
    done = runs.read(tmp_path, run["id"])
    assert done["agent_state"] == "asking" and done["question"].startswith("Use ") and secret not in done["question"]
    runs.record_event(tmp_path, run["id"], "Notification", {"notification_type": "idle_prompt"})
    assert runs.read(tmp_path, run["id"])["agent_state"] == "asking"  # the idle reminder changes nothing
    runs.record_event(tmp_path, run["id"], "UserPromptSubmit", {})  # the person answered
    done = runs.read(tmp_path, run["id"])
    assert (done["agent_state"], done["question"]) == ("working", None)


def test_a_designer_asks_and_a_reviewer_does_not(tmp_path):
    designer = create(tmp_path, role="designer", subject={"kind": "idea", "id": "i-1"})
    reviewer = create(tmp_path, role="reviewer")
    for run in (designer, reviewer):
        runs.record_event(tmp_path, run["id"], "Stop", {"last_assistant_message": "Should I go on?"})
    assert runs.read(tmp_path, designer["id"])["agent_state"] == "asking"
    assert runs.read(tmp_path, reviewer["id"])["agent_state"] == "idle"


@pytest.mark.parametrize("event", ["PermissionRequest", "PreToolUse"])
@pytest.mark.parametrize("tool_name", ["AskUserQuestion", "request_user_input", "ask_question"])
def test_a_question_tool_asks_for_sure_and_a_permission_only_waits(tmp_path, event, tool_name):
    run = create(tmp_path)
    ask = {"tool_name": tool_name, "tool_input": {"questions": [{"question": "Which   branch?"}]}}
    runs.record_event(tmp_path, run["id"], event, ask)
    done = runs.read(tmp_path, run["id"])
    assert (done["agent_state"], done["question"]) == ("asking", "Which branch?")
    runs.record_event(tmp_path, run["id"], "Notification", {"notification_type": "permission_prompt", "message": "m"})
    assert runs.read(tmp_path, run["id"])["agent_state"] == "asking"  # its dialog is the same question
    runs.record_event(tmp_path, run["id"], "PostToolUse", {})
    assert runs.read(tmp_path, run["id"])["agent_state"] == "working"
    other = create(tmp_path)
    runs.record_event(tmp_path, other["id"], "PermissionRequest", {"tool_name": "Bash", "tool_input": {}})
    assert runs.read(tmp_path, other["id"])["agent_state"] == "waiting"


@pytest.mark.parametrize("error", [
    "oauth_org_not_allowed", "authentication_failed", "billing_error", "account_on_hold", "cloud_credential_error",
])
def test_account_errors_record_error_kind_and_clear_on_work(tmp_path, error):
    assert error in runs.ACCOUNT_ERRORS
    run = create(tmp_path)
    runs.record_event(tmp_path, run["id"], "StopFailure", {
        "error": error, "last_assistant_message": "Your account cannot be used",
    })
    failed = runs.read(tmp_path, run["id"])
    assert (failed["agent_state"], failed["error"], failed["error_kind"]) == ("error", error, "account")
    assert failed["last_message"] == "Your account cannot be used"
    runs.record_event(tmp_path, run["id"], "SessionEnd", {})
    assert runs.read(tmp_path, run["id"])["error_kind"] == "account"
    runs.record_event(tmp_path, run["id"], "UserPromptSubmit", {})
    again = runs.read(tmp_path, run["id"])
    assert (again["agent_state"], again["error"], again.get("error_kind")) == ("working", None, None)


@pytest.mark.parametrize("error", ["server_error", "rate_limit"])
def test_non_account_errors_have_no_account_error_kind(tmp_path, error):
    run = create(tmp_path)
    runs.record_event(tmp_path, run["id"], "StopFailure", {"error": error})
    assert runs.read(tmp_path, run["id"]).get("error_kind") is None


def test_list_runs_skips_stray_non_run_id_files(tmp_path):
    run = create(tmp_path)
    (tmp_path / "runs" / f"._{run['id']}.json").write_bytes(b"\x00\x05\x16\x07")
    assert [r["id"] for r in runs.list_runs(tmp_path)] == [run["id"]]


def test_list_runs_and_indexes_skip_mcp_side_files(tmp_path):
    run = create(tmp_path)
    runs.put_mcp_config(tmp_path, run["id"], '{"mcpServers": {}}')
    assert [r["id"] for r in runs.list_runs(tmp_path)] == [run["id"]]
    assert [r["id"] for r in runs.list_runs(tmp_path, SUBJECT)] == [run["id"]]
    assert [r["id"] for r in runs.for_subject(tmp_path, SUBJECT["kind"], SUBJECT["id"])] == [run["id"]]
    assert [r["id"] for r in runs.by_subject(tmp_path)[(SUBJECT["kind"], SUBJECT["id"])]] == [run["id"]]

    warm = tmp_path / "warm"
    warm_run = create(warm)
    assert [r["id"] for r in runs.by_subject(warm)[(SUBJECT["kind"], SUBJECT["id"])]] == [warm_run["id"]]
    runs.put_mcp_config(warm, warm_run["id"], '{"mcpServers": {}}')
    assert [r["id"] for r in runs.by_subject(warm)[(SUBJECT["kind"], SUBJECT["id"])]] == [warm_run["id"]]


def test_list_runs_and_read_ignore_non_run_json_files(tmp_path):
    run = create(tmp_path)
    (tmp_path / "runs" / "X-1.json").write_text('{"mcpServers": {}}', encoding="utf-8")
    (tmp_path / "runs" / "X-2.json").write_text("[1, 2, 3]", encoding="utf-8")
    assert runs.read(tmp_path, "X-1") is None
    assert runs.read(tmp_path, "X-2") is None
    assert [r["id"] for r in runs.list_runs(tmp_path)] == [run["id"]]


def test_by_subject_caches_unchanged_run_files(tmp_path, monkeypatch):
    r1 = create(tmp_path, subject={"kind": "task", "id": "CHG-1.1"})
    r2 = create(tmp_path, subject={"kind": "task", "id": "CHG-1.2"})
    runs.update(tmp_path, r1["id"], lambda r: {**r, "status": "finished", "ended_at": "2026-10-01T10:00:00Z"})

    reads: list[str] = []
    real_read = runs.read

    def counted_read(root, run_id):
        reads.append(run_id)
        return real_read(root, run_id)

    monkeypatch.setattr(runs, "read", counted_read)
    first = runs.by_subject(tmp_path)
    assert set(first) == {("task", "CHG-1.1"), ("task", "CHG-1.2")}
    assert len(reads) == 2

    reads.clear()
    second = runs.by_subject(tmp_path)
    assert second == first
    assert reads == []

    # Modifying one run re-reads only that run; deleting a run removes it from the index.
    runs.update(tmp_path, r2["id"], lambda r: {**r, "status": "finished", "ended_at": "2026-10-01T10:05:00Z"})
    reads.clear()
    third = runs.by_subject(tmp_path)
    assert third[("task", "CHG-1.2")][0]["status"] == "finished"
    assert reads == [r2["id"]]

    (tmp_path / "runs" / f"{r1['id']}.json").unlink()
    reads.clear()
    fourth = runs.by_subject(tmp_path)
    assert ("task", "CHG-1.1") not in fourth
    assert reads == []


def test_is_idle_checks_liveness_agent_state_and_subagents(tmp_path):
    from launcher_support import set_liveness

    run = create(tmp_path)
    assert runs.is_idle(run) is False  # created / unknown

    set_liveness(tmp_path, run["id"], "alive")
    assert runs.is_idle(runs.read(tmp_path, run["id"])) is False  # agent_state is None

    for busy in ("starting", "working", "waiting", "asking", "limited", "error"):
        runs.update(tmp_path, run["id"], lambda r, s=busy: r.update(agent_state=s, subagents=[]))
        assert runs.is_idle(runs.read(tmp_path, run["id"])) is False

    for idle_state in ("idle", "ended"):
        runs.update(tmp_path, run["id"], lambda r, s=idle_state: r.update(agent_state=s, subagents=[]))
        assert runs.is_idle(runs.read(tmp_path, run["id"])) is True

    # An open subagent keeps the run busy even when agent_state is idle, until it counts as abandoned
    runs.update(tmp_path, run["id"], lambda r: r.update(
        agent_state="idle",
        subagents=[{"id": "s1", "type": "Explore", "started": "2026-10-01T10:00:00Z", "ended": None, "last": None}],
    ))
    soon, late = datetime(2026, 10, 1, 10, 44, tzinfo=UTC), datetime(2026, 10, 1, 10, 45, tzinfo=UTC)
    assert runs.has_open_subagent(runs.read(tmp_path, run["id"]), soon) is True
    assert runs.is_idle(runs.read(tmp_path, run["id"]), soon) is False
    assert runs.is_idle(runs.read(tmp_path, run["id"]), late) is True

    # Once the subagent ends, the run is idle again
    runs.update(tmp_path, run["id"], lambda r: r.update(
        subagents=[{"id": "s1", "type": "Explore", "started": "2026-10-01T10:00:00Z",
                    "ended": "2026-10-01T10:01:00Z", "last": None}],
    ))
    assert runs.is_idle(runs.read(tmp_path, run["id"])) is True

    # A finished run is not alive, so is_idle is False
    set_liveness(tmp_path, run["id"], "finished")
    assert runs.is_idle(runs.read(tmp_path, run["id"])) is False


def test_session_start_updates_session_id_after_clear(tmp_path):
    run = create(tmp_path)
    runs.update(tmp_path, run["id"], lambda r: r.update(session_id="first"))
    runs.record_event(tmp_path, run["id"], "SessionStart", {"session_id": "first", "source": "startup"})
    runs.record_event(tmp_path, run["id"], "SessionStart",
                      {"session_id": "after-clear", "source": "clear", "transcript_path": "/x/after-clear.jsonl"})
    now = runs.read(tmp_path, run["id"])
    assert (now["session_id"], now["transcript_path"]) == ("after-clear", "/x/after-clear.jsonl")


def test_create_records_unmasked_prompt_digest_and_swfactory_version(tmp_path):
    import hashlib

    from swfactory import __version__

    secret = "ghp_" + "a" * 36
    prompt = f"run with {secret}"
    expected_digest = "sha256:" + hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:16]

    run = create(tmp_path, prompt=prompt)
    assert secret not in run["prompt"]
    assert run["prompt_digest"] == expected_digest
    assert run["swfactory_version"] == __version__

    # Overwriting prompt with an excerpt (as replies/redesigns do) keeps the launch prompt_digest
    runs.update(tmp_path, run["id"], lambda r: r.update(prompt="short excerpt"))
    assert runs.read(tmp_path, run["id"])["prompt_digest"] == expected_digest


@pytest.mark.integration
@pytest.mark.skipif(os.name == "nt", reason="POSIX flock probe")
def test_liveness_uses_alive_lock_when_pid_is_invisible(tmp_path, monkeypatch):
    run = create(tmp_path)
    alive = runs.alive_path(tmp_path, run["id"])
    runs.update(tmp_path, run["id"], lambda r: r.update(
        status="running", wrapper={"pid": 999999, "start": "1", "alive": str(alive)}))
    alive.parent.mkdir(parents=True, exist_ok=True)
    holder = subprocess.Popen(
        [sys.executable, "-c",
         "import fcntl, pathlib, sys; "
         "f = pathlib.Path(sys.argv[1]).open('a+b'); "
         "fcntl.flock(f, fcntl.LOCK_EX); "
         "print('ready', flush=True); "
         "sys.stdin.readline()",
         str(alive)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "ready"
        monkeypatch.setattr(system, "process_start", lambda pid: None)
        loaded = runs.read(tmp_path, run["id"])
        assert runs.liveness(loaded) == "alive"
    finally:
        holder.kill()
        holder.wait()
    assert runs.liveness(runs.read(tmp_path, run["id"])) == "finished"


def test_liveness_without_alive_file_keeps_pid_behavior(tmp_path):
    run = create(tmp_path)
    runs.update(tmp_path, run["id"], lambda r: r.update(
        status="running", wrapper={"pid": os.getpid(), "start": system.process_start(os.getpid())},
    ))
    assert not runs.alive_path(tmp_path, run["id"]).exists()
    assert runs.liveness(runs.read(tmp_path, run["id"])) == "alive"
    runs.update(tmp_path, run["id"], lambda r: r.update(wrapper={"pid": os.getpid(), "start": "wrong"}))
    assert runs.liveness(runs.read(tmp_path, run["id"])) == "finished"


@pytest.mark.skipif(os.name == "nt", reason="POSIX flock probe")
def test_sweep_prompts_cleans_finished_alive_files_and_keeps_live_ones(tmp_path):
    live = create(tmp_path)
    done = create(tmp_path)
    live_alive = runs.alive_path(tmp_path, live["id"])
    runs.update(tmp_path, live["id"], lambda r: r.update(
        status="running", wrapper={"pid": 999999, "start": "1", "alive": str(live_alive)}))
    runs.update(tmp_path, done["id"], lambda r: r.update(status="finished"))
    done_alive = runs.alive_path(tmp_path, done["id"])
    old = 1_000_000_000.0
    with system.try_lock(live_alive) as acquired:
        assert acquired is True
        done_alive.write_bytes(b"")
        os.utime(live_alive, (old, old))
        os.utime(done_alive, (old, old))
        runs.sweep_prompts(tmp_path)
        assert live_alive.exists()
        assert not done_alive.exists()


def test_sweep_prompts_cleans_finished_mcp_side_files_and_keeps_live_ones(tmp_path):
    live = create(tmp_path)
    done = create(tmp_path)
    runs.update(tmp_path, live["id"], lambda r: r.update(
        status="running", wrapper={"pid": os.getpid(), "start": system.process_start(os.getpid())}))
    runs.update(tmp_path, done["id"], lambda r: r.update(status="finished"))
    live_mcp = runs.put_mcp_config(tmp_path, live["id"], '{"mcpServers": {}}')
    done_mcp = runs.put_mcp_config(tmp_path, done["id"], '{"mcpServers": {}}')
    old = 1_000_000_000.0
    os.utime(live_mcp, (old, old))
    os.utime(done_mcp, (old, old))
    runs.sweep_prompts(tmp_path)
    assert live_mcp.exists()
    assert not done_mcp.exists()
