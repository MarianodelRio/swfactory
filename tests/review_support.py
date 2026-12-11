"""Proven checks and managed review reports for integration fixtures."""

import contextlib
import io
import json
from pathlib import Path

from swfactory import reviews, tasks
from swfactory.cli import main
from swfactory.state import TaskStore

CHECKS = "\n[checks]\ntest = 'python -c \"print(1)\"'\n"


def commit_work(project, task_id="CHG-0012-01"):
    """Give the task a real diff: reviews of an empty one are refused."""
    record = TaskStore(project.root / ".factory/state").read_task(task_id)
    project.commit("src/bookings/model.py", "WEEKLY = 4\n", "task work", cwd=tasks.workspace_path(record))


def context():
    return tasks.Context(Path.cwd(), TaskStore(Path.cwd() / ".factory/state"))


def prove(task_id="CHG-0012-01"):
    """Verify the task, which a review requires; add a passing project check when there is none."""
    config = Path.cwd() / ".factory/config.toml"
    text = config.read_text() if config.exists() else ""
    if "[checks]" not in text:
        config.parent.mkdir(exist_ok=True)
        config.write_text((text or "schema_version = 1\n") + CHECKS)
    with contextlib.redirect_stdout(io.StringIO()) as output:
        code = main(["task", "verify", task_id])
    assert code == 0, output.getvalue()


def report_data(kind, commit, findings=(), verdict="pass"):
    data = {"type": kind, "commit": commit, "verdict": verdict, "findings": list(findings)}
    if verdict == "fail" or any(f["severity"] in ("major", "blocker") for f in findings):
        data["diagnosis"] = {"cause": "undetermined", "explanation": "fixture", "evidence": []}
    return data


def deliver_review(tmp_path, kind="quality", findings=(), verdict="pass", task_id="CHG-0012-01", agent=None, **fields):
    """Reserve a review and deliver its report, as the reviewer does."""
    ctx = context()
    started = reviews.start(task_id, kind, agent, ctx)[0]
    path = tmp_path / f"{started['review_id']}.json"
    path.write_text(json.dumps({**report_data(kind, started["run"]["commit"], findings, verdict), **fields}))
    return reviews.complete(task_id, started["review_id"], path, ctx)


def manual_evidence(task_id, tmp_path):
    """Record fresh evidence for the fixture's manual AC, which a conformance review requires."""
    path = tmp_path / "manual-note.txt"
    path.write_text("calendar shows the required occurrences")
    assert main(["task", "verify", task_id, "--manual", "AC-02", "--evidence", str(path)]) == 0


def coverage(run):
    return {key: {"status": "satisfied", "implementation": "src/bookings/model.py:1",
                  "assertion": "observable output equals the required result", "reason": "inspected assertion",
                  "evidence": [run["acceptance_evidence"].get(key) or f"git:{run['commit']}"]}
            for key in run["requirements"]}
