import json

import pytest
from conftest import set_home

from swfactory.app.improve import improve
from swfactory.cli.dispatch import main
from swfactory.store.state import TaskStore, empty_state

TASK = "CHG-0020-01"


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    return path


def seed(store, task_id, workspace, *, agent="claude", attempts=1, reviews=()):
    def build(state):
        state = {**empty_state(task_id), "state": "to_merge",
                 "workspace": {"orca_id": f"r::{workspace}", "branch": f"{task_id.lower()}"}}
        state["attempts"] = [
            {"id": n, "agent": agent, "model": "m", "effort": None, "reviewer": None, "terminal": None,
             "reviewer_model": None, "reviewer_effort": None, "run": None, "started_at": "2000-01-01T00:00:00+00:00",
             "ended_at": "2000-01-01T00:00:01+00:00", "result": None}  # before any session: no time window
            for n in range(1, attempts + 1)
        ]
        state["reviews"] = list(reviews)
        return state

    store.update_task(task_id, build, "seed")


def claude_message(event_type, **extra):
    return json.dumps({"type": event_type, **extra})


def tool_use_assistant(tool_id, name, command=None, usage=None):
    block = {"type": "tool_use", "id": tool_id, "name": name, "input": {"command": command} if command else {}}
    message = {"content": [block], "usage": usage or {}}
    return claude_message("assistant", message=message)


def tool_result_user(tool_id, is_error=False):
    message = {"content": [{"type": "tool_result", "tool_use_id": tool_id, "is_error": is_error}]}
    return claude_message("user", message=message)


def cost_state(cost_usd=0.01, model="claude-x"):
    return claude_message("cost-state", totalCostUSD=cost_usd,
                          modelUsage={model: {"inputTokens": 10, "outputTokens": 20, "costUSD": cost_usd}})


def claude_project_dir(home, workspace):
    from swfactory.adapters.agents import claude as claude_adapter

    return claude_adapter.project_dir(home, workspace)


def test_missing_state_is_reported_not_dropped(tmp_path):
    store = TaskStore(tmp_path / "state")
    result = improve.extract(["CHG-9999-01"], store, tmp_path / "home")
    [task] = result["tasks"]
    assert task == {"task": "CHG-9999-01", "coverage": "missing",
                    "coverage_gaps": ["no task state recorded for this task"]}
    assert result["coverage_summary"] == {"requested": 1, "resolvable": 0, "missing": ["CHG-9999-01"]}


def test_state_without_any_session_is_missing_but_keeps_lifecycle(tmp_path):
    store = TaskStore(tmp_path / "state")
    workspace = tmp_path / "work" / "repo"
    seed(store, TASK, workspace)
    [task] = improve.extract([TASK], store, tmp_path / "home")["tasks"]
    assert task["coverage"] == "missing"
    assert "no resolvable Claude, Codex, Antigravity or Grok session" in task["coverage_gaps"][0]
    assert task["lifecycle"]["attempts"] == 1


def test_observed_counts_do_not_claim_complete_historical_membership(tmp_path):
    store = TaskStore(tmp_path / "state")
    workspace = tmp_path / "work" / "repo"
    reviews = [{"type": "quality", "round": 1, "verdict": "fail", "commit": "a", "findings": []},
               {"type": "quality", "round": 2, "verdict": "pass", "commit": "b", "findings": []}]
    seed(store, TASK, workspace, reviews=reviews)
    project = claude_project_dir(tmp_path / "home", workspace)
    write(project / "session-1.jsonl", "\n".join([
        tool_use_assistant("t1", "Bash", command="pytest -k broken", usage={"input_tokens": 5, "output_tokens": 7}),
        tool_result_user("t1", is_error=True),
        tool_use_assistant("t2", "Bash", command="pytest -k broken"),
        tool_result_user("t2", is_error=True),
        tool_use_assistant("t3", "Read"),
        cost_state(),
    ]))

    [task] = improve.extract([TASK], store, tmp_path / "home")["tasks"]
    assert task["coverage"] == "partial"
    assert task["session_membership"] == "inferred"
    assert any("membership is inferred" in gap for gap in task["coverage_gaps"])
    assert task["lifecycle"]["review_rounds_total"] == 2
    assert task["lifecycle"]["reviews"]["quality"]["verdicts"] == ["fail", "pass"]
    claude = task["evidence"]["claude"]
    assert claude["sessions"] == 1
    assert claude["tool_calls"] == {"Bash": 2, "Read": 1}
    [failing] = claude["repeated_failing_commands"]
    assert failing == {"command": "pytest -k broken", "count": 2, "failures": 2}
    assert claude["tokens"]["cost_usd"] == pytest.approx(0.01)


def test_missing_cost_state_falls_back_to_message_usage_and_reports_gap(tmp_path):
    store = TaskStore(tmp_path / "state")
    workspace = tmp_path / "work" / "repo"
    seed(store, TASK, workspace)
    project = claude_project_dir(tmp_path / "home", workspace)
    write(project / "session-1.jsonl", "\n".join([
        tool_use_assistant("t1", "Read", usage={"input_tokens": 3, "output_tokens": 4}),
        tool_result_user("t1"),
    ]))

    [task] = improve.extract([TASK], store, tmp_path / "home")["tasks"]
    assert task["coverage"] == "partial"
    assert "cost-state" in task["coverage_gaps"][0]
    tokens = task["evidence"]["claude"]["tokens"]
    assert tokens["estimated_from_usage"] is True
    assert tokens["input"] == 3
    assert tokens["output"] == 4


def test_cost_state_takes_the_last_running_total_not_a_sum(tmp_path):
    """Claude Code's cost-state entries are each a running total for the whole session so far,
    not a per-turn delta — summing every line would inflate cost/tokens by ~the number of
    cost-state events in the file."""
    store = TaskStore(tmp_path / "state")
    workspace = tmp_path / "work" / "repo"
    seed(store, TASK, workspace)
    project = claude_project_dir(tmp_path / "home", workspace)
    write(project / "session-1.jsonl", "\n".join([
        tool_use_assistant("t1", "Read"),
        cost_state(cost_usd=10.0),
        tool_use_assistant("t2", "Read"),
        cost_state(cost_usd=25.0),
    ]))

    [task] = improve.extract([TASK], store, tmp_path / "home")["tasks"]
    tokens = task["evidence"]["claude"]["tokens"]
    assert tokens["cost_usd"] == pytest.approx(25.0)
    assert tokens["models"]["claude-x"]["costUSD"] == pytest.approx(25.0)


def test_mixed_cost_coverage_reports_usage_only_files_separately(tmp_path):
    """Some Claude session/subagent files carry a cost-state entry and some don't; the ones without
    one must not be silently dropped from the result just because another file had one."""
    store = TaskStore(tmp_path / "state")
    workspace = tmp_path / "work" / "repo"
    seed(store, TASK, workspace)
    project = claude_project_dir(tmp_path / "home", workspace)
    write(project / "session-1.jsonl", "\n".join([
        tool_use_assistant("t1", "Read"),
        cost_state(cost_usd=1.0),
    ]))
    write(project / "sess-1" / "subagents" / "agent-a.jsonl",
          tool_use_assistant("s1", "Read", usage={"input_tokens": 9, "output_tokens": 1}))

    [task] = improve.extract([TASK], store, tmp_path / "home")["tasks"]
    assert task["coverage"] == "partial"
    assert any("usage_only_tokens" in gap for gap in task["coverage_gaps"])
    tokens = task["evidence"]["claude"]["tokens"]
    assert tokens["cost_usd"] == pytest.approx(1.0)
    assert tokens["files_with_cost_state"] == 1
    assert tokens["files_usage_only"] == 1
    assert tokens["usage_only_tokens"]["input"] == 9
    assert tokens["usage_only_tokens"]["output"] == 1


def test_malformed_orca_id_is_a_coverage_gap_not_a_crash(tmp_path):
    store = TaskStore(tmp_path / "state")

    def build(state):
        state = {**empty_state(TASK), "state": "to_merge", "workspace": {"orca_id": "no-separator-here"}}
        return state

    store.update_task(TASK, build, "seed")

    result = improve.extract([TASK, "CHG-9999-01"], store, tmp_path / "home")
    [task, other] = result["tasks"]
    assert task["coverage"] == "missing"
    assert "no workspace recorded for this task" in task["coverage_gaps"]
    assert other["task"] == "CHG-9999-01"  # the malformed task never takes down the whole batch


def test_subagent_count_matches_parsed_transcripts_without_a_second_read(tmp_path):
    """The subagent count comes from the same `subagent_files` glob already parsed for tool
    calls/cost above, not a second pass over `activity.claude_subagents` (which re-opens every
    transcript just to read its first timestamp and additionally requires a readable
    `.meta.json`, which this fixture does not provide)."""
    store = TaskStore(tmp_path / "state")
    workspace = tmp_path / "work" / "repo"
    seed(store, TASK, workspace)
    project = claude_project_dir(tmp_path / "home", workspace)
    write(project / "session-1.jsonl", tool_use_assistant("t1", "Read"))
    write(project / "sess-1" / "subagents" / "agent-a.jsonl", tool_use_assistant("s1", "Bash", command="ls"))
    write(project / "sess-1" / "subagents" / "agent-b.jsonl", tool_use_assistant("s2", "Bash", command="ls"))

    [task] = improve.extract([TASK], store, tmp_path / "home")["tasks"]
    assert task["evidence"]["claude"]["subagents"] == 2


def test_malformed_transcript_lines_are_skipped_not_raised(tmp_path):
    store = TaskStore(tmp_path / "state")
    workspace = tmp_path / "work" / "repo"
    seed(store, TASK, workspace)
    project = claude_project_dir(tmp_path / "home", workspace)
    write(project / "session-1.jsonl", "\n".join([
        "{not json",
        tool_use_assistant("t1", "Read"),
        tool_result_user("t1"),
    ]))

    [task] = improve.extract([TASK], store, tmp_path / "home")["tasks"]
    assert task["evidence"]["claude"]["tool_calls"] == {"Read": 1}


def codex_rollout(cwd, source="cli"):
    meta = json.dumps({"payload": {"id": "sess-1", "cwd": str(cwd), "source": source}})
    call = json.dumps({"payload": {"type": "function_call", "name": "shell", "call_id": "c1",
                                   "arguments": json.dumps({"command": "pytest"})}})
    output = json.dumps({"payload": {"type": "function_call_output", "call_id": "c1", "exit_code": 1}})
    return "\n".join([meta, call, output])


def test_codex_sessions_matched_by_cwd_count_tool_calls_and_failures(tmp_path):
    store = TaskStore(tmp_path / "state")
    workspace = tmp_path / "work" / "repo"
    seed(store, TASK, workspace, agent="codex")
    home = tmp_path / "home"
    write(home / ".codex/sessions/2026/10/18/rollout-sess-1.jsonl", codex_rollout(workspace))
    write(home / ".codex/sessions/2026/10/18/rollout-other.jsonl", codex_rollout("/elsewhere"))

    [task] = improve.extract([TASK], store, home)["tasks"]
    codex = task["evidence"]["codex"]
    assert codex["sessions"] == 1
    assert codex["tool_calls"] == {"shell": 1}
    [failing] = codex["repeated_failing_commands"]
    assert failing == {"command": "pytest", "count": 1, "failures": 1}


def codex_rollout_lines(cwd, *calls):
    meta = json.dumps({"payload": {"id": "sess-1", "cwd": str(cwd), "source": "cli"}})
    return "\n".join([meta, *calls])


def js_exec_call(call_id, cmd):
    script = f'const r = await tools.exec_command({{cmd: "{cmd}", timeout_ms: 1000}});\nreturn r;'
    return json.dumps({"payload": {"type": "custom_tool_call", "name": "exec", "call_id": call_id,
                                   "input": script}})


def js_exec_output(call_id, exit_code=0):
    return json.dumps({"payload": {"type": "custom_tool_call_output", "call_id": call_id, "exit_code": exit_code}})


def test_codex_js_exec_command_is_parsed_and_masked(tmp_path):
    store = TaskStore(tmp_path / "state")
    workspace = tmp_path / "work" / "repo"
    seed(store, TASK, workspace, agent="codex")
    home = tmp_path / "home"
    write(home / ".codex/sessions/2026/10/18/rollout-sess-1.jsonl", codex_rollout_lines(
        workspace,
        js_exec_call("c1", "curl -H 'Authorization: Bearer sk-abcdefghijklmnopqrstuvwxyz'"),
        js_exec_output("c1", exit_code=1),
    ))

    [task] = improve.extract([TASK], store, home)["tasks"]
    codex = task["evidence"]["codex"]
    assert codex["tool_calls"] == {"exec": 1}
    assert codex["unsupported_calls"] == {}
    [failing] = codex["repeated_failing_commands"]
    assert failing["count"] == 1 and failing["failures"] == 1
    assert "sk-abcdefghijklmnopqrstuvwxyz" not in failing["command"]
    assert "curl" in failing["command"]


def test_codex_unrecognized_call_format_is_reported_not_silently_empty(tmp_path):
    store = TaskStore(tmp_path / "state")
    workspace = tmp_path / "work" / "repo"
    seed(store, TASK, workspace, agent="codex")
    home = tmp_path / "home"
    unrecognized = json.dumps({"payload": {"type": "custom_tool_call", "name": "exec", "call_id": "c2",
                                           "input": "await tools.run_something_else({foo: 1})"}})
    write(home / ".codex/sessions/2026/10/18/rollout-sess-1.jsonl",
          codex_rollout_lines(workspace, unrecognized, js_exec_output("c2", exit_code=1)))

    [task] = improve.extract([TASK], store, home)["tasks"]
    codex = task["evidence"]["codex"]
    assert codex["tool_calls"] == {"exec": 1}
    assert codex["unsupported_calls"] == {"exec": 1}
    assert codex["repeated_failing_commands"] == []  # not a silent "zero failures" — see the gap below
    assert any("unsupported_calls" in gap for gap in task["coverage_gaps"])


def test_codex_missing_token_fields_is_reported_as_a_gap(tmp_path):
    store = TaskStore(tmp_path / "state")
    workspace = tmp_path / "work" / "repo"
    seed(store, TASK, workspace, agent="codex")
    home = tmp_path / "home"
    write(home / ".codex/sessions/2026/10/18/rollout-sess-1.jsonl", codex_rollout(workspace))

    [task] = improve.extract([TASK], store, home)["tasks"]
    assert any("schema drift" in gap for gap in task["coverage_gaps"])


def test_cli_wiring(tmp_path, monkeypatch, repo, capsys):
    set_home(monkeypatch, tmp_path / "home")
    monkeypatch.chdir(repo.root)
    store = TaskStore(repo.root / ".factory" / "state")
    seed(store, TASK, tmp_path / "work" / "repo")
    code = main(["improve", "extract", "--tasks", TASK, "--json"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0, out
    assert out["data"]["tasks"][0]["task"] == TASK


def test_audit_cli_wiring(capsys):
    code = main(["improve", "audit", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0, out
    assert "findings" in out["data"]


def test_empty_evidence_is_not_shared_between_providers():
    from swfactory.app.improve import improve

    first, second = improve.empty_evidence(), improve.empty_evidence()
    first["tool_calls"]["x"] = 1
    first["repeated_failing_commands"].append("y")
    assert second == improve.empty_evidence()
