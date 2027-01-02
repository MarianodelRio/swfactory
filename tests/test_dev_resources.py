"""Tests for K6 worker resource guard, cache copying, start, and reports in scripts/dev.py."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from conftest import Repo, git

pytestmark = pytest.mark.platform

REPO_ROOT = Path(__file__).resolve().parent.parent
DEV_SCRIPT = REPO_ROOT / "scripts" / "dev.py"


def _load_dev_module() -> Any:
    spec = importlib.util.spec_from_file_location("dev_script_k6", DEV_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


FAKE_GH_CODE = r'''
import json
import os
import sys
from pathlib import Path

state = Path(os.environ["FAKE_DEV_GH_DIR"])
state.mkdir(parents=True, exist_ok=True)
argv = sys.argv[1:]
with (state / "calls.jsonl").open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"argv": argv, "cwd": os.getcwd()}) + "\n")

def flag(name):
    if name in argv:
        i = argv.index(name)
        if i + 1 < len(argv):
            return argv[i + 1]
    return None

p = state / "prs.json"
prs = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []

if argv[:2] == ["pr", "list"]:
    head = flag("--head")
    st = (flag("--state") or "open").lower()
    items = []
    for pr in prs:
        if head and pr.get("head") != head:
            continue
        p_state = pr.get("state", "OPEN").upper()
        if st == "open" and p_state != "OPEN":
            continue
        items.append({
            "number": pr["number"],
            "title": pr.get("title", ""),
            "headRefName": pr.get("head", ""),
            "state": p_state,
            "statusCheckRollup": pr.get("rollup", []),
        })
    print(json.dumps(items))
    sys.exit(0)

print(f"unsupported fake gh: {argv}", file=sys.stderr)
sys.exit(1)
'''

FAKE_ORCA_CODE = r'''
import json
import os
import subprocess
import sys
from pathlib import Path

state = Path(os.environ["FAKE_DEV_ORCA_DIR"])
state.mkdir(parents=True, exist_ok=True)
argv = sys.argv[1:]
with (state / "calls.jsonl").open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"argv": argv, "cwd": os.getcwd()}) + "\n")

def flag(name):
    if name in argv:
        i = argv.index(name)
        if i + 1 < len(argv):
            return argv[i + 1]
    return None

if argv[:2] == ["worktree", "create"]:
    name = flag("--name")
    repo_sel = flag("--repo")
    if repo_sel and repo_sel.startswith("path:"):
        repo_sel = repo_sel[5:]
    base = flag("--base-branch") or "origin/main"
    wt_dir = state / "worktrees" / name
    wt_dir.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "worktree", "add", "-b", flag("--branch") or f"orca/{name}", str(wt_dir), base],
        cwd=repo_sel or os.getcwd(), check=True, capture_output=True, text=True,
    )
    print(json.dumps({"ok": True, "result": {"worktree": {"path": str(wt_dir)}}}))
    sys.exit(0)

if argv[:2] == ["terminal", "create"]:
    count_file = state / "term_count.txt"
    n = int(count_file.read_text(encoding="utf-8")) + 1 if count_file.exists() else 1
    count_file.write_text(str(n), encoding="utf-8")
    print(json.dumps({"ok": True, "result": {"terminal": {"handle": f"term_fake_{n}"}}}))
    sys.exit(0)

if argv[:2] == ["terminal", "close"]:
    print(json.dumps({"ok": True, "result": {"closed": True}}))
    sys.exit(0)

if argv[:2] == ["terminal", "read"]:
    print(json.dumps({"ok": True, "result": {"terminal": {"alive": True, "status": "running"}}}))
    sys.exit(0)

print(f"unsupported fake orca: {argv}", file=sys.stderr)
sys.exit(1)
'''

FAKE_UV_CODE = r'''
import json
import os
import sys
from pathlib import Path

state = Path(os.environ["FAKE_DEV_UV_DIR"])
state.mkdir(parents=True, exist_ok=True)
with (state / "calls.jsonl").open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd()}) + "\n")
'''


class ResourceEnv:
    def __init__(self, tmp_path: Path, repo: Repo) -> None:
        self.repo = repo
        self.tmp = tmp_path
        self.gh_dir = tmp_path / "fake-dev-gh"
        self.orca_dir = tmp_path / "fake-dev-orca"
        self.uv_dir = tmp_path / "fake-dev-uv"
        self.gh_script = tmp_path / "fake_dev_gh.py"
        self.orca_script = tmp_path / "fake_dev_orca.py"
        self.uv_script = tmp_path / "fake_dev_uv.py"
        self.gh_script.write_text(FAKE_GH_CODE, encoding="utf-8")
        self.orca_script.write_text(FAKE_ORCA_CODE, encoding="utf-8")
        self.uv_script.write_text(FAKE_UV_CODE, encoding="utf-8")

    def run(self, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["CODEX_HOME"] = str(self.tmp / "codex-home")
        env["DEV_GH"] = json.dumps([sys.executable, str(self.gh_script)])
        env["DEV_ORCA"] = json.dumps([sys.executable, str(self.orca_script)])
        env["DEV_UV"] = json.dumps([sys.executable, str(self.uv_script)])
        env["FAKE_DEV_GH_DIR"] = str(self.gh_dir)
        env["FAKE_DEV_ORCA_DIR"] = str(self.orca_dir)
        env["FAKE_DEV_UV_DIR"] = str(self.uv_dir)
        return subprocess.run(
            [sys.executable, str(DEV_SCRIPT), *args],
            cwd=cwd or self.repo.root,
            env=env,
            capture_output=True,
            text=True,
        )

    def write_gh(self, name: str, data: Any) -> None:
        self.gh_dir.mkdir(parents=True, exist_ok=True)
        (self.gh_dir / name).write_text(json.dumps(data, indent=2), encoding="utf-8")

    def orca_calls(self) -> list[list[str]]:
        f = self.orca_dir / "calls.jsonl"
        return [json.loads(line)["argv"] for line in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []


@pytest.fixture
def res_env(tmp_path: Path, repo: Repo) -> ResourceEnv:
    for rel in (Path("scripts/dev/assignment.md"),):
        src = REPO_ROOT / rel
        if src.exists():
            dst = repo.root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    git("add", "-A", cwd=repo.root)
    if git("status", "--porcelain", cwd=repo.root):
        git("commit", "-q", "-m", "add assignment template", cwd=repo.root)
        git("push", "-q", "origin", "main", cwd=repo.root)
    return ResourceEnv(tmp_path, repo)


def test_assign_copies_mypy_and_ruff_caches(res_env: ResourceEnv, tmp_path: Path) -> None:
    (res_env.repo.root / ".mypy_cache" / "3.13").mkdir(parents=True)
    (res_env.repo.root / ".mypy_cache" / "3.13" / "ok.json").write_text('{"ok": true}\n', encoding="utf-8")
    (res_env.repo.root / ".ruff_cache" / "v1").mkdir(parents=True)
    (res_env.repo.root / ".ruff_cache" / "v1" / "cache").write_text("cached\n", encoding="utf-8")
    (res_env.repo.root / ".dev.local.toml").write_text(
        f'[worker]\nopener = "terminal"\nworktrees = "{tmp_path / "wts"}"\n',
        encoding="utf-8",
    )

    res = res_env.run("assign", "10", "cached")
    assert res.returncode == 0, res.stderr
    wt = Path(res.stdout.strip())
    assert (wt / ".mypy_cache" / "3.13" / "ok.json").read_text(encoding="utf-8") == '{"ok": true}\n'
    assert (wt / ".ruff_cache" / "v1" / "cache").read_text(encoding="utf-8") == "cached\n"


def test_resource_guard_waits_and_no_wait_skips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    dev = _load_dev_module()
    proc = tmp_path / "proc"
    proc.mkdir()

    # Start with low memory and high load, then recover on second poll.
    states = [
        ("MemTotal:       16000000 kB\nMemAvailable:     500000 kB\n", "9.50 8.00 7.00 1/100 1\n"),
        ("MemTotal:       16000000 kB\nMemAvailable:    4000000 kB\n", "0.50 0.60 0.70 1/100 1\n"),
    ]
    idx = {"n": 0}

    def fake_sleep(_sec: float) -> None:
        idx["n"] = min(idx["n"] + 1, len(states) - 1)
        (proc / "meminfo").write_text(states[idx["n"]][0], encoding="utf-8")
        (proc / "loadavg").write_text(states[idx["n"]][1], encoding="utf-8")

    (proc / "meminfo").write_text(states[0][0], encoding="utf-8")
    (proc / "loadavg").write_text(states[0][1], encoding="utf-8")
    monkeypatch.setattr(dev.time, "sleep", fake_sleep)

    dev._wait_for_resources({"min_free_mb": 1200, "max_load": 8.0, "resource_poll_seconds": 0.01}, proc_dir=proc)
    err = capsys.readouterr().err
    assert "Waiting for resources" in err
    assert "free" in err.lower()
    assert "load" in err.lower()
    assert idx["n"] == 1

    # Missing /proc files fall back safely without blocking or raising.
    empty_proc = tmp_path / "no-proc"
    monkeypatch.setattr(dev.os, "getloadavg", lambda: (_ for _ in ()).throw(OSError("unsupported")), raising=False)
    dev._wait_for_resources({"min_free_mb": 1200, "max_load": 1.0}, proc_dir=empty_proc)


def test_start_assigns_guards_and_launches_orca(res_env: ResourceEnv, tmp_path: Path) -> None:
    brief = tmp_path / "brief.md"
    brief.write_text("# Task\nDo the thing.\n", encoding="utf-8")
    (res_env.repo.root / ".dev.local.toml").write_text(
        '[worker]\nopener = "orca"\nagent = "codex"\nmodel = "gpt-6.1"\n',
        encoding="utf-8",
    )

    res = res_env.run(
        "start", "42", "one-step",
        "--brief", str(brief),
        "--agent", "codex",
        "--model", "gpt-6.2",
        "--read-only",
        "--no-wait",
    )
    assert res.returncode == 0, res.stderr
    lines = [line.strip() for line in res.stdout.splitlines() if line.strip()]
    assert len(lines) == 2
    wt = Path(lines[0])
    handle = lines[1]
    assert wt.is_dir()
    assert handle == "term_fake_1"
    assert (wt / ".dev" / "agent").read_text(encoding="utf-8").strip() == "codex"
    assert (wt / ".dev" / "terminal").read_text(encoding="utf-8").strip() == "term_fake_1"
    assert (wt / ".dev" / "read-only").is_file()


def test_reports_lists_states_and_close_done_closes_only_readonly_ready(
    res_env: ResourceEnv, tmp_path: Path,
) -> None:
    brief = tmp_path / "brief.md"
    brief.write_text("# Task\n", encoding="utf-8")
    (res_env.repo.root / ".dev.local.toml").write_text(
        '[worker]\nopener = "orca"\nagent = "codex"\n',
        encoding="utf-8",
    )

    # 1. Read-only worker with report ready -> should be closed by --close-done
    r1 = res_env.run("start", "101", "ro-done", "--brief", str(brief), "--agent", "codex", "--read-only", "--no-wait")
    assert r1.returncode == 0, r1.stderr
    wt1 = Path(r1.stdout.splitlines()[0].strip())
    (wt1 / ".dev" / "report.md").write_text("## What and why\nDone.\n", encoding="utf-8")

    # 2. Write worker with report ready -> should NOT be closed by --close-done
    r2 = res_env.run("start", "102", "rw-done", "--brief", str(brief), "--agent", "claude", "--no-wait")
    assert r2.returncode == 0, r2.stderr
    wt2 = Path(r2.stdout.splitlines()[0].strip())
    (wt2 / ".dev" / "report.md").write_text("## What and why\nDone.\n", encoding="utf-8")

    # 3. Read-only worker still running (no report) with an open PR
    r3 = res_env.run("start", "103", "ro-pr", "--brief", str(brief), "--agent", "grok", "--read-only", "--no-wait")
    assert r3.returncode == 0, r3.stderr

    res_env.write_gh("prs.json", [
        {
            "number": 55,
            "head": "feat/103-ro-pr",
            "state": "OPEN",
            "rollup": [{"conclusion": "SUCCESS"}],
        },
    ])

    rep = res_env.run("reports", "--close-done")
    assert rep.returncode == 0, rep.stderr
    out = rep.stdout
    assert "101-ro-done" in out and "codex" in out and "report ready" in out
    assert "102-rw-done" in out and "claude" in out and "report ready" in out
    assert "103-ro-pr" in out and "grok" in out and "PR #55" in out and "pass=1" in out

    close_calls = [c for c in res_env.orca_calls() if c[:2] == ["terminal", "close"]]
    assert len(close_calls) == 1
    assert "term_fake_1" in close_calls[0]
    assert not (wt1 / ".dev" / "terminal").exists()
    assert (wt2 / ".dev" / "terminal").exists()
