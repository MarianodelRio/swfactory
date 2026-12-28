"""Quick changes (`/factory-quick`): start, bug-fix proof checks, project checks, review
suggestions, finish and drop. The local ledger (`<state_dir>/quick.json`) and merge tracking live
in `quick_records`.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from swfactory.adapters import git, runner
from swfactory.app import (
    design,
    planning,
    quick_records,
    task_approvals,
    task_context,
    task_execution,
    task_publish,
    workspaces,
)
from swfactory.app.task_context import Context
from swfactory.core.output import EXIT_PRECONDITION, EXIT_USAGE, FactoryError
from swfactory.domain.records import (
    QuickChecks,
    QuickCheckStatus,
    QuickDocument,
    QuickEntry,
    QuickProofRun,
    QuickPullRequest,
    QuickState,
)
from swfactory.store import config, workspace_numbers
from swfactory.store.state import now

WHAT_MAX = 200
WHY_MAX = 300
PROOF_TIMEOUT_MINUTES = 10
LARGE_FILES = 8
LARGE_LINES = 300
SUMMARY_FIELDS = ("id", "what", "state", "branch", "started_at", "finished_at", "pull_request", "commit")


def _find(data: QuickDocument, quick_id: str) -> QuickEntry:
    wanted = "Q-" + quick_id.strip().upper().removeprefix("Q-")
    for entry in data["entries"]:
        if isinstance(entry, dict) and entry.get("id") == wanted:
            return entry
    raise FactoryError("quick_not_found", f"there is no quick change {wanted}", EXIT_PRECONDITION,
                       next="swfactory quick list")


def _clean_text(text: str, limit: int, label: str) -> str:
    clean = re.sub(r"\s+", " ", text).strip()
    if not clean or len(clean) > limit:
        raise FactoryError("usage_error", f"{label} needs 1-{limit} characters (got {len(clean)})", EXIT_USAGE)
    return clean


def _cfg(ctx: Context) -> dict[str, Any]:
    return config.load_config(ctx.main_checkout / ".factory" / "config.toml")


def _start(entry: QuickEntry, cwd: Path, ctx: Context) -> str:
    """The commit to compare with: where the change started, or the base commit merged into it since."""
    started, base = str(entry["from"]), ctx.base()
    if base is None:
        return started
    merged = git.merge_base(base, cwd)
    return merged if merged != git.head(cwd) and git.is_ancestor(started, merged, cwd) else started


def _changed_files(start: str, cwd: Path) -> list[str]:
    """Files changed since the commit the change started from: committed, uncommitted and untracked.
    Without the Factory's own files, so committing does not change the list."""
    tracked, untracked = git.uncommitted(cwd)
    files = {*tracked, *untracked, *git.changed_files(start, cwd)}
    return sorted(p for p in files if p and not p.startswith(".factory/"))


def _content(start: str, cwd: Path) -> str:
    """A digest of what the change leaves in its files: the same before and after committing it."""
    hashes = _file_hashes(cwd, _changed_files(start, cwd))
    return hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()


def _file_hashes(cwd: Path, paths: list[str]) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for rel in paths:
        target = cwd / rel
        if target.is_file():
            hashes[rel] = hashlib.sha256(target.read_bytes()).hexdigest()
    return hashes


def _run_proof_cmd(command: str, cwd: Path, timeout_minutes: int,
                   env: Mapping[str, str | None] | None = None) -> runner.Run:
    folder = Path(tempfile.mkdtemp(prefix="swfactory-proof-"))
    try:
        log = folder / "proof.txt"
        return runner.run(command, cwd, "", log, timeout_minutes, env)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _require_workdir(entry: QuickEntry) -> Path:
    path = Path(entry["path"])
    if not path.is_dir():
        raise FactoryError("workspace_missing", f"{entry['id']} has no workspace at {path}", EXIT_PRECONDITION)
    return path


def _ensure_clean(path: Path, quick_id: str) -> None:
    leftovers = git.run(["status", "--porcelain"], path).splitlines()
    if leftovers:
        raise FactoryError(
            "workspace_not_clean",
            f"the workspace of {quick_id} has uncommitted files: commit or discard them first",
            EXIT_PRECONDITION,
            leftovers[:20],
        )


def _quick_branch(slug: str, quick_id: str, main: Path) -> str:
    """`quick/<slug>`, with the id in it when that name is taken here or on origin (a finished quick
    change leaves only its remote branch)."""
    branch = f"quick/{slug}"
    taken = any(git.ref_exists(f"refs/{kind}/{branch}", main) for kind in ("heads", "remotes/origin"))
    return f"quick/{quick_id.lower()}-{slug}" if taken else branch


def _delete_branch(branch: str, ctx: Context) -> None:
    with contextlib.suppress(FactoryError):
        git.delete_branch(branch, ctx.main_checkout)


def _discard_workspace(workspace: dict[str, str], ctx: Context) -> None:
    """Best-effort cleanup if `quick start` fails after creating the worktree."""
    path = Path(workspace["path"])
    with contextlib.suppress(FactoryError):
        workspaces.remove(path, ctx.main_checkout, force=True)
    with contextlib.suppress(FactoryError):
        workspace_numbers.release(ctx.store.root, path.name)
    _delete_branch(workspace["branch"], ctx)


def _run_setup(workspace: dict[str, str], quick_id: str, cfg: dict[str, Any], ctx: Context) -> None:
    command = workspaces.hook(ctx.main_checkout, cfg, "setup")
    if not command:
        return
    path = Path(workspace["path"])
    env = workspaces.hook_env(ctx.main_checkout, path, workspace["branch"], cfg, quick_id)
    done = workspaces.run_hook(command, path, env, workspaces.SETUP_TIMEOUT)
    if done.exit_code != 0:
        why = "did not end in time" if done.exit_code is None else f"failed (exit {done.exit_code})"
        raise FactoryError("setup_failed", f"the setup hook {why}: {done.output.strip()}", EXIT_PRECONDITION,
                           next="fix the cause and run swfactory quick start again")


def _remove_worktree(path: Path, quick_id: str, branch: str, ctx: Context) -> list[str]:
    """Run the archive hook and remove the worktree; a failed hook is only a warning."""
    done = workspaces.run_archive(ctx.main_checkout, path, branch, _cfg(ctx), quick_id)
    failed = done is not None and done.exit_code != 0
    warnings = [f"the archive hook of {quick_id} failed: what it should have removed may be left behind "
                f"({done.output.strip()})"] if done is not None and failed else []
    with contextlib.suppress(OSError):  # Windows cannot remove the folder a process is in
        if Path.cwd().resolve().is_relative_to(path.resolve()):
            os.chdir(ctx.main_checkout)
    workspaces.remove(path, ctx.main_checkout, force=failed)  # it was clean: what is left is the hook's
    workspace_numbers.release(ctx.store.root, path.name)
    return warnings


def start(what: str, ctx: Context, idea_id: str | None = None) -> tuple[QuickEntry, list[str]]:
    """Start a new quick change in its own worktree on a new `quick/<slug>` branch from the base."""
    clean = _clean_text(what, WHAT_MAX, "a quick change description")
    base = ctx.base_or_raise()
    start_ref = git.base_ref(base, ctx.main_checkout)
    cfg = _cfg(ctx)
    slug = design.slugify(clean)
    if idea_id is not None:  # a mistyped id fails before the worktree and its setup
        planning.require_idea(ctx.store.root, idea_id)

    def reserve(data: QuickDocument) -> tuple[str, dict[str, str]]:
        quick_id = f"Q-{data['next_id']}"
        data["next_id"] += 1
        branch = _quick_branch(slug, quick_id, ctx.main_checkout)
        name = f"{quick_id.lower()}-{slug}"
        return quick_id, workspaces.create(name, start_ref, ctx.main_checkout, cfg, branch)

    quick_id, workspace = quick_records.update(ctx.store.root, reserve)
    port_warnings: list[str] = []

    def record(data: QuickDocument) -> QuickEntry:
        entry: QuickEntry = {
            "id": quick_id,
            "what": clean,
            "why": None,
            "branch": workspace["branch"],
            "from": started_from,
            "state": "open",
            "started_at": now(),
            "finished_at": None,
            "checks": None,
            "proof": None,
            "review": "none",
            "pull_request": None,
            "commit": None,
            "path": workspace["path"],
        }
        if idea_id is not None:  # last: nothing after it can fail and lose the idea
            entry["idea"] = planning.retire_idea_record(ctx.store.root, idea_id)
        data["entries"].append(entry)
        return entry

    try:  # outside the quick lock: a setup hook can take minutes
        path = Path(workspace["path"])
        workspace_numbers.ensure(ctx.store.root, ctx.main_checkout, path, task_id=quick_id,
                                 port_base=cfg["workspace"].get("port_base"), warnings=port_warnings)
        started_from = git.head(path)
        _run_setup(workspace, quick_id, cfg, ctx)
        entry = quick_records.update(ctx.store.root, record)
    except BaseException:
        _discard_workspace(workspace, ctx)
        raise
    return entry, port_warnings


def proof_fails(quick_id: str, command: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Run `command` in the quick worktree; it must fail (not pass, not_run, or time out), then record `before`."""
    # Verify the entry exists before running the command.
    current = _find(quick_records.read(ctx.store.root), quick_id)
    workdir = _require_workdir(current)
    # Hash before running: the proof command itself may leave files behind.
    hashes = _file_hashes(workdir, _changed_files(_start(current, workdir, ctx), workdir))
    ws_env = task_execution.workspace_env(workdir, ctx, task_context.task_config(ctx))
    done = _run_proof_cmd(command, workdir, PROOF_TIMEOUT_MINUTES, ws_env)
    if done.status == "not_run":
        raise FactoryError("proof_not_run", f"proof command could not run: {done.output}", EXIT_PRECONDITION)
    if done.timed_out:
        raise FactoryError("proof_timed_out", "proof command timed out", EXIT_PRECONDITION, [done.output[-3000:]])
    if done.status == "passed":
        raise FactoryError("proof_not_failing", "proof command passed, expected it to fail", EXIT_PRECONDITION)

    commit = git.head(workdir)
    before: QuickProofRun = {"status": "failed", "commit": commit, "at": now()}

    def apply(doc: QuickDocument) -> dict[str, Any]:
        entry = _find(doc, quick_id)
        entry["proof"] = {"command": command, "before": before, "after": None, "files": hashes}
        return {"id": entry["id"], "proof": entry["proof"], "output": done.output[-3000:]}

    return quick_records.update(ctx.store.root, apply), []


def proof_passes(quick_id: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Re-run the recorded proof command; it must pass, then record `after`."""
    data = quick_records.read(ctx.store.root)
    current = _find(data, quick_id)
    workdir = _require_workdir(current)
    proof = current.get("proof")
    if not isinstance(proof, dict) or not proof.get("command"):
        raise FactoryError("proof_missing", f"{current['id']} has no recorded failing proof yet", EXIT_PRECONDITION)

    ws_env = task_execution.workspace_env(workdir, ctx, task_context.task_config(ctx))
    done = _run_proof_cmd(str(proof["command"]), workdir, PROOF_TIMEOUT_MINUTES, ws_env)
    if done.status == "not_run":
        raise FactoryError("proof_not_run", f"proof command could not run: {done.output}", EXIT_PRECONDITION)
    if done.timed_out:
        raise FactoryError("proof_timed_out", "proof command timed out", EXIT_PRECONDITION, [done.output[-3000:]])
    if done.status != "passed":
        raise FactoryError("proof_still_failing", "proof command still failed", EXIT_PRECONDITION,
                           [done.output[-3000:]])

    raw_files = proof.get("files")
    recorded_files = raw_files if isinstance(raw_files, dict) else {}
    changed_tests: list[str] = []
    for rel, old_hash in recorded_files.items():
        target = workdir / rel
        new_hash = hashlib.sha256(target.read_bytes()).hexdigest() if target.is_file() else None
        if new_hash != old_hash:
            changed_tests.append(rel)

    after: QuickProofRun = {"status": "passed", "commit": git.head(workdir), "at": now()}

    def apply(doc: QuickDocument) -> dict[str, Any]:
        entry = _find(doc, quick_id)
        proof_entry = entry["proof"]
        assert proof_entry is not None
        proof_entry["after"] = after
        return {"id": entry["id"], "proof": proof_entry, "output": done.output[-3000:]}

    warnings = [f"proof test file changed since --fails: {path}" for path in changed_tests]
    return quick_records.update(ctx.store.root, apply), warnings


def _suggest_review(start: str, cwd: Path, ctx: Context) -> list[str]:
    files = _changed_files(start, cwd)
    reasons = [f"touches sensitive category '{name}'"
               for name in task_approvals.touched_categories(files, start, cwd, _cfg(ctx), worktree=True)]
    lines = git.diff_line_count(start, cwd)
    if len(files) > LARGE_FILES or lines > LARGE_LINES:
        reasons.append(
            f"large change ({len(files)} files, {lines} lines) — consider a review and a design (/factory-design)"
        )
    return reasons


def check(quick_id: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Run project checks in the quick worktree, record the result with the current commit, and report
    `suggest_review`."""
    current = _find(quick_records.read(ctx.store.root), quick_id)
    workdir = _require_workdir(current)
    content = _content(_start(current, workdir, ctx), workdir)
    result, warnings = task_execution.run_checks(workdir, ctx)
    statuses = [c["status"] for c in result["checks"].values()]
    overall: QuickCheckStatus = "passed" if result["passed"] else ("failed" if "failed" in statuses else "not_run")
    recorded: QuickChecks = {
        "status": overall,
        "names": list(result["checks"].keys()),
        "commit": git.head(workdir),
        "content": content,
        "at": now(),
    }
    suggest_review = _suggest_review(_start(current, workdir, ctx), workdir, ctx)

    def apply(doc: QuickDocument) -> dict[str, Any]:
        entry = _find(doc, quick_id)
        entry["checks"] = recorded
        return {**result, "id": entry["id"], "suggest_review": suggest_review}

    return quick_records.update(ctx.store.root, apply), warnings


def _finish_state(commit: str | None, pr_number: int | None, branch: str, quick_id: str,
                  ctx: Context) -> QuickState:
    if not commit:
        raise FactoryError("nothing_committed", f"{quick_id} has no commit yet", EXIT_PRECONDITION,
                           next="commit the change, then finish it")
    base = ctx.base()
    if not git.has_remote("origin", ctx.main_checkout):
        if base and git.ref_exists(base, ctx.main_checkout) and git.is_ancestor(commit, base, ctx.main_checkout):
            return "merged"
        return "published"
    if base and git.ref_exists(f"origin/{base}", ctx.main_checkout) and git.is_ancestor(
        commit, f"origin/{base}", ctx.main_checkout
    ):
        return "merged"
    remote_branch = f"refs/remotes/origin/{branch}"
    if git.ref_exists(remote_branch, ctx.main_checkout) and git.is_ancestor(
        commit, remote_branch, ctx.main_checkout
    ):
        return "published"
    for line in git.ref_tips(["refs/remotes/origin"], ctx.main_checkout).splitlines():
        ref = line.split(" ", 1)[0]
        if ref and git.is_ancestor(commit, ref, ctx.main_checkout):
            return "published"
    if pr_number is not None:
        try:
            if git.pr_state(pr_number, ctx.main_checkout).get("state") == "MERGED":
                return "merged"
        except FactoryError:
            pass
    raise FactoryError("not_pushed", f"{quick_id} commit {commit[:7]} is not pushed to origin", EXIT_PRECONDITION,
                       next=f"push {branch} to origin, then run swfactory quick finish {quick_id}")


def _pr_url(branch: str, number: int, cwd: Path) -> str | None:
    try:
        found = git.pr_for_branch(branch, cwd)
        if found and found.get("number") == number:
            url = found.get("url")
            return str(url) if url else None
    except FactoryError:
        pass
    return None


def finish(quick_id: str, why: str, review_passed: bool, pr_number: int | None,
           ctx: Context) -> tuple[QuickEntry, list[str]]:
    """Record the commit, why, review, PR and final state (`published` or `merged`), and remove the
    quick worktree."""
    clean_why = _clean_text(why, WHY_MAX, "--why")
    current = _find(quick_records.read(ctx.store.root), quick_id)
    workdir = _require_workdir(current)
    commit = git.head(workdir)
    if not commit or commit == current["from"]:
        raise FactoryError("nothing_committed", f"{current['id']} has no commit yet", EXIT_PRECONDITION,
                           next="commit the change, then finish it")
    content = _content(_start(current, workdir, ctx), workdir)
    state = _finish_state(commit, pr_number, current["branch"], current["id"], ctx)
    _ensure_clean(workdir, current["id"])
    pr_url = _pr_url(current["branch"], pr_number, ctx.main_checkout) if pr_number is not None else None

    def apply(doc: QuickDocument) -> tuple[QuickEntry, list[str]]:
        entry = _find(doc, quick_id)
        warnings: list[str] = []
        checks = entry.get("checks")
        if not isinstance(checks, dict) or checks.get("status") != "passed" or checks.get("content") != content:
            warnings.append("the checks did not pass on what is committed: run swfactory quick check again")
        proof = entry.get("proof")
        if isinstance(proof, dict) and proof.get("before") and not proof.get("after"):
            warnings.append("proof has a failing 'before' run without a passing 'after' run")

        pr_data: QuickPullRequest | None = entry.get("pull_request")
        if pr_number is not None:
            pr_data = {"number": pr_number, "url": pr_url}

        entry["why"] = clean_why
        entry["commit"] = commit
        entry["finished_at"] = now()
        entry["state"] = state
        entry["review"] = "passed" if review_passed else entry.get("review", "none")
        entry["pull_request"] = pr_data
        return entry, warnings

    entry, warnings = quick_records.update(ctx.store.root, apply)
    left_behind = _remove_worktree(workdir, entry["id"], entry["branch"], ctx)
    if state == "merged" or git.has_remote("origin", ctx.main_checkout):  # else it is the only copy
        _delete_branch(entry["branch"], ctx)
    if entry["pull_request"] and commit and not warnings:
        proof = entry.get("proof")
        words = ["checks passed", *(["fix proven by a test"] if proof and proof.get("after") else []),
                 *(["reviewed"] if entry["review"] == "passed" else [])]
        warnings = task_publish.mark_proven(commit, ", ".join(words), ctx)
    return entry, [*warnings, *left_behind]


def drop(quick_id: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Mark a quick change as `dropped` and remove its worktree."""
    current = _find(quick_records.read(ctx.store.root), quick_id)
    if current["state"] == "merged":
        raise FactoryError("quick_merged", f"{current['id']} is already merged", EXIT_PRECONDITION)
    path = Path(current["path"])
    open_workspace = path.is_dir()  # gone once finished: its branch name may be someone else's by now
    if open_workspace:
        _ensure_clean(path, current["id"])

    def apply(doc: QuickDocument) -> dict[str, Any]:
        entry = _find(doc, quick_id)
        if entry["state"] == "merged":
            raise FactoryError("quick_merged", f"{entry['id']} is already merged", EXIT_PRECONDITION)
        entry["state"] = "dropped"
        if not entry.get("finished_at"):
            entry["finished_at"] = now()
        result: dict[str, Any] = {"dropped": entry["id"]}
        if isinstance(entry.get("idea"), dict):
            result["idea"] = entry["idea"]
        return result

    result = quick_records.update(ctx.store.root, apply)
    warnings: list[str] = []
    if open_workspace:
        warnings = _remove_worktree(path, current["id"], current["branch"], ctx)
        _delete_branch(current["branch"], ctx)
    return result, warnings


def list_entries(state_dir: Path, full: bool = False) -> tuple[dict[str, Any], list[str]]:
    """List quick changes newest first; `--full` returns every field."""
    entries = list(reversed(quick_records.read(state_dir)["entries"]))
    if not full:
        return {"quick": [{k: e.get(k) for k in SUMMARY_FIELDS} for e in entries]}, []
    return {"quick": entries}, []
