"""Checks proven by the PR's CI (`ci = true`): deferred by `task verify`, run when the repo, the
task or a sensitive category asks for local proof."""

import json

import pytest
from conftest import CHANGE, FOLDER, TASK, cli, show
from review_support import coverage, quality
from test_finish import failing_gates, finish
from test_shared_verification import command
from test_verify import DESIGN

from swfactory.app import task_context
from swfactory.app.review import reviews
from swfactory.app.task import landing
from swfactory.board import collect, watch
from swfactory.cli.dispatch import main
from swfactory.domain import proof
from swfactory.store.state import TaskStore

LINT = 'python -c "print(1)"'
BOOKINGS = '[approvals.categories.bookings]\npaths = ["src/bookings/*"]\n'


def configure(repo, counter, mode=None, extra="", exit_code=0):
    lines = ["schema_version = 1", "[checks]", f"lint = {json.dumps(LINT)}",
             f"test-full = {{ command = {json.dumps(command(counter, exit_code))}, ci = true }}"]
    if mode:
        lines += ["[verify]", f'ci_checks = "{mode}"']
    (repo.root / ".factory/config.toml").write_text("\n".join(lines) + f"\n{extra}", encoding="utf-8")


@pytest.fixture
def counter(tmp_path):
    return tmp_path / "count"


@pytest.fixture
def project(repo, fake_orca, monkeypatch, capsys, counter, tmp_path):
    """A submitted task whose AC-01 is verified by the `test-full` check, which CI proves."""
    monkeypatch.chdir(repo.root)
    folder = repo.root / FOLDER
    folder.mkdir(parents=True)
    ac_command = """'python -c "import sys; sys.exit(0)"'"""
    (folder / "design.md").write_text(DESIGN.replace(ac_command, "{check: test-full}"))
    (repo.root / ".factory").mkdir(exist_ok=True)
    configure(repo, counter)
    assert main(["design", "approve", CHANGE, "--message", "apruebo CHG-0012"]) == 0
    assert main(["task", "claim", TASK]) == 0
    assert main(["task", "launch", TASK, "--agent", "claude"]) == 0
    store = TaskStore(repo.root / ".factory" / "state")
    workspace = task_context.workspace_path(store.read_task(TASK))
    repo.commit("src/bookings/model.py", "RULE = 'weekly'\n", "Add recurrence model", cwd=workspace)
    (tmp_path / "shot.txt").write_text("calendar shows 4 occurrences")
    assert main(["task", "verify", TASK, "--manual", "AC-02", "--evidence", str(tmp_path / "shot.txt")]) == 0
    ctx = task_context.Context(repo.root, store)
    capsys.readouterr()
    return {"repo": repo, "store": store, "ctx": ctx}


def verify(capsys, *argv):
    code, out = cli(capsys, "task", "verify", TASK, *argv)
    assert code == 0, out
    return out


def statuses(out):
    return {e["id"]: e["status"] for e in out["data"]["executions"]}


def test_ci_check_deferred_by_verify(project, counter, capsys):
    out = verify(capsys)
    assert not counter.exists()
    assert statuses(out) == {"check:lint": "passed", "check:test-full": "ci"}
    record = project["store"].read_task(TASK)
    assert record["acceptance"]["AC-01"]["status"] == "deferred"
    assert record["checks"]["status"] == "passed"
    assert record["checks"]["results"] == {"lint": "passed", "test-full": "ci"}
    shown = show(capsys)
    assert shown["ci_checks"] == "defer" and "ci_checks_reason" not in shown


def test_ci_check_deferred_stays_deferred_in_partial_runs(project, counter, capsys):
    assert statuses(verify(capsys, "--only", "lint"))["check:test-full"] == "ci"
    verify(capsys)
    assert not counter.exists()
    assert project["store"].read_task(TASK)["checks"]["status"] == "passed"


def test_ci_check_deferred_passes_finish_with_a_warning(project, tmp_path, capsys):
    verify(capsys)
    quality(project, tmp_path, capsys)
    code, out = finish(capsys)
    assert code == 0, out
    warning = next(w for w in out["warnings"] if "PR's CI" in w)
    assert "test-full" in warning and "AC-01" in warning and "do not merge on red" in warning


def test_ci_check_deferred_does_not_fail_the_review(project, tmp_path, capsys):
    verify(capsys)
    started = reviews.start(TASK, "codex", project["ctx"])[0]
    assert "AC-01: " in started["prompt"] and "[deferred, evidence " in started["prompt"]
    assert "being deferred is not a reason to fail" in started["prompt"]
    run = started["run"]
    proof.validate_coverage({"verdict": "pass", "coverage": coverage(run)}, run)


@pytest.mark.parametrize("why", ["config", "task", "category"])
def test_ci_checks_local_runs_everything(project, counter, capsys, why):
    repo = project["repo"]
    if why == "config":
        configure(repo, counter, mode="local")
    elif why == "task":
        path = repo.root / FOLDER / "tasks.yaml"
        path.write_text(path.read_text().replace("  complexity:", "  ci_checks: local\n  complexity:", 1))
    else:
        configure(repo, counter, extra=BOOKINGS)
    out = verify(capsys)
    assert counter.read_text() == "1"
    assert statuses(out)["check:test-full"] == "passed"
    assert project["store"].read_task(TASK)["acceptance"]["AC-01"]["status"] == "verified"
    shown = show(capsys)
    assert shown["ci_checks"] == "local"
    expected = {"config": "[verify] ci_checks", "task": "ci_checks: local", "category": "bookings"}[why]
    assert expected in shown["ci_checks_reason"]


def test_ci_checks_local_finish_needs_a_local_pass(project, counter, capsys):
    verify(capsys)
    configure(project["repo"], counter, mode="local")
    details = failing_gates(capsys)
    assert any("AC-01 is deferred" in d for d in details)
    assert any("check:test-full" in d and "locally" in d for d in details)
    verify(capsys)
    assert counter.read_text() == "1"
    assert not any("AC-01" in d or "locally" in d for d in _details_or_none(capsys))


def _details_or_none(capsys):
    code, out = finish(capsys)
    return [] if code == 0 else out["error"]["details"]


def test_ci_check_only_runs_it_and_records_the_result(project, counter, capsys):
    out = verify(capsys, "--only", "test-full")
    assert counter.read_text() == "1"
    assert statuses(out)["check:test-full"] == "passed"
    assert project["store"].read_task(TASK)["acceptance"]["AC-01"]["status"] == "verified"
    assert statuses(verify(capsys, "--only", "lint"))["check:test-full"] == "passed"  # kept


def test_ci_check_only_failure_is_run_again_by_verify(project, counter, capsys):
    configure(project["repo"], counter, exit_code=1)
    verify(capsys)
    verify(capsys, "--only", "test-full")
    assert project["store"].read_task(TASK)["checks"]["status"] == "failed"
    assert statuses(verify(capsys))["check:test-full"] == "failed"
    assert counter.read_text() == "2"


def test_ci_check_pr_body_names_what_ci_proves(project, tmp_path, capsys, fake_gh):
    verify(capsys)
    quality(project, tmp_path, capsys)
    assert finish(capsys)[0] == 0
    assert cli(capsys, "task", "publish", TASK)[0] == 0
    body = json.loads((fake_gh.state / "prs.json").read_text())[0]["body"]
    line = next(line for line in body.splitlines() if "this PR's CI" in line)
    assert "test-full" in line and "AC-01" in line and "red" in line


def test_ci_check_board_shows_the_pr_ci(project, tmp_path, capsys, fake_gh, monkeypatch):
    verify(capsys)
    quality(project, tmp_path, capsys)
    assert finish(capsys)[0] == 0
    assert cli(capsys, "task", "publish", TASK)[0] == 0
    fake_gh.set_pr(1, checks=[{"name": "test", "bucket": "fail"}])
    monkeypatch.setattr(watch, "ci_cache", {})
    row = next(r for r in collect.collect(project["ctx"], tmp_path)["tasks"] if r["id"] == TASK)
    assert row["ci"]["status"] == "failed"
    assert (row["card"]["state"], row["card"]["notify"]) == ("Stopped", True)
    assert "CI failed" in row["card"]["cause"]


def test_check_skips_ci_checks(project, counter, capsys):
    assert main(["check", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["data"]["passed"] and out["data"]["skipped"] == ["test-full"]
    assert list(out["data"]["checks"]) == ["lint"] and not counter.exists()
    configure(project["repo"], counter, mode="local")
    assert main(["check", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["data"]["skipped"] == [] and counter.read_text() == "1"




def test_ci_check_deferred_is_not_merged_without_ci(project, tmp_path, capsys, fake_gh, monkeypatch):
    """With checks left to CI, a PR that has no checks at all proves nothing: publish does not merge."""
    from test_integrate import publish_merge

    monkeypatch.setattr(landing, "CI_GRACE_SECONDS", 0)
    verify(capsys)
    quality(project, tmp_path, capsys)
    assert finish(capsys)[0] == 0
    assert cli(capsys, "task", "publish", TASK)[0] == 0
    fake_gh.set_pr(1, checks=[])
    code, out = publish_merge()
    assert code == 0, out
    assert (out["data"]["merged"], out["data"]["state"]) == (False, "to_merge")
    assert any("no CI checks" in w and "test-full" in w for w in out["warnings"])
    assert not [c for c in fake_gh.calls() if c[:2] == ["pr", "merge"]]


def test_status_and_show_json_include_deferred_count(project, capsys):
    verify(capsys)
    code, status_out = cli(capsys, "status")
    assert code == 0, status_out
    row = next(t for t in status_out["data"]["tasks"] if t["id"] == TASK)
    assert row["acceptance"] == {"verified": 1, "deferred": 1, "total": 2}
    assert main(["task", "show", TASK, "--json"]) == 0
    show_out = json.loads(capsys.readouterr().out)
    assert show_out["data"]["acceptance"] == {"verified": 1, "deferred": 1, "total": 2, "pending": ["AC-01"]}
