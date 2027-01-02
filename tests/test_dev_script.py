"""Tests for scripts/dev.py (the maintainer's local helper)."""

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

if argv[:2] == ["pr", "create"]:
    body_file = flag("--body-file")
    body = Path(body_file).read_text(encoding="utf-8") if body_file else (flag("--body") or "")
    number = len(prs) + 1
    head = subprocess.run(["git", "branch", "--show-current"], capture_output=True, text=True).stdout.strip()
    pr = {
        "number": number,
        "url": f"https://github.com/example/repo/pull/{number}",
        "head": head,
        "base": flag("--base") or "main",
        "title": flag("--title") or "",
        "body": body,
        "state": "OPEN",
        "checks": [],
    }
    prs.append(pr)
    save("prs.json", prs)
    print(pr["url"])
    sys.exit(0)

if argv[:2] == ["pr", "list"]:
    head = flag("--head")
    st = flag("--state") or "open"
    items = []
    for p in prs:
        if head and p.get("head") != head:
            continue
        if st == "open" and p.get("state", "OPEN") != "OPEN":
            continue
        items.append({
            "number": p["number"],
            "title": p.get("title", ""),
            "headRefName": p.get("head", ""),
            "state": p.get("state", "OPEN"),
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
    pending = any(c.get("bucket") == "pending" for c in checks)
    print(json.dumps(checks))
    sys.exit(8 if pending else 0)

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
    merge_sha = p.get("next_merge_sha") or f"merge{num:03d}" + "a" * 32
    p["state"] = "MERGED"
    p["merge_sha"] = merge_sha
    save("prs.json", prs)
    # Advance main in the bare remote if configured
    remote_dir = os.environ.get("FAKE_DEV_REMOTE")
    if remote_dir:
        # Advance main_sha in state so subsequent main checks see the new commit
        save("main_sha.json", {"sha": merge_sha})
    sys.exit(0)

if argv[:2] == ["run", "list"]:
    commit = flag("--commit")
    runs = load("runs.json", {})
    if commit:
        entry = runs.get(commit)
        print(json.dumps([{"databaseId": entry["id"], "headSha": commit}] if entry else []))
    else:
        latest = runs.get("__latest__")
        print(json.dumps([{"databaseId": latest["id"], "headSha": latest.get("sha", "abc1234")}] if latest else []))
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
        data = load("main_sha.json", {"sha": "main000" + "0" * 33})
        print(json.dumps(data))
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
    name = flag("--name") or "wt"
    repo_sel = (flag("--repo") or "").removeprefix("path:")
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
    print(json.dumps({"ok": True, "result": {"terminal": {"handle": "term_fake_1"}}}))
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


def _setup_repo_files(repo: Repo) -> None:
    """Copy helper templates and .github/scripts/pr_checks.py into the temp repo."""
    for rel in (
        Path(".github/scripts/pr_checks.py"),
        Path("scripts/dev/assignment.md"),
        Path("scripts/dev/antigravity-write.json"),
        Path("scripts/dev/antigravity-read.json"),
        Path("scripts/dev/grok-rules.json"),
    ):
        src = REPO_ROOT / rel
        if src.exists():
            dst = repo.root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    git("add", "-A", cwd=repo.root)
    if git("status", "--porcelain", cwd=repo.root):
        git("commit", "-q", "-m", "add helper files", cwd=repo.root)
        git("push", "-q", "origin", "main", cwd=repo.root)


class DevEnv:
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
        env["DEV_GH"] = json.dumps([sys.executable, str(self.gh_script)])
        env["DEV_ORCA"] = json.dumps([sys.executable, str(self.orca_script)])
        env["DEV_UV"] = json.dumps([sys.executable, str(self.uv_script)])
        env["FAKE_DEV_GH_DIR"] = str(self.gh_dir)
        env["FAKE_DEV_ORCA_DIR"] = str(self.orca_dir)
        env["FAKE_DEV_UV_DIR"] = str(self.uv_dir)
        env["FAKE_DEV_REMOTE"] = str(self.repo.remote)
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

    def gh_calls(self) -> list[list[str]]:
        f = self.gh_dir / "calls.jsonl"
        return [json.loads(line)["argv"] for line in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []

    def orca_calls(self) -> list[list[str]]:
        f = self.orca_dir / "calls.jsonl"
        return [json.loads(line)["argv"] for line in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []

    def uv_calls(self) -> list[list[str]]:
        f = self.uv_dir / "calls.jsonl"
        return [json.loads(line)["argv"] for line in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []


@pytest.fixture
def dev_env(tmp_path: Path, repo: Repo) -> DevEnv:
    _setup_repo_files(repo)
    return DevEnv(tmp_path, repo)


def test_pr_refuses_bad_title_before_commit(dev_env: DevEnv, tmp_path: Path) -> None:
    wt = dev_env.repo.add_worktree("feat/42-demo")
    (wt / "hello.txt").write_text("hi\n", encoding="utf-8")
    body = tmp_path / "body.md"
    body.write_text("Closes #42\n", encoding="utf-8")
    before_head = git("rev-parse", "HEAD", cwd=wt)

    res = dev_env.run("pr", str(wt), "--title", "Bad title without type", "--body", str(body))
    assert res.returncode == 1
    assert "pull request title" in res.stderr.lower()
    assert git("rev-parse", "HEAD", cwd=wt) == before_head
    assert git("status", "--porcelain", cwd=wt) != ""
    assert not dev_env.gh_calls()


def test_pr_commits_with_trailers_pushes_and_creates_pr(dev_env: DevEnv, tmp_path: Path) -> None:
    (dev_env.repo.root / ".dev.local.toml").write_text(
        '[git]\ntrailers = ["Co-Authored-By: Helper <helper@example.com>"]\n',
        encoding="utf-8",
    )
    wt = dev_env.repo.add_worktree("feat/42-demo")
    (wt / "hello.txt").write_text("hi\n", encoding="utf-8")
    body = tmp_path / "body.md"
    body.write_text("Closes #42\n", encoding="utf-8")

    res = dev_env.run(
        "pr", str(wt),
        "--title", "feat(cli): add demo",
        "--body", str(body),
        "--assisted-by", "TestTool (test-model)",
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "1"
    msg = git("log", "-1", "--pretty=%B", cwd=wt)
    assert "feat(cli): add demo" in msg
    assert "Assisted-by: TestTool (test-model)" in msg
    assert "Co-Authored-By: Helper <helper@example.com>" in msg


def test_pr_skips_commit_when_clean(dev_env: DevEnv, tmp_path: Path) -> None:
    wt = dev_env.repo.add_worktree("feat/43-clean")
    (wt / "hello.txt").write_text("hi\n", encoding="utf-8")
    git("add", "-A", cwd=wt)
    git("commit", "-m", "feat: already committed", cwd=wt)
    before_head = git("rev-parse", "HEAD", cwd=wt)
    body = tmp_path / "body.md"
    body.write_text("Closes #43\n", encoding="utf-8")

    res = dev_env.run("pr", str(wt), "--title", "feat(cli): clean tree", "--body", str(body))
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "1"
    assert git("rev-parse", "HEAD", cwd=wt) == before_head


def test_pr_stops_on_commit_failure(dev_env: DevEnv, tmp_path: Path) -> None:
    wt = dev_env.repo.add_worktree("feat/44-hook")
    (wt / "hello.txt").write_text("hi\n", encoding="utf-8")
    hook = dev_env.repo.root / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    body = tmp_path / "body.md"
    body.write_text("Closes #44\n", encoding="utf-8")

    res = dev_env.run("pr", str(wt), "--title", "feat(cli): hook fail", "--body", str(body))
    assert res.returncode == 1
    assert not dev_env.gh_calls()


def test_pr_returns_existing_pr_number(dev_env: DevEnv, tmp_path: Path) -> None:
    wt = dev_env.repo.add_worktree("feat/45-existing")
    (wt / "hello.txt").write_text("hi\n", encoding="utf-8")
    body = tmp_path / "body.md"
    body.write_text("Closes #45\n", encoding="utf-8")

    first = dev_env.run("pr", str(wt), "--title", "feat(cli): existing", "--body", str(body))
    assert first.returncode == 0, first.stderr
    assert first.stdout.strip() == "1"

    (wt / "hello.txt").write_text("updated\n", encoding="utf-8")
    second = dev_env.run("pr", str(wt), "--title", "feat(cli): existing", "--body", str(body))
    assert second.returncode == 0, second.stderr
    assert second.stdout.strip() == "1"
    create_calls = [c for c in dev_env.gh_calls() if c[:2] == ["pr", "create"]]
    assert len(create_calls) == 1


def test_pr_parses_number_from_pull_url_and_fails_when_missing(
    dev_env: DevEnv, tmp_path: Path
) -> None:
    wt = dev_env.repo.add_worktree("feat/46-parse")
    (wt / "hello.txt").write_text("hi\n", encoding="utf-8")
    body = tmp_path / "body.md"
    body.write_text("Closes #46\n", encoding="utf-8")

    dev_env.gh_script.write_text(
        "import sys\n"
        "if sys.argv[1:3] == ['pr', 'list']:\n"
        "    print('[]')\n"
        "    sys.exit(0)\n"
        "if sys.argv[1:3] == ['pr', 'create']:\n"
        "    print('https://github.com/example/repo/pull/77')\n"
        "    print('warning: trailing line')\n"
        "    sys.exit(0)\n",
        encoding="utf-8",
    )
    res = dev_env.run("pr", str(wt), "--title", "feat(cli): parse url", "--body", str(body))
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "77"

    dev_env.gh_script.write_text(
        "import sys\n"
        "if sys.argv[1:3] == ['pr', 'list']:\n"
        "    print('[]')\n"
        "    sys.exit(0)\n"
        "if sys.argv[1:3] == ['pr', 'create']:\n"
        "    print('unexpected output without url')\n"
        "    sys.exit(0)\n",
        encoding="utf-8",
    )
    res2 = dev_env.run("pr", str(wt), "--title", "feat(cli): parse url", "--body", str(body))
    assert res2.returncode == 1
    assert "pr number" in res2.stderr.lower()


def test_pr_builds_body_from_report_and_fails_when_missing(dev_env: DevEnv) -> None:
    (dev_env.repo.root / ".dev.local.toml").write_text(
        '[git]\ntrailers = ["Co-Authored-By: Helper <helper@example.com>"]\n',
        encoding="utf-8",
    )
    wt = dev_env.repo.add_worktree("feat/47-report")
    (wt / "hello.txt").write_text("hi\n", encoding="utf-8")

    missing = dev_env.run("pr", str(wt), "--title", "feat(cli): from report")
    assert missing.returncode == 1
    assert "report.md" in missing.stderr
    assert not dev_env.gh_calls()

    (wt / ".dev").mkdir(parents=True, exist_ok=True)
    (wt / ".dev" / "report.md").write_text(
        "## What and why\n\nImplement the thing.\n\n"
        "## Evidence per criterion\n\n| Criterion | Proven by | Result |\n|---|---|---|\n| Works | pytest | pass |\n\n"
        "## Notes\n\nNone.\n",
        encoding="utf-8",
    )
    res = dev_env.run(
        "pr", str(wt),
        "--title", "feat(cli): from report",
        "--assisted-by", "TestTool (test-model)",
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "1"
    prs = json.loads((dev_env.gh_dir / "prs.json").read_text(encoding="utf-8"))
    body = prs[0]["body"]
    assert "## What and why" in body
    assert "Implement the thing." in body
    assert "Closes #47" in body
    assert "## How it was verified" in body
    assert "| Works | pytest | pass |" in body
    assert "## AI disclosure" in body
    assert "Assisted-by: TestTool (test-model)" in body
    assert "Co-Authored-By: Helper <helper@example.com>" in body


def test_assign_without_orca_uses_git_worktree_add(dev_env: DevEnv, tmp_path: Path) -> None:
    worktrees_dir = tmp_path / "custom-wts"
    (dev_env.repo.root / ".dev.local.toml").write_text(
        f'[worker]\nopener = "terminal"\nworktrees = {json.dumps(str(worktrees_dir))}\n',
        encoding="utf-8",
    )
    brief = tmp_path / "brief.md"
    brief.write_text("# Issue 99\nDo the thing.\n", encoding="utf-8")

    res = dev_env.run("assign", "99", "sample-task", "--type", "fix", "--brief", str(brief))
    assert res.returncode == 0, res.stderr
    wt = Path(res.stdout.strip())
    assert wt.is_dir()
    assert wt.parent.resolve() == worktrees_dir.resolve()
    assert git("branch", "--show-current", cwd=wt) == "fix/99-sample-task"
    assignment = (wt / ".dev" / "assignment.md").read_text(encoding="utf-8")
    assert "Do the thing." in assignment
    assert "AGENTS.md" in assignment
    assert git("status", "--porcelain", cwd=wt) == ""  # .dev/assignment.md is git-excluded
    assert not dev_env.orca_calls()
    assert any(call[:2] == ["sync", "-q"] for call in dev_env.uv_calls())


def test_assign_with_orca_uses_orca_worktree_create(dev_env: DevEnv, tmp_path: Path) -> None:
    (dev_env.repo.root / ".dev.local.toml").write_text(
        '[worker]\nopener = "orca"\n',
        encoding="utf-8",
    )
    res = dev_env.run("assign", "101", "orca-task", "--type", "feat")
    assert res.returncode == 0, res.stderr
    wt = Path(res.stdout.strip())
    assert wt.is_dir()
    assert git("branch", "--show-current", cwd=wt) == "feat/101-orca-task"
    create = next(c for c in dev_env.orca_calls() if c[:2] == ["worktree", "create"])
    assert create[create.index("--setup") + 1] == "skip"
    assert create[create.index("--branch") + 1] == "feat/101-orca-task"  # no extra branch left behind
    assert "--no-parent" in create


def test_launch_terminal_and_orca(dev_env: DevEnv) -> None:
    wt = dev_env.repo.add_worktree("feat/55-launch")
    (wt / ".dev").mkdir(parents=True, exist_ok=True)
    (wt / ".dev" / "assignment.md").write_text("Task instructions\n", encoding="utf-8")

    (dev_env.repo.root / ".dev.local.toml").write_text(
        '[worker]\nopener = "terminal"\nagent = "antigravity"\nmodel = "test-model"\n',
        encoding="utf-8",
    )
    res = dev_env.run("launch", str(wt))
    assert res.returncode == 0, res.stderr
    assert "agy" in res.stdout and "--prompt-interactive" in res.stdout and "test-model" in res.stdout

    (dev_env.repo.root / ".dev.local.toml").write_text(
        '[worker]\nopener = "orca"\nagent = "claude"\n',
        encoding="utf-8",
    )
    res2 = dev_env.run("launch", str(wt))
    assert res2.returncode == 0, res2.stderr
    assert "term_fake_1" in res2.stdout
    assert any(c[:2] == ["terminal", "create"] for c in dev_env.orca_calls())


def test_queue_merges_in_order_and_reports_os_status(dev_env: DevEnv) -> None:
    (dev_env.repo.root / ".dev.local.toml").write_text(
        "[queue]\npoll_seconds = 0\nmax_polls = 3\n",
        encoding="utf-8",
    )
    wt1 = dev_env.repo.add_worktree("feat/10-one")
    dev_env.repo.commit("one.txt", "1\n", "feat: one", cwd=wt1)
    git("push", "-q", "-u", "origin", "feat/10-one", cwd=wt1)

    wt2 = dev_env.repo.add_worktree("feat/11-two")
    dev_env.repo.commit("two.txt", "2\n", "feat: two", cwd=wt2)
    git("push", "-q", "-u", "origin", "feat/11-two", cwd=wt2)

    main_sha = git("rev-parse", "origin/main", cwd=dev_env.repo.root)
    merge1_sha = "1111111" + "a" * 33
    merge2_sha = "2222222" + "b" * 33

    dev_env.write_gh("main_sha.json", {"sha": main_sha})
    dev_env.write_gh("rules.json", [{
        "type": "required_status_checks",
        "parameters": {
            "required_status_checks": [
                {"context": "build"},
                {"context": "test (ubuntu-latest, Python 3.13)"},
            ],
        },
    }])
    dev_env.write_gh("prs.json", [
        {
            "number": 10, "head": "feat/10-one", "state": "OPEN", "next_merge_sha": merge1_sha,
            "checks": [
                {"name": "build", "bucket": "pass"},
                {"name": "test (ubuntu-latest, Python 3.13)", "bucket": "pass"},
            ],
        },
        {
            "number": 11, "head": "feat/11-two", "state": "OPEN", "next_merge_sha": merge2_sha,
            "checks": [
                {"name": "build", "bucket": "pass"},
                {"name": "test (ubuntu-latest, Python 3.13)", "bucket": "pass"},
            ],
        },
    ])
    dev_env.write_gh("runs.json", {
        main_sha: {"id": 100, "jobs": [
            {"name": "build", "conclusion": "success"},
            {"name": "test (ubuntu-latest, Python 3.13)", "conclusion": "success"},
        ]},
        merge1_sha: {"id": 101, "jobs": [
            {"name": "build", "conclusion": "success"},
            {"name": "test (ubuntu-latest, Python 3.13)", "conclusion": "success"},
            {"name": "test (macos-latest, Python 3.13)", "conclusion": "success"},
            {"name": "test (windows-latest, Python 3.13)", "conclusion": "failure"},
        ]},
        merge2_sha: {"id": 102, "jobs": [
            {"name": "build", "conclusion": "success"},
            {"name": "test (ubuntu-latest, Python 3.13)", "conclusion": "success"},
            {"name": "test (macos-latest, Python 3.13)", "conclusion": None},
            {"name": "test (windows-latest, Python 3.13)", "conclusion": None},
        ]},
    })

    res = dev_env.run("queue", f"10:{wt1}", f"11:{wt2}")
    assert res.returncode == 0, res.stdout + res.stderr
    lines = res.stdout.splitlines()
    assert any(line.startswith("MERGED 1111111") for line in lines)
    assert any(line.startswith("MERGED 2222222") for line in lines)
    # Non-blocking macOS/Windows summary at the end
    assert any("1111111" in line and "success" in line and "failure" in line for line in lines)
    assert any("2222222" in line and "pending" in line for line in lines)
    merge_calls = [c for c in dev_env.gh_calls() if c[:2] == ["pr", "merge"]]
    assert [c[2] for c in merge_calls] == ["10", "11"]
    assert all("--squash" in c and "--match-head-commit" in c for c in merge_calls)


def test_queue_stops_on_conflict_naming_files(dev_env: DevEnv) -> None:
    (dev_env.repo.root / ".dev.local.toml").write_text(
        '[queue]\npoll_seconds = 0\nrequired = ["build"]\n',
        encoding="utf-8",
    )
    wt = dev_env.repo.add_worktree("feat/20-conflict")
    dev_env.repo.commit("README.md", "branch version\n", "branch edit", cwd=wt)
    git("push", "-q", "-u", "origin", "feat/20-conflict", cwd=wt)

    dev_env.repo.commit("README.md", "main version\n", "main edit", cwd=dev_env.repo.root)
    git("push", "-q", "origin", "main", cwd=dev_env.repo.root)

    res = dev_env.run("queue", f"20:{wt}")
    assert res.returncode != 0
    combined = res.stdout + res.stderr
    assert "STOP" in combined
    assert "README.md" in combined
    assert not [c for c in dev_env.gh_calls() if c[:2] == ["pr", "merge"]]


def test_queue_stops_on_red_check_using_toml_fallback(dev_env: DevEnv) -> None:
    (dev_env.repo.root / ".dev.local.toml").write_text(
        '[queue]\npoll_seconds = 0\nmax_polls = 2\nrequired = ["build", "test (ubuntu-latest, Python 3.13)"]\n',
        encoding="utf-8",
    )
    wt = dev_env.repo.add_worktree("feat/30-red")
    dev_env.repo.commit("red.txt", "x\n", "red", cwd=wt)
    git("push", "-q", "-u", "origin", "feat/30-red", cwd=wt)

    main_sha = git("rev-parse", "origin/main", cwd=dev_env.repo.root)
    dev_env.write_gh("main_sha.json", {"sha": main_sha})
    dev_env.write_gh("runs.json", {
        main_sha: {"id": 200, "jobs": [
            {"name": "build", "conclusion": "success"},
            {"name": "test (ubuntu-latest, Python 3.13)", "conclusion": "success"},
        ]},
    })
    dev_env.write_gh("prs.json", [{
        "number": 30, "head": "feat/30-red", "state": "OPEN",
        "checks": [
            {"name": "build", "bucket": "pass"},
            {"name": "test (ubuntu-latest, Python 3.13)", "bucket": "fail"},
        ],
    }])

    res = dev_env.run("queue", f"30:{wt}")
    assert res.returncode != 0
    combined = res.stdout + res.stderr
    assert "STOP" in combined
    assert "test (ubuntu-latest, Python 3.13)" in combined
    assert not [c for c in dev_env.gh_calls() if c[:2] == ["pr", "merge"]]


def test_changelog_joins_fragments_and_write_deletes_them(dev_env: DevEnv) -> None:
    changelog = dev_env.repo.root / "CHANGELOG.md"
    changelog.write_text(
        "# Changelog\n\n## [Unreleased]\n\n### Added\n\n- Existing item (#1)\n\n## [1.0.0] - 2026-01-01\n\n- Init\n",
        encoding="utf-8",
    )
    changes = dev_env.repo.root / "changes"
    changes.mkdir()
    f1 = changes / "10.added.md"
    f2 = changes / "11.fixed.md"
    f3 = changes / "12.removed.md"
    f1.write_text("- New feature (#10)\n", encoding="utf-8")
    f2.write_text("- Fixed crash (#11)\n", encoding="utf-8")
    f3.write_text("- Dropped old flag (#12)\n", encoding="utf-8")
    (changes / "13.changed.md").write_text("Plain line without a bullet (#13)\n", encoding="utf-8")

    # Dry run (without --write)
    res = dev_env.run("changelog")
    assert res.returncode == 0, res.stderr
    assert "- Existing item (#1)" in res.stdout
    assert "- New feature (#10)" in res.stdout
    assert "- Fixed crash (#11)" in res.stdout
    assert "- Dropped old flag (#12)" in res.stdout
    assert f1.exists() and f2.exists() and f3.exists()
    assert "New feature" not in changelog.read_text(encoding="utf-8")

    # With --write
    res2 = dev_env.run("changelog", "--write")
    assert res2.returncode == 0, res2.stderr
    updated = changelog.read_text(encoding="utf-8")
    assert "- Existing item (#1)" in updated
    assert "- New feature (#10)" in updated
    assert "### Fixed\n\n- Fixed crash (#11)" in updated
    assert "### Removed\n\n- Dropped old flag (#12)" in updated
    assert "### Changed\n\n- Plain line without a bullet (#13)" in updated
    assert "## [1.0.0] - 2026-01-01" in updated
    assert not f1.exists() and not f2.exists() and not f3.exists()


def test_status_reports_prs_worktrees_and_main_ci(dev_env: DevEnv) -> None:
    wt = dev_env.repo.add_worktree("feat/77-done")
    dev_env.write_gh("prs.json", [
        {
            "number": 77, "head": "feat/77-done", "title": "feat: done", "state": "MERGED",
        },
        {
            "number": 78, "head": "feat/78-open", "title": "feat: open", "state": "OPEN",
            "rollup": [{"name": "build", "conclusion": "SUCCESS"}],
        },
    ])
    dev_env.write_gh("runs.json", {
        "__latest__": {"id": 500, "sha": "abcdef123456", "jobs": [
            {"name": "test (ubuntu-latest, Python 3.13)", "conclusion": "success"},
            {"name": "test (macos-latest, Python 3.13)", "conclusion": "success"},
            {"name": "test (windows-latest, Python 3.13)", "conclusion": "failure"},
        ]},
    })
    res = dev_env.run("status")
    assert res.returncode == 0, res.stderr
    assert "#78" in res.stdout
    assert str(wt.name) in res.stdout and "merged" in res.stdout.lower()
    assert "ubuntu-latest" in res.stdout and "windows-latest" in res.stdout


def test_link_creates_dev_skill_links_and_excludes_them(dev_env: DevEnv) -> None:
    skill = dev_env.repo.root / ".agents" / "skills" / "dev-review"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("# dev-review\n", encoding="utf-8")
    other = dev_env.repo.root / ".agents" / "skills" / "other-skill"
    other.mkdir(parents=True)
    (other / "SKILL.md").write_text("# other\n", encoding="utf-8")

    res = dev_env.run("link")
    assert res.returncode == 0, res.stderr
    linked = dev_env.repo.root / ".claude" / "skills" / "dev-review"
    assert linked.exists()
    assert (linked / "SKILL.md").read_text(encoding="utf-8") == "# dev-review\n"
    assert not (dev_env.repo.root / ".claude" / "skills" / "other-skill").exists()
    exclude = (dev_env.repo.root / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert ".claude/skills/dev-review" in exclude


def test_assign_from_linked_worktree_reads_main_config(dev_env: DevEnv, tmp_path: Path) -> None:
    worktrees_dir = tmp_path / "from-wt-dir"
    (dev_env.repo.root / ".dev.local.toml").write_text(
        f'[worker]\nopener = "terminal"\nworktrees = {json.dumps(str(worktrees_dir))}\n',
        encoding="utf-8",
    )
    existing_wt = dev_env.repo.add_worktree("feat/1-existing")
    res = dev_env.run("assign", "2", "from-linked", "--type", "docs", cwd=existing_wt)
    assert res.returncode == 0, res.stderr
    wt = Path(res.stdout.strip())
    assert wt.parent.resolve() == worktrees_dir.resolve()
    assert git("branch", "--show-current", cwd=wt) == "docs/2-from-linked"


def test_launch_antigravity_uses_write_and_read_only_settings(dev_env: DevEnv) -> None:
    wt = dev_env.repo.add_worktree("feat/60-agy")
    (wt / ".dev").mkdir(parents=True, exist_ok=True)
    (wt / ".dev" / "assignment.md").write_text("Review the code.\n", encoding="utf-8")
    (dev_env.repo.root / ".dev.local.toml").write_text('[worker]\nopener = "terminal"\n', encoding="utf-8")

    res_write = dev_env.run("launch", str(wt), "--agent", "antigravity")
    assert res_write.returncode == 0, res_write.stderr
    assert "--settings" in res_write.stdout
    assert "command(git push)" in res_write.stdout
    # The settings are JSON inside the command line: a Windows path's backslashes are escaped there.
    write_rule = f"write_file({json.dumps(str(wt.resolve()))[1:-1]})"
    assert write_rule not in res_write.stdout

    res_read = dev_env.run("launch", str(wt), "--agent", "antigravity", "--read-only")
    assert res_read.returncode == 0, res_read.stderr
    assert "--settings" in res_read.stdout
    assert write_rule in res_read.stdout


def test_launch_grok_is_interactive_with_deny_rules_and_a_read_only_mode(dev_env: DevEnv) -> None:
    wt = dev_env.repo.add_worktree("feat/61-grok")
    (wt / ".dev").mkdir(parents=True, exist_ok=True)
    (wt / ".dev" / "assignment.md").write_text("Review the code.\n", encoding="utf-8")
    extra = dev_env.repo.root / "my-grok-rules.json"
    extra.write_text(json.dumps({"deny": ["Read({HOME}/private/**)"]}), encoding="utf-8")
    (dev_env.repo.root / ".dev.local.toml").write_text(
        f'[worker]\nopener = "terminal"\ngrok_rules = {json.dumps(str(extra))}\n', encoding="utf-8")

    res_write = dev_env.run("launch", str(wt), "--agent", "grok", "--model", "grok-4.7")
    assert res_write.returncode == 0, res_write.stderr
    out = res_write.stdout
    assert "grok" in out and "--always-approve" in out and "--trust" in out and "grok-4.7" in out
    assert "-p" not in out.split() and "--single" not in out  # headless bills API credits, not the plan
    assert "Bash(git push *)" in out and "private/**)" in out
    edit_rule = f"Edit({wt.resolve()}/**)"
    assert edit_rule not in out

    res_read = dev_env.run("launch", str(wt), "--agent", "grok", "--read-only")
    assert res_read.returncode == 0, res_read.stderr
    assert edit_rule in res_read.stdout


def test_launch_passes_the_effort_to_each_agent_and_the_model_only_to_its_agent(dev_env: DevEnv) -> None:
    wt = dev_env.repo.add_worktree("feat/62-effort")
    (wt / ".dev").mkdir(parents=True, exist_ok=True)
    (wt / ".dev" / "assignment.md").write_text("Do it.\n", encoding="utf-8")
    (dev_env.repo.root / ".dev.local.toml").write_text(
        '[worker]\nopener = "terminal"\nagent = "antigravity"\nmodel = "gemini-x-medium"\neffort = "medium"\n',
        encoding="utf-8")

    grok = dev_env.run("launch", str(wt), "--agent", "grok").stdout
    assert "--reasoning-effort medium" in grok and "gemini-x-medium" not in grok
    claude = dev_env.run("launch", str(wt), "--agent", "claude", "--effort", "high").stdout
    assert "--effort high" in claude and "gemini-x-medium" not in claude
    codex = dev_env.run("launch", str(wt), "--agent", "codex").stdout
    assert 'model_reasoning_effort=' in codex and "medium" in codex
    agy = dev_env.run("launch", str(wt)).stdout
    assert "gemini-x-medium" in agy and "--effort" not in agy and "reasoning" not in agy


def test_wait_waits_for_main_and_prs(dev_env: DevEnv) -> None:
    (dev_env.repo.root / ".dev.local.toml").write_text(
        "[queue]\npoll_seconds = 0\nmax_polls = 5\n",
        encoding="utf-8",
    )
    main_sha = git("rev-parse", "origin/main", cwd=dev_env.repo.root)
    dev_env.write_gh("main_sha.json", {"sha": main_sha})
    dev_env.write_gh("runs.json", {
        main_sha: {
            "id": 900,
            "conclusion": "success",
            "jobs": [
                {"name": "build", "conclusion": "success"},
                {"name": "test (ubuntu-latest, Python 3.13)", "conclusion": "success"},
            ],
        },
    })
    dev_env.write_gh("prs.json", [
        {
            "number": 41,
            "head": "feat/41-ok",
            "mergeable": "MERGEABLE",
            "checks": [
                [{"name": "build", "bucket": "pending"}],
                [{"name": "build", "bucket": "pass"}],
            ],
        },
        {
            "number": 42,
            "head": "feat/42-bad",
            "mergeable": "MERGEABLE",
            "checks": [
                {"name": "build", "bucket": "pass"},
                {"name": "lint", "bucket": "fail"},
            ],
        },
    ])

    res_ok = dev_env.run("wait", "--main", "41")
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr
    assert f"main {main_sha[:7]}" in res_ok.stdout and "success" in res_ok.stdout
    assert "#41" in res_ok.stdout and "pass=1" in res_ok.stdout

    res_fail = dev_env.run("wait", "42")
    assert res_fail.returncode == 1
    assert "#42" in res_fail.stdout and "lint" in res_fail.stdout and "fail" in res_fail.stdout


def test_assign_optional_issue_and_perf_type(dev_env: DevEnv, tmp_path: Path) -> None:
    worktrees_dir = tmp_path / "wts"
    (dev_env.repo.root / ".dev.local.toml").write_text(
        f'[worker]\nopener = "terminal"\nworktrees = {json.dumps(str(worktrees_dir))}\n',
        encoding="utf-8",
    )

    res_dash = dev_env.run("assign", "-", "clean-docs", "--type", "chore")
    assert res_dash.returncode == 0, res_dash.stderr
    wt_dash = Path(res_dash.stdout.strip())
    assert wt_dash.name == "clean-docs"
    assert git("branch", "--show-current", cwd=wt_dash) == "chore/clean-docs"

    res_single = dev_env.run("assign", "fast-loop", "--type", "perf")
    assert res_single.returncode == 0, res_single.stderr
    wt_single = Path(res_single.stdout.strip())
    assert wt_single.name == "fast-loop"
    assert git("branch", "--show-current", cwd=wt_single) == "perf/fast-loop"

    res_flag = dev_env.run("assign", "--issue", "77", "fast-path", "--type", "perf")
    assert res_flag.returncode == 0, res_flag.stderr
    wt_flag = Path(res_flag.stdout.strip())
    assert wt_flag.name == "77-fast-path"
    assert git("branch", "--show-current", cwd=wt_flag) == "perf/77-fast-path"

    res_both = dev_env.run("assign", "12", "conflict", "--issue", "99")
    assert res_both.returncode != 0

    res_only_dash = dev_env.run("assign", "-")
    assert res_only_dash.returncode != 0


def test_launch_brief_rotates_previous_assignment(dev_env: DevEnv, tmp_path: Path) -> None:
    wt = dev_env.repo.add_worktree("feat/88-brief")
    (wt / ".dev").mkdir(parents=True, exist_ok=True)
    (wt / ".dev" / "assignment.md").write_text("First assignment\n", encoding="utf-8")
    (dev_env.repo.root / ".dev.local.toml").write_text('[worker]\nopener = "terminal"\nagent = "claude"\n')

    brief1 = tmp_path / "review.md"
    brief1.write_text("Review brief\n", encoding="utf-8")
    res1 = dev_env.run("launch", str(wt), "--brief", str(brief1))
    assert res1.returncode == 0, res1.stderr
    assert (wt / ".dev" / "assignment.md").read_text(encoding="utf-8") == "Review brief\n"
    assert (wt / ".dev" / "assignment.1.md").read_text(encoding="utf-8") == "First assignment\n"

    brief2 = tmp_path / "followup.md"
    brief2.write_text("Followup brief\n", encoding="utf-8")
    res2 = dev_env.run("launch", str(wt), "--brief", str(brief2))
    assert res2.returncode == 0, res2.stderr
    assert (wt / ".dev" / "assignment.md").read_text(encoding="utf-8") == "Followup brief\n"
    assert (wt / ".dev" / "assignment.1.md").read_text(encoding="utf-8") == "First assignment\n"
    assert (wt / ".dev" / "assignment.2.md").read_text(encoding="utf-8") == "Review brief\n"

    res_missing = dev_env.run("launch", str(wt), "--brief", str(tmp_path / "missing.md"))
    assert res_missing.returncode == 1
    assert (wt / ".dev" / "assignment.md").read_text(encoding="utf-8") == "Followup brief\n"


def _load_dev_module() -> Any:
    spec = importlib.util.spec_from_file_location("swfactory_dev_script", DEV_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize(
    ("jobs", "expected_macos", "expected_windows"),
    [
        # shard 1 failure + shard 2 success -> failure
        (
            [
                {"name": "test (windows-latest, shard 1)", "conclusion": "failure"},
                {"name": "test (windows-latest, shard 2)", "conclusion": "success"},
                {"name": "test (macos-latest, shard 1)", "conclusion": "failure"},
                {"name": "test (macos-latest, shard 2)", "conclusion": "success"},
            ],
            "failure",
            "failure",
        ),
        # shard 1 success + shard 2 failure -> failure
        (
            [
                {"name": "test (windows-latest, shard 1)", "conclusion": "success"},
                {"name": "test (windows-latest, shard 2)", "conclusion": "failure"},
            ],
            "pending",
            "failure",
        ),
        # shard 1 cancelled + shard 2 success -> cancelled
        (
            [
                {"name": "test (windows-latest, shard 1)", "conclusion": "cancelled"},
                {"name": "test (windows-latest, shard 2)", "conclusion": "success"},
            ],
            "pending",
            "cancelled",
        ),
        # shard 1 pending (None) + shard 2 success -> pending
        (
            [
                {"name": "test (windows-latest, shard 1)", "conclusion": None},
                {"name": "test (windows-latest, shard 2)", "conclusion": "success"},
            ],
            "pending",
            "pending",
        ),
        # all shards success -> success
        (
            [
                {"name": "test (macos-latest, shard 1)", "conclusion": "success"},
                {"name": "test (macos-latest, shard 2)", "conclusion": "success"},
                {"name": "test (windows-latest, shard 1)", "conclusion": "success"},
                {"name": "test (windows-latest, shard 2)", "conclusion": "success"},
            ],
            "success",
            "success",
        ),
        # failure-like conclusions beat cancelled/pending/success
        (
            [
                {"name": "test (windows-latest, shard 1)", "conclusion": "cancelled"},
                {"name": "test (windows-latest, shard 2)", "conclusion": "timed_out"},
                {"name": "test (windows-latest, shard 3)", "conclusion": None},
            ],
            "pending",
            "timed_out",
        ),
        # skipped + success -> success; all skipped -> skipped
        (
            [
                {"name": "test (macos-latest, shard 1)", "conclusion": "skipped"},
                {"name": "test (macos-latest, shard 2)", "conclusion": "skipped"},
                {"name": "test (windows-latest, shard 1)", "conclusion": "skipped"},
                {"name": "test (windows-latest, shard 2)", "conclusion": "success"},
            ],
            "skipped",
            "success",
        ),
    ],
)
def test_os_ci_summary_aggregates_shards(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    jobs: list[dict[str, Any]],
    expected_macos: str,
    expected_windows: str,
) -> None:
    dev = _load_dev_module()

    def fake_gh(*args: str, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
        if args[:2] == ("run", "list"):
            return subprocess.CompletedProcess(args, 0, stdout=json.dumps([{"databaseId": 42}]), stderr="")
        if args[:2] == ("run", "view"):
            return subprocess.CompletedProcess(args, 0, stdout=json.dumps({"jobs": jobs}), stderr="")
        raise AssertionError(f"unexpected _gh call: {args}")

    monkeypatch.setattr(dev, "_gh", fake_gh)
    assert dev._os_ci_summary("abc123", tmp_path) == (expected_macos, expected_windows)


def test_check_runs_the_review_steps_on_the_touched_tests(dev_env: DevEnv) -> None:
    wt = dev_env.repo.add_worktree("feat/7-widget")
    dev_env.repo.commit("src/swfactory/app/widget.py", "X = 1\n", "widget", cwd=wt)
    dev_env.repo.commit("tests/test_widget.py", "def test_x():\n    pass\n", "test", cwd=wt)
    (wt / "tests" / "test_skills.py").write_text("", encoding="utf-8")
    skill = wt / "src/swfactory/templates/skills/factory-x/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("x\n", encoding="utf-8")  # uncommitted: still a change

    res = dev_env.run("check", str(wt))
    assert res.returncode == 0, res.stderr
    calls = dev_env.uv_calls()
    assert [c[:3] for c in calls[:3]] == [["run", "ruff", "check"], ["run", "mypy", "src"],
                                          ["run", "python", ".github/scripts/pr_checks.py"]]
    tests = [a for a in calls[3] if a.startswith("tests/")]
    assert tests == ["tests/test_skills.py", "tests/test_widget.py"]  # only test files that exist
    assert calls[4][-2:] == ["-m", "unit"]
    assert "ok   unit tier" in res.stdout

    dev_env.run("check", str(wt), "--no-unit")
    assert not any("unit" in c for c in dev_env.uv_calls()[5:])


def test_check_picks_the_tests_that_import_a_changed_module(dev_env: DevEnv) -> None:
    root = dev_env.repo.root
    files = {
        "tests/test_uses.py": "from swfactory.app import (\n    other,\n    gadget_parts,\n)\n",
        "tests/test_gadget.py": "",  # the area `gadget`
        "tests/test_unrelated.py": "from swfactory.app import other\n",
        # a module this many test files import is left to the unit tier, with a note
        **{f"tests/test_many_{n}.py": "import swfactory.core.common\n" for n in range(13)},
    }
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    git("add", "tests", cwd=root)
    git("commit", "-qm", "tests", cwd=root)
    git("push", "-q", "origin", "HEAD:main", cwd=root)
    git("fetch", "-q", "origin", cwd=root)
    wt = dev_env.repo.add_worktree("feat/8-gadget")
    dev_env.repo.commit("src/swfactory/app/gadget_parts.py", "X = 1\n", "gadget", cwd=wt)
    dev_env.repo.commit("src/swfactory/core/common.py", "Y = 1\n", "common", cwd=wt)

    res = dev_env.run("check", str(wt), "--no-unit")
    assert res.returncode == 0, res.stderr
    run = [a for a in dev_env.uv_calls()[3] if a.startswith("tests/")]
    assert run == ["tests/test_gadget.py", "tests/test_uses.py"]
    assert "common.py is imported by 13 test files" in res.stdout
