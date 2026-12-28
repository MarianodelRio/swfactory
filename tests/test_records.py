# ruff: noqa: F811  (the imported `project` fixture is used by name as a test argument)
"""Schema drift tests for `.factory/state/` TypedDicts in `swfactory.domain.records`."""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path
from typing import TypedDict

import pytest
import records_check
from conftest import CHANGE, DESIGN, FOLDER, TASK, cli, git
from records_check import check
from review_support import commit_work, prove

from swfactory.app import planning, pr_body, quick_records, review_status
from swfactory.board import collect
from swfactory.domain import review_policy
from swfactory.domain.records import (
    CritiqueRecord,
    PlanningDocument,
    QuickDocument,
    ReviewReport,
    ReviewRun,
    RunRecord,
    TaskRecord,
)
from swfactory.store import critiques, runs
from swfactory.store.state import TaskStore

FIXTURES = Path(__file__).parent / "fixtures" / "records"


def _py_cmd(code: str) -> str:
    argv = [sys.executable, "-B", "-c", code]
    return subprocess.list2cmdline(argv) if sys.platform == "win32" else shlex.join(argv)


def test_checker_rejects_extra_key_wrong_type_and_missing_required() -> None:
    valid_critique = {
        "schema_version": 1,
        "change": "CHG-1",
        "rounds": [
            {
                "id": "C1",
                "design_digest": "sha256:abc",
                "started_at": "2026-01-01T00:00:00Z",
                "agent": None,
                "result": {
                    "at": "2026-01-01T00:02:00Z",
                    "verdict": "pass",
                    "blockers": [],
                    "notes": None,
                },
            }
        ],
    }
    check(valid_critique, CritiqueRecord, require_all=True)

    with pytest.raises(AssertionError, match="unexpected keys"):
        check({**valid_critique, "extra": 1}, CritiqueRecord)

    bad_round = {**valid_critique["rounds"][0], "bogus": True}
    with pytest.raises(AssertionError, match="unexpected keys"):
        check({**valid_critique, "rounds": [bad_round]}, CritiqueRecord)

    with pytest.raises(AssertionError, match="expected int"):
        check({**valid_critique, "schema_version": True}, CritiqueRecord)

    with pytest.raises(AssertionError, match="expected one of"):
        bad_res = {**valid_critique["rounds"][0]["result"], "verdict": "maybe"}
        check({**valid_critique, "rounds": [{**valid_critique["rounds"][0], "result": bad_res}]}, CritiqueRecord)

    partial = {"schema_version": 1}
    check(partial, CritiqueRecord, require_all=False)
    with pytest.raises(AssertionError, match="missing required keys"):
        check(partial, CritiqueRecord, require_all=True)


def test_full_critique_flow_matches_schema(project, capsys) -> None:
    folder = project.root / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "design.md").write_text(DESIGN, encoding="utf-8")
    assert cli(capsys, "design", "critique", "start", CHANGE, "--agent", "claude")[0] == 0
    assert cli(capsys, "design", "critique", "result", CHANGE, "--verdict", "blockers",
               "--blocker", "missing rollback", "--notes", "fix first")[0] == 0

    record = critiques.read(project.root / ".factory" / "state", CHANGE)
    assert record is not None
    check(record, CritiqueRecord, require_all=True)


def test_full_quick_flow_matches_schema(project, capsys) -> None:
    cfg = project.root / ".factory" / "config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(f'schema_version = 1\n[checks]\ntest = {json.dumps(_py_cmd("print(1)"))}\n', encoding="utf-8")

    assert cli(capsys, "idea", "add", "Quick idea", "--title", "Quick")[0] == 0
    project.commit("bug.py", "VAL = 0\n", "buggy", cwd=project.root)
    git("switch", "-q", "-c", "quick/full-flow", cwd=project.root)

    code, out = cli(capsys, "quick", "start", "Fix bug", "--idea", "I-1")
    assert code == 0, out
    qid = out["data"]["id"]

    assert cli(capsys, "quick", "proof", qid, "--fails", _py_cmd("import bug; assert bug.VAL == 1"))[0] == 0
    (project.root / "bug.py").write_text("VAL = 1\n", encoding="utf-8")
    assert cli(capsys, "quick", "proof", qid, "--passes")[0] == 0
    assert cli(capsys, "quick", "check", qid)[0] == 0
    project.commit("bug.py", "VAL = 1\n", "fix bug", cwd=project.root)
    git("push", "-q", "-u", "origin", "quick/full-flow", cwd=project.root)
    assert cli(capsys, "quick", "finish", qid, "--why", "Fixes VAL.", "--review", "passed", "--pr", "12")[0] == 0

    doc = quick_records.read(project.root / ".factory" / "state")
    check(doc, QuickDocument, require_all=True)


def test_full_planning_flow_matches_schema(project, fake_orca, capsys) -> None:
    assert cli(capsys, "idea", "add", "Idea one", "--title", "One", "--from", "12.1", "--file", "a.py:1")[0] == 0
    assert cli(capsys, "idea", "add", "Idea two")[0] == 0
    assert cli(capsys, "idea", "design", "1", "--agent", "claude")[0] == 0
    assert cli(capsys, "design", "register", "--slug", "from-idea", "--idea", "I-1")[0] == 0
    assert cli(capsys, "design", "group", CHANGE, "Core")[0] == 0
    assert cli(capsys, "task", "todo", TASK)[0] == 0

    doc = planning.read(project.root / ".factory" / "state")
    check(doc, PlanningDocument, require_all=True)


def test_legacy_planning_fixture_loads_and_renders(tmp_path: Path) -> None:
    raw = json.loads((FIXTURES / "planning_legacy.json").read_text(encoding="utf-8"))
    check(raw, PlanningDocument, require_all=True)

    state = tmp_path / "state"
    state.mkdir()
    (state / "planning.json").write_text(json.dumps(raw), encoding="utf-8")
    loaded = planning.read(state)
    check(loaded, PlanningDocument, require_all=True)
    assert planning.design_brief(loaded["ideas"][0]).startswith("/factory-design Legacy open idea")


def test_legacy_quick_fixture_loads_and_renders(tmp_path: Path) -> None:
    raw = json.loads((FIXTURES / "quick_legacy.json").read_text(encoding="utf-8"))
    check(raw, QuickDocument, require_all=True)

    state = tmp_path / "state"
    state.mkdir()
    (state / "quick.json").write_text(json.dumps(raw), encoding="utf-8")
    loaded = quick_records.read(state)
    check(loaded, QuickDocument, require_all=True)
    items = collect._quick_items(state)
    assert [i["id"] for i in items] == ["Q-1"]


def test_full_run_flow_matches_schema(tmp_path: Path) -> None:
    created = runs.create(
        tmp_path,
        {"kind": "task", "id": TASK},
        "lead",
        "claude",
        "Do the work",
        str(tmp_path),
        "0012-01 · lead",
        model="sonnet",
        effort="medium",
        attempt=1,
        setup={"command": "echo ok", "env": {"FOO": "bar"}, "exit_code": None, "at": None},
    )
    check(created, RunRecord, require_all=True)

    runs.record_event(
        tmp_path,
        created["id"],
        "SessionStart",
        {"session_id": "sess-1", "transcript_path": "/tmp/t.jsonl"},
    )
    runs.record_event(tmp_path, created["id"], "SubagentStart", {"agent_id": "sub-1", "agent_type": "Explore"})
    runs.record_event(tmp_path, created["id"], "SubagentStop", {
        "agent_id": "sub-1",
        "agent_type": "Explore",
        "last_assistant_message": "Found it.",
    })
    runs.record_event(tmp_path, created["id"], "Stop", {"last_assistant_message": "Should I proceed?"})
    runs.add_reply(tmp_path, created["id"], "answer", "cli", "Yes, proceed.", "new_run")

    loaded = runs.read(tmp_path, created["id"])
    assert loaded is not None
    check(loaded, RunRecord, require_all=True)


def test_legacy_run_fixture_loads_and_renders(tmp_path: Path) -> None:
    raw = json.loads((FIXTURES / "run_legacy.json").read_text(encoding="utf-8"))
    check(raw, RunRecord, require_all=True)

    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    (runs_dir / f"{raw['id']}.json").write_text(json.dumps(raw), encoding="utf-8")
    loaded = runs.read(tmp_path, raw["id"])
    assert loaded is not None
    check(loaded, RunRecord, require_all=True)
    assert runs.liveness(loaded) == "finished"


def test_full_review_flow_matches_schema(project, capsys, tmp_path: Path) -> None:
    cfg = project.root / ".factory" / "config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(f'schema_version = 1\n[checks]\ntest = {json.dumps(_py_cmd("print(1)"))}\n', encoding="utf-8")

    code, out = cli(capsys, "task", "claim", TASK)
    assert code == 0, out
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "claude", "--reviewer", "codex")
    assert code == 0, out
    store = TaskStore(project.root / ".factory" / "state")
    record = store.read_task(TASK)
    assert record is not None
    wt = Path(record["workspace"]["path"])

    commit_work(project, TASK)
    prove(TASK)
    record = store.read_task(TASK)
    assert record is not None
    commit1 = git("rev-parse", "HEAD", cwd=wt)
    capsys.readouterr()

    code, out = cli(capsys, "task", "review", TASK, "--agent", "codex")
    assert code == 0, out
    run1_id = out["data"]["review_id"]
    run1 = (store.read_task(TASK) or {})["review_runs"][-1]
    report1 = {
        "commit": commit1,
        "verdict": "fail",
        "findings": [
            {
                "severity": "major",
                "kind": "quality",
                "problem": "Missing edge-case guard",
                "file": "src/bookings/model.py",
                "line": 2,
                "fix": "Check input before returning",
            }
        ],
        "coverage": {
            key: {
                "status": "satisfied" if key.startswith("AC-") else "not_applicable",
                "evidence": [run1["acceptance_evidence"][key]] if key.startswith("AC-") else [],
                "note": "Checked.",
            }
            for key in run1["requirements"]
        },
        "diagnosis": {"cause": "incomplete_fix", "explanation": "Needs edge-case guard."},
    }
    report1_path = tmp_path / "r1.json"
    report1_path.write_text(json.dumps(report1), encoding="utf-8")
    code, out = cli(capsys, "task", "review-complete", TASK, "--review", run1_id, "--file", str(report1_path))
    assert code == 0, out
    finding_id = out["data"]["review"]["findings"][0]["id"]

    commit2 = project.commit(
        "src/bookings/model.py", "WEEKLY = 4\n\ndef rule(x=1):\n    return x\n", "fix guard", cwd=wt
    )
    prove(TASK)
    capsys.readouterr()

    code, out = cli(capsys, "task", "review", TASK, "--agent", "codex")
    assert code == 0, out
    run2_id = out["data"]["review_id"]
    run2 = (store.read_task(TASK) or {})["review_runs"][-1]
    report2 = {
        "commit": commit2,
        "verdict": "pass",
        "findings": [],
        "finding_status": {finding_id: {"status": "resolved", "reason": "Guard added."}},
        "coverage": {
            key: {
                "status": "satisfied" if key.startswith("AC-") else "not_applicable",
                "evidence": [run2["acceptance_evidence"][key]] if key.startswith("AC-") else [],
                "note": "Verified.",
            }
            for key in run2["requirements"]
        },
        "diagnosis": "All good.",
    }
    report2_path = tmp_path / "r2.json"
    report2_path.write_text(json.dumps(report2), encoding="utf-8")
    code, out = cli(capsys, "task", "review-complete", TASK, "--review", run2_id, "--file", str(report2_path))
    assert code == 0, out

    final = store.read_task(TASK)
    assert final is not None
    check(final, TaskRecord, require_all=True)
    check(final["review_runs"], list[ReviewRun], require_all=True)
    check(final["reviews"], list[ReviewReport], require_all=True)


def test_legacy_review_records_load_and_render() -> None:
    legacy_run = {
        "id": "rev1",
        "type": "quality",
        "agent": "codex",
        "attempt": 1,
        "commit": "abcdef1",
        "base_commit": "0000000",
        "design_digest": "sha256:abc",
        "status": "completed",
        "requested_at": "2026-01-01T00:00:00Z",
        "requirements": {"AC-01": "Do thing"},
        "task_definition": {"id": TASK},
        "verification_digest": "sha256:v",
        "policy_digest": "sha256:p",
        "evidence": ["git:abcdef1"],
        "acceptance_evidence": {"AC-01": "git:abcdef1"},
        "acceptance_status": {"AC-01": "verified"},
        "previous_findings": {},
        "period": 0,
        "model": None,
        "effort": None,
    }
    legacy_report = {
        "commit": "abcdef1",
        "verdict": "fail",
        "findings": [{"severity": "minor", "kind": "quality", "problem": "Old style finding"}],
        "finding_status": {},
        "diagnosis": {"cause": "undetermined", "explanation": "Legacy"},
        "type": "quality",
        "reviewer": "codex",
        "round": 1,
    }
    check(legacy_run, ReviewRun, require_all=True)
    check(legacy_report, ReviewReport, require_all=True)
    state = {"task": TASK, "review_runs": [legacy_run], "reviews": [legacy_report], "acceptance": {}, "checks": None}
    assert review_status.review_runs_of(state) == []
    assert len(review_policy.findings(state)) == 1
    body = pr_body.build({"id": TASK, "change": CHANGE, "design": "design.md", "acceptance": {}}, state)
    assert "Reviewed by codex: fail" in body


def test_nested_task_record_schemas() -> None:
    nested_cases = [
        {"workspace": {"branch": "b", "bogus": 1}},
        {"attempts": [{"id": 1, "bogus": 1}]},
        {"acceptance": {"AC-01": {"status": "pending", "evidence": None, "bogus": 1}}},
        {"checks": {"status": "passed", "at": "t", "commit": "c", "results": {}, "evidence": {}, "bogus": 1}},
        {"verification_runs": [{"id": "check:t", "command": "x", "checks": [], "acceptance": [], "status": "passed",
                                "commit": "c", "evidence": "e", "bogus": 1}]},
        {"last_checkpoint": {"at": "t", "done": [], "next": "n", "bogus": 1}},
        {"notes": [{"at": "t", "text": "x", "pause": False, "read": False, "bogus": 1}]},
        {"sessions": [{"provider": "claude", "id": "s1", "role": "lead", "parent": None, "attached_at": "t",
                       "bogus": 1}]},
        {"pull_request": {"number": 1, "url": None, "bogus": 1}},
        {"deploy": {"prod": {"status": "succeeded", "sha": None, "checked_at": "t", "source": "s", "bogus": 1}}},
        {"category_approvals": [{"category": "auth", "approved_at": "t", "note": "ok", "bogus": 1}]},
        {"rework": [{"round": 1, "at": "t", "feedback": "fix", "attempt": 2, "commit": None, "bogus": 1}]},
        {"limit": {"provider": "claude", "window": "session", "resets_at": None, "seen_at": "t", "account": None,
                   "bogus": 1}},
        {"approval_wait": {"until": "t", "bogus": 1}},
        {"review_diagnosis": {"failed_rounds": 1, "limit": 3, "period": 0, "cause": "undetermined",
                              "explanation": "x", "bogus": 1}},
    ]
    for case in nested_cases:
        with pytest.raises(AssertionError, match="unexpected keys"):
            check({"task": TASK, **case}, TaskRecord)


def test_checker_reads_the_hints_of_a_record_type_once(monkeypatch) -> None:
    class Record(TypedDict):
        a: int

    seen: list[type] = []
    real = records_check.get_type_hints

    def counted(expected, **options):
        seen.append(expected)
        return real(expected, **options)

    monkeypatch.setattr(records_check, "get_type_hints", counted)
    check({"a": 1}, Record)
    check({"a": 2}, Record)
    assert seen == [Record]
