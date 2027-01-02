#!/usr/bin/env python3
"""Maintainer helper for running parallel workers, opening PRs, and landing the ones that are ready.

Standard library only (Python 3.11+). Run from the main checkout or any linked worktree:

    uv run scripts/dev.py assign [<issue>|-] <slug> [--issue N]
        [--type feat|fix|docs|test|chore|refactor|perf] [--brief FILE]
    uv run scripts/dev.py launch <worktree> [--agent claude|codex|antigravity|grok] [--model M]
        [--effort E] [--read-only] [--brief FILE] [--no-wait]
    uv run scripts/dev.py start [<issue>|-] <slug> --brief FILE [--issue N]
        [--type feat|fix|docs|test|chore|refactor|perf] [--agent A] [--model M]
        [--effort E] [--read-only] [--no-wait]
    uv run scripts/dev.py review <worktree> --agent claude|codex|antigravity|grok [--model M]
        [--effort E] [--same]
    uv run scripts/dev.py read <worktree> [--lines N]
    uv run scripts/dev.py rebase <worktree>
    uv run scripts/dev.py clean <worktree> [--force]
    uv run scripts/dev.py pr <worktree> --title T [--body FILE] [--assisted-by "Tool (model)"]
    uv run scripts/dev.py queue <pr>[:<worktree>]... [--clean] [--detach]
    uv run scripts/dev.py wait [<pr>...] [--main] | <worktree> [--timeout S]
    uv run scripts/dev.py status
    uv run scripts/dev.py reports [--close-done]
    uv run scripts/dev.py check <worktree> [--no-unit]
    uv run scripts/dev.py changelog [--write]
    uv run scripts/dev.py link
    uv run scripts/dev.py moved --from A.py[,B.py] --to C.py[,D.py] [--base origin/main] [--rename old:new,...]

Local settings live in `.dev.local.toml` (gitignored; see `scripts/dev/dev.local.example.toml`):
    [worker]
      opener       = "terminal" | "orca"      (default: "terminal")
      worktrees    = "../<repo>-worktrees"    (for opener = "terminal")
      agent        = "claude" | "codex" | "antigravity" | "grok"
      model        = "<model-id>"               (for the default agent only)
      read_only_model = "<model-id>"           (for read-only Codex workers)
      effort       = "medium"                 (reasoning effort; Antigravity's is in its model name)
      orca         = "<path-to-orca>"         (default: "orca")
      agy_settings = "<path-to-json>"         (optional Antigravity settings template)
      grok_rules   = "<path-to-json>"         (optional Grok deny rules, {"deny": [...]})
      min_free_mb  = 1200                     (wait to launch while free memory is below this MB)
      max_load     = 8.0                      (wait to launch while 1m load exceeds this; default 2x cores)
    [git]
      trailers     = ["Co-Authored-By: ..."]  (extra commit trailers for `pr`)
    [queue]
      required     = ["build", ...]           (fallback when branch protection cannot be read)
      poll_seconds = 15
      max_polls    = 80
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path
from typing import Any

BRANCH_TYPES = ("feat", "fix", "docs", "test", "chore", "refactor", "perf")
AGENTS = ("claude", "codex", "antigravity", "grok")
CHANGELOG_SECTIONS = ("Added", "Changed", "Fixed", "Removed")
FRAGMENT_RE = re.compile(r"^(.+)\.(added|changed|fixed|removed)\.md$", re.IGNORECASE)
ASSIGNMENT_PROMPT = "Read .dev/assignment.md and carry out the assignment."
REVIEW_PROMPT = "Read .dev/review-brief.md and carry out the review."


def _tool_cmd(name: str, env_var: str, configured: str | None = None) -> list[str]:
    override = os.environ.get(env_var)
    if override:
        stripped = override.strip()
        if stripped.startswith("["):
            parsed = json.loads(stripped)
            if isinstance(parsed, list) and all(isinstance(x, str) for x in parsed):
                return parsed
        return [stripped]
    return [configured] if configured else [name]


def _run(
    argv: list[str],
    *,
    cwd: Path | None = None,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, cwd=cwd, check=check, capture_output=True, text=True)


def _git(*args: str, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
    return _run([*_tool_cmd("git", "DEV_GIT"), *args], cwd=cwd, check=check)


def _gh(*args: str, cwd: Path | None = None, check: bool = False) -> subprocess.CompletedProcess[str]:
    return _run([*_tool_cmd("gh", "DEV_GH"), *args], cwd=cwd, check=check)


def _orca(
    *args: str,
    cfg: dict[str, Any],
    cwd: Path | None = None,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    configured = cfg.get("worker", {}).get("orca")
    cmd = _tool_cmd("orca", "DEV_ORCA", str(configured) if configured else None)
    return _run([*cmd, *args], cwd=cwd, check=check)


def _uv(*args: str, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
    return _run([*_tool_cmd("uv", "DEV_UV"), *args], cwd=cwd, check=check)


def _repo_roots(start: Path | None = None) -> tuple[Path, Path, Path]:
    """Return (current_toplevel, main_root, git_common_dir)."""
    where = start or Path.cwd()
    top = Path(_git("rev-parse", "--show-toplevel", cwd=where).stdout.strip()).resolve()
    common_raw = _git("rev-parse", "--git-common-dir", cwd=where).stdout.strip()
    common = Path(common_raw)
    if not common.is_absolute():
        common = (where / common).resolve()
    else:
        common = common.resolve()
    main_root = common.parent if common.name == ".git" else top
    return top, main_root, common


def _load_config(current_root: Path, main_root: Path) -> dict[str, Any]:
    for base in (current_root, main_root):
        path = base / ".dev.local.toml"
        if path.is_file():
            with path.open("rb") as fh:
                return tomllib.load(fh)
    return {}


def _ensure_git_exclude(common_dir: Path, entry: str) -> None:
    exclude = common_dir / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    lines = exclude.read_text(encoding="utf-8").splitlines() if exclude.exists() else []
    if entry not in lines:
        lines.append(entry)
        exclude.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _worktrees_dir(main_root: Path, cfg: dict[str, Any]) -> Path:
    configured = cfg.get("worker", {}).get("worktrees")
    if configured:
        path = Path(str(configured)).expanduser()
        return path if path.is_absolute() else (main_root / path).resolve()
    return (main_root.parent / f"{main_root.name}-worktrees").resolve()


def _format_cmd(argv: list[str]) -> str:
    if os.name == "nt":
        return subprocess.list2cmdline(argv)
    return shlex.join(argv)


def _list_worktrees(main_root: Path) -> list[tuple[Path, str]]:
    """Return [(path, branch_name)] for every worktree of the repository."""
    out = _git("worktree", "list", "--porcelain", cwd=main_root).stdout
    results: list[tuple[Path, str]] = []
    cur_path: Path | None = None
    cur_branch = ""
    for line in out.splitlines():
        if line.startswith("worktree "):
            if cur_path is not None:
                results.append((cur_path, cur_branch))
            cur_path = Path(line.removeprefix("worktree ")).resolve()
            cur_branch = ""
        elif line.startswith("branch "):
            ref = line.removeprefix("branch ").strip()
            cur_branch = ref.removeprefix("refs/heads/")
    if cur_path is not None:
        results.append((cur_path, cur_branch))
    return results


def _repo_name(main_root: Path) -> str:
    res = _gh("repo", "view", "--json", "nameWithOwner", cwd=main_root)
    if res.returncode == 0 and res.stdout.strip():
        data = json.loads(res.stdout)
        name = data.get("nameWithOwner")
        if isinstance(name, str) and name:
            return name
    return "{owner}/{repo}"


# ---------------------------------------------------------------------------
# assign
# ---------------------------------------------------------------------------


def _copy_tool_caches(main_root: Path, wt_path: Path) -> None:
    for name in (".mypy_cache", ".ruff_cache"):
        src = main_root / name
        dst = wt_path / name
        if src.is_dir() and not dst.exists():
            try:
                shutil.copytree(src, dst, dirs_exist_ok=True)
            except (OSError, shutil.Error):
                pass


def _assign_worktree(
    args: argparse.Namespace,
    current_root: Path,
    main_root: Path,
    common_dir: Path,
    cfg: dict[str, Any],
) -> Path | None:
    worker_cfg = cfg.get("worker", {})
    opener = str(worker_cfg.get("opener", "terminal"))

    if args.second is not None:
        if args.issue:
            print("Cannot specify both positional issue and --issue", file=sys.stderr)
            return None
        issue = None if args.first == "-" else args.first
        slug = args.second
    else:
        if args.first == "-":
            print("Missing slug", file=sys.stderr)
            return None
        issue = None if args.issue in (None, "-") else args.issue
        slug = args.first

    branch = f"{args.type}/{issue}-{slug}" if issue else f"{args.type}/{slug}"
    wt_name = f"{issue}-{slug}" if issue else slug

    _git("fetch", "-q", "origin", cwd=main_root)

    if opener == "orca":
        res = _orca(
            "worktree", "create",
            "--name", wt_name,
            "--repo", f"path:{main_root}",
            "--branch", branch,
            "--base-branch", "origin/main",
            "--no-parent",
            "--setup", "skip",  # Orca's own setup would add package files to the worktree
            "--json",
            cfg=cfg,
            cwd=main_root,
        )
        if res.returncode != 0:
            print(res.stderr or res.stdout or "orca worktree create failed", file=sys.stderr)
            return None
        payload = json.loads(res.stdout)
        wt_path = Path(payload["result"]["worktree"]["path"]).resolve()
    else:
        wt_base = _worktrees_dir(main_root, cfg)
        wt_base.mkdir(parents=True, exist_ok=True)
        wt_path = wt_base / wt_name
        _git("worktree", "add", "-b", branch, str(wt_path), "origin/main", cwd=main_root)

    _uv("sync", "-q", cwd=wt_path)
    _copy_tool_caches(main_root, wt_path)

    template = main_root / "scripts" / "dev" / "assignment.md"
    if not template.is_file():
        template = Path(__file__).resolve().parent / "dev" / "assignment.md"
    parts: list[str] = []
    if template.is_file():
        parts.append(template.read_text(encoding="utf-8").rstrip())
    if args.brief:
        brief_path = Path(args.brief)
        if not brief_path.is_file():
            print(f"Brief file not found: {brief_path}", file=sys.stderr)
            return None
        parts.append(brief_path.read_text(encoding="utf-8").rstrip())

    assignment_file = wt_path / ".dev" / "assignment.md"
    assignment_file.parent.mkdir(parents=True, exist_ok=True)
    assignment_file.write_text("\n\n".join(parts) + "\n", encoding="utf-8")
    _ensure_git_exclude(common_dir, ".dev/")
    return wt_path


def cmd_assign(args: argparse.Namespace) -> int:
    current_root, main_root, common_dir = _repo_roots()
    cfg = _load_config(current_root, main_root)
    wt_path = _assign_worktree(args, current_root, main_root, common_dir, cfg)
    if wt_path is None:
        return 1
    print(str(wt_path))
    return 0


# ---------------------------------------------------------------------------
# launch
# ---------------------------------------------------------------------------


def _load_agy_settings(wt_path: Path, main_root: Path, worker_cfg: dict[str, Any], read_only: bool) -> str | None:
    custom = worker_cfg.get("agy_settings")
    if custom and not read_only:
        settings_path = Path(str(custom)).expanduser()
    else:
        name = "antigravity-read.json" if read_only else "antigravity-write.json"
        settings_path = main_root / "scripts" / "dev" / name
        if not settings_path.is_file():
            settings_path = Path(__file__).resolve().parent / "dev" / name
    if not settings_path.is_file():
        return None
    raw = settings_path.read_text(encoding="utf-8")
    home_str = str(Path.home())
    wt_str = str(wt_path.resolve())
    data = json.loads(raw)

    def _expand(value: Any) -> Any:
        if isinstance(value, str):
            return value.replace("{HOME}", home_str).replace("{WORKTREE}", wt_str)
        if isinstance(value, list):
            return [_expand(item) for item in value]
        if isinstance(value, dict):
            return {k: _expand(v) for k, v in value.items()}
        return value

    expanded = _expand(data)
    expanded["trustedWorkspaces"] = [wt_str]
    return json.dumps(expanded)


def _grok_deny_rules(wt_path: Path, main_root: Path, worker_cfg: dict[str, Any], read_only: bool) -> list[str]:
    """Grok's `--deny` rules for a worker: the repo's defaults, the person's own file if set, and in read-only
    mode no edit in the worktree. Grok has no settings flag, so the rules go on the command line."""
    default = main_root / "scripts" / "dev" / "grok-rules.json"
    if not default.is_file():
        default = Path(__file__).resolve().parent / "dev" / "grok-rules.json"
    files = [default] + ([Path(str(worker_cfg["grok_rules"])).expanduser()] if worker_cfg.get("grok_rules") else [])
    rules: list[str] = []
    for path in files:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            rules += data.get("deny", []) + (data.get("read_only_deny", []) if read_only else [])
    home, wt = str(Path.home()), str(wt_path.resolve())
    expanded = (rule.replace("{HOME}", home).replace("{WORKTREE}", wt) for rule in rules)
    return list(dict.fromkeys(expanded))


def _build_agent_command(
    agent: str,
    model: str | None,
    wt_path: Path,
    main_root: Path,
    worker_cfg: dict[str, Any],
    read_only: bool = False,
    effort: str | None = None,
    prompt: str = ASSIGNMENT_PROMPT,
) -> list[str]:
    if agent == "claude":
        return ["claude", *(["--model", model] if model else []), *(["--effort", effort] if effort else []),
                prompt]
    if agent == "codex":
        profile = []
        if effort:
            if not re.fullmatch(r"[a-z0-9_-]+", effort):
                raise ValueError("Invalid Codex effort: use lowercase letters, digits, hyphens or underscores")
            codex_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
            codex_home.mkdir(parents=True, exist_ok=True)
            name = f"swfactory-effort-{effort}"
            path = codex_home / f"{name}.config.toml"
            content = f"model_reasoning_effort = {json.dumps(effort)}\n"
            try:
                with path.open("x", encoding="utf-8") as file:
                    file.write(content)
            except FileExistsError:
                if path.read_text(encoding="utf-8") != content:
                    raise ValueError(f"Codex profile already exists with different contents: {path}") from None
            profile = ["-p", name]
        return ["codex", "-C", str(wt_path.resolve()), "-s", "read-only" if read_only else "workspace-write",
                "-a", "never", *(["--model", model] if model else []), *profile, prompt]
    if agent == "antigravity":
        cmd = ["agy", "--mode", "auto"]
        if model:
            cmd.extend(["--model", model])
        settings = _load_agy_settings(wt_path, main_root, worker_cfg, read_only)
        if settings:
            cmd.extend(["--settings", settings])
        cmd.extend(["--prompt-interactive", prompt])
        return cmd
    if agent == "grok":  # interactive only: `grok -p` bills API credits, not the person's subscription
        cmd = ["grok", "--cwd", str(wt_path.resolve()), "--trust", "--always-approve"]
        if model:
            cmd.extend(["--model", model])
        if effort:
            cmd.extend(["--reasoning-effort", effort])
        for rule in _grok_deny_rules(wt_path, main_root, worker_cfg, read_only):
            cmd.extend(["--deny", rule])
        return [*cmd, "--", prompt]
    raise ValueError(f"Unsupported agent: {agent}")


def _free_memory_mb(proc_dir: Path = Path("/proc")) -> float | None:
    meminfo = proc_dir / "meminfo"
    try:
        text = meminfo.read_text(encoding="utf-8")
    except OSError:
        return None
    mem_free_kb: int | None = None
    for line in text.splitlines():
        if line.startswith("MemAvailable:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return int(parts[1]) / 1024.0
        elif line.startswith("MemFree:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                mem_free_kb = int(parts[1])
    return mem_free_kb / 1024.0 if mem_free_kb is not None else None


def _load_avg_1m(proc_dir: Path = Path("/proc")) -> float | None:
    loadavg = proc_dir / "loadavg"
    try:
        first = loadavg.read_text(encoding="utf-8").split()[0]
        return float(first)
    except (OSError, IndexError, ValueError):
        pass
    if hasattr(os, "getloadavg"):
        try:
            return float(os.getloadavg()[0])
        except OSError:
            return None
    return None


def _wait_for_resources(worker_cfg: dict[str, Any], *, proc_dir: Path = Path("/proc")) -> None:
    min_free_mb = float(worker_cfg.get("min_free_mb", 1200))
    default_max_load = float(2 * (os.cpu_count() or 1))
    max_load = float(worker_cfg.get("max_load", default_max_load))
    poll_seconds = float(worker_cfg.get("resource_poll_seconds", 5))
    while True:
        reasons: list[str] = []
        free_mb = _free_memory_mb(proc_dir)
        if free_mb is not None and free_mb < min_free_mb:
            reasons.append(f"free memory {free_mb:.0f} MB < {min_free_mb:.0f} MB")
        load_1m = _load_avg_1m(proc_dir)
        if load_1m is not None and load_1m > max_load:
            reasons.append(f"1m load {load_1m:.2f} > {max_load:.2f}")
        if not reasons:
            return
        print(f"Waiting for resources: {', '.join(reasons)}", file=sys.stderr, flush=True)
        time.sleep(poll_seconds)


def _launch_worker(
    wt_path: Path,
    main_root: Path,
    cfg: dict[str, Any],
    *,
    agent: str,
    model_arg: str | None,
    effort_arg: str | None,
    read_only: bool,
    prompt: str,
    title: str,
    record_builder: bool,
) -> int:
    worker_cfg = cfg.get("worker", {})
    opener = str(worker_cfg.get("opener", "terminal"))
    # The configured model belongs to the configured agent: another agent gets its own default.
    configured = str(worker_cfg.get("agent") or "claude")
    default_model = worker_cfg.get("model") if agent == configured else None
    if read_only and agent == "codex" and agent == configured:
        default_model = worker_cfg.get("read_only_model") or default_model
    model_raw = model_arg if model_arg is not None else default_model
    model = str(model_raw) if model_raw else None
    effort_raw = effort_arg if effort_arg is not None else worker_cfg.get("effort")
    effort = str(effort_raw) if effort_raw else None

    cmd = _build_agent_command(
        agent, model, wt_path, main_root, worker_cfg, read_only=read_only, effort=effort, prompt=prompt
    )
    cmd_str = _format_cmd(cmd)

    if record_builder:
        agent_file = wt_path / ".dev" / "agent"
        agent_file.parent.mkdir(parents=True, exist_ok=True)
        agent_file.write_text(f"{agent}\n", encoding="utf-8")
        ro_file = wt_path / ".dev" / "read-only"
        if read_only:
            ro_file.write_text("1\n", encoding="utf-8")
        else:
            ro_file.unlink(missing_ok=True)

    if opener == "orca":
        res = _orca(
            "terminal", "create",
            "--worktree", f"path:{wt_path}",
            "--title", title,
            "--command", cmd_str,
            "--json",
            cfg=cfg,
            cwd=main_root,
        )
        if res.returncode != 0:
            print(res.stderr or res.stdout or "orca terminal create failed", file=sys.stderr)
            return 1
        payload = json.loads(res.stdout)
        handle = payload.get("result", {}).get("terminal", {}).get("handle", "")
        if handle and record_builder:
            term_file = wt_path / ".dev" / "terminal"
            term_file.parent.mkdir(parents=True, exist_ok=True)
            term_file.write_text(f"{handle}\n", encoding="utf-8")
        print(handle)
        return 0

    print(cmd_str)
    return 0


def cmd_launch(args: argparse.Namespace) -> int:
    current_root, main_root, _ = _repo_roots()
    cfg = _load_config(current_root, main_root)
    worker_cfg = cfg.get("worker", {})

    wt_path = Path(args.worktree).resolve()
    assignment = wt_path / ".dev" / "assignment.md"
    if args.brief:
        brief_path = Path(args.brief)
        if not brief_path.is_file():
            print(f"Brief file not found: {brief_path}", file=sys.stderr)
            return 1
        if assignment.is_file():
            n = 1
            while (assignment.parent / f"assignment.{n}.md").exists():
                n += 1
            assignment.rename(assignment.parent / f"assignment.{n}.md")
        assignment.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(brief_path, assignment)
    elif not assignment.is_file():
        print(f"Assignment file not found: {assignment}", file=sys.stderr)
        return 1

    if not getattr(args, "no_wait", False):
        _wait_for_resources(worker_cfg)
    agent = str(args.agent or worker_cfg.get("agent") or "claude")
    return _launch_worker(
        wt_path,
        main_root,
        cfg,
        agent=agent,
        model_arg=args.model,
        effort_arg=args.effort,
        read_only=bool(args.read_only),
        prompt=ASSIGNMENT_PROMPT,
        title=wt_path.name,
        record_builder=True,
    )


def cmd_start(args: argparse.Namespace) -> int:
    current_root, main_root, common_dir = _repo_roots()
    cfg = _load_config(current_root, main_root)
    worker_cfg = cfg.get("worker", {})
    wt_path = _assign_worktree(args, current_root, main_root, common_dir, cfg)
    if wt_path is None:
        return 1
    if not getattr(args, "no_wait", False):
        _wait_for_resources(worker_cfg)
    print(str(wt_path))
    agent = str(args.agent or worker_cfg.get("agent") or "claude")
    return _launch_worker(
        wt_path,
        main_root,
        cfg,
        agent=agent,
        model_arg=args.model,
        effort_arg=args.effort,
        read_only=bool(args.read_only),
        prompt=ASSIGNMENT_PROMPT,
        title=wt_path.name,
        record_builder=True,
    )


def _find_dev_review_dir(wt_path: Path, main_root: Path) -> Path | None:
    for root in (wt_path, main_root):
        for rel in (Path(".claude/skills/dev-review"), Path(".agents/skills/dev-review")):
            candidate = root / rel
            if candidate.is_dir():
                return candidate
    return None


def _build_review_brief(wt_path: Path, main_root: Path) -> str:
    skill_dir = _find_dev_review_dir(wt_path, main_root)
    parts = [
        "# Read-only review",
        "",
        "You are a read-only reviewer. Do NOT edit repository code, commit, push, or run `gh` or `orca`.",
        "Review `git diff origin/main` (and `.dev/assignment.md` / `.dev/report.md` if present).",
        "Run both passes (Conformance and Quality) from `dev-review` below.",
        "Write your findings to `.dev/review.md` using `[blocker|major|minor] file:line — problem. Suggested fix.`",
        "(or `no findings` if there are none).",
    ]
    if skill_dir is not None:
        for label, rel in (
            ("Conformance pass", "references/conformance.md"),
            ("Quality pass", "references/quality.md"),
        ):
            ref = skill_dir / rel
            if ref.is_file():
                parts.extend(["", f"## {label}", "", ref.read_text(encoding="utf-8").strip()])
    return "\n".join(parts) + "\n"


def cmd_review(args: argparse.Namespace) -> int:
    current_root, main_root, _ = _repo_roots()
    cfg = _load_config(current_root, main_root)
    wt_path = Path(args.worktree).resolve()
    if not wt_path.is_dir():
        print(f"Worktree not found: {wt_path}", file=sys.stderr)
        return 1

    agent_file = wt_path / ".dev" / "agent"
    builder = agent_file.read_text(encoding="utf-8").strip() if agent_file.is_file() else ""
    if builder and builder == args.agent and not args.same:
        print(
            f"Refusing to review with the same provider ({builder}); pass --same to override.",
            file=sys.stderr,
        )
        return 1

    brief_file = wt_path / ".dev" / "review-brief.md"
    brief_file.parent.mkdir(parents=True, exist_ok=True)
    brief_file.write_text(_build_review_brief(wt_path, main_root), encoding="utf-8")

    return _launch_worker(
        wt_path,
        main_root,
        cfg,
        agent=args.agent,
        model_arg=args.model,
        effort_arg=args.effort,
        read_only=True,
        prompt=REVIEW_PROMPT,
        title=f"{wt_path.name} (review)",
        record_builder=False,
    )


# ---------------------------------------------------------------------------
# read
# ---------------------------------------------------------------------------


def cmd_read(args: argparse.Namespace) -> int:
    current_root, main_root, _ = _repo_roots()
    cfg = _load_config(current_root, main_root)
    opener = str(cfg.get("worker", {}).get("opener", "terminal"))
    if opener != "orca":
        print("Cannot read terminal: opener is not 'orca'.", file=sys.stderr)
        return 1

    wt_path = Path(args.worktree).resolve()
    term_file = wt_path / ".dev" / "terminal"
    handle = term_file.read_text(encoding="utf-8").strip() if term_file.is_file() else ""
    if not handle:
        print(f"Cannot read terminal: no saved handle in {term_file}.", file=sys.stderr)
        return 1

    res = _orca("terminal", "read", "--terminal", handle, "--json", cfg=cfg, cwd=main_root)
    if res.returncode != 0:
        print(res.stderr or res.stdout or "orca terminal read failed", file=sys.stderr)
        return 1

    payload = json.loads(res.stdout)
    result = payload.get("result", {}) if isinstance(payload, dict) else {}
    if not isinstance(result, dict):
        result = {}
    raw = result.get("screen") or result.get("tail") or ""
    if not raw and isinstance(result.get("terminal"), dict):
        term = result["terminal"]
        raw = term.get("screen") or term.get("tail") or ""

    if isinstance(raw, list):
        lines = [str(line) for line in raw if str(line).strip()]
    else:
        lines = [line for line in str(raw).splitlines() if line.strip()]

    if args.lines > 0:
        for line in lines[-args.lines :]:
            print(line)
    return 0


# ---------------------------------------------------------------------------
# rebase
# ---------------------------------------------------------------------------


def _find_stash_ref(wt_path: Path, message: str) -> str | None:
    out = _git("stash", "list", "--format=%gd%x00%s", cwd=wt_path).stdout
    for line in out.splitlines():
        if "\x00" not in line:
            continue
        ref, subject = line.split("\x00", 1)
        if subject == message or subject.endswith(f": {message}"):
            return ref.strip()
    return None


def _conflicted_files(wt_path: Path) -> list[str]:
    out = _git("diff", "--name-only", "--diff-filter=U", cwd=wt_path).stdout
    return [line.strip() for line in out.splitlines() if line.strip()]


def _resolve_i18n_conflict(wt_path: Path, rel: str) -> bool:
    ours_res = _git("show", f":2:{rel}", cwd=wt_path, check=False)
    theirs_res = _git("show", f":3:{rel}", cwd=wt_path, check=False)
    try:
        ours = json.loads(ours_res.stdout) if ours_res.returncode == 0 and ours_res.stdout.strip() else {}
        theirs = json.loads(theirs_res.stdout) if theirs_res.returncode == 0 and theirs_res.stdout.strip() else {}
    except json.JSONDecodeError:
        return False
    if not isinstance(ours, dict) or not isinstance(theirs, dict):
        return False

    merged: dict[str, Any] = dict(theirs)
    for key, val in ours.items():
        if key in theirs and theirs[key] != val:
            print(f"i18n conflict {rel} key {key!r}: main={val!r} worker={theirs[key]!r} (kept main)")
        merged[key] = val

    (wt_path / rel).write_text(
        json.dumps(merged, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    _git("add", rel, cwd=wt_path)
    return True


def cmd_rebase(args: argparse.Namespace) -> int:
    wt_path = Path(args.worktree).resolve()
    _git("fetch", "-q", "origin", cwd=wt_path)

    stash_msg: str | None = None
    stash_ref: str | None = None
    if _git("status", "--porcelain", cwd=wt_path).stdout.strip():
        stash_msg = f"dev-rebase-{wt_path.name}-{os.getpid()}"
        _git("add", "-A", cwd=wt_path)
        _git("stash", "push", "-m", stash_msg, cwd=wt_path)
        stash_ref = _find_stash_ref(wt_path, stash_msg)

    rebase_res = _git("rebase", "origin/main", cwd=wt_path, check=False)
    if rebase_res.returncode != 0:
        print(rebase_res.stderr or rebase_res.stdout or "git rebase origin/main failed", file=sys.stderr)
        if stash_ref:
            print(f"Kept stash {stash_ref}; drop it after resolving with: git stash drop {stash_ref}", file=sys.stderr)
        return 3

    if stash_ref and stash_msg:
        apply_res = _git("stash", "apply", stash_ref, cwd=wt_path, check=False)
        if apply_res.returncode != 0:
            for rel in _conflicted_files(wt_path):
                norm = rel.replace("\\", "/")
                if norm.startswith("src/swfactory/templates/board/i18n/") and norm.endswith(".json"):
                    _resolve_i18n_conflict(wt_path, rel)
            remaining = _conflicted_files(wt_path)
            if remaining:
                print("Conflicts remain:")
                for rel in remaining:
                    print(f"  {rel}")
                print("To finish after resolving:")
                print("  git reset")
                print(f"  git stash drop {stash_ref}")
                return 3

        _git("reset", "-q", cwd=wt_path)
        drop_ref = _find_stash_ref(wt_path, stash_msg) or stash_ref
        _git("stash", "drop", drop_ref, cwd=wt_path)

    struct_script = wt_path / "tests" / "test_structure.py"
    if struct_script.is_file():
        _run([sys.executable, str(struct_script), "--write"], cwd=wt_path, check=True)

    diff_stat = _git("diff", "--stat", cwd=wt_path).stdout
    if diff_stat:
        print(diff_stat, end="")
    return 0


# ---------------------------------------------------------------------------
# clean
# ---------------------------------------------------------------------------


def _clean_worktree(wt_path: Path, main_root: Path, cfg: dict[str, Any], *, force: bool) -> int:
    wt_resolved = wt_path.resolve()
    branch = ""
    for path, wt_branch in _list_worktrees(main_root):
        if path == wt_resolved:
            branch = wt_branch
            break
    if not branch and wt_resolved.is_dir():
        branch = _git("branch", "--show-current", cwd=wt_resolved, check=False).stdout.strip()

    if not force:
        if not branch:
            print(f"Refusing to clean {wt_resolved}: detached HEAD (use --force to override).", file=sys.stderr)
            return 1
        res = _gh("pr", "list", "--head", branch, "--state", "merged", "--json", "number", cwd=main_root)
        merged_prs = json.loads(res.stdout) if res.returncode == 0 and res.stdout.strip() else []
        if not merged_prs:
            print(
                f"Refusing to clean {wt_resolved}: no merged PR for branch {branch} (use --force to override).",
                file=sys.stderr,
            )
            return 1

    term_file = wt_resolved / ".dev" / "terminal"
    if term_file.is_file():
        handle = term_file.read_text(encoding="utf-8").strip()
        if handle:
            _orca("terminal", "close", "--terminal", handle, "--json", cfg=cfg, cwd=main_root, check=False)

    _git("worktree", "remove", "--force", str(wt_resolved), cwd=main_root)
    if branch and branch != "main":
        _git("branch", "-D", branch, cwd=main_root)
    print(f"Cleaned {wt_resolved.name} ({branch or 'detached'})")
    return 0


def cmd_clean(args: argparse.Namespace) -> int:
    current_root, main_root, _ = _repo_roots()
    cfg = _load_config(current_root, main_root)
    return _clean_worktree(Path(args.worktree), main_root, cfg, force=bool(args.force))


# ---------------------------------------------------------------------------
# pr
# ---------------------------------------------------------------------------


def _parse_report_sections(text: str) -> dict[str, str]:
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in text.splitlines():
        m = re.match(r"^#{1,3}\s+(.+?)\s*$", line)
        if m:
            current = m.group(1).strip().lower()
            sections.setdefault(current, [])
        elif current is not None:
            sections[current].append(line)
    return {k: "\n".join(v).strip() for k, v in sections.items()}


def _build_pr_body(report_text: str, branch: str, trailers: list[str]) -> str:
    sections = _parse_report_sections(report_text)
    what = next(
        (sections[k] for k in ("what and why", "what & why", "summary") if sections.get(k)),
        "",
    )
    if not what:
        what = report_text.strip()

    issue_match = re.match(r"^[a-z]+/(\d+)(?:-|$)", branch)
    if issue_match:
        closes_line = f"Closes #{issue_match.group(1)}"
        if closes_line.lower() not in what.lower():
            what = f"{what}\n\n{closes_line}" if what else closes_line

    evidence = next(
        (
            sections[k]
            for k in ("evidence per criterion", "how it was verified", "evidence", "verification")
            if sections.get(k)
        ),
        "",
    )

    parts = [f"## What and why\n\n{what}"]
    if evidence:
        parts.append(f"## How it was verified\n\n{evidence}")
    if trailers:
        disclosure = "\n".join(f"- {line}" for line in trailers)
        parts.append(f"## AI disclosure\n\n{disclosure}")
    return "\n\n".join(parts) + "\n"


def _existing_pr_number(branch: str, cwd: Path) -> str | None:
    if not branch:
        return None
    res = _gh("pr", "list", "--head", branch, "--state", "open", "--json", "number", cwd=cwd)
    if res.returncode != 0 or not res.stdout.strip():
        return None
    items = json.loads(res.stdout)
    if isinstance(items, list) and items and isinstance(items[0], dict):
        num = items[0].get("number")
        if num is not None:
            return str(int(num))
    return None


def cmd_pr(args: argparse.Namespace) -> int:
    current_root, main_root, _ = _repo_roots()
    cfg = _load_config(current_root, main_root)
    wt_path = Path(args.worktree).resolve()

    pr_checks = wt_path / ".github" / "scripts" / "pr_checks.py"
    if not pr_checks.is_file():
        pr_checks = main_root / ".github" / "scripts" / "pr_checks.py"
    if not pr_checks.is_file():
        print(f"Missing {pr_checks}", file=sys.stderr)
        return 1

    check_res = _run([sys.executable, str(pr_checks), "title", args.title], cwd=wt_path)
    if check_res.returncode != 0:
        msg = (check_res.stdout + check_res.stderr).strip()
        print(msg or "Invalid pull request title", file=sys.stderr)
        return 1

    trailers: list[str] = []
    if args.assisted_by:
        trailers.append(f"Assisted-by: {args.assisted_by}")
    for line in cfg.get("git", {}).get("trailers", []):
        trailers.append(str(line))

    branch = _git("branch", "--show-current", cwd=wt_path).stdout.strip()
    body_path: Path | None = None
    generated_body: str | None = None
    if args.body:
        body_path = Path(args.body).resolve()
        if not body_path.is_file():
            print(f"Body file not found: {body_path}", file=sys.stderr)
            return 1
    else:
        report_path = wt_path / ".dev" / "report.md"
        if not report_path.is_file():
            print(f"Neither --body nor {report_path} exists", file=sys.stderr)
            return 1
        generated_body = _build_pr_body(report_path.read_text(encoding="utf-8"), branch, trailers)

    _git("add", "-A", cwd=wt_path)
    if _git("status", "--porcelain", cwd=wt_path).stdout.strip():
        commit_args = ["commit", "-q", "-m", args.title]
        if trailers:
            commit_args.extend(["-m", "\n".join(trailers)])
        commit_res = _git(*commit_args, cwd=wt_path, check=False)
        if commit_res.returncode != 0:
            print(commit_res.stderr or commit_res.stdout or "git commit failed", file=sys.stderr)
            return 1

    push_res = _git("push", "-q", "-u", "origin", "HEAD", cwd=wt_path, check=False)
    if push_res.returncode != 0:
        print(push_res.stderr or push_res.stdout or "git push failed", file=sys.stderr)
        return 1

    existing_num = _existing_pr_number(branch, wt_path)
    if existing_num is not None:
        print(existing_num)
        return 0

    if generated_body is not None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_body = Path(tmpdir) / "pr_body.md"
            tmp_body.write_text(generated_body, encoding="utf-8")
            pr_res = _gh(
                "pr", "create",
                "--base", "main",
                "--title", args.title,
                "--body-file", str(tmp_body),
                cwd=wt_path,
            )
    else:
        pr_res = _gh(
            "pr", "create",
            "--base", "main",
            "--title", args.title,
            "--body-file", str(body_path),
            cwd=wt_path,
        )
    if pr_res.returncode != 0:
        print(pr_res.stderr or pr_res.stdout or "gh pr create failed", file=sys.stderr)
        return 1

    match = re.search(r"pull/(\d+)", pr_res.stdout)
    if not match:
        detail = pr_res.stdout.strip() or "(empty)"
        print(f"Could not parse PR number from gh output: {detail}", file=sys.stderr)
        return 1
    print(match.group(1))
    return 0


# ---------------------------------------------------------------------------
# queue
# ---------------------------------------------------------------------------


def _parse_queue_item(item: str, main_root: Path, cfg: dict[str, Any]) -> tuple[str, Path | None]:
    if ":" in item:
        pr_str, wt_raw = item.split(":", 1)
        pr_num = pr_str.lstrip("#")
        cand = Path(wt_raw)
        if cand.exists():
            return pr_num, cand.resolve()
        alt = _worktrees_dir(main_root, cfg) / wt_raw
        return pr_num, alt.resolve() if alt.exists() else cand.resolve()

    pr_num = item.lstrip("#")
    res = _gh("pr", "view", pr_num, "--json", "headRefName", cwd=main_root)
    if res.returncode == 0 and res.stdout.strip():
        branch = json.loads(res.stdout).get("headRefName", "")
        for path, wt_branch in _list_worktrees(main_root):
            if wt_branch == branch:
                return pr_num, path
    return pr_num, None


def _required_checks(repo_name: str, main_root: Path, cfg: dict[str, Any]) -> list[str]:
    # 1. Repository rulesets API
    res = _gh("api", f"repos/{repo_name}/rules/branches/main", cwd=main_root)
    if res.returncode == 0 and res.stdout.strip():
        rules = json.loads(res.stdout)
        if isinstance(rules, list):
            names: list[str] = []
            for rule in rules:
                if isinstance(rule, dict) and rule.get("type") == "required_status_checks":
                    for item in rule.get("parameters", {}).get("required_status_checks", []):
                        ctx = item.get("context") if isinstance(item, dict) else None
                        if isinstance(ctx, str) and ctx not in names:
                            names.append(ctx)
            if names:
                return names

    # 2. Classic branch protection API
    res2 = _gh("api", f"repos/{repo_name}/branches/main/protection/required_status_checks", cwd=main_root)
    if res2.returncode == 0 and res2.stdout.strip():
        data = json.loads(res2.stdout)
        if isinstance(data, dict):
            names = []
            for entry in data.get("checks", []):
                ctx = entry.get("context") if isinstance(entry, dict) else None
                if isinstance(ctx, str) and ctx not in names:
                    names.append(ctx)
            for ctx in data.get("contexts", []):
                if isinstance(ctx, str) and ctx not in names:
                    names.append(ctx)
            if names:
                return names

    # 3. Fallback from .dev.local.toml [queue] required
    configured = cfg.get("queue", {}).get("required", [])
    return [str(x) for x in configured] if isinstance(configured, list) else []


def _linux_conclusion(jobs: list[dict[str, Any]]) -> str:
    linux_jobs = [
        job for job in jobs
        if job.get("name") == "build" or "ubuntu" in str(job.get("name", "")).lower()
    ]
    conclusions = [str(job.get("conclusion") or "") for job in linux_jobs]
    if any(conclusion in ("failure", "cancelled", "timed_out") for conclusion in conclusions):
        return "failure"
    if linux_jobs and all(conclusion == "success" for conclusion in conclusions):
        return "success"
    return "pending"


def _report_main_linux(repo_name: str, main_root: Path) -> None:
    """One look at main's Linux CI. Printed, never a reason to stop the queue."""
    sha_res = _gh("api", f"repos/{repo_name}/commits/main", cwd=main_root)
    sha = ""
    if sha_res.returncode == 0 and sha_res.stdout.strip():
        sha = str(json.loads(sha_res.stdout).get("sha", ""))
    if not sha:
        print("main Linux: pending")
        return
    run_res = _gh(
        "run", "list", "--branch", "main", "--workflow", "ci.yml",
        "--commit", sha, "--json", "databaseId",
        cwd=main_root,
    )
    runs = json.loads(run_res.stdout) if run_res.returncode == 0 and run_res.stdout.strip() else []
    conclusion = "pending"
    if runs:
        view_res = _gh("run", "view", str(runs[0]["databaseId"]), "--json", "jobs", cwd=main_root)
        if view_res.returncode == 0 and view_res.stdout.strip():
            conclusion = _linux_conclusion(json.loads(view_res.stdout).get("jobs", []))
    print(f"main {sha[:7]} Linux: {conclusion}")


def _pr_check_snapshot(pr_num: str, required: list[str], main_root: Path) -> tuple[str, str]:
    """One look: ('pass'|'fail'|'pending', detail)."""
    res = _gh("pr", "checks", pr_num, "--json", "name,bucket", cwd=main_root)
    if not res.stdout.strip():
        return "pending", ""
    checks = json.loads(res.stdout)
    by_name = {str(check.get("name", "")): str(check.get("bucket", "")) for check in checks}
    targets = required if required else list(by_name.keys())
    if not targets:
        return "pending", ""
    failed = [name for name in targets if by_name.get(name) in ("fail", "cancel")]
    if failed:
        return "fail", ", ".join(failed)
    if all(by_name.get(name) in ("pass", "skipping") for name in targets):
        return "pass", ""
    return "pending", ""


def _diff_names(wt: Path, left: str, right: str) -> set[str]:
    res = _git("diff", "--name-only", left, right, cwd=wt, check=False)
    if res.returncode != 0:
        return set()
    return {line.strip() for line in res.stdout.splitlines() if line.strip()}


def _sync_with_main(pr_num: str, wt: Path, main_root: Path) -> tuple[str, str]:
    """Catch up with origin/main only when GitHub reports a conflict or the same file changed.

    Returns ('current'|'updated'|'fail', detail). 'updated' means the branch was pushed, so its
    checks start again and this round must not merge it.
    """
    view = _gh("pr", "view", pr_num, "--json", "mergeable,mergeStateStatus", cwd=main_root)
    github_conflict = False
    if view.returncode == 0 and view.stdout.strip():
        data = json.loads(view.stdout)
        mergeable = str(data.get("mergeable") or "").upper()
        status = str(data.get("mergeStateStatus") or "").upper()
        github_conflict = mergeable == "CONFLICTING" or status == "DIRTY"
    fetch = _git("fetch", "-q", "origin", cwd=wt, check=False)
    if fetch.returncode != 0:
        return "fail", "git fetch failed"
    ancestor = _git("merge-base", "--is-ancestor", "origin/main", "HEAD", cwd=wt, check=False)
    if ancestor.returncode == 0:
        return "current", ""
    base = _git("merge-base", "HEAD", "origin/main", cwd=wt, check=False)
    overlap: set[str] = set()
    if base.returncode == 0 and base.stdout.strip():
        point = base.stdout.strip()
        overlap = _diff_names(wt, point, "HEAD") & _diff_names(wt, point, "origin/main")
    if not github_conflict and not overlap:
        return "current", ""
    merge_res = _git("merge", "--no-edit", "origin/main", cwd=wt, check=False)
    if merge_res.returncode != 0:
        conflicts = [
            line.strip()
            for line in _git("diff", "--name-only", "--diff-filter=U", cwd=wt, check=False).stdout.splitlines()
            if line.strip()
        ]
        _git("merge", "--abort", cwd=wt, check=False)
        detail = ", ".join(conflicts) if conflicts else (merge_res.stderr.strip() or "merge conflict")
        return "fail", f"conflict in {detail}"
    push_res = _git("push", "-q", cwd=wt, check=False)
    if push_res.returncode != 0:
        return "fail", "git push failed"
    return "updated", ""


_CI_FAILURE_CONCLUSIONS = ("failure", "timed_out", "startup_failure", "action_required")


def _reduce_ci_states(states: list[str]) -> str:
    if not states:
        return "pending"
    for state in states:
        if state in _CI_FAILURE_CONCLUSIONS:
            return state
    if "cancelled" in states:
        return "cancelled"
    if "pending" in states:
        return "pending"
    if all(state == "skipped" for state in states):
        return "skipped"
    if all(state in ("success", "skipped", "neutral") for state in states):
        return "success"
    return states[0]


def _os_ci_summary(sha: str, main_root: Path) -> tuple[str, str]:
    run_res = _gh(
        "run", "list", "--branch", "main", "--workflow", "ci.yml",
        "--commit", sha, "--json", "databaseId",
        cwd=main_root,
    )
    if run_res.returncode != 0 or not run_res.stdout.strip():
        return "pending", "pending"
    runs = json.loads(run_res.stdout)
    if not runs:
        return "pending", "pending"
    view_res = _gh("run", "view", str(runs[0]["databaseId"]), "--json", "jobs", cwd=main_root)
    if view_res.returncode != 0 or not view_res.stdout.strip():
        return "pending", "pending"
    jobs = json.loads(view_res.stdout).get("jobs", [])
    macos_states: list[str] = []
    windows_states: list[str] = []
    for job in jobs:
        name = str(job.get("name", "")).lower()
        conclusion = job.get("conclusion")
        state = str(conclusion).lower() if conclusion else "pending"
        if "macos" in name:
            macos_states.append(state)
        elif "windows" in name:
            windows_states.append(state)
    return _reduce_ci_states(macos_states), _reduce_ci_states(windows_states)


class _QueueItem:
    def __init__(self, pr: str, wt: Path | None) -> None:
        self.pr = pr
        self.wt = wt
        self.state = "pending"
        self.sha = ""
        self.clean_failed = False


def _queue_dir(main_root: Path) -> Path:
    return main_root / ".dev" / "queue"


def _process_alive(pid: int) -> bool:
    if pid <= 0:
        return False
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


def _queue_status_rows(main_root: Path) -> list[tuple[str, str, str]]:
    queue_dir = _queue_dir(main_root)
    if not queue_dir.is_dir():
        return []
    rows: list[tuple[str, str, str]] = []
    for meta_path in sorted(queue_dir.glob("*.json")):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        log_name = str(meta.get("log") or meta_path.with_suffix(".log").name)
        pid = int(meta.get("pid") or 0)
        state = "running" if _process_alive(pid) else "finished"
        last = ""
        log_path = queue_dir / log_name
        if log_path.is_file():
            text = log_path.read_text(encoding="utf-8", errors="replace")
            lines = [line for line in text.splitlines() if line.strip()]
            last = lines[-1] if lines else ""
        rows.append((log_name, state, last or "(no output yet)"))
    return rows


def _fail_item(item: _QueueItem, reason: str) -> None:
    item.state = "failed"
    print(f"STOP #{item.pr}: {reason}")


def _advance_queue_item(
    item: _QueueItem,
    *,
    required: list[str],
    main_root: Path,
    cfg: dict[str, Any],
    clean: bool,
) -> None:
    wt = item.wt
    if wt is None or not wt.is_dir():
        _fail_item(item, "worktree not found")
        return
    if _git("status", "--porcelain", cwd=wt).stdout.strip():
        _fail_item(item, "dirty worktree")
        return
    action, detail = _sync_with_main(item.pr, wt, main_root)
    if action == "fail":
        _fail_item(item, detail)
        return
    if action == "updated":
        return
    if _git("status", "--porcelain", cwd=wt).stdout.strip():
        _fail_item(item, "dirty worktree")
        return
    status, detail = _pr_check_snapshot(item.pr, required, main_root)
    if status == "fail":
        _fail_item(item, f"failed: {detail}")
        return
    if status != "pass":
        return
    head = _git("rev-parse", "HEAD", cwd=wt).stdout.strip()
    merge_pr = _gh("pr", "merge", item.pr, "--squash", "--match-head-commit", head, cwd=main_root)
    if merge_pr.returncode != 0:
        err = (merge_pr.stderr or merge_pr.stdout).strip()
        _fail_item(item, f"merge failed: {err}")
        return
    view = _gh("pr", "view", item.pr, "--json", "state,mergeCommit", cwd=main_root)
    if view.returncode != 0 or not view.stdout.strip():
        _fail_item(item, "could not verify merge")
        return
    data = json.loads(view.stdout)
    if data.get("state") != "MERGED":
        _fail_item(item, f"not merged (state={data.get('state')})")
        return
    item.sha = str((data.get("mergeCommit") or {}).get("oid") or head)
    item.state = "merged"
    print(f"MERGED {item.sha[:7]}")
    if clean and _clean_worktree(wt, main_root, cfg, force=False) != 0:
        item.clean_failed = True
        print(f"STOP #{item.pr}: clean failed")


def _run_queue(args: argparse.Namespace) -> int:
    current_root, main_root, _ = _repo_roots()
    cfg = _load_config(current_root, main_root)
    queue_cfg = cfg.get("queue", {})
    poll_seconds = float(queue_cfg.get("poll_seconds", 15))
    max_polls = int(queue_cfg.get("max_polls", 80))
    repo_name = _repo_name(main_root)
    required = _required_checks(repo_name, main_root, cfg)
    items = [
        _QueueItem(pr, wt)
        for pr, wt in (_parse_queue_item(raw, main_root, cfg) for raw in args.items)
    ]
    print(f"queue: {len(items)} pull requests")

    for attempt in range(max_polls):
        pending = [item for item in items if item.state == "pending"]
        if not pending:
            break
        for item in pending:
            _advance_queue_item(item, required=required, main_root=main_root, cfg=cfg, clean=bool(args.clean))
        if not any(item.state == "pending" for item in items):
            break
        if attempt + 1 < max_polls and poll_seconds > 0:
            time.sleep(poll_seconds)
    else:
        for item in items:
            if item.state == "pending":
                _fail_item(item, "checks timeout")

    for item in items:
        if item.state == "merged" and item.sha:
            macos, windows = _os_ci_summary(item.sha, main_root)
            print(f"CI #{item.pr} {item.sha[:7]}: macos={macos} windows={windows}")
    _report_main_linux(repo_name, main_root)
    merged = sum(1 for item in items if item.state == "merged")
    failed = sum(1 for item in items if item.state == "failed" or item.clean_failed)
    print(f"summary: merged={merged} failed={failed}")
    return 1 if failed else 0


def _detach_queue(args: argparse.Namespace) -> int:
    _, main_root, _ = _repo_roots()
    log_dir = _queue_dir(main_root)
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    log_path = log_dir / f"{stamp}-{os.getpid()}.log"
    argv = [sys.executable, "-u", str(Path(__file__).resolve()), "queue", *args.items]
    if args.clean:
        argv.append("--clean")
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    cwd = Path.cwd()
    log_f = log_path.open("w", encoding="utf-8")
    try:
        if os.name == "nt":
            flags = int(getattr(subprocess, "DETACHED_PROCESS", 0)) | int(
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
            proc = subprocess.Popen(
                argv, cwd=cwd, stdout=log_f, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, env=env, close_fds=True, creationflags=flags,
            )
        else:
            proc = subprocess.Popen(
                argv, cwd=cwd, stdout=log_f, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, env=env, close_fds=True, start_new_session=True,
            )
    finally:
        log_f.close()
    meta = {"pid": proc.pid, "log": log_path.name}
    log_path.with_suffix(".json").write_text(json.dumps(meta), encoding="utf-8")
    print(log_path)
    return 0


def cmd_queue(args: argparse.Namespace) -> int:
    if args.detach:
        return _detach_queue(args)
    return _run_queue(args)


# ---------------------------------------------------------------------------
# wait
# ---------------------------------------------------------------------------


def _wait_main_full(repo_name: str, main_root: Path, poll_seconds: float, max_polls: int) -> bool:
    sha_res = _gh("api", f"repos/{repo_name}/commits/main", cwd=main_root)
    if sha_res.returncode != 0 or not sha_res.stdout.strip():
        print("main: cannot read head commit")
        return False
    sha = str(json.loads(sha_res.stdout).get("sha", ""))
    for attempt in range(max_polls):
        run_res = _gh(
            "run", "list", "--branch", "main", "--workflow", "ci.yml",
            "--commit", sha, "--json", "databaseId",
            cwd=main_root,
        )
        if run_res.returncode == 0 and run_res.stdout.strip():
            runs = json.loads(run_res.stdout)
            if runs:
                run_id = str(runs[0]["databaseId"])
                view_res = _gh("run", "view", run_id, "--json", "conclusion,jobs", cwd=main_root)
                if view_res.returncode == 0 and view_res.stdout.strip():
                    data = json.loads(view_res.stdout)
                    jobs = data.get("jobs", [])
                    conclusion = data.get("conclusion")
                    all_done = bool(conclusion) or (bool(jobs) and all(j.get("conclusion") for j in jobs))
                    if all_done:
                        final = str(conclusion or ("success" if all(
                            j.get("conclusion") == "success" for j in jobs
                        ) else "failure"))
                        print(f"main {sha[:7]} run {run_id}: {final}")
                        for job in jobs:
                            if job.get("conclusion") not in ("success", "skipped"):
                                print(f"  {job.get('name', '?')}: {job.get('conclusion') or 'pending'}")
                        return final == "success"
        if attempt + 1 < max_polls and poll_seconds > 0:
            time.sleep(poll_seconds)
    print(f"main {sha[:7]}: timeout")
    return False


def _orca_terminal_done(wt_path: Path, cfg: dict[str, Any], main_root: Path) -> str | None:
    if str(cfg.get("worker", {}).get("opener", "terminal")) != "orca":
        return None
    term_file = wt_path / ".dev" / "terminal"
    handle = term_file.read_text(encoding="utf-8").strip() if term_file.is_file() else ""
    if not handle:
        return None
    res = _orca("terminal", "read", "--terminal", handle, "--json", cfg=cfg, cwd=main_root)
    if res.returncode != 0:
        return "terminal gone"
    try:
        payload = json.loads(res.stdout)
    except json.JSONDecodeError:
        return "terminal gone"
    if not isinstance(payload, dict) or payload.get("ok") is False:
        return "terminal gone"
    result = payload.get("result", {})
    if not isinstance(result, dict):
        return None
    term = result.get("terminal", {})
    for info in (result, term if isinstance(term, dict) else {}):
        if info.get("idle") is True:
            return "terminal idle"
        if info.get("alive") is False or info.get("running") is False or info.get("exited") is True:
            return "terminal gone"
        state = str(info.get("status") or info.get("state") or "").lower()
        if state == "idle":
            return "terminal idle"
        if state in ("closed", "exited", "dead", "gone", "stopped", "done"):
            return "terminal gone"
    return None


def _report_ready(wt_path: Path) -> bool:
    report_file = wt_path / ".dev" / "report.md"
    assign_file = wt_path / ".dev" / "assignment.md"
    return report_file.is_file() and (
        not assign_file.is_file() or report_file.stat().st_mtime_ns > assign_file.stat().st_mtime_ns
    )


def _wait_worktree(wt_path: Path, timeout: float | None, cfg: dict[str, Any], main_root: Path) -> int:
    if not wt_path.is_dir():
        print(f"Worktree not found: {wt_path}", file=sys.stderr)
        return 1
    worker_cfg = cfg.get("worker", {})
    queue_cfg = cfg.get("queue", {})
    poll_seconds = float(worker_cfg.get("poll_seconds", queue_cfg.get("poll_seconds", 2)))
    deadline = time.monotonic() + timeout if timeout is not None else None
    report_file = wt_path / ".dev" / "report.md"

    while True:
        report_done = _report_ready(wt_path)
        term_reason = None if report_done else _orca_terminal_done(wt_path, cfg, main_root)
        if report_done or term_reason:
            reason = "report.md" if report_done else term_reason
            print(f"done ({reason}): {wt_path.name}")
            if report_file.is_file():
                print("--- .dev/report.md ---")
                for line in report_file.read_text(encoding="utf-8").splitlines()[:10]:
                    print(line)
            status_res = _git("status", "--short", cwd=wt_path, check=False)
            print("--- git status --short ---")
            print(status_res.stdout.rstrip() or "(clean)")
            return 0
        if deadline is not None and time.monotonic() >= deadline:
            print(f"timeout waiting for {wt_path.name}", file=sys.stderr)
            return 1
        step = poll_seconds if poll_seconds > 0 else 0.01
        if deadline is not None:
            step = min(step, max(0.0, deadline - time.monotonic()))
        if step > 0:
            time.sleep(step)


def cmd_wait(args: argparse.Namespace) -> int:
    if not args.main and len(args.prs) == 1 and (
        not args.prs[0].lstrip("#").isdigit() or (Path(args.prs[0]) / ".dev").is_dir()
    ):
        current_root, main_root, _ = _repo_roots()
        cfg = _load_config(current_root, main_root)
        return _wait_worktree(Path(args.prs[0]).resolve(), args.timeout, cfg, main_root)

    prs = [p.lstrip("#") for p in args.prs]
    if not args.main and not prs:
        print("Specify at least one PR number, a worktree, or --main.", file=sys.stderr)
        return 2

    current_root, main_root, _ = _repo_roots()
    cfg = _load_config(current_root, main_root)
    queue_cfg = cfg.get("queue", {})
    poll_seconds = float(queue_cfg.get("poll_seconds", 15))
    max_polls = int(queue_cfg.get("max_polls", 80))

    all_ok = True
    if args.main:
        repo_name = _repo_name(main_root)
        if not _wait_main_full(repo_name, main_root, poll_seconds, max_polls):
            all_ok = False

    if prs:
        latest: dict[str, list[dict[str, Any]]] = {p: [] for p in prs}
        for attempt in range(max_polls):
            any_pending = False
            for pr_num in prs:
                res = _gh("pr", "checks", pr_num, "--json", "name,bucket", cwd=main_root)
                checks = json.loads(res.stdout) if res.stdout.strip() else []
                latest[pr_num] = checks
                if not checks or any(c.get("bucket") == "pending" for c in checks):
                    any_pending = True
            if not any_pending:
                break
            if attempt + 1 < max_polls and poll_seconds > 0:
                time.sleep(poll_seconds)

        for pr_num in prs:
            checks = latest[pr_num]
            counts: dict[str, int] = {}
            for c in checks:
                b = str(c.get("bucket", "unknown"))
                counts[b] = counts.get(b, 0) + 1
            summary = " ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "no checks"
            view_res = _gh("pr", "view", pr_num, "--json", "mergeable", cwd=main_root)
            mergeable = ""
            if view_res.returncode == 0 and view_res.stdout.strip():
                mergeable = f" {json.loads(view_res.stdout).get('mergeable', '')}"
            print(f"#{pr_num} {summary}{mergeable}")
            for c in checks:
                bucket = str(c.get("bucket", ""))
                if bucket not in ("pass", "skipping"):
                    print(f"  {bucket}: {c.get('name', '?')}")
            if not checks or any(c.get("bucket") in ("fail", "cancel", "pending") for c in checks):
                all_ok = False

    return 0 if all_ok else 1


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------


def _summarize_rollup(rollup: list[dict[str, Any]]) -> str:
    if not rollup:
        return "no checks"
    counts = {"pass": 0, "fail": 0, "pending": 0}
    for item in rollup:
        concl = str(item.get("conclusion") or item.get("state") or "").upper()
        if concl in ("SUCCESS", "SKIPPED", "NEUTRAL"):
            counts["pass"] += 1
        elif concl in ("FAILURE", "CANCELLED", "TIMED_OUT", "ERROR"):
            counts["fail"] += 1
        else:
            counts["pending"] += 1
    parts = [f"{k}={v}" for k, v in counts.items() if v]
    return ", ".join(parts)


def cmd_status(_args: argparse.Namespace) -> int:
    _, main_root, _ = _repo_roots()

    print("Open PRs:")
    pr_res = _gh(
        "pr", "list", "--state", "open",
        "--json", "number,title,headRefName,statusCheckRollup",
        cwd=main_root,
    )
    if pr_res.returncode == 0 and pr_res.stdout.strip():
        prs = json.loads(pr_res.stdout)
        if not prs:
            print("  (none)")
        for pr in prs:
            summary = _summarize_rollup(pr.get("statusCheckRollup") or [])
            print(f"  #{pr['number']} [{pr.get('headRefName', '')}] {pr.get('title', '')} ({summary})")
    else:
        print("  (unavailable)")

    print("Worktrees:")
    worktrees = [wt for wt in _list_worktrees(main_root) if wt[0] != main_root]
    if not worktrees:
        print("  (none)")
    for path, branch in worktrees:
        note = "no PR"
        if branch:
            res = _gh("pr", "list", "--head", branch, "--state", "all", "--json", "number,state", cwd=main_root)
            if res.returncode == 0 and res.stdout.strip():
                found = json.loads(res.stdout)
                if found:
                    state = str(found[0].get("state", ""))
                    num = found[0].get("number")
                    if state == "MERGED":
                        note = f"PR #{num} merged (safe to remove)"
                    else:
                        note = f"PR #{num} {state.lower()}"
        print(f"  {path.name} ({branch or 'detached'}) - {note}")

    print("main CI:")
    run_res = _gh(
        "run", "list", "--branch", "main", "--workflow", "ci.yml",
        "--limit", "1", "--json", "databaseId,headSha",
        cwd=main_root,
    )
    if run_res.returncode == 0 and run_res.stdout.strip():
        runs = json.loads(run_res.stdout)
        if runs:
            run_id = str(runs[0]["databaseId"])
            sha = str(runs[0].get("headSha", ""))[:7]
            view_res = _gh("run", "view", run_id, "--json", "jobs", cwd=main_root)
            if view_res.returncode == 0 and view_res.stdout.strip():
                jobs = json.loads(view_res.stdout).get("jobs", [])
                print(f"  commit {sha}:")
                for job in jobs:
                    state = job.get("conclusion") or job.get("status") or "pending"
                    print(f"    {job.get('name', '?')}: {state}")
        else:
            print("  (no runs)")
    else:
        print("  (unavailable)")

    print("Queues:")
    rows = _queue_status_rows(main_root)
    if not rows:
        print("  (none)")
    for name, state, last in rows:
        print(f"  {name} {state}: {last}")
    return 0


def cmd_reports(args: argparse.Namespace) -> int:
    current_root, main_root, _ = _repo_roots()
    cfg = _load_config(current_root, main_root)
    worktrees = [wt for wt in _list_worktrees(main_root) if wt[0] != main_root]
    if not worktrees:
        print("(none)")
        return 0

    close_done = bool(getattr(args, "close_done", False))
    for path, branch in worktrees:
        agent_file = path / ".dev" / "agent"
        agent = agent_file.read_text(encoding="utf-8").strip() if agent_file.is_file() else "-"
        ready = _report_ready(path)
        is_ro = (path / ".dev" / "read-only").is_file()

        pr_info: dict[str, Any] | None = None
        if branch:
            res = _gh(
                "pr", "list", "--head", branch, "--state", "all",
                "--json", "number,state,statusCheckRollup",
                cwd=main_root,
            )
            if res.returncode == 0 and res.stdout.strip():
                found = json.loads(res.stdout)
                if found:
                    pr_info = found[0]

        if pr_info is not None:
            num = pr_info.get("number")
            pr_state = str(pr_info.get("state", "")).upper()
            if pr_state == "MERGED":
                status = f"PR #{num} merged"
            else:
                ci = _summarize_rollup(pr_info.get("statusCheckRollup") or [])
                status = f"PR #{num} {pr_state.lower()} ({ci})"
        elif ready:
            status = "report ready"
        else:
            done_reason = _orca_terminal_done(path, cfg, main_root)
            status = done_reason if done_reason else "running"

        closed_note = ""
        if close_done and ready and is_ro:
            term_file = path / ".dev" / "terminal"
            handle = term_file.read_text(encoding="utf-8").strip() if term_file.is_file() else ""
            if handle:
                close_res = _orca(
                    "terminal", "close", "--terminal", handle, "--json",
                    cfg=cfg, cwd=main_root, check=False,
                )
                if close_res.returncode == 0:
                    term_file.unlink(missing_ok=True)
                    closed_note = " [closed]"

        print(f"{path.name}\t{agent}\t{status}{closed_note}")
    return 0


# ---------------------------------------------------------------------------
# changelog
# ---------------------------------------------------------------------------


def cmd_changelog(args: argparse.Namespace) -> int:
    current_root, _, _ = _repo_roots()
    changes_dir = current_root / "changes"
    changelog_path = current_root / "CHANGELOG.md"

    fragments: list[tuple[Path, str]] = []
    if changes_dir.is_dir():
        for path in sorted(changes_dir.iterdir()):
            if not path.is_file():
                continue
            m = FRAGMENT_RE.match(path.name)
            if m:
                fragments.append((path, m.group(2).capitalize()))

    if not fragments:
        print("No changelog fragments found.")
        return 0

    if not changelog_path.is_file():
        print(f"Missing {changelog_path}", file=sys.stderr)
        return 1

    text = changelog_path.read_text(encoding="utf-8")
    marker = "## [Unreleased]"
    idx = text.find(marker)
    if idx == -1:
        print("CHANGELOG.md has no '## [Unreleased]' section.", file=sys.stderr)
        return 1

    after_marker = idx + len(marker)
    next_release = re.search(r"^## \[", text[after_marker:], flags=re.MULTILINE)
    if next_release:
        unreleased_body = text[after_marker : after_marker + next_release.start()]
        tail = text[after_marker + next_release.start() :]
    else:
        unreleased_body = text[after_marker:]
        tail = ""

    sections: dict[str, list[str]] = {sec: [] for sec in CHANGELOG_SECTIONS}
    current_sec: str | None = None
    for line in unreleased_body.splitlines():
        if line.startswith("### "):
            heading = line.removeprefix("### ").strip()
            current_sec = heading if heading in sections else None
        elif current_sec is not None and line.strip():
            sections[current_sec].append(line)

    for frag_path, kind in fragments:
        for line in frag_path.read_text(encoding="utf-8").splitlines():
            entry = line if line.startswith(("- ", "  ")) else f"- {line}"  # every entry is a bullet
            if line.strip() and entry not in sections[kind]:
                sections[kind].append(entry)

    rendered_parts = [marker, ""]
    for sec in CHANGELOG_SECTIONS:
        if sections[sec]:
            rendered_parts.append(f"### {sec}")
            rendered_parts.append("")
            rendered_parts.extend(sections[sec])
            rendered_parts.append("")
    rendered_unreleased = "\n".join(rendered_parts) + "\n"

    print(rendered_unreleased, end="")

    if args.write:
        new_text = text[:idx] + rendered_unreleased + tail
        changelog_path.write_text(new_text, encoding="utf-8")
        for frag_path, _ in fragments:
            frag_path.unlink()
    return 0


# ---------------------------------------------------------------------------
# link
# ---------------------------------------------------------------------------


def _remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def cmd_link(_args: argparse.Namespace) -> int:
    current_root, _, common_dir = _repo_roots()
    src_root = current_root / ".agents" / "skills"
    dst_root = current_root / ".claude" / "skills"

    if not src_root.is_dir():
        print("No .agents/skills directory found.")
        return 0

    skills = sorted(p for p in src_root.iterdir() if p.is_dir() and p.name.startswith("dev-"))
    if not skills:
        print("No dev-* skills found.")
        return 0

    dst_root.mkdir(parents=True, exist_ok=True)
    for skill in skills:
        dst = dst_root / skill.name
        if dst.exists() or dst.is_symlink():
            _remove_path(dst)
        rel_target = os.path.relpath(skill, dst.parent)
        try:
            os.symlink(rel_target, dst, target_is_directory=True)
            mode = "symlink"
        except OSError:
            shutil.copytree(skill, dst)
            mode = "copy"
        _ensure_git_exclude(common_dir, f".claude/skills/{skill.name}")
        print(f"{skill.name}: {mode} -> {dst}")
    return 0


# ---------------------------------------------------------------------------
# moved
# ---------------------------------------------------------------------------


def _attr_parts(node: ast.expr) -> list[str] | None:
    parts: list[str] = []
    cur: ast.expr = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        parts.reverse()
        return parts
    return None


class _MovedNormalizer(ast.NodeTransformer):
    def __init__(self, moved_modules: set[str], renames: dict[str, str]) -> None:
        self.moved_modules = moved_modules
        self.renames = renames

    def visit_Attribute(self, node: ast.Attribute) -> ast.AST:
        parts = _attr_parts(node.value)
        if parts and parts[-1] in self.moved_modules:
            new_id = self.renames.get(node.attr, node.attr)
            return ast.Name(id=new_id, ctx=node.ctx)
        self.generic_visit(node)
        node.attr = self.renames.get(node.attr, node.attr)
        return node

    def visit_Name(self, node: ast.Name) -> ast.AST:
        node.id = self.renames.get(node.id, node.id)
        return node

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST:
        self.generic_visit(node)
        node.name = self.renames.get(node.name, node.name)
        return node

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AST:
        self.generic_visit(node)
        node.name = self.renames.get(node.name, node.name)
        return node

    def visit_ClassDef(self, node: ast.ClassDef) -> ast.AST:
        self.generic_visit(node)
        node.name = self.renames.get(node.name, node.name)
        return node

    def visit_arg(self, node: ast.arg) -> ast.AST:
        self.generic_visit(node)
        node.arg = self.renames.get(node.arg, node.arg)
        return node

    def visit_keyword(self, node: ast.keyword) -> ast.AST:
        self.generic_visit(node)
        if node.arg is not None:
            node.arg = self.renames.get(node.arg, node.arg)
        return node


def _extract_top_level(
    source: str,
    moved_modules: set[str],
    renames: dict[str, str],
) -> dict[str, str]:
    tree = ast.parse(source)
    normalizer = _MovedNormalizer(moved_modules, renames)
    items: dict[str, str] = {}
    for stmt in tree.body:
        name: str | None = None
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            name = renames.get(stmt.name, stmt.name)
        elif isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            name = renames.get(stmt.targets[0].id, stmt.targets[0].id)
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            name = renames.get(stmt.target.id, stmt.target.id)
        if name is None:
            continue
        transformed = normalizer.visit(stmt)
        items[name] = ast.dump(transformed)
    return items


def cmd_moved(args: argparse.Namespace) -> int:
    current_root, _, _ = _repo_roots()
    from_paths = [p.strip() for p in args.from_files.split(",") if p.strip()]
    to_paths = [p.strip() for p in args.to_files.split(",") if p.strip()]
    renames: dict[str, str] = {}
    if args.rename:
        for pair in args.rename.split(","):
            pair = pair.strip()
            if not pair:
                continue
            if ":" not in pair:
                print(f"Invalid --rename entry (expected old:new): {pair}", file=sys.stderr)
                return 2
            old_name, new_name = pair.split(":", 1)
            renames[old_name.strip()] = new_name.strip()

    moved_modules: set[str] = set()
    for raw in (*from_paths, *to_paths):
        p = Path(raw)
        mod = p.parent.name if p.stem == "__init__" else p.stem
        if mod:
            moved_modules.add(mod)

    old_items: dict[str, str] = {}
    for rel in from_paths:
        norm = Path(rel).as_posix()
        res = _git("show", f"{args.base}:{norm}", cwd=current_root, check=False)
        if res.returncode != 0:
            print(f"Cannot read {norm} at {args.base}: {res.stderr.strip()}", file=sys.stderr)
            return 2
        old_items.update(_extract_top_level(res.stdout, moved_modules, renames))

    new_items: dict[str, str] = {}
    for rel in to_paths:
        target = current_root / rel
        if not target.is_file():
            print(f"File not found: {target}", file=sys.stderr)
            return 2
        new_items.update(_extract_top_level(target.read_text(encoding="utf-8"), moved_modules, {}))

    changed = [name for name, dump in old_items.items() if name in new_items and new_items[name] != dump]
    missing = [name for name in old_items if name not in new_items]
    added = [name for name in new_items if name not in old_items]

    for name in changed:
        print(f"changed {name}")
    for name in missing:
        print(f"missing {name}")
    for name in added:
        print(f"new {name}")
    if not changed and not missing:
        print("same")

    return 1 if (changed or missing) else 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


# Which test files cover a changed file that has no test of its own name.
CHECK_ALWAYS = ("tests/test_structure.py",)
CHECK_BY_PREFIX = (
    ("src/swfactory/templates/skills/", ("tests/test_skills.py", "tests/test_templates.py")),
    ("src/swfactory/templates/roles/", ("tests/test_skills.py", "tests/test_templates.py")),
    ("src/swfactory/templates/board/", ("tests/test_board_page.py", "tests/test_board_i18n.py")),
    ("src/swfactory/cli/", ("tests/test_cli.py", "tests/test_interface_golden.py")),
    ("scripts/dev", ("tests/test_dev_script.py", "tests/test_dev_script_kit.py")),
    (".agents/skills/", ("tests/test_dev_skills.py",)),
)
CHECK_ENV = {"SWFACTORY_ORCA": "/nonexistent/orca"}


def _changed_files(wt_path: Path) -> list[str]:
    """Files the worktree changes against origin/main: committed, staged, unstaged and untracked."""
    committed = _git("diff", "--name-only", "origin/main...HEAD", cwd=wt_path, check=False).stdout.split()
    status = _git("status", "--porcelain", "--untracked-files=all", cwd=wt_path, check=False).stdout
    local = [line[3:].split(" -> ")[-1] for line in status.splitlines() if len(line) > 3]
    return sorted(set(committed) | set(local))


CHECK_AREA_LIMIT = 6  # an area prefix (`init` of `init_detect`) adds its tests only when it names this few files
CHECK_IMPORT_LIMIT = 12  # a module imported by more test files than this is left to the unit tier


def _imported_modules(test_file: Path) -> set[str]:
    """The modules a test file imports (`import a.b`, `from a import b` gives both `a` and `a.b`)."""
    try:
        tree = ast.parse(test_file.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        return set()
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
    return found


def _module_tests(tests_dir: Path, path: Path, notes: list[str]) -> set[str]:
    """Test files for a changed module `src/swfactory/<pkg>/<stem>.py`: named after it (`test_<stem>*.py`),
    named after its area (`test_<first word>*.py`, if few), or importing it (if few; else a note in `notes`)."""
    stem = path.stem
    found = {p.name for p in (*tests_dir.glob(f"test_{stem}.py"), *tests_dir.glob(f"test_{stem}_*.py"))}
    area = sorted(p.name for p in tests_dir.glob(f"test_{stem.split('_')[0]}*.py"))
    if len(area) <= CHECK_AREA_LIMIT:
        found.update(area)
    module = ".".join(path.with_suffix("").parts[1:])  # swfactory.app.init.detect
    importing = sorted(p.name for p in tests_dir.glob("test_*.py") if module in _imported_modules(p))
    if len(importing) <= CHECK_IMPORT_LIMIT:
        found.update(importing)
    else:
        notes.append(f"{path.name} is imported by {len(importing)} test files: left to the unit tier and CI")
    return {f"tests/{name}" for name in found}


def _tests_for(wt_path: Path, changed: list[str], notes: list[str]) -> list[str]:
    """The test files to run for `changed`: changed tests, the tests of changed modules (`_module_tests`),
    and the fixed groups of CHECK_BY_PREFIX; only those that exist."""
    wanted: set[str] = set(CHECK_ALWAYS)
    tests_dir = wt_path / "tests"
    for rel in changed:
        path = Path(rel)
        if rel.startswith("tests/test_") and rel.endswith(".py"):
            wanted.add(rel)
        elif rel.startswith("src/swfactory/") and path.suffix == ".py" and path.stem != "__init__":
            wanted.update(_module_tests(tests_dir, path, notes))
        for prefix, tests in CHECK_BY_PREFIX:
            if rel.startswith(prefix):
                wanted.update(tests)
    return sorted(t for t in wanted if (wt_path / t).is_file())


def cmd_check(args: argparse.Namespace) -> int:
    """Run what a reviewer runs on a worker's change: ruff, mypy, template marks, the touched tests and
    the unit tier; print one line per step and fail if any fails."""
    wt_path = Path(args.worktree).resolve()
    changed = _changed_files(wt_path)
    notes: list[str] = []
    tests = _tests_for(wt_path, changed, notes)
    pytest = ["run", "pytest", "-q", "-o", "addopts=", "-n", "3"]
    steps: list[tuple[str, list[str]]] = [
        ("ruff", ["run", "ruff", "check", "."]),
        ("mypy", ["run", "mypy", "src"]),
        ("marks", ["run", "python", ".github/scripts/pr_checks.py", "marks", "origin/main"]),
        (f"tests ({len(tests)} files)", [*pytest, *tests]),
    ]
    if not args.no_unit:
        steps.append(("unit tier", [*pytest, "-m", "unit"]))
    print(f"{len(changed)} changed files; tests: {' '.join(t.removeprefix('tests/') for t in tests)}")
    for note in notes:
        print(f"note: {note}")
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"} | CHECK_ENV  # the worktree's own .venv
    failed = 0
    for name, uv_args in steps:
        started = time.monotonic()
        done = subprocess.run([*_tool_cmd("uv", "DEV_UV"), *uv_args], cwd=wt_path, env=env,
                              capture_output=True, text=True, check=False)
        lines = [line for line in (done.stdout + done.stderr).splitlines() if line.strip()]
        summary = [line for line in done.stdout.splitlines() if line.strip()] or lines
        last = summary[-1] if summary else ""
        mark = "ok  " if done.returncode == 0 else "FAIL"
        print(f"{mark} {name}: {last[:150]} ({time.monotonic() - started:.0f} s)")
        if done.returncode != 0:
            failed += 1
            print("\n".join(f"     {line}" for line in lines[-20:]), file=sys.stderr)
    return 1 if failed else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dev.py", description="Maintainer helper for swfactory.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_assign = sub.add_parser("assign", help="Create a worktree and write .dev/assignment.md")
    p_assign.add_argument("first", metavar="issue_or_slug", help="Issue number (or '-' for none), or slug")
    p_assign.add_argument("second", nargs="?", metavar="slug", help="Short kebab-case slug when issue is given")
    p_assign.add_argument("--issue", help="Issue number")
    p_assign.add_argument("--type", choices=BRANCH_TYPES, default="feat", help="Branch type (default: feat)")
    p_assign.add_argument("--brief", help="Path to a markdown brief appended to the shared rules")
    p_assign.set_defaults(func=cmd_assign)

    p_launch = sub.add_parser("launch", help="Start a worker on .dev/assignment.md")
    p_launch.add_argument("worktree", help="Path to the worker worktree")
    p_launch.add_argument("--agent", choices=AGENTS, help="Worker agent")
    p_launch.add_argument("--model", help="Model name/id")
    p_launch.add_argument("--effort", help="Reasoning effort (low, medium, high...); not for Antigravity")
    p_launch.add_argument("--read-only", action="store_true",
                          help="Use read-only permissions (Codex, Antigravity, Grok)")
    p_launch.add_argument("--brief", help="Path to a markdown brief to copy over .dev/assignment.md")
    p_launch.add_argument("--no-wait", action="store_true", help="Skip the memory and load guard before launching")
    p_launch.set_defaults(func=cmd_launch)

    p_start = sub.add_parser("start", help="Assign a worktree, wait for resources, and launch a worker")
    p_start.add_argument("first", metavar="issue_or_slug", help="Issue number (or '-' for none), or slug")
    p_start.add_argument("second", nargs="?", metavar="slug", help="Short kebab-case slug when issue is given")
    p_start.add_argument("--issue", help="Issue number")
    p_start.add_argument("--type", choices=BRANCH_TYPES, default="feat", help="Branch type (default: feat)")
    p_start.add_argument("--brief", required=True, help="Path to a markdown brief appended to the shared rules")
    p_start.add_argument("--agent", choices=AGENTS, help="Worker agent")
    p_start.add_argument("--model", help="Model name/id")
    p_start.add_argument("--effort", help="Reasoning effort (low, medium, high...); not for Antigravity")
    p_start.add_argument("--read-only", action="store_true",
                         help="Use read-only permissions (Codex, Antigravity, Grok)")
    p_start.add_argument("--no-wait", action="store_true", help="Skip the memory and load guard before launching")
    p_start.set_defaults(func=cmd_start)

    p_review = sub.add_parser("review", help="Launch a read-only second-provider reviewer on a worktree")
    p_review.add_argument("worktree", help="Path to the worker worktree")
    p_review.add_argument("--agent", choices=AGENTS, required=True, help="Reviewer agent provider")
    p_review.add_argument("--model", help="Model name/id")
    p_review.add_argument("--effort", help="Reasoning effort (low, medium, high...); not for Antigravity")
    p_review.add_argument("--same", action="store_true", help="Allow reviewing with the same provider as the builder")
    p_review.set_defaults(func=cmd_review)

    p_read = sub.add_parser("read", help="Read the last N non-empty lines from a worker's Orca terminal")
    p_read.add_argument("worktree", help="Path to the worker worktree")
    p_read.add_argument("--lines", type=int, default=30, help="Number of non-empty lines to show (default: 30)")
    p_read.set_defaults(func=cmd_read)

    p_rebase = sub.add_parser("rebase", help="Rebase a worker's uncommitted work onto origin/main")
    p_rebase.add_argument("worktree", help="Path to the worker worktree")
    p_rebase.set_defaults(func=cmd_rebase)

    p_clean = sub.add_parser("clean", help="Close terminal, remove worktree, and delete branch")
    p_clean.add_argument("worktree", help="Path to the worker worktree")
    p_clean.add_argument("--force", action="store_true", help="Remove even if PR is not merged")
    p_clean.set_defaults(func=cmd_clean)

    p_pr = sub.add_parser("pr", help="Check title, commit with trailers, push, and open a PR")
    p_pr.add_argument("worktree", help="Path to the worker worktree")
    p_pr.add_argument("--title", required=True, help="Pull request title (Conventional Commits)")
    p_pr.add_argument("--body", help="Path to the PR body markdown file (defaults to .dev/report.md)")
    p_pr.add_argument("--assisted-by", help='Assisted-by trailer value, e.g. "Tool (model)"')
    p_pr.set_defaults(func=cmd_pr)

    p_queue = sub.add_parser("queue", help="Land PRs as soon as their required checks are green")
    p_queue.add_argument("items", nargs="+", help="PR numbers or <pr>:<worktree> pairs")
    p_queue.add_argument("--clean", action="store_true", help="Clean each worktree after its PR merges")
    p_queue.add_argument(
        "--detach", action="store_true",
        help="Run in a new session, log under .dev/queue/, and return",
    )
    p_queue.set_defaults(func=cmd_queue)

    p_wait = sub.add_parser("wait", help="Wait for PR checks, main CI, or a worker worktree, then print results")
    p_wait.add_argument("prs", nargs="*", help="PR numbers or a worktree path to wait for")
    p_wait.add_argument("--main", action="store_true", help="Also wait for main's full CI run")
    p_wait.add_argument("--timeout", type=float, default=None, help="Timeout in seconds when waiting for a worktree")
    p_wait.set_defaults(func=cmd_wait)

    p_status = sub.add_parser("status", help="Show open PRs, worktrees, and main CI")
    p_status.set_defaults(func=cmd_status)

    p_reports = sub.add_parser("reports", help="Show one-line worker report and PR status per worktree")
    p_reports.add_argument(
        "--close-done", action="store_true",
        help="Close Orca terminals of read-only workers whose .dev/report.md is ready",
    )
    p_reports.set_defaults(func=cmd_reports)

    p_check = sub.add_parser("check", help="Run ruff, mypy, marks, the touched tests and the unit tier on a worktree")
    p_check.add_argument("worktree", help="Path to the worker worktree")
    p_check.add_argument("--no-unit", action="store_true", help="Skip the unit tier")
    p_check.set_defaults(func=cmd_check)

    p_changelog = sub.add_parser("changelog", help="Join changes/*.md fragments into CHANGELOG.md")
    p_changelog.add_argument("--write", action="store_true", help="Write CHANGELOG.md and delete fragments")
    p_changelog.set_defaults(func=cmd_changelog)

    p_link = sub.add_parser("link", help="Link .claude/skills/dev-* to .agents/skills/dev-*")
    p_link.set_defaults(func=cmd_link)

    p_moved = sub.add_parser("moved", help="Compare top-level ASTs for pure module moves/splits")
    p_moved.add_argument("--from", dest="from_files", required=True, help="Comma-separated old file paths")
    p_moved.add_argument("--to", dest="to_files", required=True, help="Comma-separated new file paths")
    p_moved.add_argument("--base", default="origin/main", help="Git ref for old files (default: origin/main)")
    p_moved.add_argument("--rename", help="Comma-separated old:new renames")
    p_moved.set_defaults(func=cmd_moved)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
