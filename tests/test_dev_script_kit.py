"""Tests for the maintainer kit commands in scripts/dev.py."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from conftest import Repo, git

pytestmark = pytest.mark.platform

REPO_ROOT = Path(__file__).resolve().parent.parent
DEV_SCRIPT = REPO_ROOT / "scripts" / "dev.py"

FAKE_GH_CODE = r'''
import json
import os
import subprocess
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

def load(name, default):
    p = state / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default

def save(name, data):
    (state / name).write_text(json.dumps(data, indent=2), encoding="utf-8")

def head_of(pr):
    if pr.get("head_sha"):
        return pr["head_sha"]
    done = subprocess.run(
        ["git", "ls-remote", "origin", f"refs/heads/{pr['head']}"],
        capture_output=True, text=True,
    )
    return done.stdout.split()[0] if done.stdout.strip() else ""

prs = load("prs.json", [])

if argv[:2] == ["repo", "view"]:
    print(json.dumps({"nameWithOwner": "example/repo"}))
    sys.exit(0)

if argv[:2] == ["pr", "list"]:
    head = flag("--head")
    st = (flag("--state") or "open").lower()
    items = []
    for p in prs:
        if head and p.get("head") != head:
            continue
        p_state = p.get("state", "OPEN").upper()
        if st == "open" and p_state != "OPEN":
            continue
        if st == "merged" and p_state != "MERGED":
            continue
        if st == "closed" and p_state not in ("CLOSED", "MERGED"):
            continue
        items.append({
            "number": p["number"],
            "title": p.get("title", ""),
            "headRefName": p.get("head", ""),
            "state": p_state,
            "statusCheckRollup": p.get("rollup", []),
        })
    print(json.dumps(items))
    sys.exit(0)

if argv[:2] == ["pr", "view"]:
    num = argv[2]
    found = [p for p in prs if str(p["number"]) == num]
    if not found:
        print(f"no pull request {num}", file=sys.stderr)
        sys.exit(1)
    p = found[0]
    out = {
        "state": p.get("state", "OPEN"),
        "headRefName": p.get("head", ""),
        "mergeable": p.get("mergeable", "MERGEABLE"),
        "mergeStateStatus": p.get("mergeStateStatus", "CLEAN"),
        "mergeCommit": {"oid": p["merge_sha"]} if p.get("merge_sha") else None,
    }
    print(json.dumps(out))
    sys.exit(0)

if argv[:2] == ["pr", "checks"]:
    num = argv[2]
    found = [p for p in prs if str(p["number"]) == num]
    if not found:
        print(f"no pull request {num}", file=sys.stderr)
        sys.exit(1)
    checks = found[0].get("checks", [])
    if checks and isinstance(checks[0], list):
        cur = checks[0]
        if len(checks) > 1:
            found[0]["checks"] = checks[1:]
            save("prs.json", prs)
        checks = cur
    print(json.dumps(checks))
    sys.exit(0)

if argv[:2] == ["pr", "merge"]:
    num = argv[2]
    found = [p for p in prs if str(p["number"]) == num]
    if not found:
        print(f"no pull request {num}", file=sys.stderr)
        sys.exit(1)
    p = found[0]
    match = flag("--match-head-commit")
    actual = head_of(p)
    if match and actual and match != actual:
        print("Head branch was modified", file=sys.stderr)
        sys.exit(1)
    merge_sha = p.get("next_merge_sha") or f"merge{int(num):03d}" + "a" * 32
    p["state"] = "MERGED"
    p["merge_sha"] = merge_sha
    save("prs.json", prs)
    sys.exit(0)

if argv[:2] == ["run", "list"]:
    commit = flag("--commit")
    runs = load("runs.json", {})
    entry = runs.get(commit) if commit else runs.get("__latest__")
    print(json.dumps([{"databaseId": entry["id"], "headSha": commit or entry.get("sha", "abc1234")}] if entry else []))
    sys.exit(0)

if argv[:2] == ["run", "view"]:
    run_id = argv[2]
    runs = load("runs.json", {})
    for v in runs.values():
        if str(v.get("id")) == str(run_id):
            print(json.dumps({"jobs": v.get("jobs", []), "conclusion": v.get("conclusion")}))
            sys.exit(0)
    print(json.dumps({"jobs": [], "conclusion": None}))
    sys.exit(0)

if argv[:1] == ["api"]:
    endpoint = argv[1]
    if endpoint.endswith("/commits/main"):
        print(json.dumps(load("main_sha.json", {"sha": "main000" + "0" * 33})))
        sys.exit(0)
    if "/rules/branches/" in endpoint:
        rules = state / "rules.json"
        if not rules.exists():
            print("HTTP 403", file=sys.stderr)
            sys.exit(1)
        print(rules.read_text(encoding="utf-8"))
        sys.exit(0)
    if "/protection/required_status_checks" in endpoint:
        prot = state / "protection.json"
        if not prot.exists():
            print("HTTP 404", file=sys.stderr)
            sys.exit(1)
        print(prot.read_text(encoding="utf-8"))
        sys.exit(0)

print(f"unsupported fake gh: {argv}", file=sys.stderr)
sys.exit(1)
'''

FAKE_ORCA_CODE = r'''
import json
import os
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

def load(name, default):
    p = state / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default

if argv[:2] == ["terminal", "create"]:
    print(json.dumps({"ok": True, "result": {"terminal": {"handle": "term_fake_1"}}}))
    sys.exit(0)

if argv[:2] == ["terminal", "read"]:
    handle = flag("--terminal")
    terminals = load("terminals.json", {})
    if handle not in terminals:
        print("terminal not found", file=sys.stderr)
        sys.exit(1)
    print(json.dumps({"ok": True, "result": terminals[handle]}))
    sys.exit(0)

if argv[:2] == ["terminal", "close"]:
    handle = flag("--terminal")
    if flag("--fail") or handle == "term_fail":
        print("close failed", file=sys.stderr)
        sys.exit(1)
    print(json.dumps({"ok": True}))
    sys.exit(0)

print(f"unsupported fake orca: {argv}", file=sys.stderr)
sys.exit(1)
'''


class DevKitEnv:
    def __init__(self, tmp_path: Path, repo: Repo) -> None:
        self.repo = repo
        self.tmp = tmp_path
        self.gh_dir = tmp_path / "fake-dev-gh"
        self.orca_dir = tmp_path / "fake-dev-orca"
        self.gh_script = tmp_path / "fake_dev_gh.py"
        self.orca_script = tmp_path / "fake_dev_orca.py"
        self.gh_script.write_text(FAKE_GH_CODE, encoding="utf-8")
        self.orca_script.write_text(FAKE_ORCA_CODE, encoding="utf-8")

    def run(self, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["DEV_GH"] = json.dumps([sys.executable, str(self.gh_script)])
        env["DEV_ORCA"] = json.dumps([sys.executable, str(self.orca_script)])
        env["FAKE_DEV_GH_DIR"] = str(self.gh_dir)
        env["FAKE_DEV_ORCA_DIR"] = str(self.orca_dir)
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

    def write_orca(self, name: str, data: Any) -> None:
        self.orca_dir.mkdir(parents=True, exist_ok=True)
        (self.orca_dir / name).write_text(json.dumps(data, indent=2), encoding="utf-8")

    def orca_calls(self) -> list[list[str]]:
        f = self.orca_dir / "calls.jsonl"
        return [json.loads(line)["argv"] for line in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []

    def gh_calls(self) -> list[list[str]]:
        f = self.gh_dir / "calls.jsonl"
        return [json.loads(line)["argv"] for line in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []


@pytest.fixture
def kit_env(tmp_path: Path, repo: Repo) -> DevKitEnv:
    return DevKitEnv(tmp_path, repo)


def test_launch_orca_saves_terminal_handle(kit_env: DevKitEnv) -> None:
    wt = kit_env.repo.add_worktree("feat/55-launch")
    (wt / ".dev").mkdir(parents=True, exist_ok=True)
    (wt / ".dev" / "assignment.md").write_text("Task\n", encoding="utf-8")
    (kit_env.repo.root / ".dev.local.toml").write_text(
        '[worker]\nopener = "orca"\nagent = "claude"\n',
        encoding="utf-8",
    )

    res = kit_env.run("launch", str(wt))
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "term_fake_1"
    assert (wt / ".dev" / "terminal").read_text(encoding="utf-8").strip() == "term_fake_1"


def test_read_returns_last_non_empty_lines_and_refuses_non_orca(kit_env: DevKitEnv) -> None:
    wt = kit_env.repo.add_worktree("feat/56-read")
    (wt / ".dev").mkdir(parents=True, exist_ok=True)

    # Terminal opener -> exit 1
    (kit_env.repo.root / ".dev.local.toml").write_text('[worker]\nopener = "terminal"\n', encoding="utf-8")
    res_term = kit_env.run("read", str(wt))
    assert res_term.returncode == 1

    # Orca opener without saved handle -> exit 1
    (kit_env.repo.root / ".dev.local.toml").write_text('[worker]\nopener = "orca"\n', encoding="utf-8")
    res_no_handle = kit_env.run("read", str(wt))
    assert res_no_handle.returncode == 1

    # Screen preferred over tail, last N non-empty lines
    (wt / ".dev" / "terminal").write_text("term_1\n", encoding="utf-8")
    kit_env.write_orca("terminals.json", {
        "term_1": {"screen": "line 1\n\nline 2\nline 3\n\nline 4\n", "tail": "old tail"},
        "term_2": {"screen": "", "tail": "tail a\n\ntail b\ntail c\n"},
    })
    res_screen = kit_env.run("read", str(wt), "--lines", "2")
    assert res_screen.returncode == 0, res_screen.stderr
    assert res_screen.stdout.splitlines() == ["line 3", "line 4"]

    # Fallback to tail when screen is empty
    (wt / ".dev" / "terminal").write_text("term_2\n", encoding="utf-8")
    res_tail = kit_env.run("read", str(wt), "--lines", "2")
    assert res_tail.returncode == 0, res_tail.stderr
    assert res_tail.stdout.splitlines() == ["tail b", "tail c"]


def test_rebase_uncommitted_work_and_i18n_auto_merge(kit_env: DevKitEnv) -> None:
    i18n_rel = Path("src/swfactory/templates/board/i18n/es.json")
    (kit_env.repo.root / i18n_rel).parent.mkdir(parents=True, exist_ok=True)
    kit_env.repo.commit(
        str(i18n_rel),
        json.dumps({"a": "uno", "b": "dos"}, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "init i18n",
    )
    git("push", "-q", "origin", "main", cwd=kit_env.repo.root)

    wt = kit_env.repo.add_worktree("feat/61-rebase")
    # Worker edits i18n (modifies 'b' and adds 'c') and adds an uncommitted file
    (wt / i18n_rel).write_text(
        json.dumps({"a": "uno", "b": "worker-b", "c": "worker-c"}, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    (wt / "worker_note.txt").write_text("hello\n", encoding="utf-8")

    # Main advances with its own i18n change (modifies 'b' and adds 'd')
    kit_env.repo.commit(
        str(i18n_rel),
        json.dumps({"a": "uno", "b": "main-b", "d": "main-d"}, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "main i18n",
    )
    git("push", "-q", "origin", "main", cwd=kit_env.repo.root)

    res = kit_env.run("rebase", str(wt))
    assert res.returncode == 0, res.stdout + res.stderr
    merged = json.loads((wt / i18n_rel).read_text(encoding="utf-8"))
    assert merged == {"a": "uno", "b": "main-b", "c": "worker-c", "d": "main-d"}
    assert "main-b" in res.stdout and "worker-b" in res.stdout
    assert (wt / "worker_note.txt").read_text(encoding="utf-8") == "hello\n"
    # Uncommitted, not staged, and stash dropped
    assert git("stash", "list", cwd=wt) == ""
    assert git("diff", "--cached", "--name-only", cwd=wt) == ""


def test_rebase_non_i18n_conflict_keeps_stash_and_exits_3(kit_env: DevKitEnv) -> None:
    kit_env.repo.commit("shared.txt", "base\n", "base")
    git("push", "-q", "origin", "main", cwd=kit_env.repo.root)

    wt = kit_env.repo.add_worktree("feat/62-conflict")
    (wt / "shared.txt").write_text("worker\n", encoding="utf-8")

    kit_env.repo.commit("shared.txt", "main\n", "main edit")
    git("push", "-q", "origin", "main", cwd=kit_env.repo.root)

    res = kit_env.run("rebase", str(wt))
    assert res.returncode == 3
    combined = res.stdout + res.stderr
    assert "shared.txt" in combined
    assert "git reset" in combined
    assert "git stash drop" in combined
    assert "dev-rebase-" in git("stash", "list", cwd=wt)


def test_clean_requires_merged_or_force_and_closes_terminal(kit_env: DevKitEnv) -> None:
    (kit_env.repo.root / ".dev.local.toml").write_text('[worker]\nopener = "orca"\n', encoding="utf-8")
    wt = kit_env.repo.add_worktree("feat/70-clean")
    (wt / ".dev").mkdir(parents=True, exist_ok=True)
    (wt / ".dev" / "terminal").write_text("term_fail\n", encoding="utf-8")

    kit_env.write_gh("prs.json", [{"number": 70, "head": "feat/70-clean", "state": "OPEN"}])
    res_refuse = kit_env.run("clean", str(wt))
    assert res_refuse.returncode == 1
    assert wt.exists()

    # --force removes even when open, and ignores terminal close error
    res_force = kit_env.run("clean", str(wt), "--force")
    assert res_force.returncode == 0, res_force.stderr
    assert not wt.exists()
    assert any(c[:2] == ["terminal", "close"] for c in kit_env.orca_calls())
    branches = git("branch", "--list", "feat/70-clean", cwd=kit_env.repo.root)
    assert branches == ""

    # Merged PR cleans without --force
    wt2 = kit_env.repo.add_worktree("feat/71-merged")
    kit_env.write_gh("prs.json", [{"number": 71, "head": "feat/71-merged", "state": "MERGED"}])
    res_merged = kit_env.run("clean", str(wt2))
    assert res_merged.returncode == 0, res_merged.stderr
    assert not wt2.exists()


def test_queue_clean_removes_worktree_after_merge(kit_env: DevKitEnv) -> None:
    (kit_env.repo.root / ".dev.local.toml").write_text(
        '[queue]\npoll_seconds = 0\nmax_polls = 2\nrequired = ["build"]\n',
        encoding="utf-8",
    )
    wt = kit_env.repo.add_worktree("feat/80-qclean")
    kit_env.repo.commit("q.txt", "q\n", "feat: q", cwd=wt)
    git("push", "-q", "-u", "origin", "feat/80-qclean", cwd=wt)

    main_sha = git("rev-parse", "origin/main", cwd=kit_env.repo.root)
    merge_sha = "8080808" + "a" * 33
    kit_env.write_gh("main_sha.json", {"sha": main_sha})
    kit_env.write_gh("prs.json", [{
        "number": 80, "head": "feat/80-qclean", "state": "OPEN", "next_merge_sha": merge_sha,
        "checks": [{"name": "build", "bucket": "pass"}],
    }])
    kit_env.write_gh("runs.json", {
        main_sha: {"id": 800, "jobs": [{"name": "build", "conclusion": "success"}]},
        merge_sha: {"id": 801, "jobs": [{"name": "build", "conclusion": "success"}]},
    })

    res = kit_env.run("queue", f"80:{wt}", "--clean")
    assert res.returncode == 0, res.stdout + res.stderr
    assert not wt.exists()


def _queue_toml(env: DevKitEnv, *, polls: int = 3, seconds: float = 0) -> None:
    (env.repo.root / ".dev.local.toml").write_text(
        f'[queue]\npoll_seconds = {seconds}\nmax_polls = {polls}\nrequired = ["build"]\n',
        encoding="utf-8",
    )


def _pushed_branch(env: DevKitEnv, number: int, slug: str, filename: str, content: str) -> Path:
    branch = f"feat/{number}-{slug}"
    wt = env.repo.add_worktree(branch)
    env.repo.commit(filename, content, slug, cwd=wt)
    git("push", "-q", "-u", "origin", branch, cwd=wt)
    return wt


def _pr(number: int, branch: str, checks: Any, **extra: Any) -> dict[str, Any]:
    return {"number": number, "head": branch, "state": "OPEN", "checks": checks, **extra}


def _merged_numbers(env: DevKitEnv) -> list[str]:
    return [call[2] for call in env.gh_calls() if call[:2] == ["pr", "merge"]]


def _has_main(cwd: Path) -> bool:
    done = subprocess.run(
        ["git", "merge-base", "--is-ancestor", "origin/main", "HEAD"],
        cwd=cwd, capture_output=True, text=True, check=False,
    )
    return done.returncode == 0


def _alive(pid: int) -> bool:
    if os.name == "nt":
        done = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True, text=True, check=False,
        )
        return str(pid) in done.stdout
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _stop(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return
    for _ in range(50):
        if not _alive(pid):
            return
        time.sleep(0.05)
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        return


def test_queue_merges_ready_prs_first_and_times_out_the_rest(kit_env: DevKitEnv) -> None:
    _queue_toml(kit_env, polls=2)
    early = _pushed_branch(kit_env, 11, "early", "early.txt", "e\n")
    late = _pushed_branch(kit_env, 10, "late", "late.txt", "l\n")
    stuck = _pushed_branch(kit_env, 12, "stuck", "stuck.txt", "s\n")
    passed = [{"name": "build", "bucket": "pass"}]
    kit_env.write_gh("prs.json", [
        _pr(10, "feat/10-late", [[{"name": "build", "bucket": "pending"}], passed]),
        _pr(11, "feat/11-early", passed),
        _pr(12, "feat/12-stuck", [{"name": "build", "bucket": "pending"}]),
    ])

    res = kit_env.run("queue", f"10:{late}", f"11:{early}", f"12:{stuck}")
    assert res.returncode == 1, res.stdout
    assert _merged_numbers(kit_env) == ["11", "10"]
    assert "checks timeout" in res.stdout
    assert "summary: merged=2 failed=1" in res.stdout


def test_queue_continues_after_conflict_and_red_check(kit_env: DevKitEnv) -> None:
    _queue_toml(kit_env)
    conflict = _pushed_branch(kit_env, 20, "conflict", "README.md", "branch\n")
    red = _pushed_branch(kit_env, 30, "red", "red.txt", "r\n")
    ready = _pushed_branch(kit_env, 21, "ready", "ready.txt", "ok\n")
    kit_env.repo.commit("README.md", "main\n", "main edit", cwd=kit_env.repo.root)
    git("push", "-q", "origin", "main", cwd=kit_env.repo.root)
    passed = [{"name": "build", "bucket": "pass"}]
    kit_env.write_gh("prs.json", [
        _pr(20, "feat/20-conflict", passed),
        _pr(30, "feat/30-red", [{"name": "build", "bucket": "fail"}]),
        _pr(21, "feat/21-ready", passed),
    ])

    res = kit_env.run("queue", f"20:{conflict}", f"30:{red}", f"21:{ready}")
    assert res.returncode == 1, res.stdout
    assert _merged_numbers(kit_env) == ["21"]
    assert "README.md" in res.stdout
    assert "STOP #30" in res.stdout and "build" in res.stdout
    assert not _has_main(ready)
    assert "summary: merged=1 failed=2" in res.stdout


def test_queue_catches_up_only_for_overlap_or_a_github_conflict(kit_env: DevKitEnv) -> None:
    _queue_toml(kit_env)
    kit_env.repo.commit("shared.txt", "a\nb\nc\n", "base shared")
    git("push", "-q", "origin", "main", cwd=kit_env.repo.root)
    overlap = _pushed_branch(kit_env, 40, "overlap", "shared.txt", "A\nb\nc\n")
    flagged = _pushed_branch(kit_env, 41, "flagged", "flag.txt", "f\n")
    kit_env.repo.commit("shared.txt", "a\nb\nC\n", "main shared", cwd=kit_env.repo.root)
    kit_env.repo.commit("other.txt", "o\n", "main other", cwd=kit_env.repo.root)
    git("push", "-q", "origin", "main", cwd=kit_env.repo.root)
    passed = [{"name": "build", "bucket": "pass"}]
    kit_env.write_gh("prs.json", [
        _pr(40, "feat/40-overlap", passed),
        _pr(41, "feat/41-flagged", passed, mergeable="CONFLICTING", mergeStateStatus="DIRTY"),
    ])

    res = kit_env.run("queue", f"40:{overlap}", f"41:{flagged}")
    assert res.returncode == 0, res.stdout + res.stderr
    assert _merged_numbers(kit_env) == ["40", "41"]
    assert _has_main(overlap)
    assert _has_main(flagged)
    viewed = [c for c in kit_env.gh_calls() if c[:3] == ["pr", "view", "41"]]
    assert any("mergeable,mergeStateStatus" in c for c in viewed)


def test_queue_reports_main_ci_without_blocking(kit_env: DevKitEnv) -> None:
    _queue_toml(kit_env)
    wt = _pushed_branch(kit_env, 50, "behind", "mine.txt", "m\n")
    kit_env.repo.commit("theirs.txt", "t\n", "main only", cwd=kit_env.repo.root)
    git("push", "-q", "origin", "main", cwd=kit_env.repo.root)
    main_sha = git("rev-parse", "origin/main", cwd=kit_env.repo.root)
    kit_env.write_gh("main_sha.json", {"sha": main_sha})
    kit_env.write_gh("prs.json", [_pr(50, "feat/50-behind", [{"name": "build", "bucket": "pass"}])])
    kit_env.write_gh("runs.json", {
        main_sha: {"id": 500, "jobs": [{"name": "build", "conclusion": "failure"}]},
    })

    res = kit_env.run("queue", f"50:{wt}")
    assert res.returncode == 0, res.stdout + res.stderr
    assert _merged_numbers(kit_env) == ["50"]
    assert not _has_main(wt)
    assert f"main {main_sha[:7]} Linux: failure" in res.stdout
    assert "summary: merged=1 failed=0" in res.stdout


def test_queue_detach_logs_and_status_shows_running_then_finished(kit_env: DevKitEnv) -> None:
    _queue_toml(kit_env, polls=3, seconds=30)
    wt = _pushed_branch(kit_env, 90, "detach", "detach.txt", "d\n")
    kit_env.write_gh("prs.json", [
        _pr(90, "feat/90-detach", [{"name": "build", "bucket": "pending"}]),
    ])
    started = time.monotonic()
    res = kit_env.run("queue", f"90:{wt}", "--detach")
    log: Path | None = None
    try:
        assert res.returncode == 0, res.stderr
        assert time.monotonic() - started < 5
        log = Path(res.stdout.strip())
        meta = json.loads(log.with_suffix(".json").read_text(encoding="utf-8"))
        pid = int(meta["pid"])
        assert pid != os.getpid()
        if hasattr(os, "getsid"):
            assert os.getsid(pid) == pid
        seen = ""
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            seen = kit_env.run("status").stdout
            if log.name in seen and "running" in seen:
                break
            time.sleep(0.05)
        assert log.name in seen and "running" in seen
    finally:
        if log is not None and log.with_suffix(".json").is_file():
            _stop(int(json.loads(log.with_suffix(".json").read_text(encoding="utf-8"))["pid"]))

    _queue_toml(kit_env, polls=2)
    done = _pushed_branch(kit_env, 91, "done", "done.txt", "d\n")
    kit_env.write_gh("prs.json", [_pr(91, "feat/91-done", [{"name": "build", "bucket": "pass"}])])
    finished = kit_env.run("queue", f"91:{done}", "--detach")
    assert finished.returncode == 0, finished.stderr
    done_log = Path(finished.stdout.strip())
    done_pid = int(json.loads(done_log.with_suffix(".json").read_text(encoding="utf-8"))["pid"])
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and _alive(done_pid):
        time.sleep(0.05)
    assert not _alive(done_pid)
    text = done_log.read_text(encoding="utf-8")
    last = [line for line in text.splitlines() if line.strip()][-1]
    status = kit_env.run("status").stdout
    assert f"{done_log.name} finished: {last}" in status
    assert "MERGED" in text and "summary: merged=1 failed=0" in text


def test_moved_compares_ast_with_qualifiers_and_renames(kit_env: DevKitEnv) -> None:
    kit_env.repo.commit(
        "old_mod.py",
        "CONST = 1\n\ndef foo(x):\n    return old_mod.bar(x)\n\ndef bar(y):\n    return y + CONST\n",
        "add old_mod",
    )
    git("push", "-q", "origin", "main", cwd=kit_env.repo.root)

    # Identical move + split + rename + qualifier drop
    (kit_env.repo.root / "new_a.py").write_text(
        "CONST = 1\n\ndef foo_v2(x):\n    return bar(x)\n",
        encoding="utf-8",
    )
    (kit_env.repo.root / "new_b.py").write_text(
        "def bar(y):\n    return y + CONST\n",
        encoding="utf-8",
    )

    res_same = kit_env.run(
        "moved",
        "--from", "old_mod.py",
        "--to", "new_a.py,new_b.py",
        "--rename", "foo:foo_v2",
    )
    assert res_same.returncode == 0, res_same.stdout + res_same.stderr
    assert "same" in res_same.stdout

    # Now mutate bar and add a new function -> changed + new -> exit 1
    (kit_env.repo.root / "new_b.py").write_text(
        "def bar(y):\n    return y + 99\n\ndef extra():\n    return 0\n",
        encoding="utf-8",
    )
    res_diff = kit_env.run(
        "moved",
        "--from", "old_mod.py",
        "--to", "new_a.py,new_b.py",
        "--rename", "foo:foo_v2",
    )
    assert res_diff.returncode == 1
    assert "changed bar" in res_diff.stdout
    assert "new extra" in res_diff.stdout


def test_wait_worktree_report_newer_than_assignment(kit_env: DevKitEnv) -> None:
    (kit_env.repo.root / ".dev.local.toml").write_text(
        '[worker]\nopener = "terminal"\npoll_seconds = 0.01\n',
        encoding="utf-8",
    )
    wt = kit_env.repo.add_worktree("feat/90-wait-report")
    (wt / ".dev").mkdir(parents=True, exist_ok=True)
    assign = wt / ".dev" / "assignment.md"
    report = wt / ".dev" / "report.md"

    assign.write_text("Build X\n", encoding="utf-8")
    report.write_text("Old report\n", encoding="utf-8")
    now = assign.stat().st_mtime
    os.utime(report, (now - 10, now - 10))

    # Stale report (older than assignment) must time out
    res_timeout = kit_env.run("wait", str(wt), "--timeout", "0.05")
    assert res_timeout.returncode != 0

    # Fresh report newer than assignment -> done, prints first lines and git status --short
    report_lines = [f"Report line {i}" for i in range(1, 16)]
    report.write_text("\n".join(report_lines) + "\n", encoding="utf-8")
    os.utime(report, (now + 10, now + 10))
    (wt / "changed.txt").write_text("hello\n", encoding="utf-8")

    res_done = kit_env.run("wait", str(wt), "--timeout", "2")
    assert res_done.returncode == 0, res_done.stdout + res_done.stderr
    assert "done" in res_done.stdout.lower()
    assert "Report line 1" in res_done.stdout
    assert "Report line 15" not in res_done.stdout
    assert "?? changed.txt" in res_done.stdout


def test_wait_worktree_orca_terminal_idle_or_gone(kit_env: DevKitEnv) -> None:
    (kit_env.repo.root / ".dev.local.toml").write_text(
        '[worker]\nopener = "orca"\npoll_seconds = 0.01\n',
        encoding="utf-8",
    )
    wt = kit_env.repo.add_worktree("feat/91-wait-orca")
    (wt / ".dev").mkdir(parents=True, exist_ok=True)
    (wt / ".dev" / "assignment.md").write_text("Build Y\n", encoding="utf-8")
    (wt / "dirty.txt").write_text("wip\n", encoding="utf-8")

    # Idle Orca terminal
    (wt / ".dev" / "terminal").write_text("term_idle\n", encoding="utf-8")
    kit_env.write_orca("terminals.json", {"term_idle": {"idle": True, "screen": "$ "}})
    res_idle = kit_env.run("wait", str(wt), "--timeout", "2")
    assert res_idle.returncode == 0, res_idle.stdout + res_idle.stderr
    assert "done" in res_idle.stdout.lower()
    assert "?? dirty.txt" in res_idle.stdout

    # Gone Orca terminal (not in terminals.json -> terminal read exits 1)
    (wt / ".dev" / "terminal").write_text("term_gone\n", encoding="utf-8")
    res_gone = kit_env.run("wait", str(wt), "--timeout", "2")
    assert res_gone.returncode == 0, res_gone.stdout + res_gone.stderr
    assert "done" in res_gone.stdout.lower()
    assert "?? dirty.txt" in res_gone.stdout


def test_review_launches_readonly_other_provider_and_refuses_same(kit_env: DevKitEnv) -> None:
    (kit_env.repo.root / ".dev.local.toml").write_text(
        '[worker]\nopener = "orca"\nagent = "claude"\n',
        encoding="utf-8",
    )
    wt = kit_env.repo.add_worktree("feat/92-review")
    (wt / ".dev").mkdir(parents=True, exist_ok=True)
    (wt / ".dev" / "assignment.md").write_text("Implement Z\n", encoding="utf-8")

    # Copy dev-review skill into repo so brief builder reads it
    skill_src = REPO_ROOT / ".agents" / "skills" / "dev-review"
    skill_dst = kit_env.repo.root / ".claude" / "skills" / "dev-review"
    (skill_dst / "references").mkdir(parents=True, exist_ok=True)
    for rel in ("SKILL.md", "references/conformance.md", "references/quality.md"):
        (skill_dst / rel).write_text((skill_src / rel).read_text(encoding="utf-8"), encoding="utf-8")

    # Builder launch records .dev/agent and .dev/terminal
    res_launch = kit_env.run("launch", str(wt), "--agent", "claude")
    assert res_launch.returncode == 0, res_launch.stderr
    assert (wt / ".dev" / "agent").read_text(encoding="utf-8").strip() == "claude"
    assert (wt / ".dev" / "terminal").read_text(encoding="utf-8").strip() == "term_fake_1"

    # Same provider refused without --same
    calls_before = len(kit_env.orca_calls())
    res_same = kit_env.run("review", str(wt), "--agent", "claude")
    assert res_same.returncode != 0
    assert len(kit_env.orca_calls()) == calls_before

    # Different provider succeeds, opens its own terminal, keeps builder files untouched
    res_codex = kit_env.run("review", str(wt), "--agent", "codex", "--model", "gpt-5.3-codex")
    assert res_codex.returncode == 0, res_codex.stderr
    assert (wt / ".dev" / "agent").read_text(encoding="utf-8").strip() == "claude"
    assert (wt / ".dev" / "terminal").read_text(encoding="utf-8").strip() == "term_fake_1"
    assert (wt / ".dev" / "assignment.md").read_text(encoding="utf-8") == "Implement Z\n"

    brief = (wt / ".dev" / "review-brief.md").read_text(encoding="utf-8")
    assert "git diff origin/main" in brief
    assert ".dev/review.md" in brief
    assert "Conformance" in brief and "Quality" in brief
    assert "file:line" in brief

    create_calls = [c for c in kit_env.orca_calls() if c[:2] == ["terminal", "create"]]
    assert len(create_calls) == 2
    review_cmd = create_calls[1][create_calls[1].index("--command") + 1]
    assert "codex" in review_cmd and "gpt-5.3-codex" in review_cmd and ".dev/review-brief.md" in review_cmd

    # --same allows reviewing with the same provider
    res_override = kit_env.run("review", str(wt), "--agent", "claude", "--same")
    assert res_override.returncode == 0, res_override.stderr

    # Read-only mode verified via antigravity settings in terminal opener
    (kit_env.repo.root / ".dev.local.toml").write_text('[worker]\nopener = "terminal"\n', encoding="utf-8")
    agy_src = REPO_ROOT / "scripts" / "dev" / "antigravity-read.json"
    (kit_env.repo.root / "scripts" / "dev").mkdir(parents=True, exist_ok=True)
    (kit_env.repo.root / "scripts" / "dev" / "antigravity-read.json").write_text(
        agy_src.read_text(encoding="utf-8"), encoding="utf-8"
    )
    res_agy = kit_env.run("review", str(wt), "--agent", "antigravity")
    assert res_agy.returncode == 0, res_agy.stderr
    assert "write_file" in res_agy.stdout and str(wt.resolve()) in res_agy.stdout
