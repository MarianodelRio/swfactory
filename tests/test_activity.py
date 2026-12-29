import json
import os
import re
import time
from pathlib import Path

import pytest
from launcher_support import set_liveness
from test_improve_extract import write

from swfactory.adapters.agents import claude as claude_adapter
from swfactory.adapters.agents import codex as codex_adapter
from swfactory.app import activity
from swfactory.store import runs

WORKSPACE = Path("/work/repo-CHG-0012-01")


def test_missing_sources_are_empty_not_errors(tmp_path):
    assert claude_adapter.Claude().subagents(tmp_path, WORKSPACE) == []
    assert codex_adapter.sessions(tmp_path, WORKSPACE) == []


def claude_subagent(home, agent, finished, description="Find the helpers"):
    folder = home / ".claude/projects" / re.sub(r"[^A-Za-z0-9]", "-", str(WORKSPACE)) / "session-1/subagents"
    meta = {"agentType": "Explore", "description": description, "finished": finished}
    write(folder / f"agent-{agent}.meta.json", meta)
    write(folder / f"agent-{agent}.jsonl", json.dumps({"timestamp": "2026-10-18T09:08:26.123Z"}) + "\n")


def test_claude_subagents_of_the_workspace(tmp_path):
    claude_subagent(tmp_path, "b2", finished=False)
    [sub] = claude_adapter.Claude().subagents(tmp_path, WORKSPACE)
    assert (sub["id"], sub["type"], sub["label"], sub["running"]) == ("b2", "Explore", "Find the helpers", True)
    assert sub["started"] == "2026-10-18T09:08:26Z"
    assert claude_adapter.Claude().subagents(tmp_path, Path("/elsewhere")) == []


def test_codex_sessions_of_the_workspace(tmp_path):
    folder = tmp_path / ".codex/sessions/2026/10/18"

    def rollout(name, cwd, source):
        return write(folder / f"rollout-{name}.jsonl",
                     json.dumps({"type": "session_meta", "payload": {"id": name, "cwd": cwd, "source": source}}) + "\n")

    rollout("main", str(WORKSPACE), "cli")
    rollout("sub", str(WORKSPACE), {"subagent": {"parent": "main"}})
    rollout("other", "/elsewhere", "cli")
    old = rollout("old", str(WORKSPACE), "cli")
    os.utime(old, (time.time() - 10 * 86400,) * 2)
    found = {s["id"]: s["subagent"] for s in codex_adapter.sessions(tmp_path, WORKSPACE)}
    assert found == {"main": False, "sub": True}


def record(run="lead-1", attempt=1, workspace=WORKSPACE):
    return {"attempts": [{"id": attempt, "run": run}], "workspace": {"orca_id": f"r::{workspace}"}}


def make(state, role="lead", attempt=1, liveness="alive", **fields):
    run = runs.create(state, {"kind": "task", "id": "CHG-0012-01"}, role, "claude", "p", str(WORKSPACE), f"t-{role}",
                      "opus", None, None, attempt)
    runs.update(state, run["id"], lambda r: r.update(fields) if fields else None)
    set_liveness(state, run["id"], liveness)
    return run["id"]


def test_runs_come_from_the_run_records_with_their_hook_states(tmp_path):
    state = tmp_path / "state"
    make(state, attempt=1, liveness="finished", agent_state="working")  # an older attempt's lead: not listed
    lead = make(state, attempt=2, agent_state="waiting", notification="Claude needs your permission to use Bash",
                last_event_at="2026-12-13T10:00:00Z")
    reviewer = make(state, "reviewer", attempt=2, agent_state="idle", last_message="LGTM")
    make(state, "reviewer", attempt=1, liveness="finished")  # a past round's reviewer: not listed
    found = activity.runs("CHG-0012-01", record(lead, 2), tmp_path, state)
    agents = [(r["run"], r["role"], r["state"], r["detail"]) for r in found if r["kind"] == "agent"]
    assert agents == [(lead, "lead", "waiting", "Claude needs your permission to use Bash"),
                      (reviewer, "reviewer", "idle", "LGTM")]
    assert found[0]["last_activity"] == "2026-12-13T10:00:00Z" and found[0]["provider"] == "claude"
    needing = activity.needing(found)
    assert needing and needing["state"] == "waiting"


def test_an_agent_that_is_gone_is_ended_stopped_or_not_started_never_waiting(tmp_path):
    state = tmp_path / "state"
    lead = make(state, liveness="finished", agent_state="waiting")
    [found] = activity.runs("CHG-0012-01", record(lead), tmp_path, state)
    assert found["state"] == "ended" and activity.needing([found]) is None
    runs.update(state, lead, lambda r: r.update(end_reason="stopped"))
    assert activity.runs("CHG-0012-01", record(lead), tmp_path, state)[0]["state"] == "stopped"
    runs.update(state, lead, lambda r: r.update(end_reason="launch_failed"))
    assert activity.runs("CHG-0012-01", record(lead), tmp_path, state)[0]["state"] == "launch_failed"


@pytest.mark.parametrize(("state_name", "needs"), [("working", False), ("idle", False), ("starting", False),
                                                    ("waiting", True), ("limited", True), ("error", True)])
def test_which_states_need_you(tmp_path, state_name, needs):
    state = tmp_path / "state"
    make(state, agent_state=state_name)
    found = activity.runs("CHG-0012-01", record(), tmp_path, state)
    assert (activity.needing(found) is not None) is needs


def test_subagents_from_hooks_merge_with_claudes_own_files(tmp_path):
    state = tmp_path / "state"
    claude_subagent(tmp_path, "a1", finished=True, description="Quality review of CHG-0012-01")
    claude_subagent(tmp_path, "b2", finished=False)
    lead = make(state, subagents=[
        {"id": "agent-a1", "type": "Explore", "started": "2026-12-13T09:00:00Z", "ended": "2026-12-13T09:01:00Z",
         "last": "pass"},
        {"id": "c3", "type": "Plan", "started": "2026-12-13T09:02:00Z", "ended": None, "last": None}])
    found = activity.runs("CHG-0012-01", record(lead), tmp_path, state)
    subs = {s["label"] or s["type"]: s for s in found if s["kind"] == "subagent"}
    review = subs["Quality review of CHG-0012-01"]  # the hook's entry, named by Claude's own file
    assert (review["state"], review["detail"], review["type"]) == ("done", "pass", "Explore")
    assert subs["Plan"]["state"] == "running" and subs["Find the helpers"]["state"] == "running"  # b2: file only
    runs.update(state, lead, lambda r: r.update(status="finished", end_reason="exited"))
    assert {s["type"]: s["state"] for s in activity.runs("CHG-0012-01", record(lead), tmp_path, state)
            if s["kind"] == "subagent" and s["type"] == "Plan"} == {"Plan": "done"}  # its agent is gone


def test_liveness_comes_from_the_run_and_missing_workspace_from_the_disk(tmp_path):
    state, run_id = tmp_path / "state", make(tmp_path / "state")
    assert activity.liveness(record(run_id), state) == "alive"
    set_liveness(state, run_id, "finished")
    assert activity.liveness(record(run_id), state) == "finished"
    assert activity.liveness(record(None), state) == "unknown"  # a record from before runs
    assert activity.liveness(record("nobody-1"), state) == "unknown"
    (tmp_path / ".git").write_text("gitdir: x")
    assert activity.workspace_missing(record(workspace=tmp_path)) is False  # an old record: its Orca id
    assert activity.workspace_missing({"attempts": [], "workspace": {"path": str(tmp_path)}}) is False
    assert activity.workspace_missing({"attempts": [], "workspace": {"path": str(tmp_path / "x")}}) is True
    assert activity.workspace_missing(record(workspace=tmp_path / "gone")) is True
    assert activity.workspace_missing({"attempts": [], "workspace": None}) is False


def test_account_error_needs_words_and_agent_detail(tmp_path):
    state = tmp_path / "state"
    run = runs.create(state, {"kind": "task", "id": "CHG-1-1"}, "lead", "claude", "p", str(tmp_path), "t")
    runs.record_event(state, run["id"], "StopFailure", {
        "error": "oauth_org_not_allowed", "last_assistant_message": "Org is not allowed",
    })
    record = {"attempts": [{"id": "a1", "run": run["id"]}]}
    agent = activity.needing(activity.runs("CHG-1-1", record, tmp_path, state))
    assert agent is not None
    assert (agent["state"], agent["error_kind"], agent["detail"]) == ("error", "account", "Org is not allowed")
    assert activity.needs_say(agent)["text"] == (
        "Claude cannot use your account: Org is not allowed. Fix the account, or continue with another agent"
    )


def test_claude_roots_dedupes_symlinked_projects_dir(tmp_path):
    home = tmp_path / "home"
    target = home / ".claude" / "projects"
    target.mkdir(parents=True)
    account_home = tmp_path / "orca-claude"
    account_home.mkdir()
    try:
        (account_home / "projects").symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks not supported on this platform")
    roots = claude_adapter.session_roots(home, {"claude": {"accounts": [{"home": str(account_home)}]}})
    assert roots == [target]


def test_task_runs_prefers_attempt_run_over_newer_lead(tmp_path):
    state = tmp_path / "state"
    attempt_lead = make(state, attempt=1, agent_state="working")
    newer_lead = make(state, attempt=1, agent_state="idle")
    found = activity.task_runs("CHG-0012-01", record(attempt_lead, 1), state)
    assert [r["id"] for r in found] == [attempt_lead]
    # Falls back to the newest lead run when the attempt has no recorded run.
    fallback = activity.task_runs("CHG-0012-01", record(None, 1), state)
    assert [r["id"] for r in fallback] == [newer_lead]


def test_designer_prefers_change_designer_over_idea_designer(tmp_path):
    state = tmp_path / "state"
    idea_run = runs.create(state, {"kind": "idea", "id": "I-1"}, "designer", "claude", "p", str(tmp_path), "idea")
    change_run = runs.create(
        state, {"kind": "change", "id": "CHG-0012"}, "designer", "codex", "p", str(tmp_path), "change"
    )
    index = runs.by_subject(state)
    both = activity.designer(index, "I-1", "CHG-0012")
    assert both is not None and both["run"] == change_run["id"]
    only_idea = activity.designer(index, "I-1", "CHG-9999")
    assert only_idea is not None and only_idea["run"] == idea_run["id"]
    assert activity.designer(index, "I-9999", "CHG-9999") is None


def test_jsonl_entries_caches_by_stat_and_evicts_lru(tmp_path, monkeypatch):
    from swfactory.adapters import transcripts
    from swfactory.adapters.agents import base as agent_base

    agent_base._jsonl_cache.clear()
    path = tmp_path / "session.jsonl"
    path.write_text(json.dumps({"n": 1}) + "\n", encoding="utf-8")

    reads = 0
    real_read = transcripts.read_jsonl

    def counted_read(*args, **kwargs):
        nonlocal reads
        reads += 1
        return real_read(*args, **kwargs)

    monkeypatch.setattr(transcripts, "read_jsonl", counted_read)

    assert agent_base.jsonl_entries(path, 1024, tail=True) == [{"n": 1}]
    assert agent_base.jsonl_entries(path, 1024, tail=True) == [{"n": 1}]
    assert reads == 1

    assert agent_base.jsonl_entries(path, 2048, tail=True) == [{"n": 1}]
    assert agent_base.jsonl_entries(path, 1024, tail=False) == [{"n": 1}]
    assert reads == 3

    # File change invalidates the cache
    path.write_text(json.dumps({"n": 1}) + "\n" + json.dumps({"n": 2}) + "\n", encoding="utf-8")
    assert agent_base.jsonl_entries(path, 1024, tail=True) == [{"n": 1}, {"n": 2}]
    assert reads == 4

    # LRU bound (~256 entries) evicts oldest entries
    reads = 0
    for size in range(1, 261):
        agent_base.jsonl_entries(path, size, tail=True)
    assert reads == 260
    assert agent_base.jsonl_entries(path, 260, tail=True) == [{"n": 1}, {"n": 2}]
    assert reads == 260
    agent_base.jsonl_entries(path, 1, tail=True)
    assert reads == 261
