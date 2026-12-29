"""Tests for per-task workspace numbers, port blocks, IDs, and [workspace.env]."""

from __future__ import annotations

import json
import re
import socket
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from conftest import TASK, git

from swfactory.adapters import runner
from swfactory.app import task_context, workspaces
from swfactory.app.quick import quick
from swfactory.app.task import claim as task_claim
from swfactory.app.task import cleanup as task_cleanup
from swfactory.app.task import evidence as task_evidence
from swfactory.app.task import execution as task_execution
from swfactory.app.task import show as task_show
from swfactory.app.task import verify as task_verify
from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.store import config, runs, workspace_numbers
from swfactory.store.state import TaskStore
from swfactory.supervisor.launcher import Supervisor


def _second_task(repo) -> str:
    """Add a second ready task to the approved change in `repo`."""
    design = repo.root / ".factory" / "changes" / "CHG-0001-example" / "design.md"
    text = design.read_text(encoding="utf-8")
    second = text.replace(TASK, "CHG-0001-02").replace("Task one", "Task two")
    if "CHG-0001-02" not in text:
        # Append a second task section and update the task table/heading if needed.
        design.write_text(text + "\n\n### Task CHG-0001-02: Second task\n\n"
                          "- **AC-0001-02-01**: pass (`python -c \"print('ok')\"`)\n", encoding="utf-8")
    else:
        design.write_text(second, encoding="utf-8")
    git("add", "-A", cwd=repo.root)
    git("commit", "-m", "add second task", cwd=repo.root)
    git("push", "origin", "main", cwd=repo.root)
    return "CHG-0001-02"


def _make_worktree(main: Path, name: str) -> Path:
    made = workspaces.create(name, "main", main, {"workspace": {"copy": []}, "git": {}})
    return Path(made["path"])


def test_id_format_and_windows_path_hash(tmp_path):
    win_upper = Path(r"C:\Users\Alice\Repo")
    win_lower = Path("c:/users/alice/repo")
    assert workspace_numbers.repo_hash(win_upper) == workspace_numbers.repo_hash(win_lower)

    state = tmp_path / ".factory" / "state"
    main = tmp_path / "repo"
    main.mkdir()
    ws = _make_worktree_dir(tmp_path, "chg-0001-01-very-long-workspace-name-exceeding-limit")
    entry = workspace_numbers.ensure(state, main, ws, task_id="CHG-0001-01-LONG-TASK-ID")
    assert entry is not None
    ws_id = entry["id"]
    assert len(ws_id) <= 32
    assert re.fullmatch(r"[a-z][a-z0-9_]*", ws_id)


def _make_worktree_dir(tmp_path: Path, name: str) -> Path:
    ws = tmp_path / "worktrees" / name
    ws.mkdir(parents=True)
    (ws / ".git").write_text("gitdir: /nonexistent\n", encoding="utf-8")
    return ws


def test_two_allocations_differ_and_freed_number_reused_but_id_not(tmp_path):
    state = tmp_path / ".factory" / "state"
    main = tmp_path / "repo"
    main.mkdir()
    ws1 = _make_worktree_dir(tmp_path, "ws-one")
    ws2 = _make_worktree_dir(tmp_path, "ws-two")

    e1 = workspace_numbers.ensure(state, main, ws1, task_id="CHG-0001-01")
    e2 = workspace_numbers.ensure(state, main, ws2, task_id="CHG-0001-02")
    assert e1 is not None and e2 is not None
    assert e1["number"] == 1
    assert e2["number"] == 2
    assert e1["port_base"] != e2["port_base"]
    assert e1["id"] != e2["id"]

    workspace_numbers.release(state, ws1.name)
    ws3 = _make_worktree_dir(tmp_path, "ws-three")
    e3 = workspace_numbers.ensure(state, main, ws3, task_id="CHG-0001-01")
    assert e3 is not None
    assert e3["number"] == 1
    assert e3["id"] != e1["id"]


def test_pre_upgrade_workspace_assigned_lazily_and_missing_pruned(tmp_path):
    state = tmp_path / ".factory" / "state"
    main = tmp_path / "repo"
    main.mkdir()
    ws1 = _make_worktree_dir(tmp_path, "ws-one")
    ws2 = _make_worktree_dir(tmp_path, "ws-two")

    e1 = workspace_numbers.ensure(state, main, ws1, task_id="CHG-0001-01")
    assert e1 is not None and e1["number"] == 1

    # Hand-delete ws1 without calling release(); ws2 (pre-upgrade) should prune ws1 and reuse 1.
    (ws1 / ".git").unlink()
    ws1.rmdir()
    assert workspace_numbers.lookup(state, ws2) is None
    e2 = workspace_numbers.ensure(state, main, ws2, task_id="CHG-0001-02")
    assert e2 is not None
    assert e2["number"] == 1
    assert workspace_numbers.lookup(state, ws1) is None


def test_concurrent_allocation_gives_unique_numbers(tmp_path):
    state = tmp_path / ".factory" / "state"
    main = tmp_path / "repo"
    main.mkdir()
    dirs = [_make_worktree_dir(tmp_path, f"ws-{i}") for i in range(8)]

    def alloc(idx: int) -> int:
        entry = workspace_numbers.ensure(state, main, dirs[idx], task_id=f"CHG-0001-{idx:02d}")
        assert entry is not None
        return entry["number"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        numbers = list(pool.map(alloc, range(8)))
    assert sorted(numbers) == list(range(1, 9))


def test_busy_port_block_is_skipped(tmp_path):
    state = tmp_path / ".factory" / "state"
    main = tmp_path / "repo"
    main.mkdir()
    ws1 = _make_worktree_dir(tmp_path, "ws-one")

    # A real bound socket makes block 1 busy; the probe skips to block 2 without assuming OS ports for block 2 are free.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
        blocker.bind(("127.0.0.1", 0))
        busy_port = blocker.getsockname()[1]
        assert not workspace_numbers._block_free(busy_port)

        base = 20000
        e1 = workspace_numbers.ensure(
            state,
            main,
            ws1,
            task_id="CHG-0001-01",
            port_base=base,
            block_free=lambda port: workspace_numbers._block_free(busy_port) if port == base else port == base + 10,
        )
        assert e1 is not None
        assert e1["number"] == 2
        assert e1["port_base"] == base + 10


def _ctx(main: Path) -> task_context.Context:
    return task_context.Context(main, TaskStore(main / ".factory" / "state"))


def test_main_checkout_gets_nothing(repo):
    ctx = _ctx(repo.root)
    assert workspace_numbers.ensure(ctx.store.root, repo.root, repo.root, task_id=TASK) is None
    assert workspace_numbers.lookup(ctx.store.root, repo.root) is None
    assert workspaces.workspace_env(repo.root, repo.root, task_context.task_config(ctx)) == {}


def test_config_workspace_env_validation(tmp_path):
    def write_cfg(body: str) -> Path:
        p = tmp_path / "config.toml"
        p.write_text(body, encoding="utf-8")
        return p

    valid = write_cfg("""
[workspace]
port_base = 22000

[workspace.env]
PORT = "{port}"
API_PORT = "{port+1}"
LAST_PORT = "{port+9}"
DB_NAME = "{id}"
WS_NUM = "{number}"
KEEP_SHELL = "${HOME}/tmp"
""")
    cfg = config.load_config(valid)
    assert cfg["workspace"]["port_base"] == 22000
    assert cfg["workspace"]["env"]["PORT"] == "{port}"

    for bad_toml in (
        '[workspace]\nport_base = 0\n',
        '[workspace]\nport_base = 65530\n',
        '[workspace.env]\nPORT = "{port+10}"\n',
        '[workspace.env]\nPORT = "{unknown}"\n',
        '[workspace.env]\nSWFACTORY_PORT_BASE = "{port}"\n',
        '[workspace.env]\nORCA_PORT = "{port}"\n',
    ):
        with pytest.raises(FactoryError) as exc:
            config.load_config(write_cfg(bad_toml))
        assert exc.value.code == "config_invalid"
        assert exc.value.exit_code == EXIT_PRECONDITION


def test_claim_cleanup_and_show_workspace_env(project):
    ctx = _ctx(project.root)
    claimed, _ = task_claim.claim(TASK, ctx)
    ws_path = Path(claimed["path"])
    entry = workspace_numbers.lookup(ctx.store.root, ws_path)
    assert entry is not None
    assert entry["number"] == 1

    shown = task_show.show_task(TASK, ctx)
    assert shown["workspace_env"] == {
        "number": entry["number"],
        "id": entry["id"],
        "port_base": entry["port_base"],
    }

    # Cleanup --keep keeps the workspace number; normal cleanup releases it.
    ctx.store.update_task(TASK, lambda s: {**s, "state": "done"}, "done")
    task_cleanup.cleanup(TASK, ctx, keep=True)
    assert workspace_numbers.lookup(ctx.store.root, ws_path) is not None

    task_cleanup.cleanup(TASK, ctx, keep=False)
    assert workspace_numbers.lookup(ctx.store.root, ws_path) is None


def test_every_process_kind_receives_workspace_env(project, tmp_path, monkeypatch):
    cfg_path = project.root / ".factory" / "config.toml"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    existing = cfg_path.read_text(encoding="utf-8") if cfg_path.exists() else ""
    cfg_path.write_text(
        existing + '\n[workspace.env]\nAPP_PORT = "{port+2}"\nSHELL_VAR = "${KEEP_ME}"\n',
        encoding="utf-8",
    )
    git("add", "-A", cwd=project.root)
    git("commit", "-m", "add workspace.env", cwd=project.root)
    git("push", "origin", "main", cwd=project.root)

    ctx = _ctx(project.root)
    claimed, _ = task_claim.claim(TASK, ctx)
    ws_path = Path(claimed["path"])
    entry = workspace_numbers.lookup(ctx.store.root, ws_path)
    assert entry is not None
    expected_port_base = str(entry["port_base"])
    expected_app_port = str(entry["port_base"] + 2)
    expected_id = entry["id"]

    # 1. Hook env
    h_env = workspaces.hook_env(project.root, ws_path, claimed["branch"], task_context.task_config(ctx), TASK)
    assert h_env["SWFACTORY_WORKSPACE_NUMBER"] == "1"
    assert h_env["SWFACTORY_WORKSPACE_ID"] == expected_id
    assert h_env["SWFACTORY_PORT_BASE"] == expected_port_base
    assert h_env["APP_PORT"] == expected_app_port
    assert h_env["SHELL_VAR"] == "${KEEP_ME}"

    # 2. runner.run_ready (via task_execution.require_ready)
    dump_py = ws_path / "dump_env.py"
    dump_py.write_text(
        "import json, os, pathlib; "
        "pathlib.Path('env.json').write_text(json.dumps({k: os.environ.get(k) for k in "
        "('SWFACTORY_WORKSPACE_NUMBER', 'SWFACTORY_WORKSPACE_ID', 'SWFACTORY_PORT_BASE', 'APP_PORT')}))\n",
        encoding="utf-8",
    )
    rc, out = runner.run_ready(f'"{sys.executable}" "{dump_py}"', ws_path, 10, env=h_env)
    assert rc == 0, out
    seen = json.loads((ws_path / "env.json").read_text(encoding="utf-8"))
    assert seen == {
        "SWFACTORY_WORKSPACE_NUMBER": "1",
        "SWFACTORY_WORKSPACE_ID": expected_id,
        "SWFACTORY_PORT_BASE": expected_port_base,
        "APP_PORT": expected_app_port,
    }

    # 3. Check command (swfactory check) and acceptance command (task verify)
    check_script = ws_path / "check_env.py"
    check_script.write_text(
        "import json, os, pathlib; "
        "pathlib.Path('check_seen.json').write_text(json.dumps({k: os.environ.get(k) for k in "
        "('SWFACTORY_WORKSPACE_NUMBER', 'SWFACTORY_WORKSPACE_ID', 'SWFACTORY_PORT_BASE', 'APP_PORT')}))\n",
        encoding="utf-8",
    )
    envcheck_cmd = json.dumps(f'"{sys.executable}" {check_script.name}')
    cfg_path.write_text(
        cfg_path.read_text(encoding="utf-8") + f"\n[checks]\nenvcheck = {envcheck_cmd}\n",
        encoding="utf-8",
    )
    git("add", "-A", cwd=project.root)
    git("commit", "-m", "add envcheck", cwd=project.root)
    git("push", "origin", "main", cwd=project.root)
    check_res, _ = task_execution.run_checks(ws_path, _ctx(project.root))
    assert check_res["passed"]
    assert json.loads((ws_path / "check_seen.json").read_text(encoding="utf-8")) == seen

    # 4. Launcher environment()
    task_run: runs.Run = {
        "id": "run-1",
        "subject": {"kind": "task", "id": TASK},
        "role": "lead",
        "provider": "claude",
        "cwd": str(ws_path),
    }  # type: ignore[typeddict-item]
    sup = Supervisor(ctx.store.root, task_run, 1.0)
    l_env = sup.environment()
    assert l_env["SWFACTORY_WORKSPACE_NUMBER"] == "1"
    assert l_env["SWFACTORY_WORKSPACE_ID"] == expected_id
    assert l_env["SWFACTORY_PORT_BASE"] == expected_port_base
    assert l_env["APP_PORT"] == expected_app_port

    # Launcher in main checkout gets none of the workspace variables even if inherited in os.environ
    monkeypatch.setenv("SWFACTORY_WORKSPACE_NUMBER", "99")
    main_run: runs.Run = {
        "id": "run-2",
        "subject": {"kind": "idea", "id": "IDEA-1"},
        "role": "lead",
        "provider": "claude",
        "cwd": str(project.root),
    }  # type: ignore[typeddict-item]
    main_sup = Supervisor(ctx.store.root, main_run, 1.0)
    m_env = main_sup.environment()
    assert "SWFACTORY_WORKSPACE_NUMBER" not in m_env
    assert "SWFACTORY_WORKSPACE_ID" not in m_env
    assert "SWFACTORY_PORT_BASE" not in m_env

    # 5. task_verify.verify (ready + check + acceptance)
    ready_script = ws_path / "ready_env.py"
    ready_script.write_text(
        "import json, os, pathlib; "
        "pathlib.Path('ready_seen.json').write_text(json.dumps({k: os.environ.get(k) for k in "
        "('SWFACTORY_WORKSPACE_NUMBER', 'SWFACTORY_WORKSPACE_ID', 'SWFACTORY_PORT_BASE', 'APP_PORT')}))\n",
        encoding="utf-8",
    )
    ready_cmd = json.dumps(f'"{sys.executable}" {ready_script.name}')
    cfg_path.write_text(
        cfg_path.read_text(encoding="utf-8") + f"\n[verify]\nready = {ready_cmd}\n",
        encoding="utf-8",
    )
    git("add", "-A", cwd=project.root)
    git("commit", "-m", "add verify ready", cwd=project.root)
    git("push", "origin", "main", cwd=project.root)
    git("add", "-A", cwd=ws_path)
    git("commit", "-m", "add env scripts", cwd=ws_path)
    verified, _ = task_verify.verify(TASK, _ctx(project.root), only=["check:envcheck"], force=True)
    assert verified["checks"]["results"]["envcheck"] == "passed"
    assert json.loads((ws_path / "ready_seen.json").read_text(encoding="utf-8")) == seen

    # 6. quick proof in a quick worktree
    q_entry, _ = quick.start("check proof env", _ctx(project.root))
    q_path = Path(q_entry["path"])
    q_ws = workspace_numbers.lookup(ctx.store.root, q_path)
    assert q_ws is not None
    q_seen = {
        "SWFACTORY_WORKSPACE_NUMBER": str(q_ws["number"]),
        "SWFACTORY_WORKSPACE_ID": q_ws["id"],
        "SWFACTORY_PORT_BASE": str(q_ws["port_base"]),
        "APP_PORT": str(q_ws["port_base"] + 2),
    }
    proof_script = q_path / "proof_env.py"
    proof_script.write_text(
        "import json, os, pathlib, sys; "
        "pathlib.Path('proof_seen.json').write_text(json.dumps({k: os.environ.get(k) for k in "
        "('SWFACTORY_WORKSPACE_NUMBER', 'SWFACTORY_WORKSPACE_ID', 'SWFACTORY_PORT_BASE', 'APP_PORT')})); "
        "sys.exit(1 if os.environ.get('APP_PORT') == sys.argv[1] else 0)\n",
        encoding="utf-8",
    )
    with pytest.raises(FactoryError) as exc:
        quick.proof_fails(q_entry["id"], f'"{sys.executable}" "{proof_script}" wrong', _ctx(project.root))
    assert exc.value.code == "proof_not_failing"
    assert json.loads((q_path / "proof_seen.json").read_text(encoding="utf-8")) == q_seen


def test_workspace_env_change_invalidates_verify_digest(repo):
    cfg_path = repo.root / ".factory" / "config.toml"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_before = config.load_config(cfg_path)
    existing = cfg_path.read_text(encoding="utf-8") if cfg_path.exists() else ""
    cfg_path.write_text(
        existing + '\n[workspace.env]\nAPP_PORT = "{port}"\n',
        encoding="utf-8",
    )
    cfg_after = config.load_config(cfg_path)
    assert task_evidence.policy_digest(cfg_before) != task_evidence.policy_digest(cfg_after)
