"""Proven checks and managed review reports for integration fixtures."""

import contextlib
import io
import json
import tempfile
from pathlib import Path

from conftest import git

from swfactory.app import task_context
from swfactory.app.review import reviews
from swfactory.app.review import status as review_status
from swfactory.app.task import catalog as task_catalog
from swfactory.cli.dispatch import main
from swfactory.store.state import TaskStore

CHECKS = "\n[checks]\ntest = 'python -c \"print(1)\"'\n"


def commit_work(project, task_id="CHG-0012-01"):
    """Give the task a real diff (reviews of an empty one are refused), with the passing test its
    command criterion runs."""
    record = TaskStore(project.root / ".factory/state").read_task(task_id)
    cwd = task_context.workspace_path(record)
    test = cwd / "tests/bookings/test_recurrence.py"
    test.parent.mkdir(parents=True, exist_ok=True)
    test.write_text("def test_weekly():\n    assert len(range(4)) == 4\n")
    git("add", str(test), cwd=cwd)
    project.commit("src/bookings/model.py", "WEEKLY = 4\n", "task work", cwd=cwd)


def context():
    return task_context.Context(Path.cwd(), TaskStore(Path.cwd() / ".factory/state"))


def prove(task_id="CHG-0012-01", manual=True):
    """Verify the task, which a review requires; add a passing project check when there is none. With
    `manual`, also record evidence for the manual criteria, which a review requires too."""
    config = Path.cwd() / ".factory/config.toml"
    text = config.read_text() if config.exists() else ""
    if "[checks]" not in text:
        config.parent.mkdir(exist_ok=True)
        config.write_text((text or "schema_version = 1\n") + CHECKS)
    with contextlib.redirect_stdout(io.StringIO()) as output:
        code = main(["task", "verify", task_id])
    assert code == 0, output.getvalue()
    if manual:
        record_manual(task_id)


def record_manual(task_id):
    ctx = context()
    for ac, how in task_catalog.catalog(ctx)[task_id]["acceptance"].items():
        if how != "manual":
            continue
        with tempfile.TemporaryDirectory() as folder:
            note = Path(folder) / "manual-note.txt"
            note.write_text("calendar shows the required occurrences")
            with contextlib.redirect_stdout(io.StringIO()) as output:
                code = main(["task", "verify", task_id, "--manual", ac, "--evidence", str(note)])
            assert code == 0, output.getvalue()


def coverage(run):
    return {key: {"status": "satisfied", "note": "src/bookings/model.py:1; inspected assertion",
                  "evidence": [run["acceptance_evidence"].get(key) or f"git:{run['commit']}"]}
            for key in run["requirements"]}


def report_data(run, findings=(), verdict="pass"):
    """A report for the stored `run`, every requirement satisfied."""
    return {"commit": run["commit"], "verdict": verdict, "coverage": coverage(run),
            "findings": [{"kind": "quality", **f} for f in findings]}


def deliver_review(tmp_path, findings=(), verdict="pass", task_id="CHG-0012-01", agent=None, ctx=None, **fields):
    """Reserve a review and deliver its report, as the reviewer does."""
    ctx = ctx or context()
    started = reviews.start(task_id, agent, ctx)[0]
    path = tmp_path / f"{started['review_id']}.json"
    path.write_text(json.dumps({**report_data(started["run"], findings, verdict), **fields}))
    return reviews.complete(task_id, started["review_id"], path, ctx)


def quality(project, tmp_path, capsys, task_id="CHG-0012-01"):
    run = reviews.start(task_id, None, project["ctx"])[0]
    report = tmp_path / "quality.json"
    report.write_text(json.dumps(report_data(run["run"])))
    reviews.complete(task_id, run["review_id"], report, project["ctx"])
    capsys.readouterr()


def reviewed(ctx, tmp_path, task_id="CHG-0012-01"):
    """The task has a passing review; returns its workspace."""
    deliver_review(tmp_path, task_id=task_id, ctx=ctx)
    record = ctx.store.read_task(task_id)
    status = review_status.gates(task_catalog.catalog(ctx)[task_id], record, task_context.task_config(ctx), ctx)
    assert status == {"review": "passed"}
    return task_context.workspace_path(ctx.store.read_task(task_id))


def manual_evidence(task_id, tmp_path):
    """Record fresh evidence for the fixture's manual AC, which a review requires."""
    record_manual(task_id)
