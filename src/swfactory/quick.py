"""Short local record of quick changes (`/factory-quick`), kept in `<state_dir>/quick.json`.

Every write is atomic (temp file + replace), happens under an exclusive lock with the whole
read-modify-write inside it, and goes through `mask_secrets`. Unknown keys are kept on rewrite.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from swfactory import config, git, planning, runner, system, tasks
from swfactory.output import EXIT_ERROR, EXIT_PRECONDITION, EXIT_USAGE, FactoryError, mask_secrets
from swfactory.state import now

_T = TypeVar("_T")
SCHEMA_VERSION = 1
WHAT_MAX = 200
WHY_MAX = 300
PROOF_TIMEOUT_MINUTES = 10
LARGE_FILES = 8
LARGE_LINES = 300
SUMMARY_FIELDS = ("id", "what", "state", "branch", "started_at", "finished_at", "pull_request", "commit")


def _file(state_dir: Path) -> Path:
    return state_dir / "quick.json"


def _defaults() -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "next_id": 1, "entries": []}


def read(state_dir: Path) -> dict[str, Any]:
    """The whole quick-changes document with defaults filled in; a missing file is an empty document."""
    path = _file(state_dir)
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _defaults()
    except (OSError, ValueError) as exc:
        raise FactoryError("quick_corrupted", f"{path} is unreadable: {exc}", EXIT_ERROR) from exc
    if not isinstance(loaded, dict):
        raise FactoryError("quick_corrupted", f"{path} is not a JSON object", EXIT_ERROR)
    data = {**_defaults(), **loaded}
    shapes: dict[str, type] = {"entries": list, "next_id": int}
    for key, kind in shapes.items():
        if not isinstance(data[key], kind):
            raise FactoryError("quick_corrupted", f"{path}: '{key}' has the wrong type", EXIT_ERROR)
    return data


def _write(state_dir: Path, data: dict[str, Any]) -> None:
    system.write_atomic(_file(state_dir), mask_secrets(json.dumps(data, indent=2, ensure_ascii=False)) + "\n")


def _update(state_dir: Path, change: Callable[[dict[str, Any]], _T]) -> _T:
    """Read, apply `change` and write back, all under the quick lock. If `change` raises,
    nothing is written."""
    state_dir.mkdir(parents=True, exist_ok=True)
    with system.exclusive_lock(state_dir / ".quick.mutex"):
        data = read(state_dir)
        result = change(data)
        _write(state_dir, data)
        return result


def _find(data: dict[str, Any], quick_id: str) -> dict[str, Any]:
    wanted = "Q-" + quick_id.strip().upper().removeprefix("Q-")
    for entry in data["entries"]:
        if isinstance(entry, dict) and entry.get("id") == wanted:
            return entry
    raise FactoryError("quick_not_found", f"there is no quick change {wanted}", EXIT_PRECONDITION)


def _clean_text(text: str, limit: int, label: str) -> str:
    clean = re.sub(r"\s+", " ", text).strip()
    if not clean or len(clean) > limit:
        raise FactoryError("usage_error", f"{label} needs 1-{limit} characters (got {len(clean)})", EXIT_USAGE)
    return clean


def _cfg(ctx: tasks.Context) -> dict[str, Any]:
    return config.load_config(ctx.main_checkout / ".factory" / "config.toml")


def _start(entry: dict[str, Any], cwd: Path, ctx: tasks.Context) -> str:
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


def _run_proof_cmd(command: str, cwd: Path, timeout_minutes: int) -> runner.Run:
    folder = Path(tempfile.mkdtemp(prefix="swfactory-proof-"))
    try:
        log = folder / "proof.txt"
        return runner.run(command, cwd, "", log, timeout_minutes)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def start(what: str, cwd: Path, ctx: tasks.Context, idea_id: str | None = None) -> tuple[dict[str, Any], list[str]]:
    """Start a new quick change record on the current branch."""
    clean = _clean_text(what, WHAT_MAX, "a quick change description")
    branch, started_from = git.current_branch(cwd), git.head(cwd)
    retired_idea: dict[str, str] | None = None
    if idea_id is not None:
        read(ctx.store.root)
        retired_idea = planning.retire_idea_record(ctx.store.root, idea_id)

    def apply(data: dict[str, Any]) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "id": f"Q-{data['next_id']}",
            "what": clean,
            "why": None,
            "branch": branch,
            "from": started_from,
            "state": "open",
            "started_at": now(),
            "finished_at": None,
            "checks": None,
            "proof": None,
            "review": "none",
            "pull_request": None,
            "commit": None,
        }
        if retired_idea is not None:
            entry["idea"] = retired_idea
        data["next_id"] += 1
        data["entries"].append(entry)
        return entry

    return _update(ctx.store.root, apply), []


def proof_fails(quick_id: str, command: str, cwd: Path, ctx: tasks.Context) -> tuple[dict[str, Any], list[str]]:
    """Run `command` in `cwd`; it must fail (not pass, not_run, or time out), then record `before`."""
    # Verify the entry exists before running the command.
    current = _find(read(ctx.store.root), quick_id)
    hashes = _file_hashes(cwd, _changed_files(_start(current, cwd, ctx), cwd))  # before it runs: it may leave files
    done = _run_proof_cmd(command, cwd, PROOF_TIMEOUT_MINUTES)
    if done.status == "not_run":
        raise FactoryError("proof_not_run", f"proof command could not run: {done.output}", EXIT_PRECONDITION)
    if done.timed_out:
        raise FactoryError("proof_timed_out", "proof command timed out", EXIT_PRECONDITION, [done.output[-3000:]])
    if done.status == "passed":
        raise FactoryError("proof_not_failing", "proof command passed, expected it to fail", EXIT_PRECONDITION)

    commit = git.head(cwd)
    before = {"status": "failed", "commit": commit, "at": now()}

    def apply(doc: dict[str, Any]) -> dict[str, Any]:
        entry = _find(doc, quick_id)
        entry["proof"] = {"command": command, "before": before, "after": None, "files": hashes}
        return {"id": entry["id"], "proof": entry["proof"], "output": done.output[-3000:]}

    return _update(ctx.store.root, apply), []


def proof_passes(quick_id: str, cwd: Path, ctx: tasks.Context) -> tuple[dict[str, Any], list[str]]:
    """Re-run the recorded proof command; it must pass, then record `after`."""
    data = read(ctx.store.root)
    current = _find(data, quick_id)
    proof = current.get("proof")
    if not isinstance(proof, dict) or not proof.get("command"):
        raise FactoryError("proof_missing", f"{current['id']} has no recorded failing proof yet", EXIT_PRECONDITION)

    done = _run_proof_cmd(str(proof["command"]), cwd, PROOF_TIMEOUT_MINUTES)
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
        target = cwd / rel
        new_hash = hashlib.sha256(target.read_bytes()).hexdigest() if target.is_file() else None
        if new_hash != old_hash:
            changed_tests.append(rel)

    after = {"status": "passed", "commit": git.head(cwd), "at": now()}

    def apply(doc: dict[str, Any]) -> dict[str, Any]:
        entry = _find(doc, quick_id)
        entry["proof"]["after"] = after
        return {"id": entry["id"], "proof": entry["proof"], "output": done.output[-3000:]}

    warnings = [f"proof test file changed since --fails: {path}" for path in changed_tests]
    return _update(ctx.store.root, apply), warnings


def _suggest_review(start: str, cwd: Path, ctx: tasks.Context) -> list[str]:
    files = _changed_files(start, cwd)
    reasons = [f"touches sensitive category '{name}'"
               for name in tasks._touched_categories(files, start, cwd, _cfg(ctx), worktree=True)]
    lines = git.diff_line_count(start, cwd)
    if len(files) > LARGE_FILES or lines > LARGE_LINES:
        reasons.append(
            f"large change ({len(files)} files, {lines} lines) — consider a review and a design (/factory-design)"
        )
    return reasons


def check(quick_id: str, cwd: Path, ctx: tasks.Context) -> tuple[dict[str, Any], list[str]]:
    """Run project checks, record the result with the current commit, and report `suggest_review`."""
    current = _find(read(ctx.store.root), quick_id)
    content = _content(_start(current, cwd, ctx), cwd)
    result, warnings = tasks.run_checks(cwd, ctx)
    statuses = [c["status"] for c in result["checks"].values()]
    overall = "passed" if result["passed"] else ("failed" if "failed" in statuses else "not_run")
    recorded = {
        "status": overall,
        "names": list(result["checks"].keys()),
        "commit": git.head(cwd),
        "content": content,
        "at": now(),
    }
    suggest_review = _suggest_review(_start(current, cwd, ctx), cwd, ctx)

    def apply(doc: dict[str, Any]) -> dict[str, Any]:
        entry = _find(doc, quick_id)
        entry["checks"] = recorded
        return {**result, "id": entry["id"], "suggest_review": suggest_review}

    return _update(ctx.store.root, apply), warnings


def _in_base(commit: str | None, ctx: tasks.Context) -> bool:
    if not commit:
        return False
    base = ctx.base()
    if not base:
        return False
    targets = [ref for ref in (f"origin/{base}", base) if git.ref_exists(ref, ctx.main_checkout)]
    return any(git.is_ancestor(commit, ref, ctx.main_checkout) for ref in targets)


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
           cwd: Path, ctx: tasks.Context) -> tuple[dict[str, Any], list[str]]:
    """Record the commit, why, review, PR and final state (`published` or `merged`)."""
    clean_why = _clean_text(why, WHY_MAX, "--why")
    commit = git.head(cwd)
    current = _find(read(ctx.store.root), quick_id)
    if commit == current["from"]:
        raise FactoryError("nothing_committed", f"{current['id']} has no commit yet", EXIT_PRECONDITION,
                           next="commit the change, then finish it")
    content = _content(_start(current, cwd, ctx), cwd)
    state = "merged" if _in_base(commit, ctx) else "published"

    def apply(doc: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        entry = _find(doc, quick_id)
        warnings: list[str] = []
        checks = entry.get("checks")
        if not isinstance(checks, dict) or checks.get("status") != "passed" or checks.get("content") != content:
            warnings.append("the checks did not pass on what is committed: run swfactory quick check again")
        proof = entry.get("proof")
        if isinstance(proof, dict) and proof.get("before") and not proof.get("after"):
            warnings.append("proof has a failing 'before' run without a passing 'after' run")

        pr_data = entry.get("pull_request")
        if pr_number is not None:
            pr_data = {"number": pr_number, "url": _pr_url(entry["branch"], pr_number, cwd)}

        entry["why"] = clean_why
        entry["commit"] = commit
        entry["finished_at"] = now()
        entry["state"] = state
        entry["review"] = "passed" if review_passed else entry.get("review", "none")
        entry["pull_request"] = pr_data
        return entry, warnings

    entry, warnings = _update(ctx.store.root, apply)
    if entry["pull_request"] and commit and not warnings:
        proof = entry.get("proof") or {}
        words = ["checks passed", *(["fix proven by a test"] if proof.get("after") else []),
                 *(["reviewed"] if entry["review"] == "passed" else [])]
        warnings = tasks.mark_proven(commit, ", ".join(words), ctx)
    return entry, warnings


def drop(quick_id: str, ctx: tasks.Context) -> tuple[dict[str, Any], list[str]]:
    """Mark a quick change as `dropped`."""

    def apply(doc: dict[str, Any]) -> dict[str, Any]:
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

    return _update(ctx.store.root, apply), []


def list_entries(state_dir: Path, full: bool = False) -> tuple[dict[str, Any], list[str]]:
    """List quick changes newest first; `--full` returns every field."""
    entries = list(reversed(read(state_dir)["entries"]))
    if not full:
        entries = [{k: e.get(k) for k in SUMMARY_FIELDS} for e in entries]
    return {"quick": entries}, []


def _outcome(entry: dict[str, Any], ctx: tasks.Context) -> tuple[str, str] | None:
    """(`merged` or `dropped`, when) for a published change, or None while it waits."""
    commit, base = entry.get("commit"), ctx.base()
    for ref in (f"origin/{base}", base) if commit and base else ():
        if git.ref_exists(ref, ctx.main_checkout) and git.is_ancestor(str(commit), ref, ctx.main_checkout):
            return "merged", git.merged_at(str(commit), ref, ctx.main_checkout) or now()
    pull_request = entry.get("pull_request")
    if not isinstance(pull_request, dict) or not pull_request.get("number"):
        return None
    found = git.pr_state(int(pull_request["number"]), ctx.main_checkout)
    if found.get("state") == "MERGED":
        return "merged", str(found.get("mergedAt") or now())
    return ("dropped", now()) if found.get("state") == "CLOSED" else None


def record_merges(ctx: tasks.Context) -> list[str]:
    """Move `published` quick changes to `merged` (or `dropped` if their PR was closed).
    Never asks `gh` for entries that are already `merged` or `dropped`, and never raises."""
    try:
        data = read(ctx.store.root)
    except FactoryError as exc:
        return [exc.message]
    published = [e for e in data["entries"] if isinstance(e, dict) and e.get("state") == "published"]
    if not published:
        return []

    updates: dict[str, tuple[str, str]] = {}
    for entry in published:
        try:
            if found := _outcome(entry, ctx):
                updates[str(entry.get("id"))] = found
        except FactoryError:
            continue  # no `gh`, no network: asked again the next time
    if not updates:
        return []

    def apply(doc: dict[str, Any]) -> None:
        for entry in doc["entries"]:
            if not isinstance(entry, dict):
                continue
            qid = entry.get("id")
            if qid in updates and entry.get("state") == "published":
                new_state, when = updates[qid]
                entry["state"], entry["finished_at"] = new_state, when

    try:
        _update(ctx.store.root, apply)
    except FactoryError as exc:
        return [exc.message]
    return []
