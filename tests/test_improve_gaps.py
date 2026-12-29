"""`improve extract` gaps: reused verifies, compound swfactory commands, a window derived from the
tasks, and Antigravity sessions read from the run records."""

import json
import shutil
from pathlib import Path

from test_improve_adoption import at, session, user
from test_improve_extract import (
    TASK,
    claude_message,
    seed,
    tool_use_assistant,
)

from swfactory.app.improve import improve
from swfactory.store import runs
from swfactory.store.state import TaskStore

FIXTURES = Path(__file__).parent / "fixtures" / "telemetry"


def error_result(tool_id, text):
    message = {"content": [{"type": "tool_result", "tool_use_id": tool_id, "is_error": True, "content": text}]}
    return claude_message("user", message=message)


def test_a_verify_that_reused_everything_says_what_it_reused_and_its_result(tmp_path):
    store = TaskStore(tmp_path / "state")
    seed(store, TASK, tmp_path / "work" / "repo")
    run = {"id": "check:unit", "status": "passed", "commit": "c1", "evidence": "e/1.txt"}

    def verify(status):
        def apply(state):
            state["checks"] = {"commit": "c1", "status": status}
            state["verification_runs"] = [run]
            return state

        store.update_task(TASK, apply, "verify")

    verify("passed")
    verify("passed")
    [task] = improve.extract([TASK], store, tmp_path / "home")["tasks"]
    first, second = task["verifies"]
    assert first["executions"] and first["reused"] == [] and first["status"] == "passed"
    assert second["executions"] == [] and second["reused"] == ["check:unit"] and second["status"] == "passed"


def test_a_compound_command_is_attributed_only_when_one_swfactory_call_is_in_it(tmp_path):
    store = TaskStore(tmp_path / "state")
    home, workspace = tmp_path / "home", tmp_path / "work" / "repo"
    seed(store, TASK, workspace)
    session(home, workspace, "s1",
            tool_use_assistant("a", "Bash", "cd x && swfactory task verify CHG-0020-01 --json"),
            error_result("a", "error (verification_invalid): x"),
            tool_use_assistant("b", "Bash", "swfactory status; swfactory task show CHG-0020-01"),
            error_result("b", "error (not_a_git_repo): y"),
            tool_use_assistant("c", "Bash", "swfactory status && swfactory task show CHG-0020-01"),
            error_result("c", "error (not_a_git_repo): y"))
    [task] = improve.extract([TASK], store, home)["tasks"]
    assert task["swfactory_errors"] == {"task verify": {"verification_invalid": 1}}
    assert task["swfactory_errors_ambiguous"] == {"status | task show": {"not_a_git_repo": 2}}


def test_tasks_without_since_get_the_repo_block_from_their_events(tmp_path):
    store = TaskStore(tmp_path / "state")
    home, main_checkout = tmp_path / "home", tmp_path / "main"
    seed(store, TASK, tmp_path / "work" / "repo")
    events = store.root / f"{TASK}.events.jsonl"
    events.write_text("\n".join(json.dumps({"event": e, "at": stamp}) for e, stamp in (
        ("start", "2026-12-03T10:00:00Z"), ("verify", "2026-12-04T10:00:00Z"))) + "\n")
    session(home, main_checkout, "design-1", user("design it", at(3, 11)))
    session(home, main_checkout, "deploy-1", user("deploy it", at(4, 10)))
    session(home, main_checkout, "before", user("old", at(2, 10), "u2"))
    session(home, main_checkout, "after", user("later", at(9, 10), "u3"))
    result = improve.extract([TASK], store, home, main=main_checkout)
    assert [s["id"] for s in result["repo"]["sessions"]] == ["design-1", "deploy-1"]
    assert "repo" not in improve.extract([TASK], store, home)  # without the main checkout there is no block


def antigravity_run(store, folder=None, files=(("transcript_full.jsonl", "antigravity-transcript_full.jsonl"),),
                    session_id="agy-1", role="lead"):
    """A run record of Antigravity; its hook records `<folder>/transcript.jsonl`, `files` are copied there."""
    run = runs.create(store.root, {"kind": "task", "id": TASK}, role, "antigravity", "p", "/w", "t")
    if folder is not None:
        folder.mkdir(parents=True, exist_ok=True)
        for name, fixture in files:
            shutil.copy(FIXTURES / fixture, folder / name)

    def set_ids(record):
        record["session_id"] = session_id
        record["transcript_path"] = str(folder / "transcript.jsonl") if folder is not None else None

    runs.update(store.root, run["id"], set_ids)
    return run


def test_antigravity_sessions_are_read_from_the_run_records(tmp_path):
    store = TaskStore(tmp_path / "state")
    seed(store, TASK, tmp_path / "work" / "repo", agent="antigravity")
    antigravity_run(store, tmp_path / "logs")
    [task] = improve.extract([TASK], store, tmp_path / "home")["tasks"]
    agy = task["evidence"]["antigravity"]
    assert agy["sessions"] == 1 and agy["subagents"] == 1
    assert agy["tool_calls"] == {"run_command": 4, "read_file": 1, "invoke_subagent": 1}
    assert agy["tokens"]["input_tokens"] == 6000 and agy["tokens"]["cache_read_tokens"] == 4400
    assert agy["tokens"]["output_tokens"] == 150 and agy["tokens"]["models"] == {"gemini-test": 3}
    assert agy["command_outcomes"] == {"success": 2, "failure": 2, "unknown": 0, "pending": 0}
    assert agy["swfactory_errors"] == {"task verify": {"verification_invalid": 1}}
    assert agy["swfactory_errors_ambiguous"] == {"status | task show": {"not_a_git_repo": 1}}
    assert {c["command"] for c in agy["repeated_failing_commands"]} >= {"swfactory task verify CHG-0020-01 --json"}
    [source] = agy["sources"]
    assert source["id"] == "agy-1" and source["role"] == "lead" and source["attribution"] == "run_record"
    assert source["start"] == "2026-12-03T10:00:00Z" and source["end"] == "2026-12-03T10:02:30Z"
    assert "sk-abcdefghijklmnopqrstuvwxyz" not in json.dumps(agy)
    assert task["coverage"] == "partial"  # no workspace session, but its Antigravity one counts
    assert not any("not supported" in gap for gap in task["coverage_gaps"])


def test_antigravity_without_the_full_log_reads_the_short_one_and_says_its_arguments_are_cut(tmp_path):
    store = TaskStore(tmp_path / "state")
    seed(store, TASK, tmp_path / "work" / "repo", agent="antigravity")
    antigravity_run(store, tmp_path / "logs", files=(("transcript.jsonl", "antigravity-transcript.jsonl"),))
    [task] = improve.extract([TASK], store, tmp_path / "home")["tasks"]
    agy = task["evidence"]["antigravity"]
    assert agy["sessions"] == 1 and agy["tool_calls"]["run_command"] == 4 and agy["tokens"]["output_tokens"] == 150
    assert agy["swfactory_errors"] == {}
    assert any("transcript_full.jsonl" in gap for gap in task["coverage_gaps"])


def test_a_missing_antigravity_transcript_is_a_gap_not_a_zero_or_an_error(tmp_path):
    store = TaskStore(tmp_path / "state")
    seed(store, TASK, tmp_path / "work" / "repo", agent="antigravity")
    antigravity_run(store)  # no transcript recorded
    antigravity_run(store, tmp_path / "logs", files=(), session_id="agy-2", role="reviewer")  # nothing there
    [task] = improve.extract([TASK], store, tmp_path / "home")["tasks"]
    agy = task["evidence"]["antigravity"]
    assert agy["sessions"] == 0 and agy["tokens"] == {}
    assert task["coverage"] == "missing"
    gaps = " ".join(task["coverage_gaps"])
    assert "has no transcript recorded" in gaps and "cannot be read" in gaps and "no token" not in gaps


def test_antigravity_without_run_records_is_a_gap(tmp_path):
    store = TaskStore(tmp_path / "state")
    seed(store, TASK, tmp_path / "work" / "repo", agent="antigravity")
    [task] = improve.extract([TASK], store, tmp_path / "home")["tasks"]
    assert task["evidence"]["antigravity"]["sessions"] == 0
    assert any("Antigravity" in gap and "run record" in gap for gap in task["coverage_gaps"])


def test_a_run_record_labels_the_role_of_a_session_of_any_provider(tmp_path):
    store = TaskStore(tmp_path / "state")
    home, workspace = tmp_path / "home", tmp_path / "work" / "repo"
    seed(store, TASK, workspace)
    session(home, workspace, "rev-1", user("review", at(9)), claude_message("cost-state", totalCostUSD=1))
    session(home, workspace, "stray", user("who", at(9, 12), "u2"), claude_message("cost-state", totalCostUSD=1))
    run = runs.create(store.root, {"kind": "task", "id": TASK}, "reviewer", "claude", "p", "/w", "t")
    runs.update(store.root, run["id"], lambda r: r.update(session_id="rev-1"))
    [task] = improve.extract([TASK], store, home)["tasks"]
    roles = {s["id"]: (s["role"], s["attribution"]) for s in task["evidence"]["claude"]["sources"]}
    assert roles == {"rev-1": ("review", "run_record"), "stray": ("unknown", "unknown")}
