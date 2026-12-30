"""Task verification (`task verify`, `--quick`, `--manual`, `--refresh`) and evidence recording.

Raises FactoryError with these codes:
- workspace_not_clean (EXIT_PRECONDITION): `verify` of a workspace with uncommitted changes in
  behavioral files.
- config_invalid (EXIT_PRECONDITION): `verify` of a workspace whose changed `.factory/config.toml`
  is refused by `load_config`.
- verification_unknown_id (EXIT_USAGE): `verify --only` names no execution; `details` lists the ids.
- ac_not_in_task / ac_not_manual / evidence_not_found / secret_file_refused (EXIT_PRECONDITION):
  invalid `verify --manual` or `--refresh`.
"""

from __future__ import annotations

import json
import shutil
import statistics
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from swfactory.adapters import git, runner
from swfactory.app import task_context, workspaces
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import evidence as task_evidence
from swfactory.app.task import execution as task_execution
from swfactory.app.task_context import Context
from swfactory.core import file_policy
from swfactory.core.output import (
    EXIT_PRECONDITION,
    EXIT_USAGE,
    FAILURE_LINES,
    FactoryError,
    is_secret_file,
    redact_secrets,
)
from swfactory.domain import task_states, verification
from swfactory.domain.records import AcceptanceStatus, ChecksStatus, PlanEntry, VerificationResult
from swfactory.store import config, locks
from swfactory.store.state import State, now

TEXT_EVIDENCE = (".txt", ".log", ".md", ".json")  # evidence stored masked; anything else is copied as is


def verify(task_id: str, ctx: Context, only: list[str] | None = None,
           force: bool = False, dirty: bool = False) -> tuple[dict[str, Any], list[str]]:
    """Run, in the task's workspace, the project checks and AC commands that are not proven for the
    code as it is; the others are reused. `force` runs all of them. An AC is `verified`
    only on exit code 0; a command that cannot run is `not_run`, never passed. In `ci_mode`
    `defer`, a `ci = true` check is not run: it is `ci` and its ACs `deferred`, unless `only`
    names it.

    Refuses with `workspace_not_clean` before queueing or running anything when behavioral files
    have tracked uncommitted changes, unless `--only` or `--dirty` is passed.

    `only` (execution ids or check names) runs just those and keeps the other results with the
    commit they ran on, so one that no longer covers the code is `stale`."""
    task, record = _verifiable(task_id, ctx)
    cfg = task_context.task_config(ctx)
    entries = verification.plan(task, cfg["checks"])
    if only is not None:
        _selected(only, entries)  # an unknown id is refused before waiting for any lock
    cwd = task_context.workspace_path(record)
    if only is None and not dirty:
        _require_clean_code(task_id, cwd, cfg)
    _require_valid_workspace_config(cwd, ctx.main_checkout)
    with locks.task_verify(ctx.store.root, task_id):
        locks.verify_step(ctx.store.root, task_id)  # from here on the task is shown as verifying
        return _with_slot(
            task_id, ctx, cfg,
            lambda shared, light: _run_verify(task_id, ctx, only, force, shared=shared, light=light),
        )


def verify_quick(task_id: str, ctx: Context, only: list[str] | None = None) -> tuple[dict[str, Any], list[str]]:
    """Run each check's `quick` command (plus non-CI checks named with `only`) without recording
    evidence or updating task state. Allows uncommitted changes and takes a verify slot."""
    task, _ = _verifiable(task_id, ctx)
    cfg = task_context.task_config(ctx)
    entries = verification.plan(task, cfg["checks"])
    if only is not None:
        _selected(only, entries)
    with locks.task_verify(ctx.store.root, task_id):
        locks.verify_step(ctx.store.root, task_id)
        return _with_slot(
            task_id, ctx, cfg,
            lambda shared, light: _run_verify_quick(task_id, ctx, only, shared=shared, light=light),
        )


def _with_slot(task_id: str, ctx: Context, cfg: dict[str, Any],
               run: Callable[[bool, dict[str, Any] | None], tuple[dict[str, Any], list[str]]]
               ) -> tuple[dict[str, Any], list[str]]:
    slots = config.verify_slots(cfg)
    if slots is None:
        return run(True, None)
    try:  # a verify with nothing to run (or only light work) does not wait for another task's suite
        return run(False, None)
    except _NeedsSharedLock as needed:
        expected, light = needed.expected, needed.light
    with locks.shared_verify(ctx.store.root, task_id, expected, slots):
        return run(True, light)


def _failure_reason(done: runner.Run) -> str:
    if done.status == "not_run":
        return "not run"
    if done.timed_out:
        return "timed out"
    return f"exit {done.exit_code}"


def _skip_note(output: Path, command: str, why: str) -> None:
    output.write_text(redact_secrets(f"command: {command}\nnot run: {why}\n"), encoding="utf-8")


def _run_verify_quick(task_id: str, ctx: Context, only: list[str] | None,
                      shared: bool, light: dict[str, Any] | None = None) -> tuple[dict[str, Any], list[str]]:
    started = time.monotonic()
    task, record = _verifiable(task_id, ctx)
    cfg = task_context.task_config(ctx)
    cwd = task_context.workspace_path(record)
    entries = verification.plan(task, cfg["checks"])
    selected = None if only is None else _selected(only, entries)
    to_run: list[tuple[int, PlanEntry, str]] = []
    for number, entry in enumerate(entries, start=1):
        if selected is not None and entry["id"] not in selected:
            continue
        if entry.get("quick"):
            to_run.append((number, entry, entry["quick"]))
        elif selected is not None and not entry.get("ci"):
            to_run.append((number, entry, entry["command"]))
    light_run = [(n, e, c) for n, e, c in to_run if e.get("slot") is False]
    slot_run = [(n, e, c) for n, e, c in to_run if e.get("slot") is not False]
    ws_env = task_execution.workspace_env(cwd, ctx, cfg, task_id=task_id)
    if light is None and to_run:
        task_execution.require_ready(
            cfg, cwd, lambda report: [redact_secrets(report)[-workspaces.OUTPUT_CHARS:]], env=ws_env)
    executions: list[dict[str, Any]] = list(light["executions"]) if light is not None else []
    failures: list[dict[str, Any]] = list(light["failures"]) if light is not None else []
    folder = (light["folder"] if light is not None
              else (Path(tempfile.mkdtemp(prefix="swfactory-quick-verify-")) if to_run else None))
    keep = bool(failures)
    handover = False
    try:
        with task_execution.changed_env(ctx.base(), cwd) as changed_env:
            env: dict[str, str | None] = {**task_execution.jobs_env(cfg), **ws_env, **changed_env}

            def run_items(items: list[tuple[int, PlanEntry, str]]) -> None:
                nonlocal keep
                for number, entry, cmd in items:
                    assert folder is not None
                    log = folder / f"quick-{number}.txt"
                    locks.verify_step(ctx.store.root, task_id, entry["id"])
                    task_execution.announce(f"verify --quick: running {entry['id']} (output: {log})")
                    began = time.monotonic()
                    done = runner.run(cmd, cwd, entry.get("cwd", ""), log,
                                      task_execution.timeout_minutes(entry, cfg), env)
                    secs = round(time.monotonic() - began, 1)
                    item: dict[str, Any] = {
                        "id": entry["id"], "command": cmd, "status": done.status,
                        "seconds": secs, "exit_code": done.exit_code, "timed_out": done.timed_out,
                    }
                    if done.status != "passed":
                        keep = True
                        reason = _failure_reason(done)
                        item["log"] = str(log)
                        failures.append({"id": entry["id"], "evidence": str(log), "reason": reason})
                        tail = "\n".join(done.output.splitlines()[-FAILURE_LINES:])
                        task_execution.announce(f"verify --quick: {entry['id']} {reason}, last lines:\n{tail}")
                    executions.append(item)

            if light is None:
                run_items(light_run)
                if failures:
                    for number, entry, cmd in slot_run:
                        assert folder is not None
                        log = folder / f"quick-{number}.txt"
                        _skip_note(log, cmd, "skipped because a light check failed")
                        keep = True
                        failures.append({"id": entry["id"], "evidence": str(log), "reason": "not run"})
                        executions.append({"id": entry["id"], "command": cmd, "status": "not_run",
                                           "seconds": 0.0, "exit_code": None, "timed_out": False, "log": str(log)})
                elif slot_run and not shared:
                    raise _NeedsSharedLock(None, {"executions": executions, "failures": failures, "folder": folder})
                else:
                    run_items(slot_run)
            else:
                run_items(slot_run)
    except _NeedsSharedLock:
        handover = True
        raise
    finally:
        if folder is not None and not keep and not handover:
            shutil.rmtree(folder, ignore_errors=True)
    warnings = [] if to_run else ["no checks have a quick command configured"]
    return {"task": task_id, "quick": True, "status": "fail" if failures else "pass",
            "ran": [e["id"] for e in executions], "reused": [],
            "failed": failures, "seconds": round(time.monotonic() - started),
            "executions": executions}, warnings


class _NeedsSharedLock(Exception):
    """Raised before any slot check is run: the verify has slot work to run and must wait for the
    shared lock first. `expected`: how long what it will run usually takes, when known."""

    def __init__(self, expected: float | None, light: dict[str, Any] | None = None) -> None:
        super().__init__()
        self.expected = expected
        self.light = light


def _require_clean_code(task_id: str, cwd: Path, cfg: dict[str, Any]) -> None:
    """Refuse `verify` when tracked behavioral files have uncommitted changes."""
    changed, _ = git.uncommitted(cwd)
    uncommitted_code = [path for path in changed if file_policy.behavioral(path, cfg)]
    if uncommitted_code:
        shown = ", ".join(uncommitted_code[:5]) + ("…" if len(uncommitted_code) > 5 else "")
        raise FactoryError(
            "workspace_not_clean",
            f"the workspace of {task_id} has uncommitted changes ({shown}): commit them before verifying",
            EXIT_PRECONDITION,
            details=uncommitted_code,
            next=f"commit first, then: swfactory task verify {task_id} (or pass --dirty or --only <id>)",
        )


def _require_valid_workspace_config(cwd: Path, main_checkout: Path) -> None:
    """Refuse `verify` when the workspace's `.factory/config.toml` differs from the main checkout's
    and `load_config` rejects it."""
    ws_config = cwd / ".factory" / "config.toml"
    if not ws_config.is_file():
        return
    main_config = main_checkout / ".factory" / "config.toml"
    try:
        different = not main_config.is_file() or ws_config.read_bytes() != main_config.read_bytes()
    except OSError:
        different = True
    if not different:
        return
    try:
        loaded = config.load_config(ws_config)
        config.validate_deploy_commands(loaded["environments"])
    except FactoryError as exc:
        raise FactoryError(
            "config_invalid",
            f".factory/config.toml in {cwd} is invalid: {exc.message}",
            EXIT_PRECONDITION,
            next=f"fix .factory/config.toml in {cwd}, then verify again",
        ) from exc


def _verifiable(task_id: str, ctx: Context) -> tuple[dict[str, Any], State]:
    task, record = task_catalog.started_task(task_id, ctx)
    if record["state"] == "to_merge":
        fresh = task_evidence.task_freshness(record, task_context.task_config(ctx), ctx)
        if (fresh is not None and fresh["verify"] == "repeat") or not task_evidence.last_verify_passed(record):
            return task, record
    task_states.require(record, task_states.WORKING, "verify")
    return task, record


@dataclass(frozen=True)
class _VerifyPlan:
    to_run: list[tuple[int, PlanEntry]]
    to_defer: list[tuple[int, PlanEntry]]
    to_defer_quick: list[tuple[int, PlanEntry]]
    light_run: list[tuple[int, PlanEntry]]
    slot_run: list[tuple[int, PlanEntry]]
    light_defer_quick: list[tuple[int, PlanEntry]]
    slot_defer_quick: list[tuple[int, PlanEntry]]
    deferrable: set[str]
    current: Callable[[dict[str, Any]], bool]


@dataclass(frozen=True)
class _VerifyContext:
    task_id: str
    ctx: Context
    cfg: dict[str, Any]
    cwd: Path
    commit: str
    evidence_dir: Path | None
    env: dict[str, str | None]
    ran: dict[str, dict[str, Any]]
    deferred: dict[str, dict[str, Any]]
    reasons: dict[str, str]


@dataclass
class _ApplyOutcome:
    executions: list[dict[str, Any]] = field(default_factory=list)
    discarded: bool = False


def _plan_verify(task: dict[str, Any], record: State, cfg: dict[str, Any], cwd: Path,
                 entries: list[PlanEntry], selected: set[str] | None, force: bool, plan_digest: str,
                 policy_hash: str, changed: list[str], commit: str, base: str | None, ctx: Context) -> _VerifyPlan:
    deferrable = {entry["id"] for entry in entries if entry.get("ci")}
    if deferrable and task_evidence.ci_mode(task, record, cfg, ctx)[0] == "local":
        deferrable = set()
    code_commit = git.last_code_commit(base, cwd, cfg) if base else commit
    judge = task_context.freshness_judge(record, cfg, ctx)
    seen: dict[tuple[Any, Any, bool], bool] = {}

    def current(run: dict[str, Any]) -> bool:
        """Whether a result still speaks for the branch: taken on `HEAD`, or on committed code of
        this branch with only memory or docs committed since."""
        ci_ok = task_evidence.ci_kept_run(run)
        key = (run["commit"], run.get("dirty"), ci_ok)
        if key not in seen:
            seen[key] = (run["commit"] == commit
                         or (task_evidence.covers_behavior(run, code_commit, cwd, judge, ci=ci_ok)
                             and git.is_ancestor(run["commit"], commit, cwd)))
        return seen[key]

    kept_before = _kept_runs(record, plan_digest, policy_hash, ctx) if not force else {}
    edited = any(file_policy.behavioral(path, cfg) for path in changed)

    def deferred_quick_covered(entry_id: str) -> bool:
        prev = kept_before.get(entry_id)
        return (prev is not None and not edited and not prev["dirty"]
                and prev["status"] in ("passed", "ci") and current(prev))

    if selected is None and not force:
        # Nothing is proven for code that is edited and not committed.
        proven = {key for key, run in kept_before.items()
                  if not edited and run["status"] == "passed" and not run["dirty"] and current(run)}
        # A deferred check runs its full command again only when it was run here (not via quick) and did not pass.
        selected = {entry["id"] for entry in entries
                    if (kept_before.get(entry["id"], {}).get("status") in ("failed", "not_run")
                        and not isinstance(kept_before.get(entry["id"], {}).get("quick"), dict)
                        if entry["id"] in deferrable else entry["id"] not in proven)}
    numbered = list(enumerate(entries, start=1))
    to_run = [(number, entry) for number, entry in numbered
              if (entry["id"] not in deferrable if selected is None else entry["id"] in selected)]
    running = {entry["id"] for _, entry in to_run}
    to_defer_quick = [(number, entry) for number, entry in numbered
                      if entry["id"] in deferrable - running and entry.get("quick")
                      and not deferred_quick_covered(entry["id"])]
    to_defer = [(number, entry) for number, entry in numbered
                if entry["id"] in deferrable - running and not entry.get("quick")
                and not (entry["id"] in kept_before and current(kept_before[entry["id"]]))]
    return _VerifyPlan(
        to_run=to_run, to_defer=to_defer, to_defer_quick=to_defer_quick,
        light_run=[(n, e) for n, e in to_run if e.get("slot") is False],
        slot_run=[(n, e) for n, e in to_run if e.get("slot") is not False],
        light_defer_quick=[(n, e) for n, e in to_defer_quick if e.get("slot") is False],
        slot_defer_quick=[(n, e) for n, e in to_defer_quick if e.get("slot") is not False],
        deferrable=deferrable, current=current,
    )


def _run_batch(vc: _VerifyContext, batch_run: list[tuple[int, PlanEntry]],
               batch_quick: list[tuple[int, PlanEntry]], batch_usual: list[float | None],
               rest_after: float | None = None) -> None:
    for position, (number, entry) in enumerate(batch_run):
        assert vc.evidence_dir is not None
        output = vc.evidence_dir / f"execution-{number}.txt"
        rest = _total([*batch_usual[position + 1:], *([rest_after] if rest_after is not None else [])])
        locks.verify_step(vc.ctx.store.root, vc.task_id, entry["id"], batch_usual[position], rest)
        task_execution.announce(f"verify: running {entry['id']} (output: {output})")
        began = time.monotonic()
        done = runner.run(entry["command"], vc.cwd, entry.get("cwd", ""), output,
                          task_execution.timeout_minutes(entry, vc.cfg), vc.env)
        base_entry = {k: v for k, v in entry.items() if k != "quick"}
        vc.ran[entry["id"]] = {**base_entry, "status": done.status, "commit": vc.commit,
                               "evidence": output.relative_to(vc.ctx.store.root).as_posix(),
                               "seconds": round(time.monotonic() - began, 1), "exit_code": done.exit_code,
                               "timed_out": done.timed_out}
        if done.status != "passed":
            vc.reasons[entry["id"]] = _failure_reason(done)
            tail = "\n".join(done.output.splitlines()[-FAILURE_LINES:])
            task_execution.announce(f"verify: {entry['id']} {vc.reasons[entry['id']]}, last lines:\n{tail}")
    offset = len(batch_run)
    for index, (number, entry) in enumerate(batch_quick):
        assert vc.evidence_dir is not None
        pos = offset + index
        output = vc.evidence_dir / f"execution-{number}.txt"
        rest = _total([*batch_usual[pos + 1:], *([rest_after] if rest_after is not None else [])])
        locks.verify_step(vc.ctx.store.root, vc.task_id, entry["id"], batch_usual[pos], rest)
        task_execution.announce(f"verify: running {entry['id']} (quick, output: {output})")
        began = time.monotonic()
        done = runner.run(entry["quick"], vc.cwd, entry.get("cwd", ""), output,
                          task_execution.timeout_minutes(entry, vc.cfg), vc.env)
        secs = round(time.monotonic() - began, 1)
        evidence_rel = output.relative_to(vc.ctx.store.root).as_posix()
        quick_meta = {"status": done.status, "seconds": secs, "evidence": evidence_rel}
        if done.status == "passed":
            vc.deferred[entry["id"]] = {**entry, "status": "ci", "commit": vc.commit,
                                        "evidence": evidence_rel, "quick": quick_meta}
        else:
            vc.ran[entry["id"]] = {**entry, "status": done.status, "commit": vc.commit,
                                   "evidence": evidence_rel, "exit_code": done.exit_code,
                                   "timed_out": done.timed_out, "quick": quick_meta}
            vc.reasons[entry["id"]] = _failure_reason(done)
            tail = "\n".join(done.output.splitlines()[-FAILURE_LINES:])
            task_execution.announce(
                f"verify: {entry['id']} (quick) {vc.reasons[entry['id']]}, last lines:\n{tail}")


def _skip_slot_checks(vc: _VerifyContext, slot_run: list[tuple[int, PlanEntry]],
                      slot_defer_quick: list[tuple[int, PlanEntry]]) -> None:
    for number, entry in slot_run:
        assert vc.evidence_dir is not None
        output = vc.evidence_dir / f"execution-{number}.txt"
        _skip_note(output, entry["command"], "skipped because a light check failed")
        base_entry = {k: v for k, v in entry.items() if k != "quick"}
        vc.ran[entry["id"]] = {**base_entry, "status": "not_run", "commit": vc.commit,
                               "evidence": output.relative_to(vc.ctx.store.root).as_posix(),
                               "seconds": 0.0, "exit_code": None, "timed_out": False}
        vc.reasons[entry["id"]] = "not run"
    for number, entry in slot_defer_quick:
        assert vc.evidence_dir is not None
        output = vc.evidence_dir / f"execution-{number}.txt"
        _skip_note(output, entry["quick"], "skipped because a light check failed")
        evidence_rel = output.relative_to(vc.ctx.store.root).as_posix()
        vc.ran[entry["id"]] = {**entry, "status": "not_run", "commit": vc.commit,
                               "evidence": evidence_rel, "exit_code": None, "timed_out": False,
                               "quick": {"status": "not_run", "seconds": 0.0, "evidence": evidence_rel}}
        vc.reasons[entry["id"]] = "not run"


def _apply_verify_state(state: State, task: dict[str, Any], record: State, entries: list[PlanEntry],
                        plan: _VerifyPlan, ran: dict[str, dict[str, Any]], deferred: dict[str, dict[str, Any]],
                        *, commit: str, dirty: bool, changed_during_run: bool, partial: bool,
                        plan_digest: str, policy_hash: str, ctx: Context, outcome: _ApplyOutcome) -> State:
    allowed = (*task_states.WORKING, "to_merge") if record["state"] == "to_merge" else task_states.WORKING
    if state["state"] not in allowed:
        task_states.reject(state, "verify", f"it became {state['state']} while verifying")
    kept = _kept_runs(state, plan_digest, policy_hash, ctx) if partial else {}
    outcome.discarded = partial and not kept and bool(state.get("verification_runs"))
    # A result left to CI does not count once the task needs it here.
    kept = {key: run for key, run in kept.items() if run["status"] != "ci" or key in plan.deferrable}
    merged = {**kept, **deferred, **ran}
    executions = [merged[entry["id"]] for entry in entries if entry["id"] in merged]
    outcome.executions = executions
    up_to_date = {key for key, run in merged.items() if plan.current(run)}
    results: dict[str, str] = {}
    check_evidence: dict[str, str] = {}
    for ac, how in task["acceptance"].items():
        state["acceptance"].setdefault(ac, {"status": "pending", "evidence": None})
        if how != "manual":  # without a result in this plan, an earlier one no longer counts
            state["acceptance"][ac] = {"status": "pending", "evidence": None}
    for execution in executions:
        for name in execution["checks"]:
            results[name], check_evidence[name] = execution["status"], execution["evidence"]
        outcome_status = execution["status"] if execution["id"] in up_to_date else "stale"
        for ac in execution["acceptance"]:
            state["acceptance"][ac] = {
                "status": cast(AcceptanceStatus, {"passed": "verified", "ci": "deferred"}.get(
                    outcome_status, outcome_status)),
                "evidence": execution["evidence"],
                "execution": execution["id"], "commit": execution["commit"]}
    state["checks"] = {"status": _checks_status(entries, merged, up_to_date), "at": now(), "commit": commit,
                       "dirty": dirty or any(e.get("dirty") for e in executions),
                       "results": results, "evidence": check_evidence,
                       "plan_digest": plan_digest, "policy_digest": policy_hash,
                       "changed_during_run": changed_during_run}
    state["verification_runs"] = cast(list[VerificationResult], executions)
    return state


def _verify_summary(task_id: str, started: float, entries: list[PlanEntry], updated: State,
                    outcome: _ApplyOutcome, ran: dict[str, dict[str, Any]], deferred: dict[str, dict[str, Any]],
                    reasons: dict[str, str], untracked: list[str], partial: bool,
                    current: Callable[[dict[str, Any]], bool], ctx: Context) -> tuple[dict[str, Any], list[str]]:
    checks = updated["checks"]
    assert checks is not None
    warnings = [task_execution.UNCOMMITTED_VERIFY] if checks["dirty"] else []
    warnings += task_execution.untracked_warning(untracked)
    by_id = {execution["id"]: execution for execution in outcome.executions}
    passed = {key for key, run in by_id.items() if run["status"] in ("passed", "ci") and current(run)}
    if partial:
        warnings += _partial_warnings(entries, outcome.executions, {k for k, run in by_id.items() if current(run)},
                                      outcome.discarded)
    failures = []
    for entry in entries:
        key = entry["id"]
        if key in passed:
            continue
        run = by_id.get(key)
        reason = reasons.get(key) or ("no result" if run is None else "stale" if not current(run) else "failed")
        evidence = str(ctx.store.root / run["evidence"]) if run else None
        failures.append({"id": key, "evidence": evidence, "reason": reason})
    ran_ids = [*ran, *(key for key, item in deferred.items() if "quick" in item)]
    return {"task": task_id, "status": "fail" if failures else "pass",
            "ran": ran_ids, "reused": [e["id"] for e in entries if e["id"] in passed - set(ran) - set(deferred)],
            "failed": failures, "seconds": round(time.monotonic() - started),
            "checks": updated["checks"], "acceptance": updated["acceptance"],
            "executions": outcome.executions}, warnings


def _run_verify(task_id: str, ctx: Context, only: list[str] | None,
                force: bool, shared: bool, light: dict[str, Any] | None = None) -> tuple[dict[str, Any], list[str]]:
    """`verify` once its locks are held: everything is read again, as the wait may have been long.
    Light checks (`slot = false`) run before `shared_verify`; without `shared` it refuses to run
    slot checks (`_NeedsSharedLock`)."""
    started = time.monotonic()
    task, record = _verifiable(task_id, ctx)
    cfg = task_context.task_config(ctx)
    cwd = task_context.workspace_path(record)
    entries = verification.plan(task, cfg["checks"])
    plan_digest = verification.digest(entries)

    def evidence_of_ready(report: str) -> list[str]:
        output = task_execution.evidence_dir(task_id, ctx) / "ready.txt"
        output.write_text(redact_secrets(report), encoding="utf-8")
        return [f"evidence: {output}"]

    selected = None if only is None else _selected(only, entries)
    partial = not force
    policy_hash = task_evidence.policy_digest(cfg)
    changed, untracked = git.uncommitted(cwd)
    dirty = bool(changed)
    commit = git.run(["rev-parse", "HEAD"], cwd)
    base = ctx.base()
    plan = _plan_verify(task, record, cfg, cwd, entries, selected, force, plan_digest,
                        policy_hash, changed, commit, base, ctx)
    light_execute = [*plan.light_run, *plan.light_defer_quick]
    slot_execute = [*plan.slot_run, *plan.slot_defer_quick]
    to_execute = [*light_execute, *slot_execute]
    usual_light = _usual_seconds([e for _, e in light_execute], record, ctx) if light_execute and light is None else []
    usual_slot = _usual_seconds([e for _, e in slot_execute], record, ctx) if slot_execute else []
    ws_env = task_execution.workspace_env(cwd, ctx, cfg, task_id=task_id)
    if light is None and to_execute:
        task_execution.require_ready(cfg, cwd, evidence_of_ready, env=ws_env)
    reasons: dict[str, str] = dict(light["reasons"]) if light is not None else {}  # why each execution run did not pass
    ran: dict[str, dict[str, Any]] = dict(light["ran"]) if light is not None else {}
    deferred: dict[str, dict[str, Any]] = dict(light["deferred"]) if light is not None else {}
    evidence_dir = (light["evidence_dir"] if light is not None
                    else (task_execution.evidence_dir(task_id, ctx) if to_execute or plan.to_defer else None))
    with task_execution.changed_env(base, cwd) as changed_env:
        env: dict[str, str | None] = {**task_execution.jobs_env(cfg), **ws_env, **changed_env}
        vc = _VerifyContext(task_id, ctx, cfg, cwd, commit, evidence_dir, env, ran, deferred, reasons)
        if light is None:
            _run_batch(vc, plan.light_run, plan.light_defer_quick, usual_light, _total(usual_slot))
            if reasons:
                _skip_slot_checks(vc, plan.slot_run, plan.slot_defer_quick)
            elif slot_execute and not shared:
                raise _NeedsSharedLock(_total(usual_slot), {"ran": ran, "deferred": deferred,
                                                            "reasons": reasons, "evidence_dir": evidence_dir})
            elif slot_execute:
                _run_batch(vc, plan.slot_run, plan.slot_defer_quick, usual_slot)
        else:
            _run_batch(vc, plan.slot_run, plan.slot_defer_quick, usual_slot)
    for number, entry in plan.to_defer:
        assert evidence_dir is not None
        output = evidence_dir / f"execution-{number}.txt"
        _skip_note(output, entry["command"], "left to the PR's CI (ci = true)")
        deferred[entry["id"]] = {**entry, "status": "ci", "commit": commit,
                                 "evidence": output.relative_to(ctx.store.root).as_posix()}
    after_changed, after_untracked = git.uncommitted(cwd)
    changed_during_run = git.run(["rev-parse", "HEAD"], cwd) != commit
    dirty = dirty or bool(after_changed) or changed_during_run
    for execution in [*ran.values(), *deferred.values()]:
        execution["dirty"] = dirty
    untracked = sorted(set(untracked) | set(after_untracked))
    outcome = _ApplyOutcome()
    updated = ctx.store.update_task(
        task_id,
        lambda state: _apply_verify_state(
            state, task, record, entries, plan, ran, deferred,
            commit=commit, dirty=dirty, changed_during_run=changed_during_run,
            partial=partial, plan_digest=plan_digest, policy_hash=policy_hash,
            ctx=ctx, outcome=outcome,
        ),
        "verify",
    )
    return _verify_summary(task_id, started, entries, updated, outcome, ran, deferred,
                           reasons, untracked, partial, plan.current, ctx)


def _usual_seconds(entries: list[PlanEntry], record: State, ctx: Context) -> list[float | None]:
    """How long each execution usually takes: this task's last run of it, else the median of the
    last runs of the same command in the other tasks; None without history."""

    def times(state: State | None) -> dict[tuple[Any, Any], float]:
        return {(run.get("id"), run.get("command")): run["seconds"]
                for run in (state.get("verification_runs") if state else None) or []
                if isinstance(run.get("seconds"), int | float) and run.get("status") != "not_run"
                and not run.get("timed_out")}

    own = times(record)
    others: list[dict[tuple[Any, Any], float]] = []
    keys = [(entry["id"], entry["command"]) for entry in entries]
    if any(key not in own for key in keys):
        try:  # an estimate never fails a verify
            others = [times(ctx.store.read_task(task)) for task in task_catalog.catalog(ctx, sync=False)]
        except FactoryError:
            pass
    found: list[float | None] = []
    for key in keys:
        seen = [own[key]] if key in own else [known[key] for known in others if key in known]
        found.append(statistics.median(seen) if seen else None)
    return found


def _total(seconds: list[float | None]) -> float | None:
    known = [value for value in seconds if value is not None]
    return sum(known) if len(known) == len(seconds) else None


def _selected(only: list[str], entries: list[PlanEntry]) -> set[str]:
    """The execution ids `--only` names; a check may be named without its `check:` prefix."""
    valid = [entry["id"] for entry in entries]
    selected = set()
    for name in only:
        found = name if name in valid else f"check:{name}"
        if found not in valid:
            raise FactoryError("verification_unknown_id", f"unknown --only id '{name}'; valid ids: "
                               f"{', '.join(valid)}", EXIT_USAGE, valid)
        selected.add(found)
    return selected


def _kept_runs(record: State, plan_digest: str, policy_digest: str, ctx: Context) -> dict[str, dict[str, Any]]:
    """The recorded executions a partial run can keep: none after the plan or the file policy
    changed, and never one whose evidence is gone."""
    checks = record.get("checks")
    if not checks or checks.get("plan_digest") != plan_digest or checks.get("policy_digest") != policy_digest:
        return {}
    return {run["id"]: {"dirty": checks.get("dirty", False), **run}
            for run in record.get("verification_runs", []) if task_evidence.evidence_exists(run.get("evidence"), ctx)}


def _checks_status(entries: list[PlanEntry], runs: dict[str, dict[str, Any]], current: set[str]) -> ChecksStatus:
    """`not_run`, `failed`, `stale` (a result that no longer covers the code) or `passed` (counting
    those left to CI, `ci`)."""
    project = [entry["id"] for entry in entries if entry["checks"]]
    status = {key: run["status"] for key, run in runs.items() if key in current}
    if not project or any(key not in runs or status.get(key) == "not_run" for key in project):
        return "not_run"
    if any(status.get(key) == "failed" for key in project):
        return "failed"
    return "stale" if len(status) < len(runs) else "passed"


def _partial_warnings(entries: list[PlanEntry], executions: list[dict[str, Any]], current: set[str],
                      discarded: bool) -> list[str]:
    recorded = {e["id"] for e in executions}
    missing = [entry["id"] for entry in entries if entry["id"] not in recorded]
    warnings = []
    if discarded and missing:
        warnings.append("the verification plan or file policy changed: earlier results were discarded")
    if stale := [e["id"] for e in executions if e["id"] not in current]:
        warnings.append(f"results of older code ({', '.join(stale)}): run task verify again before finishing")
    if missing:
        warnings.append(f"no result yet ({', '.join(missing)}): run task verify before finishing")
    return warnings


def _manual_ac(task_id: str, ac: str, ctx: Context) -> State:
    """The record of a started task whose `ac` is a `manual` one that can be recorded now."""
    task, record = _verifiable(task_id, ctx)
    if ac not in task["acceptance"]:
        raise FactoryError("ac_not_in_task", f"{task_id} has no {ac}", EXIT_PRECONDITION)
    if task["acceptance"][ac] != "manual":
        message = f"{ac} is verified by its command; run swfactory task verify"
        raise FactoryError("ac_not_manual", message, EXIT_PRECONDITION)
    return record


def verify_manual(task_id: str, ac: str, evidence: Path, ctx: Context,
                  by: str = "agent") -> tuple[dict[str, Any], list[str]]:
    """Record a `manual` AC with the person's or agent's evidence file."""
    record = _manual_ac(task_id, ac, ctx)
    if not evidence.is_file():
        raise FactoryError("evidence_not_found", f"{evidence} does not exist", EXIT_PRECONDITION)
    suffix = evidence.suffix
    evidence = evidence.resolve()  # a link named notes.txt can point at a key
    if is_secret_file(str(evidence)):
        message = f"{evidence.name} looks like a secret (key or .env file) and cannot be evidence"
        raise FactoryError("secret_file_refused", message, EXIT_PRECONDITION)
    target = task_execution.evidence_dir(task_id, ctx) / f"{ac}{suffix}"
    cwd = task_context.workspace_path(record)
    commit = git.run(["rev-parse", "HEAD"], cwd)
    if suffix.lower() in TEXT_EVIDENCE:
        target.write_text(redact_secrets(evidence.read_text(encoding="utf-8", errors="replace")), encoding="utf-8")
    else:
        shutil.copyfile(evidence, target)
    relative = target.relative_to(ctx.store.root).as_posix()
    changed, _ = git.uncommitted(cwd)

    def apply(state: State) -> State:
        allowed = (*task_states.WORKING, "to_merge") if record["state"] == "to_merge" else task_states.WORKING
        if state["state"] not in allowed:
            task_states.reject(state, "verify", "the task changed while attaching evidence")
        state["acceptance"][ac] = {"status": "verified", "evidence": relative, "commit": commit, "by": by,
                                   "dirty": bool(changed) or git.run(["rev-parse", "HEAD"], cwd) != commit}
        return state

    ctx.store.update_task(task_id, apply, "verify_manual")
    return {"task": task_id, "acceptance": {ac: {"status": "verified", "evidence": relative}}}, []


def refresh_manual(task_id: str, ac: str, reason: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Bind a `manual` AC's existing evidence to the current `HEAD`, recording why it still holds."""
    record = _manual_ac(task_id, ac, ctx)
    cwd = task_context.workspace_path(record)
    commit = git.run(["rev-parse", "HEAD"], cwd)
    changed, _ = git.uncommitted(cwd)
    dirty = bool(changed)
    refreshed: dict[str, Any] = {}

    def apply(state: State) -> State:
        allowed = (*task_states.WORKING, "to_merge") if record["state"] == "to_merge" else task_states.WORKING
        if state["state"] not in allowed:
            task_states.reject(state, "verify", "the task changed while refreshing evidence")
        entry = state["acceptance"].get(ac)
        old_commit = entry.get("commit") if entry else None
        if not entry or not old_commit or not task_evidence.evidence_exists(entry.get("evidence"), ctx):
            message = f"{ac} has no earlier evidence to refresh: record it with --evidence"
            raise FactoryError("evidence_not_found", message, EXIT_PRECONDITION)
        entry["previous_commit"] = old_commit
        entry["commit"] = commit
        entry["dirty"] = dirty
        entry["reason"] = reason
        entry["refreshed_at"] = now()
        refreshed.update(entry)
        return state

    ctx.store.update_task(task_id, apply, "refresh_manual")
    data = {"task": task_id, "acceptance": {ac: json.loads(redact_secrets(json.dumps(refreshed)))}}
    return data, [task_execution.UNCOMMITTED_VERIFY] if dirty else []


def acceptance_summary(entries: dict[str, Any]) -> dict[str, Any]:
    """Criteria verified here, out of all; those left to the PR's CI are not pending."""
    status = {ac: entry.get("status") for ac, entry in entries.items()}
    return {"verified": sum(s == "verified" for s in status.values()),
            "deferred": sum(s == "deferred" for s in status.values()),
            "total": len(status),
            "pending": [ac for ac, s in status.items() if s not in ("verified", "deferred")]}


def compact_verify(data: dict[str, Any]) -> dict[str, Any]:
    """`task verify` after a run; `--manual` and `--refresh` are left as they are."""
    if "executions" not in data:
        return data
    out: dict[str, Any] = {
        "status": data["status"], "ran": data["ran"], "reused": data["reused"],
        "failed": [{"id": f["id"], "evidence": f["evidence"]} for f in data["failed"]],
        "seconds": data["seconds"],
    }
    if data.get("quick"):
        out["quick"] = True
    if "acceptance" in data:
        out["acceptance"] = acceptance_summary(data["acceptance"])
    return out


def _format_failed(failed: list[dict[str, Any]], label: str) -> str:
    return ", ".join(
        f"{f['id'].removeprefix('check:')} ({f['reason']})"
        + (f" — {label}: {f['evidence']}" if f["evidence"] else "")
        for f in failed
    )


def verify_line(data: Mapping[str, Any]) -> str | None:
    """The one line a person reads after `task verify`; None for `--manual` and `--refresh`."""
    if "executions" not in data:
        return None
    if data.get("quick"):
        if data["status"] == "pass":
            return (f"{data['task']} verify --quick: PASS — ran {len(data['ran'])} checks "
                    f"(no evidence recorded); {data['seconds']} s")
        return f"{data['task']} verify --quick: FAIL {_format_failed(data['failed'], 'log')}"
    ac = acceptance_summary(data["acceptance"])
    criteria = f"AC {ac['verified']}/{ac['total']} verified"
    if deferred := ac["deferred"]:
        criteria += f", {deferred} left to CI"
    if ac["pending"]:
        criteria += f" (pending: {', '.join(ac['pending'])})"
    if data["status"] == "pass":
        return (f"{data['task']} verify: PASS — ran {len(data['ran'])}, reused {len(data['reused'])} checks; "
                f"{criteria}; {data['seconds']} s")
    return f"{data['task']} verify: FAIL {_format_failed(data['failed'], 'evidence')}; {criteria}"
