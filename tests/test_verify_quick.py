"""`quick` per check: SWFACTORY_BASE/SWFACTORY_CHANGED env, `task verify --quick`,
defer-mode quick runs, sensitive/local full-command forcing, and finish/PR/board texts."""

import json
import sys
import threading
import time
from pathlib import Path

import pytest
from conftest import CHANGE, FOLDER, TASK, cli
from review_support import report_data
from test_board import run_page
from test_finish import finish
from test_shared_verification import command
from test_verify import DESIGN

from swfactory import board, git, locks, reviews, tasks
from swfactory.cli import main
from swfactory.state import TaskStore

LINT = f'"{sys.executable}" -c "print(1)"'
BOOKINGS = '[approvals.categories.bookings]\npaths = ["src/bookings/*"]\n'


def py_cmd(code: str) -> str:
    return f'"{sys.executable}" -c "{code}"'


def env_dump_cmd(out_file: Path) -> str:
    code = (
        "import json, os, pathlib; "
        "p = os.environ.get('SWFACTORY_CHANGED'); "
        "changed = pathlib.Path(p).read_text(encoding='utf-8').splitlines() "
        "if p and pathlib.Path(p).exists() else None; "
        f"pathlib.Path({out_file.as_posix()!r}).write_text("
        "json.dumps({'base': os.environ.get('SWFACTORY_BASE'), 'changed_path': p, "
        "'changed': changed}), encoding='utf-8')"
    )
    return py_cmd(code)


def configure(repo, full_counter, quick_counter, *, ci=True, mode=None, extra="",
              full_exit=0, quick_exit=0, quick_cmd=None, full_cmd=None, lint_cmd=LINT, extra_checks=""):
    fcmd = full_cmd or command(full_counter, full_exit)
    qcmd = quick_cmd or command(quick_counter, quick_exit)
    parts = [f"command = {json.dumps(fcmd)}", f"quick = {json.dumps(qcmd)}"]
    if ci:
        parts.append("ci = true")
    lines = ["schema_version = 1", "[checks]", f"lint = {json.dumps(lint_cmd)}",
             f"test = {{ {', '.join(parts)} }}"]
    if extra_checks:
        lines.append(extra_checks)
    if mode:
        lines += ["[verify]", f'ci_checks = "{mode}"']
    (repo.root / ".factory/config.toml").write_text("\n".join(lines) + f"\n{extra}", encoding="utf-8")


@pytest.fixture
def counters(tmp_path):
    return tmp_path / "full_count", tmp_path / "quick_count"


@pytest.fixture
def project(repo, fake_orca, monkeypatch, capsys, counters, tmp_path):
    """A claimed task whose AC-01 is verified by `test` (with `quick` and `ci = true`)."""
    monkeypatch.chdir(repo.root)
    folder = repo.root / FOLDER
    folder.mkdir(parents=True)
    ac_command = """'python -c "import sys; sys.exit(0)"'"""
    (folder / "design.md").write_text(DESIGN.replace(ac_command, "{check: test}"))
    (repo.root / ".factory").mkdir(exist_ok=True)
    full_c, quick_c = counters
    configure(repo, full_c, quick_c)
    assert main(["design", "approve", CHANGE, "--message", "approve CHG-0012"]) == 0
    assert main(["task", "claim", TASK]) == 0
    assert main(["task", "launch", TASK, "--agent", "claude"]) == 0
    store = TaskStore(repo.root / ".factory" / "state")
    workspace = tasks.workspace_path(store.read_task(TASK))
    repo.commit("src/bookings/model.py", "RULE = 'weekly'\n", "Add recurrence model", cwd=workspace)
    (tmp_path / "shot.txt").write_text("calendar shows 4 occurrences")
    assert main(["task", "verify", TASK, "--manual", "AC-02", "--evidence", str(tmp_path / "shot.txt")]) == 0
    ctx = tasks.Context(repo.root, store)
    capsys.readouterr()
    return {"repo": repo, "store": store, "ctx": ctx, "workspace": workspace}


def quality(project, tmp_path, capsys):
    run = reviews.start(TASK, None, project["ctx"])[0]
    report = tmp_path / "quality.json"
    report.write_text(json.dumps(report_data(run["run"])))
    reviews.complete(TASK, run["review_id"], report, project["ctx"])
    capsys.readouterr()


def test_env_base_and_changed_passed_to_command_and_quick(project, counters, capsys, tmp_path):
    repo, workspace = project["repo"], project["workspace"]
    full_c, quick_c = counters
    quick_env = tmp_path / "quick_env.json"
    full_env = tmp_path / "full_env.json"
    configure(repo, full_c, quick_c, quick_cmd=env_dump_cmd(quick_env), full_cmd=env_dump_cmd(full_env))

    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0, out
    data = json.loads(quick_env.read_text(encoding="utf-8"))
    expected_base = git.merge_base("main", workspace)
    assert data["base"] == expected_base
    assert data["changed"] == ["src/bookings/model.py"]
    assert not Path(data["changed_path"]).exists()  # temp file cleaned up

    # Full command in local mode receives the same variables.
    configure(repo, full_c, quick_c, mode="local", quick_cmd=env_dump_cmd(quick_env), full_cmd=env_dump_cmd(full_env))
    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0, out
    data_full = json.loads(full_env.read_text(encoding="utf-8"))
    assert data_full["base"] == expected_base
    assert data_full["changed"] == ["src/bookings/model.py"]
    assert not Path(data_full["changed_path"]).exists()


def test_verify_quick_flag_no_evidence_allows_dirty_and_only_selects_non_ci(project, counters, capsys, tmp_path):
    repo, store, workspace = project["repo"], project["store"], project["workspace"]
    full_c, quick_c = counters
    lint_c = tmp_path / "lint_count"
    e2e_c = tmp_path / "e2e_count"
    quick_env = tmp_path / "quick_env.json"
    configure(
        repo, full_c, quick_c,
        lint_cmd=command(lint_c),
        quick_cmd=env_dump_cmd(quick_env),
        extra_checks=f'e2e = {{ command = {json.dumps(command(e2e_c))}, ci = true }}',
    )
    # Uncommitted edit to behavioral file is allowed with --quick and included in SWFACTORY_CHANGED.
    (workspace / "src/bookings/model.py").write_text("RULE = 'daily'\n", encoding="utf-8")
    (workspace / "src/bookings/new_helper.py").write_text("X = 1\n", encoding="utf-8")

    before = store.read_task(TASK)
    evidence_root = store.root / "evidence" / TASK
    evidence_before = sorted(p.name for p in evidence_root.iterdir()) if evidence_root.exists() else []

    code, out = cli(capsys, "task", "verify", TASK, "--quick")
    assert code == 0, out
    assert out["data"]["status"] == "pass"
    assert out["data"]["quick"] is True
    assert out["data"]["ran"] == ["check:test"]
    assert not full_c.exists() and not lint_c.exists() and not e2e_c.exists()
    env_data = json.loads(quick_env.read_text(encoding="utf-8"))
    assert env_data["changed"] == ["src/bookings/model.py", "src/bookings/new_helper.py"]
    # No evidence recorded and task state unchanged.
    assert store.read_task(TASK) == before
    evidence_after = sorted(p.name for p in evidence_root.iterdir()) if evidence_root.exists() else []
    assert evidence_after == evidence_before

    # --only includes non-ci check when named, but still skips ci-without-quick.
    code, out = cli(capsys, "task", "verify", TASK, "--quick", "--only", "lint,e2e")
    assert code == 0, out
    assert out["data"]["ran"] == ["check:lint"]
    assert lint_c.read_text() == "1"
    assert not e2e_c.exists()
    assert store.read_task(TASK) == before


def test_verify_quick_runs_each_quick_command_and_warns_when_none_configured(project, counters, capsys, tmp_path):
    repo, store = project["repo"], project["store"]
    full_c, quick_c = counters
    lint_full_c, lint_quick_c = tmp_path / "lint_full", tmp_path / "lint_quick"
    # Two checks with quick declared: --quick runs both quick commands and neither full command.
    lines = [
        "schema_version = 1",
        "[checks]",
        f"lint = {{ command = {json.dumps(command(lint_full_c))}, quick = {json.dumps(command(lint_quick_c))} }}",
        f"test = {{ command = {json.dumps(command(full_c))}, quick = {json.dumps(command(quick_c))}, ci = true }}",
    ]
    (repo.root / ".factory/config.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    before = store.read_task(TASK)
    code, out = cli(capsys, "task", "verify", TASK, "--quick")
    assert code == 0, out
    assert out["data"]["status"] == "pass"
    assert set(out["data"]["ran"]) == {"check:lint", "check:test"}
    assert lint_quick_c.read_text() == "1" and quick_c.read_text() == "1"
    assert not lint_full_c.exists() and not full_c.exists()
    assert store.read_task(TASK) == before

    # No check declares quick: --quick runs nothing, warns, and leaves task state untouched.
    (repo.root / ".factory/config.toml").write_text(
        f'schema_version = 1\n[checks]\nlint = {json.dumps(LINT)}\n'
        f'test = {{ command = {json.dumps(command(full_c))}, ci = true }}\n',
        encoding="utf-8",
    )
    code, out = cli(capsys, "task", "verify", TASK, "--quick")
    assert code == 0, out
    assert out["data"]["status"] == "pass"
    assert out["data"]["ran"] == []
    assert any("quick" in w.lower() for w in out["warnings"])
    assert not full_c.exists()
    assert store.read_task(TASK) == before


@pytest.mark.parametrize("verify_cfg", ["[verify]\nexclusive = true\n", "[verify]\nmax_parallel = 1\n"])
def test_verify_quick_takes_a_slot(project, counters, capsys, verify_cfg):
    repo, store = project["repo"], project["store"]
    full_c, quick_c = counters
    configure(repo, full_c, quick_c, extra=verify_cfg)

    released = threading.Event()
    entered = threading.Event()

    def hold_slot():
        with locks.shared_verify(store.root, "CHG-0099.1", slots=1):
            entered.set()
            released.wait(timeout=10)

    holder = threading.Thread(target=hold_slot, daemon=True)
    holder.start()
    assert entered.wait(timeout=5)
    t0 = time.monotonic()

    def release_soon():
        time.sleep(0.4)
        released.set()

    threading.Thread(target=release_soon, daemon=True).start()
    code, out = cli(capsys, "task", "verify", TASK, "--quick")
    elapsed = time.monotonic() - t0
    holder.join(timeout=5)
    assert code == 0, out
    assert elapsed >= 0.35
    assert quick_c.read_text() == "1"


@pytest.mark.parametrize("flags", [
    ("--quick", "--force"),
    ("--quick", "--manual", "AC-02", "--evidence", "shot.txt"),
])
def test_verify_quick_flag_conflicts(project, capsys, flags):
    code, out = cli(capsys, "task", "verify", TASK, *flags)
    assert code == 2 and out["error"]["code"] == "usage_error"


def test_defer_mode_with_quick_pass_and_reuse(project, counters, capsys):
    repo, store, workspace = project["repo"], project["store"], project["workspace"]
    full_c, quick_c = counters
    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0, out
    assert not full_c.exists() and quick_c.read_text() == "1"
    by_id = {e["id"]: e for e in out["data"]["executions"]}
    test_exec = by_id["check:test"]
    assert test_exec["status"] == "ci"
    assert test_exec["quick"]["status"] == "passed"
    assert isinstance(test_exec["quick"]["seconds"], int | float)
    assert (store.root / test_exec["quick"]["evidence"]).is_file()
    record = store.read_task(TASK)
    assert record["checks"]["status"] == "passed"
    assert record["acceptance"]["AC-01"]["status"] == "deferred"

    # Repeat on same commit: reused, quick does not run again.
    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0, out
    assert quick_c.read_text() == "1"

    # New behavioral commit: quick runs again.
    repo.commit("src/bookings/model.py", "RULE = 'monthly'\n", "Update rule", cwd=workspace)
    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0, out
    assert quick_c.read_text() == "2" and not full_c.exists()


def test_defer_mode_with_quick_failure_fails_verify_and_reruns_quick(project, counters, capsys):
    repo, store = project["repo"], project["store"]
    full_c, quick_c = counters
    configure(repo, full_c, quick_c, quick_exit=1)
    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0, out
    assert out["data"]["status"] == "fail"
    assert not full_c.exists() and quick_c.read_text() == "1"
    record = store.read_task(TASK)
    assert record["checks"]["status"] == "failed"
    assert record["acceptance"]["AC-01"]["status"] == "failed"
    test_exec = next(e for e in record["verification_runs"] if e["id"] == "check:test")
    assert test_exec["status"] == "failed"
    assert test_exec["quick"]["status"] == "failed"

    # Fix quick and re-run verify: re-runs quick (NOT full command).
    configure(repo, full_c, quick_c, quick_exit=0)
    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0, out
    assert out["data"]["status"] == "pass"
    assert not full_c.exists() and quick_c.read_text() == "2"


@pytest.mark.parametrize("why", ["config", "task", "category"])
def test_local_mode_and_sensitive_category_force_full_command_over_quick(project, counters, capsys, why):
    repo, store = project["repo"], project["store"]
    full_c, quick_c = counters
    if why == "config":
        configure(repo, full_c, quick_c, mode="local")
    elif why == "task":
        path = repo.root / FOLDER / "tasks.yaml"
        path.write_text(path.read_text().replace("  complexity:", "  ci_checks: local\n  complexity:", 1))
    else:
        configure(repo, full_c, quick_c, extra=BOOKINGS)
    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0, out
    assert full_c.read_text() == "1" and not quick_c.exists()
    record = store.read_task(TASK)
    assert record["acceptance"]["AC-01"]["status"] == "verified"
    test_exec = next(e for e in record["verification_runs"] if e["id"] == "check:test")
    assert test_exec["status"] == "passed"
    assert "quick" not in test_exec


def test_quick_without_ci_runs_full_command_on_normal_verify(project, counters, capsys):
    repo, store = project["repo"], project["store"]
    full_c, quick_c = counters
    configure(repo, full_c, quick_c, ci=False)
    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0, out
    assert full_c.read_text() == "1" and not quick_c.exists()
    assert store.read_task(TASK)["acceptance"]["AC-01"]["status"] == "verified"


def test_finish_pr_body_and_board_texts_with_quick_ci(project, tmp_path, capsys, fake_gh):
    code, out = cli(capsys, "task", "verify", TASK)
    assert code == 0, out
    quality(project, tmp_path, capsys)
    code, out = finish(capsys)
    assert code == 0, out
    assert any("related tests passed locally; full suite in CI" in w and "test" in w for w in out["warnings"])

    assert cli(capsys, "task", "publish", TASK)[0] == 0
    body = json.loads((fake_gh.state / "prs.json").read_text())[0]["body"]
    assert "Related tests passed locally; full suite in CI" in body

    row = next(r for r in board.collect(project["ctx"], tmp_path)["tasks"] if r["id"] == TASK)
    assert row["checks_quick_ci"] is True

    run_page(tmp_path, """
const t = { state: "to_merge", checks: "passed", checks_quick_ci: true,
  review_status: {}, updated_at: "2026-10-01T10:00:00Z" };
const got = activityOf(t).text;
if (got !== "Related tests passed locally; full suite in CI") throw new Error(got);
const plain = activityOf({ ...t, checks_quick_ci: false }).text;
if (plain !== "Checks passed") throw new Error(plain);
""")
