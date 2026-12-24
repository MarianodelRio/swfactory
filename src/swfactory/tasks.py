"""Task lifecycle.

Raises FactoryError with these codes:
- invalid_transition (EXIT_PRECONDITION): the action is not allowed from the task's state.
- task_not_found (EXIT_PRECONDITION): no approved change has a task with that id.
- task_not_ready (EXIT_PRECONDITION): claim of a task that is not `ready` (the reason is given).
- approval_not_on_base (EXIT_PRECONDITION): the approval commit is not on the base branch.
- task_claimed (EXIT_CONFLICT): the task is already claimed (from swfactory.state).
- already_launched (EXIT_CONFLICT): the current attempt already has a lead agent, or a launch
  whose result is unknown.
- launch_unconfirmed (EXIT_UNAVAILABLE): Orca did not answer a launch; an agent may have started.
- task_not_started (EXIT_PRECONDITION): the task has no state yet (it was never claimed).
- approval_not_valid (EXIT_PRECONDITION): unblock while the change's approval is not valid.
- evidence_not_found / ac_not_in_task / ac_not_manual / secret_file_refused (EXIT_PRECONDITION): bad
  `verify --manual`.
- verification_unknown_id (EXIT_USAGE): `verify --only` names no execution; `details` lists the ids.
- manual_evidence_stale (EXIT_PRECONDITION): a review while a `manual` AC's evidence is
  missing or stale; `details` lists the ids (from swfactory.reviews).
- review_invalid (EXIT_PRECONDITION): the reviewer JSON does not follow the reviewer JSON contract.
- agent_missing (EXIT_USAGE): `task launch` without `--agent` and without `agents.lead` in the config.
- review_agent_missing (EXIT_USAGE): a review without `--agent`, a recorded reviewer or lead.
- gates_not_met (EXIT_PRECONDITION): `finish` with closing criteria unmet; `details` lists them.
- workspace_not_clean (EXIT_PRECONDITION): `task cleanup` of a workspace with uncommitted files, or `task update`
  with uncommitted changes (or a merge in progress).
- workspace_in_use (EXIT_PRECONDITION): `task cleanup` of a workspace where an agent (lead, reviewer, subagent)
  is still running; `details` lists them.
- archive_hook_failed (EXIT_PRECONDITION): `task cleanup` refused because the repo's archive hook failed.
- checks_missing (EXIT_PRECONDITION): `swfactory check` without any check configured.
- not_merged (EXIT_PRECONDITION): `task merged` for a task that is neither waiting to be merged nor done.
- session_alive (EXIT_PRECONDITION): `recover --confirm` while Orca says the agent is alive.
- workspace_missing (EXIT_PRECONDITION): `recover --confirm` or `task update` when the workspace no longer
  exists.
- feedback_missing (EXIT_USAGE): `task rework` without feedback.
- already_merged (EXIT_PRECONDITION): `task rework` of a task whose work was already merged.
- category_unknown (EXIT_PRECONDITION): `task approve-category` names no category in `approvals.categories`.
Plus the codes of factory.orca (Orca unavailable, not local, ...) and factory.models (model_unknown, ...).
"""

from __future__ import annotations

import contextlib
import copy
import datetime
import fnmatch
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, NoReturn

from swfactory import (
    activity,
    agents,
    config,
    design,
    design_model,
    file_policy,
    freshness,
    git,
    landing,
    language,
    launcher,
    limits,
    locks,
    models,
    orca,
    planning,
    replies,
    review_policy,
    reviews,
    runner,
    runs,
    sensitive,
    spawn,
    sync,
    system,
    terminals,
    verification,
    workspaces,
)
from swfactory import memory as project_memory
from swfactory.output import (
    EXIT_CONFLICT,
    EXIT_PRECONDITION,
    EXIT_UNAVAILABLE,
    EXIT_USAGE,
    FAILURE_LINES,
    FactoryError,
    is_secret_file,
    mask_secrets,
)
from swfactory.state import State, TaskStore, iso, now, parse

# Reasons for `blocked` that the CLI sets itself; any other text comes from `task block --reason`.
TEXT_EVIDENCE = (".txt", ".log", ".md", ".json")  # evidence stored masked; anything else is copied as is
PAUSED = "paused"
DESIGN_CHANGED = "design_changed"
DESIGN_CHANGE_REQUESTED = "design_change_requested"
DESIGN_BLOCK_REASONS = (DESIGN_CHANGED, DESIGN_CHANGE_REQUESTED)
BLOCK_SUGGESTIONS = ("continue", "set_aside", "change_design")
REVIEW_NOT_CONVERGING = "review_not_converging"

# (state, action) -> next state. `block` records the previous state in
# `blocked_from`; `unblock` and `reapprove` return to it. The callers check the conditions
# that are not about states: a valid approval for `unblock`, liveness for `recover`.
TRANSITIONS: dict[tuple[str, str], str] = {
    ("ready", "claim"): "in_progress",  # swfactory task claim
    ("interrupted", "recover"): "in_progress",  # swfactory task recover --confirm
    ("in_progress", "recover"): "in_progress",  # only when liveness is unknown
    ("in_review", "recover"): "in_progress",  # also only when unknown; the new lead reviews again
    ("blocked", "recover"): "in_progress",  # a new agent takes over (not for design_changed)
    ("interrupted", "resume"): "in_progress",  # swfactory task resume: continue the lead's session
    ("in_progress", "resume"): "in_progress",  # lead run finished before status marked it interrupted
    ("in_review", "resume"): "in_review",  # its reviews go on, and count
    ("in_progress", "submit"): "in_review",  # swfactory task review
    ("in_progress", "finish"): "to_merge",  # swfactory task finish (closing gates)
    ("in_review", "finish"): "to_merge",
    ("to_merge", "merged"): "done",  # sync saw it in the base branch, or the person said so
    ("to_merge", "rework"): "in_progress",  # swfactory task rework: the person requests changes
    ("done", "unmerged"): "to_merge",  # a task finished before `to_merge` existed, not merged yet
    ("in_progress", "block"): "blocked",  # task block, a read pause note, a design change
    ("in_review", "block"): "blocked",  # also a review that does not converge
    ("interrupted", "block"): "blocked",  # a design change
    ("in_progress", "interrupt"): "interrupted",  # status/recover: the lead agent finished
    ("in_review", "interrupt"): "interrupted",  # before finish, while the reviews run
}
RETURNS = {"unblock", "reapprove"}
# States that a design change blocks.
BLOCKED_BY_DESIGN_CHANGE = ("in_progress", "in_review", "interrupted")


def transition(task: State, action: str, current: str | None = None, reason: str | None = None) -> State:
    """Return a copy of `task` after `action`. `current` is the computed state (`pending` or
    `ready`) of a task that has no stored state yet; a stored state always wins."""
    state: str = task["state"] or current or ""
    result = copy.deepcopy(task)

    if state == "blocked" and action in (*RETURNS, "recover") and task.get("blocked_reason") == limits.REASON:
        # The limit it comes back from is not applied again; only a later one is.
        result.update(limit_ack=(task.get("limit") or {}).get("seen_at"), limit=None)

    if action in RETURNS and state == "blocked":
        if action == "reapprove" and task["blocked_reason"] not in DESIGN_BLOCK_REASONS:
            _reject(task, action, f"it is blocked for '{task['blocked_reason']}', not by a design change")
        result.update(state=task["blocked_from"], blocked_reason=None, blocked_from=None)
        result.pop("blocked_suggestion", None)
        result.pop("blocked_detail", None)
        return result

    target = TRANSITIONS.get((state, action))
    if target is None:
        _reject(task, action, f"not allowed from '{state}'")
    if state == "blocked" and action == "recover":
        if task["blocked_reason"] in DESIGN_BLOCK_REASONS:
            _reject(task, action, "it is blocked by a design change: approve the design again first")
        result.update(blocked_reason=None, blocked_from=None)
        result.pop("blocked_suggestion", None)
        result.pop("blocked_detail", None)
    if action == "block":
        if not reason:
            _reject(task, action, "a reason is required")
        result.update(blocked_reason=reason, blocked_from=state)
        result.pop("blocked_suggestion", None)
        result.pop("blocked_detail", None)
    result["state"] = target
    return result


def _reject(task: State, action: str, why: str) -> NoReturn:
    message = f"cannot {action} {task['task']}: {why}"
    if task.get("state") == "blocked" and action not in ("unblock", "reapprove", "recover", "block"):
        message += (f" (blocked: {task.get('blocked_reason')}). If the person resumed the work, they unblock it "
                    f"first: swfactory task unblock {task['task']}")
    blocked = task.get("state") == "blocked" and action not in ("unblock", "reapprove", "recover", "block")
    command = "unblock" if blocked else "show"
    raise FactoryError("invalid_transition", message, EXIT_PRECONDITION,
                       next=f"swfactory task {command} {task['task']}")


def _tell_reapproved_lead(task_id: str, record: State, store: TaskStore,
                          change_id: str | None, ctx: Context | None) -> str | None:
    change = change_id or task_id.rsplit(".", 1)[0]
    text = (f"The design of {change} was changed and approved again. "
            f"Read it again (swfactory design show {change}), then continue this task.")
    attempts = record.get("attempts") or []
    run_id = attempts[-1].get("run") if attempts else None
    try:
        if run_id and runs.liveness_of(store.root, str(run_id)) == "alive":
            receipt = replies.send(
                store.root,
                lambda: ctx or Context(store.root.parent.parent, store),
                str(run_id),
                text,
                "note",
                "factory",
            )
            store.update_task(task_id, lambda s: {**s, "lead_told": {**receipt, "at": now()}}, "lead_told")
        else:
            note_ctx = ctx or Context(store.root.parent.parent, store)
            note(task_id, text, False, note_ctx)
    except (FactoryError, OSError):
        return f"lead_not_told: {task_id}"
    return None


def sync_with_design(task_ids: list[str], approved: bool, store: TaskStore,
                     change_id: str | None = None, ctx: Context | None = None) -> list[str]:
    """Keep the approved tasks of a change in step with its design: while the design does not match its
    approval, tasks in progress are blocked (`design_changed`); once it matches again (re-approval
    or a reverted edit), those tasks return to their previous state and their leads are told.
    `done` tasks are not touched."""
    warnings: list[str] = []
    for task_id in task_ids:
        stored = store.read_task(task_id)
        if stored is None:
            continue
        if not approved and stored["state"] in BLOCKED_BY_DESIGN_CHANGE:
            block_fn = _if_state(BLOCKED_BY_DESIGN_CHANGE, "block", DESIGN_CHANGED)
            store.update_task(task_id, block_fn, "design_changed")
        elif approved and stored["state"] == "blocked" and stored.get("blocked_reason") in DESIGN_BLOCK_REASONS:
            updated = store.update_task(task_id, _if_state(("blocked",), "reapprove", None), "reapproved")
            if updated["state"] != "blocked":
                warning = _tell_reapproved_lead(task_id, updated, store, change_id, ctx)
                if warning:
                    warnings.append(warning)
    return warnings


def _require(task: State, states: tuple[str, ...], action: str) -> None:
    if task["state"] not in states:
        _reject(task, action, f"it is {task['state']}")


def _if_state(states: tuple[str, ...], action: str, reason: str | None) -> Callable[[State], State]:
    """A transition applied inside the task lock only if the state is still one of `states`."""

    def apply(task: State) -> State:
        if task["state"] not in states:
            return task
        if action == "reapprove" and task["blocked_reason"] not in DESIGN_BLOCK_REASONS:
            return task
        return transition(task, action, reason=reason)

    return apply


class Context:
    """What computing task states needs: the main checkout (owner of the approved changes and the
    shared state) and the base branch, worked out once and only when a dependency needs it."""

    def __init__(self, main_checkout: Path, store: TaskStore) -> None:
        self.main_checkout = main_checkout
        self.changes_dir = main_checkout / ".factory" / "changes"
        self.store = store
        self._base: str | None = None
        self._base_error: str | None = None
        self._accounts: dict[str, Any] | None = None

    def accounts(self) -> dict[str, Any]:
        """Orca's accounts and their usage, read once; {} when Orca cannot say."""
        if self._accounts is None:
            self._accounts = orca.accounts()
        return self._accounts

    def use_accounts(self, accounts: dict[str, Any]) -> None:
        self._accounts = accounts

    def use_base(self, base: str) -> None:
        self._base = base

    def base(self) -> str | None:
        if self._base is None and self._base_error is None:
            try:
                cfg = config.load_config(self.main_checkout / ".factory" / "config.toml")
                self._base = workspaces.base_branch(self.main_checkout, cfg["git"].get("base"))
            except FactoryError as exc:
                self._base_error = exc.message
        return self._base

    def base_or_raise(self) -> str:
        """The base branch, or the error that says why it is not known."""
        if (base := self.base()) is None:
            raise FactoryError("base_branch_unknown", self.base_error(), EXIT_PRECONDITION)
        return base

    def known_base(self) -> str | None:
        """The base branch if it was already read; never asks Orca."""
        return self._base

    def base_error(self) -> str:
        return self._base_error or ""


def catalog(ctx: Context, sync: bool = True) -> dict[str, dict[str, Any]]:
    """Every task of every approved, not rejected change: id -> task definition plus `change`
    and whether the change's approval is still valid. Syncs each change with its design first,
    unless `sync` is False (read-only views)."""
    tasks: dict[str, dict[str, Any]] = {}
    for change_id, folder in design_model.change_folders(ctx.changes_dir):
        tasks_file = folder / "tasks.yaml"
        if not tasks_file.exists() or (folder / "rejection.json").exists():
            continue
        approval = design_model.approval_of(folder)
        current = design_model.digest((folder / "design.md").read_text(encoding="utf-8"))
        approved = approval is not None and approval.get("design_digest") == current
        data = design_model.load_yaml(tasks_file.read_text(encoding="utf-8")) or {}
        if sync and approval is not None:
            sync_with_design([str(task["id"]) for task in data.get("tasks", [])], approved, ctx.store,
                             change_id=change_id, ctx=ctx)
        for task in data.get("tasks", []):
            tasks[str(task["id"])] = {**task, "change": change_id, "approved": approved,
                                      "design": f".factory/changes/{folder.name}/design.md",
                                      "design_path": str(folder / "design.md")}
    return tasks


def _base_name(ctx: Context, ask: bool) -> str:
    """The base branch for a message; without `ask`, only if Orca was already asked."""
    return (ctx.base() if ask else ctx.known_base()) or "the base branch"


def view(task: dict[str, Any], ctx: Context, ask: bool = True) -> dict[str, Any]:
    """The task with its state and the reason it is not ready. Without `ask`, Orca is not asked
    for the base branch's name."""
    record = ctx.store.read_task(task["id"])
    state, reason = (record["state"], record.get("blocked_reason")) if record else _computed(task, ctx, ask)
    workspace = (record or {}).get("workspace") or {}
    return {
        "id": task["id"],
        "title": task["title"],
        "change": task["change"],
        "state": state,
        "reason": reason,
        "depends_on": task.get("depends_on", []),
        "workspace": str(workspaces.path_of(workspace)) if workspace else None,
        "branch": workspace.get("branch"),
    }


def _computed(task: dict[str, Any], ctx: Context, ask: bool = True) -> tuple[str, str | None]:
    """`pending` or `ready` for a task without a state file: approval valid and every dependency
    `done` (merged into the base branch)."""
    if not task["approved"]:
        return "pending", f"{task['change']} is awaiting approval"
    for dep in task.get("depends_on", []):
        record = ctx.store.read_task(dep)
        if record is not None and record["state"] == "to_merge":
            return "pending", f"waiting for {dep} to be merged into {_base_name(ctx, ask)}"
        if record is None or record["state"] != "done":
            return "pending", f"waiting for {dep} to be done"
    return "ready", None


def _merged(record: State, base: str, cwd: Path) -> str | None:
    """When the task's last commit reached the base branch (local or remote), or None if it has not
    (a squashed or rebased merge has not: the pull request's state tells those). Now if git cannot
    tell, or for a task without commits of its own, which has no merge to date."""
    branch = (record.get("workspace") or {}).get("branch")
    tip = branch if branch and git.ref_exists(branch, cwd) else (record.get("commits") or [None])[-1]
    if not tip:
        return None
    targets = [ref for ref in (f"origin/{base}", base) if git.ref_exists(ref, cwd)]
    found = next((ref for ref in targets if git.is_ancestor(tip, ref, cwd)), None)
    if not found:
        return None
    return (git.merged_at(tip, found, cwd) if record.get("commits") else None) or now()


def _pr_call(record: State, call: Callable[[int], dict[str, Any]]) -> dict[str, Any] | None:
    """What GitHub says of the task's pull request; None without one or without a usable `gh`."""
    pull_request = record.get("pull_request")
    if not pull_request:
        return None
    try:
        return call(int(pull_request["number"]))
    except FactoryError:
        return None


def _pull_request_state(record: State, ctx: Context) -> dict[str, Any] | None:
    return _pr_call(record, lambda number: git.pr_state(number, ctx.main_checkout))


def _merge_status(record: State, base: str | None, ctx: Context) -> tuple[bool, str | None, bool]:
    """(merged, when, pull request closed without merging) for a finished task: merged if its pull
    request is (GitHub knows about squash and rebase merges) or if its commits are in the base."""
    state = _pull_request_state(record, ctx)
    if state and state.get("state") == "MERGED":
        return True, state.get("mergedAt") or now(), False
    if base and (when := _merged(record, base, ctx.main_checkout)):
        return True, when, False
    return False, None, bool(state and state.get("state") == "CLOSED")


def record_merges(ctx: Context) -> list[str]:
    """Move each `to_merge` task whose work reached the base branch to `done`. A task finished
    before `to_merge` existed (`done` without `merged_at`) gets its merge date, or goes back to
    `to_merge` if it is not merged yet. Returns warnings (never raises for one task)."""
    warnings: list[str] = []
    if ctx.base() is None:
        return [f"cannot check which tasks are merged: {ctx.base_error()}"] + retry_cleanups(ctx)
    for path in sorted(ctx.store.root.glob("*.events.jsonl")) if ctx.store.root.is_dir() else []:
        task_id = path.name.removesuffix(".events.jsonl")
        record = ctx.store.read_task(task_id)
        if record is None or not (record["state"] == "to_merge"
                                  or (record["state"] == "done" and not record.get("merged_at"))):
            continue
        try:
            merged, when, closed = _merge_status(record, ctx.base(), ctx)
        except FactoryError as exc:
            warnings.append(f"cannot tell whether {task_id} is merged: {exc.message}")
            continue
        warnings += _apply_merge(task_id, record["state"], merged, when, closed, ctx)
    from swfactory import quick
    warnings += quick.record_merges(ctx)
    warnings += retry_cleanups(ctx)
    return warnings


def check_pull_request(task_id: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Ask GitHub now whether the pull request of a `to_merge` task was merged, and record the merge
    (or its closing) if so. Only GitHub's answer moves the task: a missing or failing `gh` raises
    (`gh_unavailable`, `gh_failed`, `gh_timeout`) and changes nothing."""
    record = ctx.store.read_task(task_id)
    pull_request = (record or {}).get("pull_request") or {}
    if record is None or record["state"] != "to_merge" or not pull_request.get("number"):
        raise FactoryError("precondition_failed", f"{task_id} is not waiting for a pull request to be merged",
                           EXIT_PRECONDITION)
    number = int(pull_request["number"])
    found = git.pr_state(number, ctx.main_checkout)
    state = found.get("state")
    merged, closed = state == "MERGED", state == "CLOSED"
    warnings = _apply_merge(task_id, "to_merge", merged, (found.get("mergedAt") or now()) if merged else None,
                            closed, ctx) if merged or closed != bool(pull_request.get("closed")) else []
    return {"task": task_id, "pull_request": number, "state": state, "merged": merged}, warnings


def _apply_merge(task_id: str, state: str, merged: bool, when: str | None, closed: bool,
                 ctx: Context) -> list[str]:
    def apply(current: State) -> State:
        if current["state"] != state:
            return current  # something else changed it meanwhile
        if merged:
            if current["state"] == "to_merge":
                current = transition(current, "merged")
            current["merged_at"] = when
        elif current["state"] == "done":
            current = transition(current, "unmerged")
        if current.get("pull_request"):
            current["pull_request"]["closed"] = closed
        return current

    previous = ctx.store.read_task(task_id) or {}
    if merged:
        record = ctx.store.update_task(task_id, apply, "merged")
    elif state == "done" or (previous.get("pull_request") or {}).get("closed", False) != closed:
        record = ctx.store.update_task(task_id, apply, "awaiting_merge" if state == "done" else "pr_closed")
    else:
        return []
    workspace = record.get("workspace")
    task = catalog(ctx, sync=False).get(task_id)
    warnings = []
    if workspace and task:
        warnings += orca.update_card(workspaces.path_of(workspace), task_id, task["title"], record["state"],
                                     card_detail(record))
    if merged and state == "to_merge":
        warnings += _after_merge(task_id, record, ctx)
    return warnings


DEPLOY_STATUSES = ("succeeded", "pending", "failed", "rolled_back")
DEPLOY_SETTLED = ("succeeded", "failed", "rolled_back")
DEPLOY_CHECK_SECONDS = 60


def record_deploys(ctx: Context) -> list[str]:
    """Observe, for each merged (`done`) task, every environment's `deploy_check` and record its
    result under `deploy`. swfactory never deploys anything: the repo's own read-only command
    reports. Only environments without a settled fact for the task are checked here (`task
    check-deploy` always checks again). Returns warnings (never raises, never blocks)."""
    environments = [env for env in _config(ctx)["environments"] if env.get("deploy_check")]
    if not environments or not ctx.store.root.is_dir():
        return []
    warnings: list[str] = []
    for path in sorted(ctx.store.root.glob("*.events.jsonl")):
        task_id = path.name.removesuffix(".events.jsonl")
        record = ctx.store.read_task(task_id)
        if record is None or record["state"] != "done":
            continue
        warnings += _check_deploys(task_id, record, environments, False, ctx)[1]
    return warnings


def _check_deploys(task_id: str, record: State, environments: list[dict[str, Any]], recheck: bool,
                   ctx: Context) -> tuple[list[str], list[str]]:
    """Run the deploy checks of `environments` for one merged task; (environments recorded,
    warnings). A check that cannot run or prints no usable JSON is a gap: nothing is written."""
    checked: list[str] = []
    warnings: list[str] = []
    head: str | None = None
    for env in environments:
        name = env["name"]
        previous = (record.get("deploy") or {}).get(name) or {}
        if not recheck and previous.get("status") in DEPLOY_SETTLED:
            continue
        # No merged SHA is stored (a squash merge makes a new one): the base branch's head when first
        # checked stands for it, and is kept so later checks ask about the same commit.
        sha = previous.get("checked_sha") or head or _base_head(ctx)
        if not sha:
            return checked, warnings + [f"cannot check the deploys of {task_id}: {ctx.base_error() or 'no base'}"]
        head = head or sha
        fact = _run_deploy_check(env, sha, ctx.main_checkout)
        if fact is None:
            warnings.append(f"the deploy check of {name} gave no usable result for {task_id}: not recorded")
            continue
        checked.append(name)
        if {k: v for k, v in fact.items() if k != "checked_at"} == \
                {k: v for k, v in previous.items() if k != "checked_at"}:
            continue  # the same fact again: nothing to write

        def apply(current: State, name: str = name, fact: dict[str, Any] = fact) -> State:
            if current["state"] != "done":
                return current  # something else changed it meanwhile
            current["deploy"] = {**(current.get("deploy") or {}), name: fact}
            return current

        ctx.store.update_task(task_id, apply, "deploy_observed")
    return checked, warnings


def _base_head(ctx: Context) -> str | None:
    base = ctx.base()
    for ref in (f"origin/{base}", base) if base else ():
        if git.ref_exists(ref, ctx.main_checkout):
            return git.run(["rev-parse", ref], ctx.main_checkout)
    return None


def _run_deploy_check(env: dict[str, Any], sha: str, cwd: Path) -> dict[str, Any] | None:
    """Run one environment's `deploy_check` with `{sha}` and `{environment}` filled in. It must
    exit 0 and print `{"status", "sha", "checked_at"}`; anything else is None (no fact)."""
    if system.shell_only(env["deploy_check"]):
        return None  # `a && b` would run `a` with literal arguments
    try:
        command = system.command_line(env["deploy_check"])
        if isinstance(command, list):
            command = [arg.replace("{sha}", sha).replace("{environment}", env["name"]) for arg in command]
        else:
            command = command.replace("{sha}", sha).replace("{environment}", env["name"])
        done = subprocess.run(command, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=DEPLOY_CHECK_SECONDS)
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    try:
        output = json.loads(done.stdout)
    except json.JSONDecodeError:
        return None
    if not isinstance(output, dict) or output.get("status") not in DEPLOY_STATUSES:
        return None
    reported_sha, checked_at = output.get("sha"), output.get("checked_at")
    return {"status": output["status"], "sha": reported_sha if isinstance(reported_sha, str) else None,
            "checked_at": checked_at if isinstance(checked_at, str) else now(), "checked_sha": sha,
            "source": f"environments.{env['name']}.deploy_check"}


def check_deploy(task_id: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """`task check-deploy`: run every environment's deploy check for one merged task now, and
    report each environment's `deploy_command` (never run) for the commit checked."""
    _, record = _started(task_id, ctx)
    if record["state"] != "done":
        raise FactoryError("not_merged", f"{task_id} is {record['state']}: only a merged (done) task is deployed",
                           EXIT_PRECONDITION)
    declared = _config(ctx)["environments"]
    environments = [env for env in declared if env.get("deploy_check")]
    checked: list[str] = []
    warnings: list[str] = []
    if environments:
        checked, warnings = _check_deploys(task_id, record, environments, True, ctx)
        record = ctx.store.read_task(task_id) or record
    else:
        warnings.append("no environment in .factory/config.toml has a deploy_check")
    data = {"task": task_id, "checked": checked, "deploy": record.get("deploy") or {}}
    commands = _deploy_commands(record, declared, ctx)
    if commands:
        data["deploy_commands"] = commands
    return data, warnings


def _deploy_commands(record: State, environments: list[dict[str, Any]], ctx: Context) -> dict[str, str]:
    """Each environment's `deploy_command` for a merged task: `{sha}` is the commit its deploy was
    checked for (or the base head), `{ref}` the base branch. Unknown values stay as written."""
    declared = [env for env in environments if env.get("deploy_command")]
    if not declared:
        return {}
    head, ref = _base_head(ctx), ctx.base()
    return {env["name"]: config.fill_deploy_command(
        env["deploy_command"], ((record.get("deploy") or {}).get(env["name"]) or {}).get("checked_sha") or head, ref)
        for env in declared}


def _record_merge_warnings(task_id: str, warnings: list[str], ctx: Context) -> None:
    """Keep merge warnings on the task record via the state store, without duplicating existing ones."""
    if not warnings:
        return
    record = ctx.store.read_task(task_id)
    if record is None:
        return
    existing = list(record.get("merge_warnings") or [])
    if not any(w not in existing for w in warnings):
        return

    def apply(state: State) -> State:
        merged = list(dict.fromkeys([*(state.get("merge_warnings") or []), *warnings]))
        return {**state, "merge_warnings": merged}

    ctx.store.update_task(task_id, apply, "merge_warnings")


def _try_auto_cleanup(task_id: str, ctx: Context) -> list[str]:
    """Close ended agents' terminals and clean up when `git.cleanup` is `always`. Never closes a
    terminal while any run of the task is still alive; never raises."""
    if alive := workspace_in_use(task_id, ctx):
        return [f"the workspace of {task_id} was kept: {_in_use_refusal(task_id, alive).message}"]
    task_runs = runs.list_runs(ctx.store.root, {"kind": "task", "id": task_id})
    seen_terminals: set[tuple[str, str]] = set()
    for run in task_runs:
        terminal = run.get("terminal") or {}
        opener_name = str(terminal.get("opener") or "orca")
        ref = terminal.get("ref")
        if not ref or opener_name == "manual":
            continue
        key = (opener_name, str(ref))
        if key not in seen_terminals:
            seen_terminals.add(key)
            spawn.close(run)
    try:
        return cleanup(task_id, ctx)[1]
    except FactoryError as exc:
        return [f"the workspace of {task_id} was kept: {exc.message}"]


def _after_merge(task_id: str, record: State, ctx: Context) -> list[str]:
    """Tidy up after a merge: delete the remote branch, and remove the workspace and the local
    branch when `git.cleanup` is `always` (with `ask`, the person is asked)."""
    warnings: list[str] = []
    branch = (record.get("workspace") or {}).get("branch")
    if branch and git.ref_exists(f"origin/{branch}", ctx.main_checkout):
        try:
            git.delete_remote_branch(branch, ctx.main_checkout)
        except FactoryError as exc:
            warnings.append(f"the remote branch {branch} was not deleted: {exc.message}")
    if _config(ctx)["git"]["cleanup"] == "always":
        warnings += _try_auto_cleanup(task_id, ctx)
    if warnings:
        _record_merge_warnings(task_id, warnings, ctx)
    return warnings


def _archive(task_id: str, record: State, ctx: Context, ignore_hook_failure: bool) -> str | None:
    """Run the archive hook in the workspace. A failure refuses the removal unless `ignore_hook_failure`;
    then it is returned as the text of what failed, else None."""
    command = workspaces.hook(ctx.main_checkout, _config(ctx), "archive")
    if not command:
        return None
    path = workspace_path(record)
    env = workspaces.hook_env(ctx.main_checkout, path, str(record["workspace"]["branch"]))
    done = workspaces.run_hook(command, path, env, workspaces.ARCHIVE_TIMEOUT)
    if done.exit_code == 0:
        return None
    why = (f"did not end in {workspaces.ARCHIVE_TIMEOUT} seconds" if done.exit_code is None
           else f"failed (exit {done.exit_code})")
    if not ignore_hook_failure:
        message = (f"the archive hook {why}, so the workspace of {task_id} was kept. Fix the cause and run "
                   f"`swfactory task cleanup {task_id}` again, or add --ignore-hook-failure to remove it anyway. "
                   f"{done.output.strip()}")
        raise FactoryError("archive_hook_failed", message, EXIT_PRECONDITION)
    return done.output.strip() or why


def workspace_in_use(task_id: str, ctx: Context) -> list[dict[str, Any]]:
    """The agents of a task (lead, reviewer, subagents...) whose process is still alive: removing the
    workspace under them would break them. Read-only."""
    return [{"run": run["id"], "role": run["role"], "provider": run["provider"]}
            for run in runs.list_runs(ctx.store.root, {"kind": "task", "id": task_id})
            if runs.liveness(run) == "alive"]


def _in_use_refusal(task_id: str, alive: list[dict[str, Any]]) -> FactoryError:
    who = ", ".join(f"the {a['role']} ({a['provider']})" if a.get("provider") else f"the {a['role']}" for a in alive)
    return FactoryError("workspace_in_use", f"{who} of {task_id} still {'runs' if len(alive) == 1 else 'run'} in its "
                        "workspace: close or stop it first", EXIT_PRECONDITION,
                        [f"{a['role']} {a['run']}" for a in alive])


def cleanup_preview(task_id: str, ctx: Context) -> dict[str, Any]:
    """What `cleanup` would remove, for the board to show before the person agrees, and `refusal` when it
    would be refused now. Changes nothing and does not run the archive hook."""
    _, record = _started(task_id, ctx)
    if record["state"] != "done":
        _reject(record, "clean up", f"it is {record['state']}; only a merged (done) task is cleaned up")
    path = workspace_path(record)
    branch = (record.get("workspace") or {}).get("branch")
    present = path.is_dir()
    leftovers = git.run(["status", "--porcelain"], path).splitlines() if present else []
    ignored = git.ignored_paths(path) if present else []
    refusal: dict[str, Any] | None = None
    alive = workspace_in_use(task_id, ctx)
    if alive:
        error = _in_use_refusal(task_id, alive)
        refusal = {"code": error.code, "message": error.message, "details": [f"{a['role']} {a['run']}" for a in alive]}
    elif leftovers:
        refusal = {"code": "workspace_not_clean", "message": f"the workspace of {task_id} has uncommitted files: "
                   "commit or discard them first", "details": leftovers[:20]}
    hook = bool(present and workspaces.hook(ctx.main_checkout, _config(ctx), "archive"))
    steps = [f"Run the archive hook, then remove the workspace {path}." if hook else
             f"Remove the workspace {path}." if present else f"Forget the workspace {path} (the folder is gone)."]
    if branch:
        steps.append(f"Delete the local branch {branch} (the merge is on the base branch).")
    return {"task": task_id, "state": record["state"], "path": str(path), "workspace_present": present,
            "branch": branch, "archive_hook": hook,
            "uncommitted": leftovers[:20], "uncommitted_count": len(leftovers),
            "ignored": ignored[:5], "ignored_count": len(ignored), "refusal": refusal, "steps": steps}


def cleanup(task_id: str, ctx: Context, keep: bool = False,
            ignore_hook_failure: bool = False) -> tuple[dict[str, Any], list[str]]:
    """Remove a merged task's workspace and its local branch (or, with `keep`, record that the
    person keeps them). Refused while an agent still runs in the workspace (`workspace_in_use`), while it
    has uncommitted or untracked files, and when the
    repo's archive hook fails (unless `ignore_hook_failure`)."""
    _, record = _started(task_id, ctx)
    if record["state"] != "done":
        _reject(record, "clean up", f"it is {record['state']}; only a merged (done) task is cleaned up")
    if keep:
        ctx.store.update_task(task_id, lambda s: {**s, "cleanup": "kept"}, "cleanup_kept")
        return {"task": task_id, "kept": True}, []
    workspace = record.get("workspace") or {}
    path = workspace_path(record)
    if alive := workspace_in_use(task_id, ctx):
        raise _in_use_refusal(task_id, alive)
    if path.is_dir():
        leftovers = git.run(["status", "--porcelain"], path).splitlines()
        if leftovers:
            raise FactoryError("workspace_not_clean", f"the workspace of {task_id} has uncommitted files",
                               EXIT_PRECONDITION, leftovers[:20])
        waived = _archive(task_id, record, ctx, ignore_hook_failure)
        workspaces.remove(path, ctx.main_checkout)
    else:
        waived = None
        workspaces.remove(path, ctx.main_checkout)  # forgets a folder that was deleted by hand
    warnings: list[str] = []
    if waived:
        warnings.append(f"the archive hook of {task_id} failed and was ignored: what it should have removed "
                        f"may be left behind ({waived})")
    branch = workspace.get("branch")
    if branch and git.ref_exists(f"refs/heads/{branch}", ctx.main_checkout):
        try:
            git.run(["branch", "-q", "-D", branch], ctx.main_checkout)
        except FactoryError as exc:
            warnings.append(f"the local branch {branch} was kept: {exc.message}")

    def finish_cleanup(state: State) -> State:
        kept_prefix = f"the workspace of {task_id} was kept:"
        remaining = [w for w in (state.get("merge_warnings") or []) if not w.startswith(kept_prefix)]
        updated = {**state, "cleanup": "done"}
        if remaining:
            updated["merge_warnings"] = remaining
        else:
            updated.pop("merge_warnings", None)
        return updated

    ctx.store.update_task(task_id, finish_cleanup, "cleanup")
    data = {"task": task_id, "workspace_removed": not path.is_dir(), "branch": branch}
    if waived:
        data["archive_hook_failed"] = True
    return data, warnings


def cleanup_pending(record: State | None, cfg: dict[str, Any]) -> bool:
    """A merged task whose workspace is still there and cleanup has not finished or been declined."""
    return (record is not None and record["state"] == "done" and cfg["git"]["cleanup"] in ("ask", "always")
            and not record.get("cleanup") and bool(record.get("workspace")) and workspace_path(record).is_dir())


def retry_cleanups(ctx: Context) -> list[str]:
    """Retry cleanup for merged tasks when `git.cleanup` is `always` and the workspace is still
    present. Cheap when nothing is pending; never raises."""
    try:
        cfg = _config(ctx)
    except FactoryError as exc:
        return [f"cannot retry cleanup: {exc.message}"]
    if cfg["git"]["cleanup"] != "always" or not ctx.store.root.is_dir():
        return []
    warnings: list[str] = []
    for path in sorted(ctx.store.root.glob("*.events.jsonl")):
        task_id = path.name.removesuffix(".events.jsonl")
        try:
            record = ctx.store.read_task(task_id)
            if not cleanup_pending(record, cfg):
                continue
            found = _try_auto_cleanup(task_id, ctx)
            if found:
                _record_merge_warnings(task_id, found, ctx)
                warnings += found
        except FactoryError as exc:
            msg = f"the workspace of {task_id} was kept: {exc.message}"
            with contextlib.suppress(FactoryError):
                _record_merge_warnings(task_id, [msg], ctx)
            warnings.append(msg)
    return warnings


def mark_merged(task_id: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """The person says a `to_merge` task is merged (for example squashed without `gh`). On a task
    already `done` it changes nothing."""
    task, record = _started(task_id, ctx)
    if record["state"] == "done":
        return {"task": task_id, "state": "done", "already": True}, []
    if record["state"] != "to_merge":
        raise FactoryError("not_merged", f"{task_id} is {record['state']}, not waiting to be merged",
                           EXIT_PRECONDITION)
    when = (_pull_request_state(record, ctx) or {}).get("mergedAt")
    if not when:
        base = ctx.base()
        when = (_merged(record, base, ctx.main_checkout) if base else None) or now()
    return {"task": task_id, "state": "done"}, _apply_merge(task_id, "to_merge", True, when, False, ctx)


def list_tasks(ctx: Context, observe: bool = True) -> dict[str, Any]:
    """Without `observe`, only what is on disk: no git, `gh` or Orca."""
    if observe:
        record_merges(ctx)
        record_deploys(ctx)
    all_tasks = catalog(ctx)
    return {"tasks": [view(task, ctx, ask=observe) for task in all_tasks.values()]}


def _task(task_id: str, ctx: Context) -> dict[str, Any]:
    all_tasks = catalog(ctx)
    if task_id not in all_tasks:
        raise FactoryError("task_not_found", f"no approved change has a task {task_id}", EXIT_PRECONDITION,
                           next="swfactory task list")
    return all_tasks[task_id]


def _brief_parts(task: dict[str, Any]) -> dict[str, Any]:
    """What the lead reads first: the task's brief and the design parts that concern it (see
    `design.task_sections`), masked; `design_path` has the rest. Nothing if the design file is gone."""
    path = Path(task["design_path"])
    sections = {}
    if path.is_file():
        found = design.task_sections(path.read_text(encoding="utf-8"), task)
        sections = {title: mask_secrets(body) for title, body in found.items()}
    return {"brief": mask_secrets(task["brief"]).strip() if task.get("brief") else None,
            "design_sections": sections, "design_path": task["design_path"]}


def show_task(task_id: str, ctx: Context) -> dict[str, Any]:
    record_merges(ctx)
    record_deploys(ctx)
    task = _task(task_id, ctx)
    limits.refresh(task_id, ctx)
    shown = view(task, ctx)
    shown.update(_verify_lock(task_id, ctx))
    definition = {k: v for k, v in task.items() if k not in ("change", "approved")}
    record = ctx.store.read_task(task_id)
    cfg = _config(ctx)
    attempts = (record or {}).get("attempts") or []
    if attempts and attempts[-1].get("relaunched_after"):
        shown["previous_limit"] = attempts[-2].get("limit")
    try:
        mode, why = ci_mode(task, record, cfg, ctx)
    except FactoryError as exc:  # showing a task never fails for this
        mode, why = "local", f"sensitive categories cannot be checked: {exc.message}"
    judge = _judge(task, record, cfg, ctx) if record else None
    owed_checks, owed_acceptance = deferred_to_ci(record, judge) if record else ([], [])
    return {**definition, **shown, **_brief_parts(task), "record": record, "behind": _behind(record, ctx),
            "setup": setup_status(task_id, record, ctx) if record and record.get("workspace") else None,
            "models": _helper_models(attempts, cfg),
            "review_agent": reviews.review_agent(record, cfg),
            "review_status": reviews.gates(task, record, cfg, ctx) if record else {},
            "review_integration": reviews.covers_whole_change(task, record, ctx),
            "freshness": task_freshness(task, record, cfg, ctx) if record and record["state"] in ACTIVE else None,
            "adr": project_memory.adr_settings(cfg["docs"]["adr"]), "language": cfg["language"]["artifacts"],
            "ci_checks": mode, **({"ci_checks_reason": why} if why else {}),
            **({"ci_owed": {"checks": owed_checks, "acceptance": owed_acceptance,
                            "summary": _named_deferred(owed_checks, owed_acceptance)}}
               if owed_checks or owed_acceptance else {}),
            "sensitive": _sensitive_shown(task_id, record, ctx),
            "unpublished": _unpublished(task, record, cfg),
            **({"ci": ci_status(record, ctx)} if record and record.get("published_at") else {}),
            **({"code_scanning": scanning}
               if record and record.get("published_at") and (scanning := code_scanning_status(record, ctx)) else {})}


def brief_task(task_id: str, ctx: Context) -> dict[str, Any]:
    """`task show` without `--full`: what the lead needs to decide its next step, from the files.
    Nothing is observed or recorded. Only a claimed, unfinished task asks git (and Orca for the base
    branch), read-only, because whether its reviews and checks still cover the code depends on it."""
    task = _task(task_id, ctx)
    record = ctx.store.read_task(task_id)
    stored: State = record or {}
    cfg = _config(ctx)
    row = view(task, ctx, ask=False)
    state = row["state"]
    unfinished = state in ACTIVE
    statuses = reviews.gates(task, stored, cfg, ctx) if record and unfinished else {}
    pending = _unverified(task, stored)
    workspace = stored.get("workspace")
    pull_request = stored.get("pull_request")
    data: dict[str, Any] = {
        "id": task_id, "title": task["title"], "state": state, "reason": row["reason"], "branch": row["branch"],
        "workspace_path": str(workspace_path(stored)) if workspace else None,
        "setup": setup_status(task_id, stored, ctx) if workspace else None,
        "next_step": _next_step(row, record, task, cfg, ctx, ask=False, statuses=statuses),
        "acceptance": {"verified": len(task["acceptance"]) - len(pending), "total": len(task["acceptance"]),
                       "pending": pending},
        "review_status": statuses,
        "checks": _brief_checks(task, stored, cfg, ctx, unfinished),
        "pr": {"number": pull_request["number"], "url": pull_request.get("url"),
               "state": "merged" if stored.get("merged_at") else "closed" if pull_request.get("closed")
               else "open"} if pull_request else None,
        "last_checkpoint": stored.get("last_checkpoint"),
        **_brief_parts(task),
    }
    if _unpublished(task, record, cfg):
        data["unpublished"] = True
    if record and unfinished:
        data["sensitive"] = _sensitive_shown(task_id, record, ctx)
        data["models"] = _helper_models(stored.get("attempts") or [], cfg)
        data["behind"] = _behind(record, ctx)
        data["freshness"] = task_freshness(task, record, cfg, ctx)
    if unfinished and (rework_round := _open_rework(stored)):
        data["rework"] = rework_round
    if limits.limited(record):
        data["limit"] = stored.get("limit")
    data.update(_verify_lock(task_id, ctx))
    return data


def _verify_lock(task_id: str, ctx: Context) -> dict[str, Any]:
    """`verify_lock` of a task whose verify runs or waits its turn; nothing otherwise."""
    place = locks.verify_places(ctx.store.root).get(task_id)
    return {"verify_lock": place} if place else {}


def last_attempt(record: State | None) -> dict[str, Any]:
    """The task's current attempt; {} before the first one."""
    attempts = (record or {}).get("attempts") or [{}]
    return dict(attempts[-1])


def _open_rework(record: State) -> dict[str, Any] | None:
    """The rework round the current attempt was opened for, if any."""
    rounds = record.get("rework") or []
    return rounds[-1] if rounds and rounds[-1]["attempt"] == last_attempt(record).get("id") else None


def _unverified(task: dict[str, Any], record: State) -> list[str]:
    acceptance = record.get("acceptance") or {}
    return [ac for ac in task["acceptance"] if (acceptance.get(ac) or {}).get("status") != "verified"]


def _verified_count(record: State | None) -> int:
    return sum(1 for ac in ((record or {}).get("acceptance") or {}).values() if ac.get("status") == "verified")


def _brief_checks(task: dict[str, Any], record: State, cfg: dict[str, Any], ctx: Context,
                  unfinished: bool) -> str | None:
    """`pass`, `fail`, `not_run` or `stale` (code was committed after they ran)."""
    checks = record.get("checks")
    if not checks:
        return None
    if unfinished and record.get("workspace") and checks.get("commit"):
        cwd = workspace_path(record)
        base = ctx.base() if cwd.is_dir() else None
        try:
            last = git.last_code_commit(base, cwd, cfg) if base else None
            if last and last != checks["commit"] and not git.is_ancestor(last, checks["commit"], cwd):
                return "stale"
            judge = _judge(task, record, cfg, ctx)
            if judge and _stale_checks_reason(record, judge):
                return "stale"  # code came in from the base after they ran
        except FactoryError:
            return "stale"  # the commit they ran on cannot be placed
    status = str(checks.get("status", "not_run"))
    return {"passed": "pass", "failed": "fail"}.get(status, status)


def _helper_models(attempts: list[dict[str, Any]], cfg: dict[str, Any]) -> dict[str, dict[str, str | None]]:
    """The advisor and worker of the lead's provider, so the lead need not read the config. A model
    the catalog refuses is shown as written: showing a task never fails for this."""
    agent = (attempts[-1].get("agent") if attempts else None) or cfg["agents"]["lead"]
    found: dict[str, dict[str, str | None]] = {}
    for role in ("advisor", "worker"):
        try:
            model, effort, _ = models.for_role(cfg, agent, role, Path.home())
        except FactoryError:
            table = cfg["models"][agent]
            model, effort = table.get(role) or None, table.get(f"{role}_effort") or None
        found[role] = {"model": model, "effort": effort}
    return found


def ci_mode(task: dict[str, Any], record: State | None, cfg: dict[str, Any], ctx: Context) -> tuple[str, str | None]:
    """Whether the task's `ci = true` checks are left to the PR's CI (`defer`) or must pass here too
    (`local`, with why): the repo's choice, the task's, or a sensitive category the branch touches."""
    if cfg["verify"]["ci_checks"] == "local":
        return "local", '[verify] ci_checks = "local" in the config'
    if task.get("ci_checks") == "local":
        return "local", "the task sets ci_checks: local"
    if cfg["approvals"]["categories"] and record and record.get("workspace"):
        cwd = workspace_path(record)
        if cwd.is_dir():
            base = ctx.base()
            if base is None:
                return "local", f"sensitive categories cannot be checked: {ctx.base_error()}"
            if touched := _touched_categories(git.changed_files(base, cwd), base, cwd, cfg):
                return "local", f"the branch touches the sensitive category {', '.join(map(repr, touched))}"
    return "defer", None


def _ci_kept_run(run: dict[str, Any]) -> bool:
    """Whether `run` is a `ci = true` check that passed locally or was deferred to CI."""
    return bool(run.get("ci")) and run.get("status") in ("passed", "ci")


def _ci_kept_executions(record: State) -> set[str]:
    """Execution ids that have a passed or CI-deferred `ci = true` result."""
    return {str(r["id"]) for r in record.get("verification_runs", []) if _ci_kept_run(r)}


def _stale_checks_reason(record: State, judge: Callable[..., freshness.Decision]) -> str | None:
    """Why the recorded checks do not cover what came in from the base, or None when they still hold."""
    runs = [r for r in record.get("verification_runs") or [] if r.get("checks")]
    if runs:
        for run in runs:
            decision = judge(str(run["commit"]), ci=_ci_kept_run(run))
            if decision.verify != "keep":
                return _why_repeat(decision)
        return None
    checks = record.get("checks") or {}
    decision = judge(str(checks["commit"]))
    return _why_repeat(decision) if decision.verify != "keep" else None


def deferred_to_ci(record: State,
                   judge: Callable[..., freshness.Decision] | None = None) -> tuple[list[str], list[str]]:
    """The checks and ACs the PR's CI still owes: either left to CI (`ci`), or passed locally before
    an unrelated base update kept them under `[verify] after_update = "ci"`."""
    runs = []
    for run in record.get("verification_runs", []):
        if run["status"] == "ci":
            runs.append(run)
        elif (judge is not None and _ci_kept_run(run) and run.get("commit")
              and judge(str(run["commit"]), ci=False).verify != "keep"
              and judge(str(run["commit"]), ci=True).verify == "keep"):
            runs.append(run)
    return [name for run in runs for name in run["checks"]], sorted(ac for run in runs for ac in run["acceptance"])


def deferred_quick_passed(record: State) -> bool:
    """True when at least one CI-deferred check ran and passed its `quick` command locally."""
    return any(run.get("status") == "ci" and isinstance(run.get("quick"), dict)
               and run["quick"].get("status") == "passed"
               for run in record.get("verification_runs", []))


def _named_deferred(checks: list[str], acceptance: list[str]) -> str:
    return f"checks {', '.join(checks)}" + (f"; {', '.join(acceptance)}" if acceptance else "")


CI_TIMEOUT_SHOW = 10.0


def ci_status(record: State, ctx: Context) -> dict[str, Any] | None:
    """The CI of a published task's PR, read live; None without a PR or a usable `gh`."""
    return _pr_call(record, lambda number: git.pr_checks(number, ctx.main_checkout, CI_TIMEOUT_SHOW))


def code_scanning_view(mode: str, scan: dict[str, Any], pull_request: dict[str, Any]) -> dict[str, Any]:
    """What `[git] code_scanning = mode` makes of a scan (`git.code_scanning_alerts`) of a PR: `status` is
    `alerts` (new ones), `ok` (none), `pending` (head not analysed yet) or `unavailable` (with `why`);
    `blocked` when `block` stops the merge."""
    if scan["status"] == "pending":
        return {"mode": mode, "status": "pending", "count": 0, "new": [], "blocked": False}
    if scan["status"] != "ok":
        return {"mode": mode, "status": "unavailable", "why": scan["why"], "count": 0, "new": [], "blocked": False}
    number, count = pull_request["number"], scan["count"]
    url = str(pull_request.get("url") or "").rsplit("/pull/", 1)[0]
    return {"mode": mode, "status": "alerts" if count else "ok", "count": count, "new": scan["new"],
            "blocked": mode == "block" and count > 0,
            "url": f"{url}/security/code-scanning?query=pr%3A{number}" if url.startswith("https://") else None}


def scanning_line(scan: dict[str, Any], number: int) -> str:
    """`PR #n adds N new code scanning alerts (rule path:line URL; ...)`, with what `block` did."""
    count = scan["count"]
    noun = f"new code scanning alert{'s' if count != 1 else ''}"
    line = f"PR #{number} adds {count} {noun} ({landing.alert_places(scan)})"
    return line + ("; automatic merge is stopped" if scan["blocked"] else "")


def code_scanning_status(record: State, ctx: Context) -> dict[str, Any] | None:
    """The new code scanning alerts of a published task's PR, read live (never raises); None when
    `[git] code_scanning` is `off`, or without a PR or a base."""
    mode = str(_config(ctx)["git"]["code_scanning"])
    pull_request, base = record.get("pull_request"), ctx.base()
    if mode == "off" or not pull_request or base is None:
        return None
    branch = record.get("branch")
    head = (git.commit_of(f"refs/heads/{branch}", ctx.main_checkout) if branch else None) or (
        record.get("commits") or [None])[-1]
    scan = git.code_scanning_alerts(int(pull_request["number"]), base, ctx.main_checkout, CI_TIMEOUT_SHOW, head=head)
    return code_scanning_view(mode, scan, pull_request)


def _behind(record: State | None, ctx: Context) -> int | None:
    """Base commits the task's branch lacks, as last fetched; None without a workspace to ask."""
    base = ctx.base()
    if base is None or not record or not record.get("workspace"):
        return None
    cwd = workspace_path(record)
    if not cwd.is_dir():
        return None
    try:
        return git.behind(base, cwd)
    except FactoryError:
        return None  # showing a task never fails for this


def _judge(task: dict[str, Any], record: State, cfg: dict[str, Any],
           ctx: Context) -> Callable[..., freshness.Decision] | None:
    """`freshness.decide` for this task's branch as it is now; None without a workspace or base to ask."""
    base = ctx.base()
    if base is None or not record.get("workspace"):
        return None
    cwd = workspace_path(record)
    return freshness.judge(base, cwd, cfg, task.get("scope") or []) if cwd.is_dir() else None


def task_freshness(task: dict[str, Any], record: State | None, cfg: dict[str, Any], ctx: Context,
                   fallback: str | None = None) -> dict[str, Any] | None:
    """What came in from the base since the oldest evidence the task has (a review, the checks, a verified
    AC), or since `fallback`, and what that makes it repeat: `Decision.as_json`. None without a workspace.
    Showing a task never fails for this."""
    judge = _judge(task, record, cfg, ctx) if record else None
    if judge is None or record is None:
        return None
    cwd = workspace_path(record)
    try:
        commits = [str(r["commit"]) for r in reviews._runs(record)]
        commits += [str(e["commit"]) for e in [record.get("checks") or {}, *(record.get("acceptance") or {}).values()]
                    if e.get("commit")]
        oldest = next((c for c in commits if all(git.is_ancestor(c, o, cwd) for o in commits)), None)
        since = oldest or fallback or git.merge_base(ctx.base_or_raise(), cwd)
        runs = record.get("verification_runs") or []
        ci_only = bool(runs) and all(_ci_kept_run(r) for r in runs if r.get("commit") == since)
        return judge(since, ci=ci_only).as_json()
    except FactoryError:
        return None


def update(task_id: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Fetch and merge the base branch into the task's branch (never a rebase). Conflicts are left
    in progress for the person or the lead; approvals and task state are not touched."""
    _, record = _started(task_id, ctx)
    cwd = workspace_path(record) if record.get("workspace") else None
    if cwd is None or not cwd.is_dir():
        raise FactoryError("workspace_missing", f"{task_id} has no workspace to update", EXIT_PRECONDITION)
    with locks.task_verify(ctx.store.root, task_id):  # not while a verify runs in this worktree
        return _update(task_id, record, cwd, ctx)


def _update(task_id: str, record: State, cwd: Path, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    base = ctx.base_or_raise()
    changed, _untracked = git.uncommitted(cwd)
    if changed or git.ref_exists("MERGE_HEAD", cwd):
        raise FactoryError("workspace_not_clean", f"the workspace of {task_id} has uncommitted changes: commit or "
                           "discard them (or finish the merge) before updating", EXIT_PRECONDITION, changed[:20])
    warnings = sync.fetch(ctx.main_checkout, ctx.store.root, force=True)
    ref = git.base_ref(base, cwd)
    before = git.run(["rev-parse", "HEAD"], cwd)
    conflicts = git.merge(ref, cwd)
    head = git.run(["rev-parse", "HEAD"], cwd)
    if head != before and record["state"] in ("in_review", "to_merge"):
        warnings.append(f"{task_id} is {record['state']} and its branch moved: the checks and reviews recorded "
                        "so far ran on the previous commit")
    data: dict[str, Any] = {"task": task_id, "base": ref, "conflicts": conflicts,
                            "commit": None if conflicts else head,
                            "behind": git.behind(base, cwd)}
    if not conflicts:
        data["freshness"] = task_freshness(_task(task_id, ctx), record, _config(ctx), ctx, fallback=before)
        if data["freshness"] and data["freshness"]["kind"] in ("code", "overlap"):
            warnings.append(data["freshness"]["summary"])
    if conflicts:
        then = "publish" if record["state"] == "to_merge" else "verify"  # a finished task is tested by publish
        data["next"] = ("resolve the conflicts, `git add` the files, `git commit`, "
                        f"then run swfactory task {then} {task_id} again")
    return data, warnings


# What `rework` carries to the new attempt, so reviews keep them until a new launch chooses again.
AGENT_CHOICES = ("agent", "model", "effort", "reviewer", "reviewer_model", "reviewer_effort")


def new_attempt(number: int) -> dict[str, Any]:
    return {
        "id": number,
        "agent": None,
        "reviewer": None,
        "model": None,
        "effort": None,
        "reviewer_model": None,
        "reviewer_effort": None,
        "run": None,
        "started_at": now(),
        "ended_at": None,
        "result": None,
    }


def _off_todo(task_id: str, ctx: Context) -> list[str]:
    """Take a started task off the to-do list. The claim is already made: a failure only warns."""
    try:
        planning.prune_todo(ctx.store.root, lambda planned: planned != task_id)
    except (FactoryError, OSError) as exc:
        return [f"{task_id} was not taken off the to-do list: {exc}"]
    return []


def claim(task_id: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Claim a ready task and create its workspace (a Git worktree, shown by Orca) from the latest base
    branch (fetched first, so the work starts from what is on the remote)."""
    task = _task(task_id, ctx)
    if ctx.store.read_claim(task_id) is not None:
        raise FactoryError("task_claimed", f"{task_id} is already claimed", EXIT_CONFLICT,
                           next=f"swfactory task show {task_id}")
    base = ctx.base_or_raise()
    synced = sync_repo(ctx)
    shown = view(task, ctx)
    if shown["state"] != "ready":
        raise FactoryError("task_not_ready", f"{task_id} is {shown['state']}: {shown['reason']}", EXIT_PRECONDITION,
                           next=f"swfactory task show {task_id}")
    start_ref = _approved_start(task["change"], base, ctx)

    ctx.store.create_claim(task_id, 1)
    try:
        name = f"{task_id.lower()}-{design.slugify(task['title'])}"  # the workspace and its branch
        workspace = workspaces.create(name, start_ref, ctx.main_checkout, _config(ctx))
        try:
            def start(state: State) -> State:
                state = transition(state, "claim", current="ready")
                state["workspace"] = {"path": workspace["path"], "branch": workspace["branch"]}
                state["attempts"] = [new_attempt(1)]
                return state

            ctx.store.update_task(task_id, start, "claim")
        except BaseException:  # the worktree was made for nothing
            _discard_workspace(workspace, ctx)
            raise
    except BaseException:  # also Ctrl-C and SIGTERM: no claim without a task
        ctx.store.release_claim(task_id)  # the task goes back to ready
        raise
    synced += _off_todo(task_id, ctx) + _push_quietly(workspace["branch"], ctx)
    next_action = f"launch the lead agent (swfactory task launch {task_id})"
    warnings = synced + _show_in_orca(ctx)
    warnings += orca.update_card(Path(workspace["path"]), task_id, task["title"], "in_progress", next_action,
                                 discover=True)
    data = {"task": task_id, "state": "in_progress", "workspace": workspace["path"], "path": workspace["path"],
            "branch": workspace["branch"], "base": start_ref, "attempt": 1}
    return data, warnings


def _discard_workspace(workspace: dict[str, str], ctx: Context) -> None:
    """Remove a workspace that was just created and is not wanted (best effort)."""
    with contextlib.suppress(FactoryError):
        workspaces.remove(Path(workspace["path"]), ctx.main_checkout, force=True)
    with contextlib.suppress(FactoryError):
        if git.ref_exists(f"refs/heads/{workspace['branch']}", ctx.main_checkout):
            git.delete_branch(workspace["branch"], ctx.main_checkout)


def _show_in_orca(ctx: Context) -> list[str]:
    """Have Orca list the repo's Git-made worktrees, when Orca is running; a failure is only a warning."""
    if not orca.ready(min_version(ctx)):
        return []
    try:
        orca.show_external_worktrees(ctx.main_checkout)
    except FactoryError as exc:
        return [f"Orca was not set to show the workspaces ({exc.message}); turn on external worktree "
                "visibility for this repo in Orca"]
    return []


SETUP_TIMEOUT = 30 * 60  # seconds, for `task setup`


def setup_for(task_id: str, record: State, ctx: Context) -> dict[str, Any] | None:
    """The setup hook the next agent run of this workspace must run before it starts, or None when there is
    no hook or it already succeeded (by a run, or by `task setup`)."""
    command = workspaces.hook(ctx.main_checkout, _config(ctx), "setup")
    workspace = record.get("workspace")
    if not command or not workspace or (workspace.get("setup") or {}).get("exit_code") == 0:
        return None
    subject = {"kind": "task", "id": task_id}
    here = workspace_path(record)
    if any((r.get("setup") or {}).get("exit_code") == 0 and workspaces.same_folder(Path(r["cwd"]), here)
           for r in runs.list_runs(ctx.store.root, subject)):
        return None
    env = workspaces.hook_env(ctx.main_checkout, workspace_path(record), str(workspace["branch"]))
    return {"command": command, "env": env, "exit_code": None, "at": None}


def setup_status(task_id: str, record: State, ctx: Context) -> str | None:
    """`done`, `pending` or `failed` for the setup hook of the task's workspace; None without a hook."""
    if not record.get("workspace") or not workspaces.hook(ctx.main_checkout, _config(ctx), "setup"):
        return None
    if setup_for(task_id, record, ctx) is None:
        return "done"
    latest = (record["workspace"].get("setup") or {}).get("exit_code")
    for run in reversed(runs.list_runs(ctx.store.root, {"kind": "task", "id": task_id})):
        if (run.get("setup") or {}).get("exit_code") is not None and workspaces.same_folder(
                Path(run["cwd"]), workspace_path(record)):
            latest = run["setup"]["exit_code"]
            break
    return "failed" if latest is not None else "pending"


def setup(task_id: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Run the workspace's setup hook now, in the workspace, and record how it ended (the retry after a
    setup that failed before the lead agent started)."""
    _, record = _started(task_id, ctx)
    command = workspaces.hook(ctx.main_checkout, _config(ctx), "setup")
    if not command:
        raise FactoryError("no_setup_hook", "no setup hook is configured: set `setup` under [workspace] in "
                           ".factory/config.toml, or `scripts.setup` in orca.yaml", EXIT_PRECONDITION)
    path = workspace_path(record)
    if not workspaces.exists(path):
        raise FactoryError("workspace_missing", f"the workspace of {task_id} no longer exists", EXIT_PRECONDITION)
    env = workspaces.hook_env(ctx.main_checkout, path, str(record["workspace"]["branch"]))
    with system.exclusive_lock(workspaces.setup_lock(path)):  # not while a launcher runs it too
        done = workspaces.run_hook(command, path, env, SETUP_TIMEOUT)
    code = 124 if done.exit_code is None else done.exit_code

    def apply(state: State) -> State:
        state["workspace"]["setup"] = {"exit_code": code, "at": now()}
        return state

    ctx.store.update_task(task_id, apply, "setup")
    if code != 0:
        why = "did not end in 30 minutes" if done.exit_code is None else f"failed (exit {code})"
        raise FactoryError("setup_failed", f"the setup hook of {task_id} {why}: {done.output.strip()}",
                           EXIT_PRECONDITION, next=f"fix the cause and run swfactory task setup {task_id} again")
    return {"task": task_id, "setup": "done"}, []


def launch_choices(agent: str | None, reviewer: str | None, ctx: Context,
                   previous: dict[str, Any] | None = None) -> tuple[dict[str, str | None], list[str]]:
    """The lead's and reviewer's provider, with the model id and effort `[models.<provider>]` gives
    each; a provider not given comes from `previous` or `[agents]`, and the reviewer's else is the lead's.
    Raises the usage error `launch` would give; the board checks this before claiming, so a bad choice claims
    nothing."""
    cfg = _config(ctx)
    agent = agent or cfg["agents"]["lead"] or None
    if not agent:
        raise FactoryError("agent_missing",
                           f"name the lead agent (--agent {'|'.join(config.AGENT_NAMES)}) or set agents.lead",
                           EXIT_USAGE)
    reviewer, reviewer_source = reviews.resolve_reviewer(reviewer, previous=previous, cfg=cfg, lead=agent)
    assert reviewer is not None
    in_orca = orca_in_use(ctx)
    model, effort, warnings = models.for_role(cfg, agent, "lead", Path.home(), in_orca)
    reviewer_model, reviewer_effort, more = models.for_role(cfg, reviewer, "reviewer", Path.home(), in_orca)
    configured_reviewer = cfg["agents"]["reviewer"] or None
    if configured_reviewer and reviewer != configured_reviewer:
        warnings = warnings + [
            f"reviewer is {limits.NAMES.get(reviewer, reviewer)} "
            f"(config says {limits.NAMES.get(configured_reviewer, configured_reviewer)})"
        ]
    return {"agent": agent, "reviewer": reviewer, "reviewer_source": reviewer_source,
            "model": model, "effort": effort,
            "reviewer_model": reviewer_model, "reviewer_effort": reviewer_effort}, warnings + more


def launch(task_id: str, agent: str | None, reviewer: str | None, ctx: Context,
           note: str | None = None, terminal: str | None = None) -> tuple[dict[str, Any], list[str]]:
    """Open the lead agent in the task's workspace with the brief `/factory-build <id>`. Providers not
    given are those of the previous attempt, else `[agents]`; their models come from the config. `terminal`
    names the opener of an earlier run to reuse while it is usable."""
    task = _task(task_id, ctx)
    if ctx.store.read_task(task_id) is None:
        _reject({"task": task_id}, "launch", f"it is {view(task, ctx)['state']}; claim it first")
    attempts = (ctx.store.read_task(task_id) or {}).get("attempts") or []
    previous: dict[str, Any] = next((a for a in reversed(attempts) if a.get("agent")), {})
    chosen, warnings = launch_choices(agent or previous.get("agent"), reviewer, ctx, previous=previous)
    agent, reviewer = str(chosen["agent"]), str(chosen["reviewer"])
    reviewer_source = chosen["reviewer_source"]
    model, effort = chosen["model"], chosen["effort"]
    reviewer_model, reviewer_effort = chosen["reviewer_model"], chosen["reviewer_effort"]
    where = opener(ctx, terminal)

    before: dict[str, Any] = {}

    def mark(state: State) -> State:
        """Take the attempt for this launch inside the task lock, so two launches never both start."""
        if state["state"] != "in_progress":
            how = (f"swfactory task recover {task_id} --confirm, then launch" if state["state"] == "interrupted"
                   else "only a task in progress is launched")
            _reject(state, "launch", f"it is {state['state']}; {how}")
        attempt = state["attempts"][-1]
        if attempt["agent"] is not None and not attempt.get("inherited"):
            message = f"attempt {attempt['id']} of {task_id} already has a lead agent"
            raise FactoryError("already_launched", message, EXIT_CONFLICT)
        before.update({key: attempt.get(key)
                       for key in (*AGENT_CHOICES, "reviewer_source", "inherited") if key in attempt})
        attempt.pop("inherited", None)
        attempt.update(agent=agent, reviewer=reviewer, reviewer_source=reviewer_source, model=model, effort=effort,
                       reviewer_model=reviewer_model, reviewer_effort=reviewer_effort)
        return state

    record = ctx.store.update_task(task_id, mark, "launch")
    prompt = f"/{_build_skill(ctx)} {task_id} --reviewer {reviewer}"
    if agent == "antigravity":
        prompt += ("\nIn Antigravity, run `swfactory`, `git commit` and `gh` outside the sandbox "
                   "(BypassSandbox: true) from the start: inside it they cannot see the project's state.")
    if note:
        prompt += f"\n{note}"
    subject = {"kind": "task", "id": task_id}
    number = record["attempts"][-1]["id"]
    mcp = _config(ctx)["agents"]["mcp"]
    if agent == "claude" and isinstance(mcp, list):
        warnings += agents.mcp_config(mcp, workspace_path(record))[1]
    try:
        launched = spawn.start(ctx.store.root, subject, "lead", agent, prompt, str(workspace_path(record)),
                               f"{_short_id(task_id)} · lead", model, effort, where,
                               attempt=number, setup=setup_for(task_id, record, ctx), mcp=mcp)
    except orca.OrcaError as exc:
        if exc.orca_code is None:
            unconfirmed = spawn.find(ctx.store.root, subject, "lead", number)
            if unconfirmed:  # its launcher may still start: keep the run, so liveness can tell
                _set_attempt(ctx, task_id, {"run": unconfirmed["id"]}, "launch_unconfirmed")
            message = (f"Orca did not confirm the launch ({exc.message}); an agent may have started. "
                       f"Check the workspace's terminal; if no agent is there, use swfactory task recover {task_id}")
            raise FactoryError("launch_unconfirmed", message, EXIT_UNAVAILABLE) from exc
        _set_attempt(ctx, task_id, before, "launch_failed",
                     drop=() if "reviewer_source" in before else ("reviewer_source",))
        raise
    except FactoryError:
        _set_attempt(ctx, task_id, before, "launch_failed",
                     drop=() if "reviewer_source" in before else ("reviewer_source",))
        raise
    _set_attempt(ctx, task_id, {"run": launched["id"]}, "launched")
    warnings += orca.update_card(workspace_path(record), task_id, task["title"], "in_progress",
                                 f"lead agent {agent} working")
    data = {"task": task_id, "agent": agent, "reviewer": reviewer, "model": model, "effort": effort,
            "reviewer_model": reviewer_model,
            "run": launched["id"], **spawn.receipt(launched),
            "message": f"{task_id} launched; {spawn.message(launched)}"}
    return data, warnings


def _build_skill(ctx: Context) -> str:
    """The skill the lead is launched with: `factory-build`, or `factory-implement` in a repository
    whose skills were installed before the rename (until `/factory-init` updates them)."""
    installed = [ctx.main_checkout / base for base in (".claude/skills", ".agents/skills")]
    if not any((base / "factory-build").is_dir() for base in installed) and \
            any((base / "factory-implement").is_dir() for base in installed):
        return "factory-implement"
    return "factory-build"


def _push_quietly(branch: str, ctx: Context) -> list[str]:
    """Push the task branch so it is visible on the remote (at claim) and backed up (at finish);
    a failure is only a warning."""
    if not git.has_remote("origin", ctx.main_checkout):
        return []
    try:
        git.push_branch(branch, ctx.main_checkout)
    except FactoryError as exc:
        return [f"the branch {branch} was not pushed: {exc.message}"]
    return []


def _short_id(task_id: str) -> str:
    """How a task is named in a terminal tab: `12.1`; ids before 2.0 in full."""
    return task_id.removeprefix("CHG-") if "." in task_id else task_id


def _set_attempt(ctx: Context, task_id: str, fields: dict[str, Any], event: str,
                 drop: tuple[str, ...] = ()) -> None:
    def apply(state: State) -> State:
        state["attempts"][-1].update(fields)
        for key in drop:
            state["attempts"][-1].pop(key, None)
        return state

    ctx.store.update_task(task_id, apply, event)


def min_version(ctx: Context) -> str:
    """The Orca version the config requires."""
    return str(_config(ctx)["orca"]["min_version"])


def opener(ctx: Context, prefer: str | None = None) -> terminals.Opener:
    """Where agents open (`[terminal] open`); `prefer` is the opener of an earlier run, kept while usable."""
    return spawn.resolve(str(_config(ctx)["terminal"]["open"]), min_version(ctx), prefer)


def open_run(run_id: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Open a terminal again for a run nobody has started (a manual run returns the command to run)."""
    run = spawn.reopen(ctx.store.root, run_id, opener(ctx))
    return {"run": run["id"], **spawn.receipt(run), "message": spawn.message(run)}, []


def orca_in_use(ctx: Context) -> bool:
    """Whether agents open in Orca (so its model catalog is the one to read, and its accounts apply)."""
    try:
        return opener(ctx).name == "orca"
    except FactoryError:
        return False


def _approved_start(change_id: str, base: str, ctx: Context) -> str:
    """The ref a task workspace starts from: `origin/<base>` when the approval is already there,
    else the local base branch (an approval that could not be pushed yet)."""
    folder = design_model.change_folder(ctx.changes_dir, change_id)
    approval = (design_model.approval_of(folder) if folder else None) or {}
    for ref in (f"origin/{base}", base):
        on_ref = git.show_file(ref, f".factory/changes/{folder.name if folder else change_id}/approval.json",
                               ctx.main_checkout)
        if on_ref is not None and json.loads(on_ref).get("design_digest") == approval.get("design_digest"):
            return ref
    message = f"the approval of {change_id} is not committed on {base}"
    raise FactoryError("approval_not_on_base", message, EXIT_PRECONDITION)


def _started(task_id: str, ctx: Context) -> tuple[dict[str, Any], State]:
    task = _task(task_id, ctx)
    record = ctx.store.read_task(task_id)
    if record is None:
        raise FactoryError("task_not_started", f"{task_id} has not been claimed yet", EXIT_PRECONDITION,
                           next=f"swfactory task claim {task_id}")
    return task, record


def card_detail(record: State, pending: bool = False) -> str | None:
    """The card comment for the task's state."""
    state = record["state"]
    if state == "in_progress":
        checkpoint = record.get("last_checkpoint") or {}
        asked = _open_rework(record)
        if asked and (checkpoint.get("at") or "") <= (last_attempt(record).get("started_at") or ""):
            return "changes requested: " + str(asked["feedback"])[:80]
        return checkpoint.get("next") or "lead agent working"
    if state == "in_review":
        return "review pending" if pending else "review passed: finish"
    if state == "blocked":
        if record["blocked_reason"] == limits.REASON:
            return limits.describe(record.get("limit"))
        return str(record["blocked_reason"])
    if state in ("to_merge", "done"):
        pr = (record.get("pull_request") or {}).get("number")
        total = len(record.get("acceptance") or {})
        return orca.done_comment(_verified_count(record), total, pr, merged=state == "done")
    return None


def _card(task: dict[str, Any], record: State, ctx: Context) -> list[str]:
    workspace = workspace_path(record)
    pending = record["state"] == "in_review" and any(
        status != "passed" for status in reviews.gates(task, record, _config(ctx), ctx).values())
    return orca.update_card(workspace, task["id"], task["title"], record["state"], card_detail(record, pending))


def checkpoint(task_id: str, done: str, next_step: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Record progress and hand over the person's unread notes, marking them read. A pause note
    moves the task to `blocked` (`paused`)."""
    task, _ = _started(task_id, ctx)
    delivered: list[dict[str, Any]] = []

    def apply(state: State) -> State:
        _require(state, WORKING, "checkpoint")
        state["last_checkpoint"] = {"at": now(), "done": [done], "next": next_step}
        return _deliver_notes(state, delivered)

    record = ctx.store.update_task(task_id, apply, "checkpoint")
    paused = record["state"] == "blocked"
    data = {"task": task_id, "state": record["state"], "notes": delivered, "paused": paused}
    if paused:
        data["message"] = "paused by the person: stop here; they continue with swfactory task unblock"
    return data, _card(task, record, ctx)


def _deliver_notes(state: State, delivered: list[dict[str, Any]]) -> State:
    """Mark the unread notes as read, adding them to `delivered`; a pause note blocks the task."""
    unread = [n for n in state["notes"] if not n["read"]]
    for note in unread:
        note["read"] = True
    delivered.extend(dict(n) for n in unread)
    if any(n.get("pause") for n in unread):
        return transition(state, "block", reason=PAUSED)
    return state


def note(task_id: str, text: str, pause: bool, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Leave a note (or a pause) for the lead agent; it reads it at its next checkpoint or before
    its first review."""
    _started(task_id, ctx)

    def apply(state: State) -> State:
        state["notes"].append({"at": now(), "text": text, "pause": pause, "read": False})
        return state

    ctx.store.update_task(task_id, apply, "pause_note" if pause else "note")
    return {"task": task_id, "note": text, "pause": pause}, []


def block(task_id: str, reason: str, ctx: Context, suggest: str | None = None) -> tuple[dict[str, Any], list[str]]:
    if suggest is not None and suggest not in BLOCK_SUGGESTIONS:
        raise FactoryError("usage_error", f"--suggest must be one of {', '.join(BLOCK_SUGGESTIONS)}", EXIT_USAGE)
    task, _ = _started(task_id, ctx)

    def apply(state: State) -> State:
        updated = transition(state, "block", reason=reason)
        if suggest is not None:
            updated["blocked_suggestion"] = suggest
        return updated

    record = ctx.store.update_task(task_id, apply, "block")
    return {"task": task_id, "state": "blocked", "reason": reason, "suggestion": suggest}, _card(task, record, ctx)


def redesign(task_id: str, reason: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Ask the change's designer to revise the design and keep the task blocked with
    `design_change_requested` until the new design is approved."""
    problem = launcher.check_text(reason)
    if problem:
        raise FactoryError("usage_error", problem, EXIT_USAGE)
    task, record = _started(task_id, ctx)
    _require(record, ("in_progress", "blocked"), "redesign")
    if record["state"] == "blocked" and record.get("blocked_reason") == limits.REASON:
        _reject(record, "redesign", "it is blocked by a usage limit")
    change = str(task["change"])
    folder = design_model.change_folder(ctx.changes_dir, change)
    if folder is None:
        raise FactoryError("change_not_found", f"there is no change {change}", EXIT_PRECONDITION)

    designer, warnings = planning.request_redesign(change, task_id, reason, ctx)

    def apply(state: State) -> State:
        if state["state"] == "blocked":
            updated = copy.deepcopy(state)
            updated["blocked_reason"] = DESIGN_CHANGE_REQUESTED
            updated.pop("blocked_suggestion", None)
        else:
            updated = transition(state, "block", reason=DESIGN_CHANGE_REQUESTED)
        updated["blocked_detail"] = reason
        return updated

    updated = ctx.store.update_task(task_id, apply, "redesign")
    warnings += _card(task, updated, ctx)
    return {
        "task": task_id,
        "state": "blocked",
        "reason": DESIGN_CHANGE_REQUESTED,
        "designer": designer,
    }, warnings


def unblock(task_id: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Return a blocked task to its previous state, only while the change's approval is valid."""
    task, _ = _started(task_id, ctx)
    if not task["approved"]:
        message = f"{task['change']} is awaiting approval: approve the design again before unblocking"
        raise FactoryError("approval_not_valid", message, EXIT_PRECONDITION)
    def apply(state: State) -> State:
        review_stop = state["blocked_reason"] == REVIEW_NOT_CONVERGING
        state = transition(state, "unblock")
        if review_stop:
            state["review_period"] = state.get("review_period", 0) + 1
            state["review_diagnosis"] = None
        return state

    record = ctx.store.update_task(task_id, apply, "unblock")
    return {"task": task_id, "state": record["state"]}, _card(task, record, ctx)


def workspace_path(record: State) -> Path:
    return workspaces.path_of(record["workspace"])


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
    cfg = _config(ctx)
    entries = verification.plan(task, cfg["checks"])
    if only is not None:
        _selected(only, entries)  # an unknown id is refused before waiting for any lock
    if only is None and not dirty:
        _require_clean_code(task_id, workspace_path(record), cfg)
    with locks.task_verify(ctx.store.root, task_id):
        locks.verify_step(ctx.store.root, task_id)  # from here on the task is shown as verifying
        slots = config.verify_slots(cfg)
        if slots is None:
            return _run_verify(task_id, ctx, only, force, shared=True)
        try:  # a verify with nothing to run (or only light work) does not wait for another task's suite
            return _run_verify(task_id, ctx, only, force, shared=False)
        except _NeedsSharedLock as needed:
            expected, light = needed.expected, needed.light
        with locks.shared_verify(ctx.store.root, task_id, expected, slots):
            return _run_verify(task_id, ctx, only, force, shared=True, light=light)


def verify_quick(task_id: str, ctx: Context, only: list[str] | None = None) -> tuple[dict[str, Any], list[str]]:
    """Run each check's `quick` command (plus non-CI checks named with `only`) without recording
    evidence or updating task state. Allows uncommitted changes and takes a verify slot."""
    task, _ = _verifiable(task_id, ctx)
    cfg = _config(ctx)
    entries = verification.plan(task, cfg["checks"])
    if only is not None:
        _selected(only, entries)
    with locks.task_verify(ctx.store.root, task_id):
        locks.verify_step(ctx.store.root, task_id)
        slots = config.verify_slots(cfg)
        if slots is None:
            return _run_verify_quick(task_id, ctx, only, shared=True)
        try:
            return _run_verify_quick(task_id, ctx, only, shared=False)
        except _NeedsSharedLock as needed:
            expected, light = needed.expected, needed.light
        with locks.shared_verify(ctx.store.root, task_id, expected, slots):
            return _run_verify_quick(task_id, ctx, only, shared=True, light=light)


def _run_verify_quick(task_id: str, ctx: Context, only: list[str] | None,
                      shared: bool, light: dict[str, Any] | None = None) -> tuple[dict[str, Any], list[str]]:
    started = time.monotonic()
    task, record = _verifiable(task_id, ctx)
    cfg = _config(ctx)
    cwd = workspace_path(record)
    entries = verification.plan(task, cfg["checks"])
    selected = None if only is None else _selected(only, entries)
    to_run: list[tuple[int, dict[str, Any], str]] = []
    for number, entry in enumerate(entries, start=1):
        if selected is not None and entry["id"] not in selected:
            continue
        if entry.get("quick"):
            to_run.append((number, entry, entry["quick"]))
        elif selected is not None and not entry.get("ci"):
            to_run.append((number, entry, entry["command"]))
    light_run = [(n, e, c) for n, e, c in to_run if e.get("slot") is False]
    slot_run = [(n, e, c) for n, e, c in to_run if e.get("slot") is not False]
    if light is None and to_run:
        _require_ready(cfg, cwd, lambda report: [mask_secrets(report)[-3000:]])
    executions: list[dict[str, Any]] = list(light["executions"]) if light is not None else []
    failures: list[dict[str, Any]] = list(light["failures"]) if light is not None else []
    folder = (light["folder"] if light is not None
              else (Path(tempfile.mkdtemp(prefix="swfactory-quick-verify-")) if to_run else None))
    keep = bool(failures)
    handover = False
    try:
        with _changed_env(ctx.base(), cwd) as changed_env:
            env = {**_jobs_env(cfg), **changed_env}

            def run_items(items: list[tuple[int, dict[str, Any], str]]) -> None:
                nonlocal keep
                for number, entry, cmd in items:
                    assert folder is not None
                    log = folder / f"quick-{number}.txt"
                    locks.verify_step(ctx.store.root, task_id, entry["id"])
                    _announce(f"verify --quick: running {entry['id']} (output: {log})")
                    began = time.monotonic()
                    done = runner.run(cmd, cwd, entry.get("cwd", ""), log, _timeout_minutes(entry, cfg), env)
                    secs = round(time.monotonic() - began, 1)
                    item: dict[str, Any] = {
                        "id": entry["id"], "command": cmd, "status": done.status,
                        "seconds": secs, "exit_code": done.exit_code, "timed_out": done.timed_out,
                    }
                    if done.status != "passed":
                        keep = True
                        reason = ("not run" if done.status == "not_run" else
                                  "timed out" if done.timed_out else f"exit {done.exit_code}")
                        item["log"] = str(log)
                        failures.append({"id": entry["id"], "evidence": str(log), "reason": reason})
                        tail = "\n".join(done.output.splitlines()[-FAILURE_LINES:])
                        _announce(f"verify --quick: {entry['id']} {reason}, last lines:\n{tail}")
                    executions.append(item)

            if light is None:
                run_items(light_run)
                if failures:
                    for number, entry, cmd in slot_run:
                        assert folder is not None
                        log = folder / f"quick-{number}.txt"
                        log.write_text(mask_secrets(f"command: {cmd}\nnot run: skipped because a light check failed\n"),
                                       encoding="utf-8")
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


def _verifiable(task_id: str, ctx: Context) -> tuple[dict[str, Any], State]:
    task, record = _started(task_id, ctx)
    if record["state"] == "to_merge":
        fresh = task_freshness(task, record, _config(ctx), ctx)
        if fresh is not None and fresh["verify"] == "repeat":
            return task, record
    _require(record, WORKING, "verify")
    return task, record


def _run_verify(task_id: str, ctx: Context, only: list[str] | None,
                force: bool, shared: bool, light: dict[str, Any] | None = None) -> tuple[dict[str, Any], list[str]]:
    """`verify` once its locks are held: everything is read again, as the wait may have been long.
    Light checks (`slot = false`) run before `shared_verify`; without `shared` it refuses to run
    slot checks (`_NeedsSharedLock`)."""
    started = time.monotonic()
    task, record = _verifiable(task_id, ctx)
    cfg = _config(ctx)
    cwd = workspace_path(record)
    entries = verification.plan(task, cfg["checks"])
    plan_digest = verification.digest(entries)

    def evidence_of_ready(report: str) -> list[str]:
        output = _evidence_dir(task_id, ctx) / "ready.txt"
        output.write_text(mask_secrets(report), encoding="utf-8")
        return [f"evidence: {output}"]

    selected = None if only is None else _selected(only, entries)
    partial = not force
    policy_digest = file_policy.digest(cfg)
    changed, untracked = git.uncommitted(cwd)
    dirty = bool(changed)
    commit = git.run(["rev-parse", "HEAD"], cwd)
    deferrable = {entry["id"] for entry in entries if entry.get("ci")}
    if deferrable and ci_mode(task, record, cfg, ctx)[0] == "local":
        deferrable = set()
    base = ctx.base()
    code_commit = git.last_code_commit(base, cwd, cfg) if base else commit
    judge = _judge(task, record, cfg, ctx)

    seen: dict[tuple[Any, Any, bool], bool] = {}

    def current(run: dict[str, Any]) -> bool:
        """Whether a result still speaks for the branch: taken on `HEAD`, or on committed code of
        this branch with only memory or docs committed since."""
        ci_ok = _ci_kept_run(run)
        key = (run["commit"], run.get("dirty"), ci_ok)
        if key not in seen:
            seen[key] = run["commit"] == commit or (covers_behavior(run, code_commit, cwd, judge, ci=ci_ok)
                                                    and git.is_ancestor(run["commit"], commit, cwd))
        return seen[key]

    kept_before = _kept_runs(record, plan_digest, policy_digest, ctx) if partial else {}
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
    light_run = [(n, e) for n, e in to_run if e.get("slot") is False]
    slot_run = [(n, e) for n, e in to_run if e.get("slot") is not False]
    light_defer_quick = [(n, e) for n, e in to_defer_quick if e.get("slot") is False]
    slot_defer_quick = [(n, e) for n, e in to_defer_quick if e.get("slot") is not False]
    light_execute = [*light_run, *light_defer_quick]
    slot_execute = [*slot_run, *slot_defer_quick]
    to_execute = [*light_execute, *slot_execute]
    usual_light = _usual_seconds([e for _, e in light_execute], record, ctx) if light_execute and light is None else []
    usual_slot = _usual_seconds([e for _, e in slot_execute], record, ctx) if slot_execute else []
    if light is None and to_execute:
        _require_ready(cfg, cwd, evidence_of_ready)
    reasons: dict[str, str] = dict(light["reasons"]) if light is not None else {}  # why each execution run did not pass
    ran: dict[str, dict[str, Any]] = dict(light["ran"]) if light is not None else {}
    deferred: dict[str, dict[str, Any]] = dict(light["deferred"]) if light is not None else {}
    evidence_dir = (light["evidence_dir"] if light is not None
                    else (_evidence_dir(task_id, ctx) if to_execute or to_defer else None))
    with _changed_env(base, cwd) as changed_env:
        env = {**_jobs_env(cfg), **changed_env}

        def run_batch(batch_run: list[tuple[int, dict[str, Any]]],
                      batch_quick: list[tuple[int, dict[str, Any]]],
                      batch_usual: list[float | None], rest_after: float | None = None) -> None:
            for position, (number, entry) in enumerate(batch_run):
                assert evidence_dir is not None
                output = evidence_dir / f"execution-{number}.txt"
                rest = _total([*batch_usual[position + 1:], *([rest_after] if rest_after is not None else [])])
                locks.verify_step(ctx.store.root, task_id, entry["id"], batch_usual[position], rest)
                _announce(f"verify: running {entry['id']} (output: {output})")
                began = time.monotonic()
                done = runner.run(entry["command"], cwd, entry.get("cwd", ""), output,
                                  _timeout_minutes(entry, cfg), env)
                base_entry = {k: v for k, v in entry.items() if k != "quick"}
                ran[entry["id"]] = {**base_entry, "status": done.status, "commit": commit,
                                    "evidence": output.relative_to(ctx.store.root).as_posix(),
                                    "seconds": round(time.monotonic() - began, 1), "exit_code": done.exit_code,
                                    "timed_out": done.timed_out}
                if done.status != "passed":
                    reasons[entry["id"]] = ("not run" if done.status == "not_run" else
                                            "timed out" if done.timed_out else f"exit {done.exit_code}")
                    tail = "\n".join(done.output.splitlines()[-FAILURE_LINES:])
                    _announce(f"verify: {entry['id']} {reasons[entry['id']]}, last lines:\n{tail}")
            offset = len(batch_run)
            for index, (number, entry) in enumerate(batch_quick):
                assert evidence_dir is not None
                pos = offset + index
                output = evidence_dir / f"execution-{number}.txt"
                rest = _total([*batch_usual[pos + 1:], *([rest_after] if rest_after is not None else [])])
                locks.verify_step(ctx.store.root, task_id, entry["id"], batch_usual[pos], rest)
                _announce(f"verify: running {entry['id']} (quick, output: {output})")
                began = time.monotonic()
                done = runner.run(entry["quick"], cwd, entry.get("cwd", ""), output, _timeout_minutes(entry, cfg), env)
                secs = round(time.monotonic() - began, 1)
                evidence_rel = output.relative_to(ctx.store.root).as_posix()
                quick_meta = {"status": done.status, "seconds": secs, "evidence": evidence_rel}
                if done.status == "passed":
                    deferred[entry["id"]] = {**entry, "status": "ci", "commit": commit,
                                             "evidence": evidence_rel, "quick": quick_meta}
                else:
                    ran[entry["id"]] = {**entry, "status": done.status, "commit": commit,
                                        "evidence": evidence_rel, "exit_code": done.exit_code,
                                        "timed_out": done.timed_out, "quick": quick_meta}
                    reasons[entry["id"]] = ("not run" if done.status == "not_run" else
                                            "timed out" if done.timed_out else f"exit {done.exit_code}")
                    tail = "\n".join(done.output.splitlines()[-FAILURE_LINES:])
                    _announce(f"verify: {entry['id']} (quick) {reasons[entry['id']]}, last lines:\n{tail}")

        def skip_slot_checks() -> None:
            for number, entry in slot_run:
                assert evidence_dir is not None
                output = evidence_dir / f"execution-{number}.txt"
                output.write_text(
                    mask_secrets(f"command: {entry['command']}\nnot run: skipped because a light check failed\n"),
                    encoding="utf-8",
                )
                base_entry = {k: v for k, v in entry.items() if k != "quick"}
                ran[entry["id"]] = {**base_entry, "status": "not_run", "commit": commit,
                                    "evidence": output.relative_to(ctx.store.root).as_posix(),
                                    "seconds": 0.0, "exit_code": None, "timed_out": False}
                reasons[entry["id"]] = "not run"
            for number, entry in slot_defer_quick:
                assert evidence_dir is not None
                output = evidence_dir / f"execution-{number}.txt"
                output.write_text(
                    mask_secrets(f"command: {entry['quick']}\nnot run: skipped because a light check failed\n"),
                    encoding="utf-8",
                )
                evidence_rel = output.relative_to(ctx.store.root).as_posix()
                ran[entry["id"]] = {**entry, "status": "not_run", "commit": commit,
                                    "evidence": evidence_rel, "exit_code": None, "timed_out": False,
                                    "quick": {"status": "not_run", "seconds": 0.0, "evidence": evidence_rel}}
                reasons[entry["id"]] = "not run"

        if light is None:
            run_batch(light_run, light_defer_quick, usual_light, _total(usual_slot))
            if reasons:
                skip_slot_checks()
            elif slot_execute and not shared:
                raise _NeedsSharedLock(_total(usual_slot), {"ran": ran, "deferred": deferred,
                                                            "reasons": reasons, "evidence_dir": evidence_dir})
            elif slot_execute:
                run_batch(slot_run, slot_defer_quick, usual_slot)
        else:
            run_batch(slot_run, slot_defer_quick, usual_slot)
    for number, entry in to_defer:
        assert evidence_dir is not None
        output = evidence_dir / f"execution-{number}.txt"
        output.write_text(mask_secrets(f"command: {entry['command']}\nnot run: left to the PR's CI (ci = true)\n"),
                          encoding="utf-8")
        deferred[entry["id"]] = {**entry, "status": "ci", "commit": commit,
                                 "evidence": output.relative_to(ctx.store.root).as_posix()}
    after_changed, after_untracked = git.uncommitted(cwd)
    changed_during_run = git.run(["rev-parse", "HEAD"], cwd) != commit
    dirty = dirty or bool(after_changed) or changed_during_run
    for execution in [*ran.values(), *deferred.values()]:
        execution["dirty"] = dirty
    untracked = sorted(set(untracked) | set(after_untracked))
    executions: list[dict[str, Any]] = []
    discarded = False

    def apply(state: State) -> State:
        nonlocal executions, discarded
        allowed = (*WORKING, "to_merge") if record["state"] == "to_merge" else WORKING
        if state["state"] not in allowed:
            _reject(state, "verify", f"it became {state['state']} while verifying")
        kept = _kept_runs(state, plan_digest, policy_digest, ctx) if partial else {}
        discarded = partial and not kept and bool(state.get("verification_runs"))
        # A result left to CI does not count once the task needs it here.
        kept = {key: run for key, run in kept.items() if run["status"] != "ci" or key in deferrable}
        merged = {**kept, **deferred, **ran}
        executions = [merged[entry["id"]] for entry in entries if entry["id"] in merged]
        up_to_date = {key for key, run in merged.items() if current(run)}
        results: dict[str, str] = {}
        check_evidence: dict[str, str] = {}
        for ac, how in task["acceptance"].items():
            state["acceptance"].setdefault(ac, {"status": "pending", "evidence": None})
            if how != "manual":  # without a result in this plan, an earlier one no longer counts
                state["acceptance"][ac] = {"status": "pending", "evidence": None}
        for execution in executions:
            for name in execution["checks"]:
                results[name], check_evidence[name] = execution["status"], execution["evidence"]
            outcome = execution["status"] if execution["id"] in up_to_date else "stale"
            for ac in execution["acceptance"]:
                state["acceptance"][ac] = {
                    "status": {"passed": "verified", "ci": "deferred"}.get(outcome, outcome),
                    "evidence": execution["evidence"],
                    "execution": execution["id"], "commit": execution["commit"]}
        state["checks"] = {"status": _checks_status(entries, merged, up_to_date), "at": now(), "commit": commit,
                           "dirty": dirty or any(e.get("dirty") for e in executions),
                           "results": results, "evidence": check_evidence,
                           "plan_digest": plan_digest, "policy_digest": policy_digest,
                           "changed_during_run": changed_during_run}
        state["verification_runs"] = executions
        return state

    updated = ctx.store.update_task(task_id, apply, "verify")
    warnings = [UNCOMMITTED_VERIFY] if updated["checks"]["dirty"] else []
    warnings += _untracked_warning(untracked)
    by_id = {execution["id"]: execution for execution in executions}
    passed = {key for key, run in by_id.items() if run["status"] in ("passed", "ci") and current(run)}
    if partial:
        warnings += _partial_warnings(entries, executions, {k for k, run in by_id.items() if current(run)},
                                      discarded)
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
            "checks": updated["checks"], "acceptance": updated["acceptance"], "executions": executions}, warnings


def _usual_seconds(entries: list[dict[str, Any]], record: State, ctx: Context) -> list[float | None]:
    """How long each execution usually takes: this task's last run of it, else the median of the
    last runs of the same command in the other tasks; None without history."""

    def times(state: State | None) -> dict[tuple[Any, Any], float]:
        return {(run.get("id"), run.get("command")): run["seconds"]
                for run in (state or {}).get("verification_runs") or []
                if isinstance(run.get("seconds"), int | float) and run.get("status") != "not_run"
                and not run.get("timed_out")}

    own = times(record)
    others: list[dict[tuple[Any, Any], float]] = []
    keys = [(entry["id"], entry["command"]) for entry in entries]
    if any(key not in own for key in keys):
        try:  # an estimate never fails a verify
            others = [times(ctx.store.read_task(task)) for task in catalog(ctx, sync=False)]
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


READY_TIMEOUT_SECONDS = 120  # `[verify] ready` only asks whether the environment is up


def _selected(only: list[str], entries: list[dict[str, Any]]) -> set[str]:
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
    checks = record.get("checks") or {}
    if checks.get("plan_digest") != plan_digest or checks.get("policy_digest") != policy_digest:
        return {}
    return {run["id"]: {"dirty": checks.get("dirty", False), **run}
            for run in record.get("verification_runs", []) if _evidence_exists(run.get("evidence"), ctx)}


def _checks_status(entries: list[dict[str, Any]], runs: dict[str, dict[str, Any]], current: set[str]) -> str:
    """`not_run`, `failed`, `stale` (a result that no longer covers the code) or `passed` (counting
    those left to CI, `ci`)."""
    project = [entry["id"] for entry in entries if entry["checks"]]
    status = {key: run["status"] for key, run in runs.items() if key in current}
    if not project or any(key not in runs or status.get(key) == "not_run" for key in project):
        return "not_run"
    if any(status.get(key) == "failed" for key in project):
        return "failed"
    return "stale" if len(status) < len(runs) else "passed"


def _partial_warnings(entries: list[dict[str, Any]], executions: list[dict[str, Any]], current: set[str],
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


def _timeout_minutes(entry: dict[str, Any], cfg: dict[str, Any]) -> int:
    """A project check may set its own limit; AC commands use `verify.timeout_minutes`."""
    own = [cfg["checks"][name].get("timeout_minutes") for name in entry["checks"]]
    return int(next((minutes for minutes in own if minutes), cfg["verify"]["timeout_minutes"]))


@contextlib.contextmanager
def _changed_env(base: str | None, cwd: Path) -> Iterator[dict[str, str]]:
    """`SWFACTORY_BASE` (the merge-base commit) and `SWFACTORY_CHANGED` (path of a temp file with one
    changed path per line, committed since base plus uncommitted working-tree changes)."""
    if not base:
        yield {}
        return
    try:
        merge_base = git.merge_base(base, cwd)
        committed = git.changed_files(base, cwd)
        changed, untracked = git.uncommitted(cwd)
    except FactoryError:
        yield {}
        return
    paths = sorted(set(committed) | set(changed) | set(untracked))
    with tempfile.TemporaryDirectory(prefix="swfactory-changed-") as folder:
        file = Path(folder) / "changed.txt"
        file.write_text("".join(f"{path}\n" for path in paths), encoding="utf-8")
        yield {"SWFACTORY_BASE": merge_base, "SWFACTORY_CHANGED": str(file)}


def _jobs_env(cfg: dict[str, Any]) -> dict[str, str]:
    """What tells a check how many processes to use when verifies are limited: the cores divided
    by the slots, also as pytest-xdist's `-n auto` unless the person set that."""
    slots = config.verify_slots(cfg)
    if slots is None:
        return {}
    jobs = str(max(1, (os.cpu_count() or 1) // slots))
    env = {"SWFACTORY_JOBS": jobs}
    if "PYTEST_XDIST_AUTO_NUM_WORKERS" not in os.environ:
        env["PYTEST_XDIST_AUTO_NUM_WORKERS"] = jobs
    return env


def _announce(line: str) -> None:
    """Tell whoever is waiting where to follow the output; stdout is left to the result."""
    print(mask_secrets(line), file=sys.stderr, flush=True)


UNCOMMITTED_VERIFY = "the workspace has uncommitted changes: commit them and verify again before finishing"


def _untracked_warning(untracked: list[str]) -> list[str]:
    """Untracked files are not part of the branch: a new module left out would break it."""
    if not untracked:
        return []
    listed = ", ".join(untracked[:5]) + (", ..." if len(untracked) > 5 else "")
    return [f"untracked files are not part of the branch ({listed}): commit them if they belong to the work"]


def _evidence_dir(task_id: str, ctx: Context) -> Path:
    """A new folder for one run's evidence, `evidence/<task>/<UTC time>`, so a later run never
    overwrites the output an earlier event points to."""
    base = ctx.store.root / "evidence" / task_id
    base.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%SZ")
    folder, number = base / stamp, 1
    while True:
        try:
            folder.mkdir()
            return folder
        except FileExistsError:
            number += 1
            folder = base / f"{stamp}-{number}"


def _require_ready(cfg: dict[str, Any], root: Path, details: Callable[[str], list[str]]) -> None:
    """Run `[verify] ready` in `root`; unless it exits 0, fail with `environment_not_ready`, with
    what `details` makes of its output."""
    ready = cfg["verify"].get("ready")
    if not ready:
        return
    command, subdir = ready["command"], ready["cwd"]
    reason = system.shell_only(command)  # why it cannot run, as text
    if reason is None and subdir and not (root / subdir).is_dir():
        reason = f"cwd `{subdir}` is not a folder in {root}"
    if reason is None:
        try:
            done = subprocess.run(system.command_line(command), cwd=root / subdir, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=READY_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            reason = f"timed out after {READY_TIMEOUT_SECONDS:g} s"
        except (ValueError, OSError) as exc:
            reason = str(exc)
        else:
            if done.returncode == 0:
                return
            outcome = f"exit code: {done.returncode}\n\n--- stdout ---\n{done.stdout}\n--- stderr ---\n{done.stderr}"
    if reason is not None:
        outcome = f"not run: {reason}"
    message = f"the environment is not ready (`{command}` failed): start it, then verify again"
    raise FactoryError("environment_not_ready", mask_secrets(message), EXIT_PRECONDITION,
                       details(f"command: {command}\n{outcome}\n"),
                       next="tell the person, with this output; never start shared services from the task's worktree")


def run_checks(cwd: Path, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """`swfactory check`: run the project checks in `cwd`, for a quick change outside any task.
    `ci = true` checks are skipped unless `[verify] ci_checks = "local"`. Nothing is recorded: the
    output can be followed in a temporary file, kept only for a check that did not pass, whose
    output (its end) is also returned."""
    cfg = _config(ctx)
    checks = cfg["checks"]
    if not checks:
        raise FactoryError("checks_missing", "no checks are configured in .factory/config.toml", EXIT_PRECONDITION,
                           next="add them under [checks] in .factory/config.toml (/factory-init proposes them)")
    # Nothing is recorded here, so the end of the output goes in the error itself.
    results: dict[str, dict[str, Any]] = {}
    env = _jobs_env(cfg)
    defer = cfg["verify"]["ci_checks"] == "defer"
    skipped = [name for name, check in checks.items() if defer and check.get("ci")]
    to_run = [(number, name, check) for number, (name, check) in enumerate(checks.items(), start=1)
              if name not in skipped]
    light = [(n, name, check) for n, name, check in to_run if check.get("slot") is False]
    heavy = [(n, name, check) for n, name, check in to_run if check.get("slot") is not False]
    slots = config.verify_slots(cfg)
    if to_run:
        _require_ready(cfg, cwd, lambda report: [mask_secrets(report)[-3000:]])
    folder = Path(tempfile.mkdtemp(prefix="swfactory-check-"))
    keep = False
    try:
        with _changed_env(ctx.base(), cwd) as changed_env:
            full_env = {**env, **changed_env}

            def run_group(group: list[tuple[int, str, Any]]) -> None:
                nonlocal keep
                for number, name, check in group:
                    log = folder / f"check-{number}.txt"
                    _announce(f"check: running {name} (output: {log})")
                    started = time.monotonic()
                    done = runner.run(check["command"], cwd, check["cwd"], log,
                                      _timeout_minutes({"checks": [name]}, cfg), full_env)
                    kept = {"passed": "", "failed": done.output[-3000:], "not_run": done.output}[done.status]
                    results[name] = {"command": check["command"], "status": done.status, "output": kept,
                                     "seconds": round(time.monotonic() - started, 1)}
                    if done.status != "passed":
                        results[name]["log"], keep = str(log), True

            run_group(light)
            if any(r["status"] != "passed" for r in results.values()):
                for number, name, check in heavy:
                    log = folder / f"check-{number}.txt"
                    note = "not run: skipped because a light check failed"
                    log.write_text(mask_secrets(f"command: {check['command']}\n{note}\n"), encoding="utf-8")
                    results[name] = {"command": check["command"], "status": "not_run", "output": note,
                                     "seconds": 0.0, "log": str(log)}
                    keep = True
            elif heavy:
                lock = (locks.shared_verify(ctx.store.root, "swfactory check", slots=slots)
                        if slots else contextlib.nullcontext())
                with lock:
                    run_group(heavy)
    finally:
        if not keep:
            shutil.rmtree(folder, ignore_errors=True)
    warnings = [f"left to the PR's CI, not run: {', '.join(skipped)}"] if skipped else []
    data = {"passed": all(r["status"] == "passed" for r in results.values()), "checks": results, "skipped": skipped}
    return data, warnings


def _manual_ac(task_id: str, ac: str, ctx: Context) -> State:
    """The record of a started task whose `ac` is a `manual` one that can be recorded now."""
    task, record = _verifiable(task_id, ctx)
    if ac not in task["acceptance"]:
        raise FactoryError("ac_not_in_task", f"{task_id} has no {ac}", EXIT_PRECONDITION)
    if task["acceptance"][ac] != "manual":
        message = f"{ac} is verified by its command; run swfactory task verify"
        raise FactoryError("ac_not_manual", message, EXIT_PRECONDITION)
    return record


def covers_behavior(entry: State, code_commit: str, cwd: Path,
                    judge: Callable[..., freshness.Decision] | None = None, *, ci: bool = False) -> bool:
    """Whether an AC's evidence was taken on committed code at or after the last behavioral change of the
    task, and (with `judge`) nothing that must be verified again came in from the base since."""
    commit = str(entry.get("commit") or "")
    return (bool(commit) and not entry.get("dirty")
            and (code_commit == commit or git.is_ancestor(code_commit, commit, cwd))
            and (judge is None or judge(commit, ci=ci).verify == "keep"))


def outdated_manual_evidence(task: dict[str, Any], record: State, code_commit: str, cwd: Path,
                             ctx: Context) -> list[str]:
    """The task's `manual` ACs whose evidence is missing or stale."""
    judge = _judge(task, record, _config(ctx), ctx)
    outdated = []
    for ac, how in task["acceptance"].items():
        entry = record["acceptance"].get(ac) or {}
        if how == "manual" and not (entry.get("status") == "verified" and _evidence_exists(entry.get("evidence"), ctx)
                                    and covers_behavior(entry, code_commit, cwd, judge)):
            outdated.append(ac)
    return outdated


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
    target = _evidence_dir(task_id, ctx) / f"{ac}{suffix}"
    cwd = workspace_path(record)
    commit = git.run(["rev-parse", "HEAD"], cwd)
    if suffix.lower() in TEXT_EVIDENCE:
        target.write_text(mask_secrets(evidence.read_text(encoding="utf-8", errors="replace")), encoding="utf-8")
    else:
        shutil.copyfile(evidence, target)
    relative = target.relative_to(ctx.store.root).as_posix()
    changed, _ = git.uncommitted(cwd)

    def apply(state: State) -> State:
        allowed = (*WORKING, "to_merge") if record["state"] == "to_merge" else WORKING
        if state["state"] not in allowed:
            _reject(state, "verify", "the task changed while attaching evidence")
        state["acceptance"][ac] = {"status": "verified", "evidence": relative, "commit": commit, "by": by,
                                   "dirty": bool(changed) or git.run(["rev-parse", "HEAD"], cwd) != commit}
        return state

    ctx.store.update_task(task_id, apply, "verify_manual")
    return {"task": task_id, "acceptance": {ac: {"status": "verified", "evidence": relative}}}, []


def refresh_manual(task_id: str, ac: str, reason: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Bind a `manual` AC's existing evidence to the current `HEAD`, recording why it still holds."""
    record = _manual_ac(task_id, ac, ctx)
    cwd = workspace_path(record)
    commit = git.run(["rev-parse", "HEAD"], cwd)
    changed, _ = git.uncommitted(cwd)
    dirty = bool(changed)
    refreshed: State = {}

    def apply(state: State) -> State:
        allowed = (*WORKING, "to_merge") if record["state"] == "to_merge" else WORKING
        if state["state"] not in allowed:
            _reject(state, "verify", "the task changed while refreshing evidence")
        entry = state["acceptance"].get(ac) or {}
        if not entry.get("commit") or not _evidence_exists(entry.get("evidence"), ctx):
            message = f"{ac} has no earlier evidence to refresh: record it with --evidence"
            raise FactoryError("evidence_not_found", message, EXIT_PRECONDITION)
        entry.update(commit=commit, dirty=dirty, previous_commit=entry["commit"], reason=reason, refreshed_at=now())
        refreshed.update(entry)
        return state

    ctx.store.update_task(task_id, apply, "refresh_manual")
    data = {"task": task_id, "acceptance": {ac: json.loads(mask_secrets(json.dumps(refreshed)))}}
    return data, [UNCOMMITTED_VERIFY] if dirty else []


SEVERITIES = ("blocker", "major", "minor")
FINDING_KINDS = ("quality", "conformance", "rule")
VERDICTS = ("pass", "fail")


def needs_review(task: dict[str, Any], cfg: dict[str, Any], ctx: Context | None = None) -> bool:
    """The task's `review` field (true, or a non-empty list in older designs), with the config's
    `always` / `never` applied. The last task of a multi-task change always gets a review unless
    reviews are disabled (`mode = "never"`)."""
    mode = cfg["review"]["mode"]
    if mode == "never":
        return False
    if mode == "always" or bool(task.get("review")):
        return True
    return ctx is not None and reviews.is_integration(task, ctx)


def _config(ctx: Context) -> dict[str, Any]:
    return config.load_config(ctx.main_checkout / ".factory" / "config.toml")


def _review_report(path: Path) -> dict[str, Any]:
    problems: list[str] = []
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FactoryError("review_invalid", f"{path} is not a readable JSON file: {exc}", EXIT_PRECONDITION) from exc
    if not isinstance(report, dict):
        problems.append("the review must be a JSON object")
        report = {}
    if not isinstance(report.get("commit"), str) or not re.fullmatch(r"[0-9a-f]{7,40}", report["commit"]):
        problems.append("commit must be the reviewed commit (git rev-parse HEAD)")
    if report.get("verdict") not in VERDICTS:
        problems.append(f"verdict must be one of {', '.join(VERDICTS)}")
    findings = report.get("findings")
    if not isinstance(findings, list):
        problems.append("findings must be a list")
        findings = []
    for number, finding in enumerate(findings, start=1):
        if not isinstance(finding, dict):
            problems.append(f"finding {number} must be an object")
            continue
        if finding.get("severity") not in SEVERITIES:
            problems.append(f"finding {number}: severity must be one of {', '.join(SEVERITIES)}")
        if finding.get("kind") not in FINDING_KINDS:
            problems.append(f"finding {number}: kind must be one of {', '.join(FINDING_KINDS)}")
        if not isinstance(finding.get("problem"), str) or not finding["problem"].strip():
            problems.append(f"finding {number}: problem is required")
    if problems:
        raise FactoryError("review_invalid", f"{path} is not a valid review", EXIT_PRECONDITION, problems)
    return {key: report[key] for key in ("commit", "verdict", "findings", "coverage", "finding_status", "diagnosis")
            if key in report}


def finish(task_id: str, memory: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Move the task to `to_merge` only if every closing criterion holds; it becomes `done` once
    its work is merged into the base branch."""
    task, _ = _started(task_id, ctx)
    delivered: list[dict[str, Any]] = []

    def read_notes(state: State) -> State:
        """Like the first review, `finish` hands over unread notes first; a pause blocks the task."""
        _require(state, WORKING, "finish")
        return _deliver_notes(state, delivered)

    record = ctx.store.update_task(task_id, read_notes, "finish_notes")
    if record["state"] == "blocked":
        data = {"task": task_id, "state": "blocked", "notes": delivered, "paused": True,
                "message": "paused by the person before finishing: stop here"}
        return data, _card(task, record, ctx)
    base = ctx.base_or_raise()
    cwd = workspace_path(record)
    problems: list[str] = []
    cfg = _config(ctx)
    code_commit = git.last_code_commit(base, cwd, cfg)
    judge = _judge(task, record, cfg, ctx)
    mode, why = ci_mode(task, record, cfg, ctx)
    left_checks, _ = deferred_to_ci(record)
    if mode == "local" and left_checks:
        problems.append(f"{', '.join(f'check:{name}' for name in left_checks)} was left to CI but must pass locally "
                        f"({why}): run swfactory task verify {task_id} again")
    ci_execs = _ci_kept_executions(record)
    for ac in task["acceptance"]:
        entry = record["acceptance"].get(ac) or {}
        status = entry.get("status", "pending")
        if status != "verified" and not (status == "deferred" and mode == "defer"):
            problems.append(f"{ac} is {status}, not verified")
        elif not _evidence_exists(entry.get("evidence"), ctx):
            problems.append(f"the evidence of {ac} is missing: verify it again")
        elif not covers_behavior(entry, code_commit, cwd, judge, ci=entry.get("execution") in ci_execs):
            if task["acceptance"][ac] == "manual":
                problems.append(f"the manual evidence of {ac} is stale: it does not cover current committed "
                                "behavior; renew it with task verify --manual (--refresh --reason, or new "
                                "--evidence)")
            else:
                problems.append(f"the evidence of {ac} does not cover current committed behavior: verify it again")
    changed, untracked = git.uncommitted(cwd)
    if changed:
        problems.append(f"the workspace has uncommitted changes ({', '.join(changed[:5])}"
                        f"{', ...' if len(changed) > 5 else ''}): commit or discard them")
    problems += check_problems(task, record, code_commit, cwd, cfg, ctx)
    status = reviews.gates(task, record, cfg, ctx, last_behavior=code_commit).get(review_policy.REVIEW, "passed")
    if status == "stale":
        problems.append("the review does not cover the last commit with code or current design"
                        + (f" or what came in from the base ({_why_repeat(decision)})"
                           if (decision := _review_decision(task, record, cfg, ctx)) else ""))
    elif status != "passed":
        problems.append(f"the review has no current pass verdict ({status})")
    if not memory.strip():
        problems.append("memory was not evaluated: pass --memory '<summary>' or --memory none")
    if not task["approved"]:
        problems.append(f"the approval of {task['change']} is no longer valid")
    changed_files = git.changed_files(base, cwd)
    problems += _unapproved_categories(task_id, record, cwd, base, cfg)
    if problems:
        raise FactoryError("gates_not_met", f"{task_id} cannot be done yet", EXIT_PRECONDITION, problems,
                           next=f"fix each item in details, then swfactory task finish {task_id} --memory <summary>")

    out_of_scope = _outside_scope(task, changed_files, cfg)
    commits = git.branch_commits(base, cwd)
    behind = git.behind(base, cwd)

    def apply(state: State) -> State:
        state = transition(state, "finish")
        state["memory"] = memory
        state["scope_warnings"] = out_of_scope
        state["commits"] = commits
        return state

    updated = ctx.store.update_task(task_id, apply, "finish")
    ctx.store.release_claim(task_id)
    warnings = [f"changed outside the task scope: {path}" for path in out_of_scope]
    owed_checks, owed_acceptance = deferred_to_ci(record, judge)
    if owed_checks:
        if deferred_quick_passed(updated):
            warnings.append(f"related tests passed locally; full suite in CI "
                            f"({_named_deferred(owed_checks, owed_acceptance)}): do not merge on red")
        else:
            warnings.append(f"proven by the PR's CI, not run here ({_named_deferred(owed_checks, owed_acceptance)}): "
                            "do not merge on red")
    warnings += _untracked_warning(untracked)
    unfixed = review_policy.open_findings(updated)
    for finding in unfixed:
        at = review_policy.where(finding)
        warnings.append(f"open finding {finding['id']} ({finding['severity']}{f', {at}' if at else ''}): "
                        f"{' '.join(finding['problem'].split())}")
    if behind:
        warnings.append(f"the base moved {behind} commit{'s' if behind != 1 else ''} since this branch: "
                        "run `swfactory task update` and verify again")
    if cfg["review"]["mode"] != "never" and reviews.missing_whole_change_review(task, updated, ctx):
        warnings.append("no review covered the whole change")
    pr_on_done = str(cfg["git"]["pr_on_done"])
    integrate = _integrate_mode(task, cfg)
    warnings += _card(task, updated, ctx)
    published: dict[str, Any] | None = None
    next_step: str | None = None
    if pr_on_done == "always" and integrate == "pr":
        try:
            published, pub_warnings = publish(task_id, ctx)
            warnings += pub_warnings
            next_step = published.get("next_step")
        except FactoryError as exc:
            warnings.append(f"finished, but publishing failed: {exc.message}")
            next_step = f"swfactory task publish {task_id}"
    else:
        warnings += _push_quietly(updated["workspace"]["branch"], ctx)
        if pr_on_done in ("offer", "always"):
            next_step = f"swfactory task publish {task_id}"
    data = {
        "task": task_id, "state": "to_merge", "memory": memory, "scope_warnings": out_of_scope,
        "notes": delivered, "open_findings": unfixed, "published": published,
    }
    if next_step:
        data["next_step"] = next_step
    return data, warnings


def check_problems(task: dict[str, Any], record: State, code_commit: str, cwd: Path, cfg: dict[str, Any],
                   ctx: Context) -> list[str]:
    """Why the task's checks do not prove the current code; empty when they do. `finish` and every
    review require it."""
    problems: list[str] = []
    checks = record.get("checks") or {}
    if checks.get("policy_digest", file_policy.digest(cfg)) != file_policy.digest(cfg):
        problems.append("memory/freshness policy changed: verify again")
    if not cfg["checks"]:
        problems.append("the repository has no project checks, and a task needs at least one: add it to [checks] in "
                        ".factory/config.toml (for example test = \"pytest\")")
    elif checks.get("status", "not_run") != "passed":
        problems.append(f"the project checks are {checks.get('status', 'not_run')}, not passed")
    elif checks.get("dirty"):
        problems.append("the project checks ran with uncommitted changes: commit them and verify again")
    elif checks["commit"] != code_commit and not git.is_ancestor(code_commit, checks["commit"], cwd):
        problems.append("the project checks passed on an older commit: run swfactory task verify again")
    elif (judge := _judge(task, record, cfg, ctx)) and (stale_why := _stale_checks_reason(record, judge)):
        problems.append("the project checks passed before code came in from the base "
                        f"({stale_why}): run swfactory task verify again")
    else:
        problems += [f"the evidence of the {name} check is missing: verify again"
                     for name, path in (checks.get("evidence") or {}).items() if not _evidence_exists(path, ctx)]
    if checks.get("plan_digest"):
        try:
            current_plan = verification.digest(verification.plan(task, cfg["checks"]))
        except FactoryError as exc:
            problems.append(exc.message)
        else:
            if checks["plan_digest"] != current_plan:
                problems.append("verification commands or acceptance bindings changed: verify again")
    return problems


def _review_decision(task: dict[str, Any], record: State, cfg: dict[str, Any],
                     ctx: Context) -> freshness.Decision | None:
    """What came in from the base after the last review, when that makes the review stale."""
    runs = reviews._runs(record)
    judge = _judge(task, record, cfg, ctx) if runs else None
    decision = judge(str(runs[-1]["commit"])) if judge else None
    return decision if decision and decision.review != "keep" else None


def _why_repeat(decision: freshness.Decision) -> str:
    return "; ".join(decision.reasons[:3]) or ", ".join(decision.incoming[:3])


def _evidence_exists(relative: str | None, ctx: Context) -> bool:
    return bool(relative) and (ctx.store.root / str(relative)).is_file()


def _unapproved_categories(task_id: str, record: State, cwd: Path, base: str, cfg: dict[str, Any]) -> list[str]:
    """A `finish` problem for each sensitive category the branch touches without its approval, or
    with an approval that a later change to the files that trigger it made outdated."""
    problems = []
    for found in sensitive_state(record, base, cwd, cfg, worktree=False):
        if found["state"] == sensitive.APPROVED:
            continue
        name, files = found["category"], ", ".join(found["files"])
        if found["state"] == sensitive.OUTDATED:
            problems.append(f"the approval of the sensitive category '{name}' is outdated: "
                            f"{', '.join(found['changed'])} changed since commit {found['approval']['commit'][:7]}; "
                            f"the person approves again with swfactory task approve-category {task_id} {name} "
                            f"--note '<why>'")
            continue
        about = f" ({found['description']})" if found["description"] else ""
        problems.append(f"the change touches the sensitive category '{name}'{about} in {files}: the person approves "
                        f"it with swfactory task approve-category {task_id} {name} --note '<why>'")
    return problems


def _touching(files: list[str], base: str, cwd: Path, cfg: dict[str, Any],
              worktree: bool = False) -> dict[str, list[str]]:
    """The sensitive categories (`approvals.categories`) the branch touches, with the files that
    trigger each; with `worktree`, uncommitted changes count too."""
    return sensitive.touching(files, cfg["approvals"]["categories"],
                              lambda matched: git.changed_lines(base, matched, cwd, worktree))


def _touched_categories(files: list[str], base: str, cwd: Path, cfg: dict[str, Any],
                        worktree: bool = False) -> list[str]:
    return list(_touching(files, base, cwd, cfg, worktree))


def sensitive_state(record: State | None, base: str, cwd: Path, cfg: dict[str, Any],
                    worktree: bool = True) -> list[dict[str, Any]]:
    """The sensitive categories the task touches, each with its files, `needed | approved | outdated`
    (an approval ends when one of the files that triggered it changes) and its approval."""
    categories = cfg["approvals"]["categories"]
    if not categories or not cwd.is_dir():
        return []
    files = git.changed_files(base, cwd)
    if worktree:
        files = sorted({*files, *(path for found in git.uncommitted(cwd) for path in found)})
    touched = _touching(files, base, cwd, cfg, worktree)
    if not touched:
        return []
    head = git.head(cwd) or "HEAD"
    entries: dict[str, dict[str, Any]] = {e["category"]: e for e in (record or {}).get("category_approvals") or []}
    shown = []
    for name, matched in touched.items():
        entry = entries.get(name)
        digest = sensitive.files_digest(git.blob_ids(head, matched, cwd))
        state = sensitive.status(entry, digest)
        changed: list[str] = []
        if state == sensitive.OUTDATED and entry:
            changed = _changed_since(entry, matched, head, cwd) or matched
        shown.append({
            "category": name, "description": categories[name].get("description"), "files": matched, "state": state,
            "approval": {"approved_at": entry.get("approved_at"), "note": entry.get("note"),
                         "commit": entry.get("commit"), "legacy": not entry.get("digest")} if entry else None,
            "changed": changed,
        })
    return shown


def _changed_since(entry: dict[str, Any], matched: list[str], head: str, cwd: Path) -> list[str]:
    paths = sorted({*matched, *(entry.get("files") or [])})
    try:
        then = git.blob_ids(entry["commit"], paths, cwd)
    except FactoryError:  # the approved commit is gone: nothing says which one changed
        return []
    now_ = git.blob_ids(head, paths, cwd)
    return [path for path in paths if then[path] != now_[path]]


def _sensitive_of(record: State | None, ctx: Context, worktree: bool = True) -> list[dict[str, Any]]:
    """`sensitive_state` of a task with a workspace; nothing without one or when the base is unknown."""
    cfg = _config(ctx)
    if not (cfg["approvals"]["categories"] and record and record.get("workspace")):
        return []
    base = ctx.base()
    return sensitive_state(record, base, workspace_path(record), cfg, worktree) if base else []


WAIT_APPROVAL_POLL = 1.0


def _sensitive_shown(task_id: str, record: State | None, ctx: Context) -> list[dict[str, Any]]:
    try:
        return _sensitive_of(record, ctx)
    except FactoryError:  # showing a task never fails for this
        return []


def wait_approval(task_id: str, timeout: float, ctx: Context) -> dict[str, Any]:
    """Wait until every sensitive category the task touches is approved (`pending: true` on timeout).
    While it waits the record says so, so the board can show the person that the agent is stuck on it."""
    if not 0 <= timeout <= reviews.WAIT_MAX_SECONDS:
        raise FactoryError("usage_error", f"wait timeout must be between 0 and {reviews.WAIT_MAX_SECONDS} seconds",
                           EXIT_USAGE)
    _started(task_id, ctx)

    def mark(until: str | None) -> None:
        def apply(state: State) -> State:
            state["approval_wait"] = {"until": until} if until else None
            return state
        ctx.store.update_task(task_id, apply, "approval_wait")

    deadline = time.monotonic() + timeout
    waiting = False
    try:
        while True:
            found = _sensitive_of(ctx.store.read_task(task_id), ctx)
            todo = [c for c in found if c["state"] != sensitive.APPROVED]
            if not todo or time.monotonic() >= deadline:
                break
            if not waiting:
                waiting = True
                mark(iso(time.time() + timeout))
            time.sleep(min(WAIT_APPROVAL_POLL, max(0.0, deadline - time.monotonic())))
    finally:
        if waiting:
            mark(None)
    data: dict[str, Any] = {"task": task_id, "sensitive": found, "pending": bool(todo)}
    if todo:
        data["next_step"] = f"swfactory task wait {task_id} --approval --timeout 1800 --json"
    return data


def approve_category(task_id: str, category: str, note_text: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Record the person's explicit approval of a sensitive category for this task, independent of
    and in addition to the design approval. It covers the files that trigger the category, as they are
    at the workspace's HEAD, and ends when one of them changes. Approving again replaces the entry.
    A category not in the config, or that the task does not touch, is refused."""
    _, record = _started(task_id, ctx)
    cfg = _config(ctx)
    categories = cfg["approvals"]["categories"]
    if category not in categories:
        known = ", ".join(sorted(categories)) or "none"
        raise FactoryError("category_unknown", f"no approval category '{category}' in .factory/config.toml "
                           f"(known: {known})", EXIT_PRECONDITION)
    found = {c["category"]: c for c in _sensitive_of(record, ctx)}
    if category not in found:
        touched = ", ".join(sorted(found)) or "none"
        raise FactoryError("category_not_touched", f"{task_id} does not touch the sensitive category '{category}' "
                           f"(it touches: {touched}): an approval would cover nothing", EXIT_PRECONDITION,
                           next="approve a category the change touches, or wait until the agent changes its files")
    cwd, matched = workspace_path(record), found[category]["files"]
    head = git.head(cwd) or "HEAD"
    entry = {"category": category, "approved_at": now(), "note": note_text, "commit": git.head(cwd),
             "files": matched, "digest": sensitive.files_digest(git.blob_ids(head, matched, cwd))}
    uncommitted = sorted(set(matched) & {p for kind in git.uncommitted(cwd) for p in kind})
    replaced = False

    def apply(state: State) -> State:
        nonlocal replaced
        _require(state, ACTIVE, "approve a category for")
        others = [e for e in state.get("category_approvals") or [] if e.get("category") != category]
        replaced = len(others) != len(state.get("category_approvals") or [])
        state["category_approvals"] = [*others, entry]
        return state

    updated = ctx.store.update_task(task_id, apply, "category_approved")
    warnings = [f"{', '.join(uncommitted)} not committed yet: the approval covers the committed version"
                ] if uncommitted else []
    return {"task": task_id, "approval": entry, "replaced": replaced,
            "category_approvals": updated["category_approvals"]}, warnings


def _outside_scope(task: dict[str, Any], files: list[str], cfg: dict[str, Any]) -> list[str]:
    """Files outside the task's `scope` globs, ignoring `docs/` and `.factory/`."""
    scope = task.get("scope")
    if not scope:
        return []
    return [
        path for path in files
        if not path.startswith(".factory/") and not file_policy.memory(path, cfg)
        and not any(fnmatch.fnmatch(path, g) for g in scope)
    ]


def publish(task_id: str, ctx: Context, wait_ci: int = 0) -> tuple[dict[str, Any], list[str]]:
    """Push the task branch (only it, never forced) and open its PR against the base branch, or
    reuse the open one; a task that integrates by `merge` has its PR merged right away, unless its
    CI failed or is still running after `wait_ci` minutes. With `pr` (the person merges) `wait_ci`
    waits for the CI of the pushed commit and reports it, never merging. Without a usable `gh` the PR
    (and the merge) is left to the person."""
    if wait_ci < 0:
        raise FactoryError("usage_error", "--wait-ci takes minutes, 0 or more", EXIT_USAGE)
    with system.try_lock(ctx.store.root / "locks" / f"publish-{task_id}.lock") as free:
        if not free:
            raise FactoryError("publish_running", f"{task_id} is already being published", EXIT_PRECONDITION,
                               next=f"once it ends, read the result: swfactory task show {task_id}")
        data, warnings = _publish(task_id, ctx, wait_ci)
    if wait_ci and data["integrate"] != "merge" and data["pull_request"] and not data["merged"]:
        warnings += _wait_pr_ci(task_id, data, ctx, wait_ci)  # the lock is released: nothing is held while waiting
    return data, warnings


def _wait_pr_ci(task_id: str, data: dict[str, Any], ctx: Context, minutes: int) -> list[str]:
    """`pr` mode with `--wait-ci`: wait for the CI of the pushed commit and put it in `data["ci"]` with what to do
    next. Never merges, never updates the branch; a PR the person merged meanwhile is recorded as merged."""
    number, branch = data["pull_request"]["number"], data["branch"]
    head = git.commit_of(f"refs/heads/{branch}", ctx.main_checkout)
    if head is None:
        return []
    ci, error = landing.wait_for_ci(number, head, minutes, ctx.main_checkout)
    warnings: list[str] = []
    try:
        pr = git.pr_state(number, ctx.main_checkout)
    except FactoryError:
        pr = {}
    if pr.get("state") == "MERGED":  # the person merged it while swfactory waited
        warnings += sync.refresh(ctx.main_checkout, ctx.store.root, ctx.base_or_raise())
        warnings += _apply_merge(task_id, "to_merge", True, pr.get("mergedAt") or now(), False, ctx)
        data.update(merged=True, state="done", ci=ci)
        return warnings
    data["ci"] = ci
    again = f"swfactory task publish {task_id} --wait-ci <minutes>"
    if ci is None:
        warning = f"PR #{number} is published, but its CI could not be read ({error})"
        data["next_step"] = f"{warning}; publish again with `{again}`, or check the CI yourself"
    elif ci["status"] == "failed":
        warning = f"PR #{number} is published, but its CI failed ({', '.join(ci['failed'])})"
        data["next_step"] = (f"{warning}; fix the task: swfactory task rework {task_id} "
                             f"--feedback \"<failing checks: {', '.join(ci['failed'])}>\"")
    elif ci["status"] == "pending":
        warning = f"PR #{number} is published, but its CI is still running ({', '.join(ci['pending'])})"
        data["next_step"] = f"{warning}; publish again with `{again}`, or tell the person"
    else:
        data["next_step"] = f"CI {ci['status']}: the person merges PR #{number}"
        return warnings
    return [*warnings, warning]


_SCANNING_WHY = {"no_permission": "no permission", "not_enabled": "it is not enabled for the repository"}


def _integrate_mode(task: dict[str, Any], cfg: dict[str, Any]) -> str:
    """Effective integration mode for a task: its own `integrate` or `git.integrate`."""
    return str(task.get("integrate") or cfg["git"]["integrate"])


def _unpublished(task: dict[str, Any], record: State | None, cfg: dict[str, Any]) -> bool:
    """Whether a finished task integrates by PR and has not opened one yet."""
    return (
        record is not None
        and record["state"] == "to_merge"
        and _integrate_mode(task, cfg) == "pr"
        and not record.get("pull_request")
    )


def _publish(task_id: str, ctx: Context, wait_ci: int) -> tuple[dict[str, Any], list[str]]:
    task, record = _started(task_id, ctx)
    if record["state"] != "to_merge":
        _reject(record, "publish", f"it is {record['state']}; only a finished task waiting to be merged is published")
    base = ctx.base_or_raise()
    branch = record["workspace"]["branch"]
    git.push_branch(branch, ctx.main_checkout)

    warnings: list[str] = []
    pull_request = None
    try:
        git.gh_version(ctx.main_checkout)
        lang = _config(ctx)["language"]["artifacts"]
        judge = _judge(task, record, _config(ctx), ctx)
        pull_request = git.pr_for_branch(branch, ctx.main_checkout) or git.pr_create(
            base, branch, f"{task_id}: {task['title']}", mask_secrets(pr_body(task, record, lang, judge)),
            ctx.main_checkout
        )
    except FactoryError as exc:
        if exc.code not in ("gh_unavailable", "gh_failed", "gh_timeout"):
            raise
        warnings.append(f"{exc.message}: the branch {branch} is pushed; open the PR against {base} yourself")

    mode = _integrate_mode(task, _config(ctx))  # `pr` (the person merges) or `merge`
    merged, merged_at = False, None
    ci: dict[str, Any] | None = None
    blocker: str | None = None
    conflicts: list[str] = []
    scan: dict[str, Any] | None = None  # the PR's new code scanning alerts, when they were read
    scan_mode = str(_config(ctx)["git"]["code_scanning"])

    def apply(state: State) -> State:
        _require(state, ("to_merge",), "publish")  # it may have been merged meanwhile
        state["pull_request"] = pull_request or state.get("pull_request")
        state["published_at"] = now()
        return state

    record = ctx.store.update_task(task_id, apply, "publish")
    warnings += _card(task, record, ctx)
    if pull_request:
        warnings += orca.link_pull_request(workspace_path(record), pull_request["number"])
        finished_at = (record.get("commits") or [None])[-1]
        if finished_at and finished_at == git.commit_of(f"refs/heads/{branch}", ctx.main_checkout):
            warnings += mark_proven(finished_at, _proven_words(record), ctx)
        added = _added_after(finished_at, branch, base, ctx) if mode == "merge" else 0
        if added:
            blocker = (f"PR #{pull_request['number']} was not merged: {added} commit(s) were added after the task was "
                       f"finished, so its checks and review do not cover them; run swfactory task rework {task_id} "
                       "--feedback \"<what changed>\", or merge the PR yourself")
            warnings.append(blocker)
        elif mode == "merge":
            left_checks, left_acceptance = deferred_to_ci(record, _judge(task, record, _config(ctx), ctx))
            deferred = _named_deferred(left_checks, left_acceptance) if left_checks or left_acceptance else ""
            landed = landing.land(
                branch=branch, worktree=activity.workspace_path(record), number=pull_request["number"],
                minutes=wait_ci, base=base, main_checkout=ctx.main_checkout, state_root=ctx.store.root,
                task_id=task_id, deferred=deferred, proven=finished_at,
                checks=lambda folder: run_checks(folder, ctx)[0], code_scanning=scan_mode)
            merged, ci, blocker, conflicts = landed.merged, landed.ci, landed.reason, landed.conflicts
            scan = landed.code_scanning
            if landed.updated:
                warnings.append(f"the base was merged into {branch} ({landed.updated[:9]}): the checks and reviews "
                                "recorded so far ran on the previous commit")
            if blocker:
                warnings.append(blocker)
        if scan is None and scan_mode != "off" and not merged:
            head = git.commit_of(f"refs/heads/{branch}", ctx.main_checkout)
            scan = git.code_scanning_alerts(pull_request["number"], base, ctx.main_checkout, CI_TIMEOUT_SHOW, head=head)
        if merged:
            try:
                merged_at = git.pr_state(pull_request["number"], ctx.main_checkout).get("mergedAt")
            except FactoryError:
                merged_at = None
    elif mode == "merge":
        warnings.append(f"the task integrates by merge, but without gh it cannot be merged: merge {branch} "
                        f"into {base} yourself")
    if merged:
        warnings += sync.refresh(ctx.main_checkout, ctx.store.root, base)
        warnings += _apply_merge(task_id, "to_merge", True, merged_at or now(), False, ctx)
    data = {"task": task_id, "branch": branch, "integrate": mode, "pull_request": pull_request,
            "merged": merged, "state": "done" if merged else "to_merge", "ci": ci}
    if scan is not None and pull_request:
        shown = code_scanning_view(scan_mode, scan, pull_request)
        data["code_scanning"] = shown
        if shown["count"] and not (shown["blocked"] and blocker and "code scanning alert" in blocker):
            warnings.append(scanning_line(shown, pull_request["number"]))
        elif shown["status"] == "pending" and not (blocker and "code scanning" in blocker):
            warnings.append(f"code scanning has not analysed PR #{pull_request['number']}'s head commit yet (pending)")
        elif shown["status"] == "unavailable" and scan_mode == "block":
            warnings.append(f"code scanning could not be read ({_SCANNING_WHY.get(shown['why'], 'error')}): "
                            "the merge was not stopped by it")
    if blocker:
        data["next_step"] = blocker
    if conflicts:
        data["conflicts"] = conflicts
    return data, warnings


def _added_after(finished_at: str | None, branch: str, base: str, ctx: Context) -> int:
    """Commits of the branch made after the task was finished, other than the base merged in (with its
    conflicts resolved, which the CI or the checks of `landing` test)."""
    if not finished_at:
        return 0
    cwd, upstream = ctx.main_checkout, f"origin/{base}"
    skip = [f"^{upstream}"] if git.ref_exists(upstream, cwd) else []
    return len(git.run(["rev-list", "--no-merges", f"refs/heads/{branch}", f"^{finished_at}", *skip], cwd).split())


def mark_proven(commit: str, words: str, ctx: Context) -> list[str]:
    """Set swfactory's status on a pushed commit. It never stops what was being done: a warning at most."""
    try:
        git.set_evidence_status(commit, words, ctx.main_checkout)
    except FactoryError as exc:
        return [f"the pull request does not show swfactory's status ({exc.message})"]
    return []


def _proven_words(record: State) -> str:
    """What the finished task proved, in one line: "5/5 criteria, checks passed, reviewed"."""
    found = [(entry or {}).get("status") for entry in record["acceptance"].values()]
    left = found.count("deferred")
    return ", ".join([f"{found.count('verified')}/{len(found)} criteria" + (f" ({left} left to CI)" if left else ""),
                      f"checks {(record.get('checks') or {}).get('status', 'not run')}",
                      *(["reviewed"] if record["reviews"] else [])])


def pr_body(task: dict[str, Any], record: State, lang: str = "en",
            judge: Callable[..., freshness.Decision] | None = None) -> str:
    """PR description from the task: change, AC with evidence, reviews with every finding, memory
    and what remains pending, in `[language] artifacts` (`lang`)."""
    def say(english: str, **fields: object) -> str:
        return language.text(lang, english, **fields)

    lines = [say("Task {task} of change {change} (design: `{design}`).",
                 task=task["id"], change=task["change"], design=task["design"])]
    if unfixed := review_policy.open_findings(record):
        lines += ["", f"## {say('Open findings (not confirmed as fixed)')}", ""]
        for finding in unfixed:
            at = review_policy.where(finding)
            lines.append(f"- {finding['id']} {finding['severity']}{f' {at}' if at else ''}: "
                         f"{' '.join(finding['problem'].split())}")
    lines += ["", f"## {say('Acceptance criteria')}", ""]
    for ac, how in task["acceptance"].items():
        entry = record["acceptance"].get(ac) or {}
        evidence = Path(entry["evidence"]).name if entry.get("evidence") else say("no evidence")
        lines.append("- " + say("{ac} ({how}): {status} — evidence `{evidence}`", ac=ac, how=verification.describe(how),
                                status=entry.get("status", "pending"), evidence=evidence))
    checks = record.get("checks") or {}
    lines += ["", say("Project checks: {status}.", status=checks.get("status", "not run"))]
    left_checks, left_acceptance = deferred_to_ci(record, judge)
    if left_checks:
        if deferred_quick_passed(record):
            lines += ["", say("**Related tests passed locally; full suite in CI** ({named}): do not merge it on red.",
                              named=_named_deferred(left_checks, left_acceptance))]
        else:
            lines += ["", say("**Proven by this PR's CI** ({named}), not run locally: do not merge it on red.",
                              named=_named_deferred(left_checks, left_acceptance))]
    lines += ["", f"## {say('Reviews')}", ""]
    if not record["reviews"]:
        lines.append(f"- {say('none required')}")
    for review in record["reviews"]:
        lines.append("- " + say("{type} by {reviewer}, round {round}: {verdict}", type=review["type"],
                                reviewer=review["reviewer"], round=review["round"], verdict=review["verdict"]))
        for finding in review["findings"]:
            lines.append(f"  - {finding['severity']} {review_policy.where(finding)}: {finding['problem']}")
    lines += ["", f"## {say('Memory')}", "", str(record.get("memory") or say("none")), "", f"## {say('Pending')}", ""]
    pending = [say("changed outside the task scope: `{path}`", path=p) for p in record.get("scope_warnings") or []]
    lines += [f"- {p}" for p in pending] or [f"- {say('nothing')}"]
    return "\n".join(lines) + "\n"


STALE_MINUTES = 10
ACTIVE = ("in_progress", "in_review", "blocked", "interrupted")
# States whose lead agent must still be running: liveness is checked and recover is allowed.
WORKING = ("in_progress", "in_review")


def _liveness_and_interrupt(task: dict[str, Any], ctx: Context,
                            persist: bool = True) -> tuple[str | None, State | None]:
    """Ask Orca about the lead agent of an `in_progress` or `in_review` task; a session that
    finished before `finish` moves the task to `interrupted` now (not with `persist` false: a
    preview changes nothing)."""
    record = ctx.store.read_task(task["id"])
    if record is None or record["state"] not in WORKING:
        return None, record
    attempt = record["attempts"][-1]["id"]
    liveness = runs.liveness_of(ctx.store.root, record["attempts"][-1].get("run"))
    if liveness == "finished" and persist:
        def interrupt(state: State) -> State:
            if state["state"] not in WORKING or state["attempts"][-1]["id"] != attempt:
                return state  # something else changed the task meanwhile
            return transition(state, "interrupt")

        record = ctx.store.update_task(task["id"], interrupt, "interrupted")
        _card(task, record, ctx)
    return liveness, record


def _broken_link(record: State | None) -> bool | None:
    """True if the task's workspace folder no longer exists."""
    if record is None or record["state"] not in ACTIVE or not record.get("workspace"):
        return False
    return not workspaces.exists(workspace_path(record))


def _minutes_since(timestamp: str | None) -> int | None:
    if not timestamp:
        return None
    return int((datetime.datetime.now(datetime.UTC) - parse(timestamp)).total_seconds() // 60)


def sync_repo(ctx: Context, force: bool = True) -> list[str]:
    """Fetch origin, bring the local base branch up to date (see swfactory.sync) and record the
    tasks whose work is now merged."""
    warnings = sync.refresh(ctx.main_checkout, ctx.store.root, ctx.base(), force)
    return warnings + record_merges(ctx) + record_deploys(ctx)


def sync_command(ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """`swfactory sync`: fetch, update the base branch and report where it stands."""
    warnings = sync_repo(ctx)
    base = ctx.base()
    data: dict[str, Any] = {"base": base, "head": None}
    if base and not git.ref_exists(base, ctx.main_checkout):
        warnings.append(f"the base branch {base} does not exist here: set [git] base in .factory/config.toml")
    if base and git.ref_exists(base, ctx.main_checkout):
        data["head"] = git.run(["rev-parse", base], ctx.main_checkout)
    return data, warnings


def status(ctx: Context, full: bool = False) -> tuple[dict[str, Any], list[str]]:
    """Summary, every task and what needs attention, with liveness from Orca. Fetches and looks
    for merges, deploys and usage limits first, at most once a minute (`full`: looks always)."""
    synced = sync.refresh(ctx.main_checkout, ctx.store.root, ctx.base(), force=False)
    observe = sync.observation_due(ctx.store.root) or full
    if observe:
        synced += record_merges(ctx) + record_deploys(ctx)
    all_tasks = catalog(ctx)
    cfg = _config(ctx)
    rows: list[dict[str, Any]] = []
    attention: list[str] = []
    run_index = runs.by_subject(ctx.store.root)
    awaiting = awaiting_approval(ctx)
    attention += [f"{change} is awaiting approval" for change in awaiting]

    places = locks.verify_places(ctx.store.root)
    for task in all_tasks.values():
        liveness, record = _liveness_and_interrupt(task, ctx)
        if observe:
            record = limits.refresh(task["id"], ctx)
        row = task_row(task, record, liveness, _broken_link(record), cfg, ctx)
        reviewing = record is not None and row["state"] == "in_review" and (
            row["review_status"].get("review") in ("running", "pending"))
        needing = (activity.task_needing(task["id"], record, ctx.store.root, run_index, reviewing)
                   if record and record["state"] in ACTIVE else None)
        if record and row["state"] == "to_merge" and record.get("published_at") and (
                scanning := code_scanning_status(record, ctx)):
            row["code_scanning"] = scanning
            if scanning["count"]:
                attention.append(f"{task['id']}: {scanning_line(scanning, record['pull_request']['number'])}")
        if place := places.get(task["id"]):
            row["verify_lock"] = place
        row["needs_you"] = needing is not None
        row["needs_note"] = needing and (
            f"{task['id']} is waiting for you: answer its agent in its terminal" if needing["state"] == "waiting"
            else f"{task['id']} asks you: {needing.get('detail') or 'answer its agent in its terminal'}"
            if needing["state"] == "asking"
            else f"{task['id']}: its agent stopped at a usage limit" if needing["state"] == "limited"
            else f"{task['id']}: its setup hook failed: fix the cause and run swfactory task setup {task['id']}"
            if needing["state"] == "setup_failed"
            else f"{task['id']}: its agent failed: {needing.get('detail') or 'unknown error'}")
        rows.append(row)
        attention += _attention(row)

    counts: dict[str, int] = {}
    for row in rows:
        counts[row["state"]] = counts.get(row["state"], 0) + 1
    summary = {"awaiting_approval": awaiting, "tasks": counts}
    lingering = _lingering_agents(rows, run_index)
    if lingering:
        done = ", ".join(dict.fromkeys(agent["task"] for agent in lingering))
        attention.append(f"1 agent of finished tasks is still open ({done}): close its terminal when you no longer "
                         "need it" if len(lingering) == 1 else
                         f"{len(lingering)} agents of finished tasks are still open ({done}): close their terminals "
                         "when you no longer need them")
    return {"summary": summary, "tasks": rows, "attention": attention, "lingering_agents": lingering}, synced


def _lingering_agents(rows: list[dict[str, Any]], index: dict[tuple[str, str], list[runs.Run]]
                      ) -> list[dict[str, Any]]:
    """The agents still alive whose task is done (nothing stops them but the person)."""
    return [{"task": row["id"], "run": run["id"], "role": run["role"], "provider": run["provider"]}
            for row in rows if row["state"] == "done"
            for run in index.get(("task", row["id"]), []) if runs.liveness(run) == "alive"]


def task_row(task: dict[str, Any], record: State | None, liveness: str | None, broken: bool | None,
             cfg: dict[str, Any], ctx: Context, review_status: bool = True) -> dict[str, Any]:
    """One task as `status` shows it, from its record and what Orca said about it. `review_status`
    False skips the review gates (git calls) for a task whose reviews no longer matter."""
    row = view(task, ctx)
    statuses = reviews.gates(task, record, cfg, ctx) if record and review_status else None
    attempt = last_attempt(record)
    checkpoint = (record or {}).get("last_checkpoint")
    row.update(
        agent=attempt.get("agent"),
        model=attempt.get("model"),
        reviewer=attempt.get("reviewer"),
        reviewer_model=attempt.get("reviewer_model"),
        review_agent=reviews.review_agent(record, cfg),
        liveness=liveness,
        last_checkpoint=checkpoint,
        minutes_since_checkpoint=_minutes_since((checkpoint or {}).get("at") or attempt.get("started_at")),
        acceptance={"verified": _verified_count(record), "total": len(task["acceptance"])},
        reviews=[{k: r[k] for k in ("type", "round", "verdict", "commit")} for r in (record or {}).get("reviews", [])],
        review_status=statuses or {},
        review_runs=(record or {}).get("review_runs", []),
        review_diagnosis=(record or {}).get("review_diagnosis"),
        finding_status=review_policy.findings(record or {}),
        memory_policy=file_policy.settings(cfg),
        pull_request=(record or {}).get("pull_request"),
        rework=(record or {}).get("rework") or [],
        broken_link=broken,
        limit=(record or {}).get("limit"),
        unpublished=_unpublished(task, record, cfg),
        next_step=_next_step(row, record, task, cfg, ctx, statuses=statuses),
    )
    return row


def awaiting_approval(ctx: Context) -> list[str]:
    waiting = []
    for change_id, folder in design_model.change_folders(ctx.changes_dir):
        if not (folder / "design.md").exists() or (folder / "rejection.json").exists():
            continue
        if not design_model.is_current(folder):
            waiting.append(change_id)
    return waiting


def _attention(row: dict[str, Any]) -> list[str]:
    task, state, reason = row["id"], row["state"], row["reason"]
    notes = []
    if state == "done" and row["next_step"].startswith("merged: remove its workspace"):
        notes.append(f"{task} is merged: remove its workspace and branch? (swfactory task cleanup {task})")
    if state == "blocked" and reason == limits.REASON:
        notes.append(f"{task}: {limits.describe(row.get('limit'))}; resume it with swfactory task resume {task}")
    elif state == "blocked":
        notes.append(f"{task} is blocked: {reason}")
    if state == "interrupted" and not row.get("needs_you"):
        notes.append(f"{task} is interrupted: recover it with /factory-status")
    if row.get("needs_you") and not (state == "blocked" and reason == limits.REASON):  # that one says it already
        notes.append(row["needs_note"])
    if state == "pending" and reason and "merged into" in reason:
        notes.append(f"{task} is pending: {reason}")
    if state == "to_merge" and (row.get("pull_request") or {}).get("closed"):
        notes.append(f"{task}: its PR was closed without merging")
    if state == "in_progress" and (row["minutes_since_checkpoint"] or 0) > STALE_MINUTES:
        notes.append(f"{task}: no checkpoint for {row['minutes_since_checkpoint']} minutes (only a warning)")
    if row["broken_link"]:
        notes.append(f"{task} has a broken link: its workspace no longer exists")
    return notes


def _next_step(
    row: dict[str, Any], record: State | None, task: dict[str, Any], cfg: dict[str, Any], ctx: Context,
    ask: bool = True, statuses: dict[str, str] | None = None,
) -> str:
    state = row["state"]
    if state == "ready":
        return f"/factory-build {task['id']}"
    if state == "pending":
        return str(row["reason"])
    if state == "in_progress":
        run_id = last_attempt(record).get("run") if record else None
        lead = runs.read(ctx.store.root, str(run_id)) if run_id else None
        if lead and runs.liveness(lead) == "finished":
            return f"its lead agent ended: swfactory task resume {task['id']}, or recover it"
        return (card_detail(record) or "") if record else ""
    if state == "in_review":
        if statuses is None:
            statuses = reviews.gates(task, record, cfg, ctx) if record else {}
        if statuses.get(review_policy.REVIEW) == "reviewer_ended":
            return ("the reviewer ended without a result: cancel that review (swfactory task review-cancel "
                    f"{task['id']} --review <id>) and request another")
        return f"review: {statuses.get(review_policy.REVIEW, 'not required')}, then finish"
    if state == "blocked" and row["reason"] == limits.REASON:
        return (f"after the reset: swfactory task resume {task['id']} (or, with another account active in Orca, "
                "--relaunch)")
    if state == "blocked":
        return f"resolve '{row['reason']}', then swfactory task unblock {task['id']}"
    if state == "interrupted":
        return f"swfactory task recover {task['id']}"
    if state == "to_merge" and record:
        return _after_finish(record, task, ctx, ask)
    if state == "done":
        if cleanup_pending(record, cfg):
            if cfg["git"]["cleanup"] == "always":
                return f"merged: cleanup pending (swfactory task cleanup {task['id']})"
            return f"merged: remove its workspace? (swfactory task cleanup {task['id']}, or --keep)"
        return f"nothing: merged into {_base_name(ctx, ask)}"
    return "nothing"


def _after_finish(record: State, task: dict[str, Any], ctx: Context, ask: bool = True) -> str:
    """Next step of a finished task: publish it, then the person merges it (or its PR)."""
    base = _base_name(ctx, ask)
    branch = record["workspace"]["branch"]
    pull_request = record.get("pull_request")
    if pull_request and pull_request.get("closed"):
        return (f"PR #{pull_request['number']} was closed without merging: reopen it, or tell the Factory "
                f"it is merged (swfactory task merged {task['id']})")
    if pull_request:
        return f"merge PR #{pull_request['number']} when ready (the person decides)"
    if record.get("published_at"):
        return f"{branch} is pushed: open its PR or merge it into {base} (the person decides)"
    return f"swfactory task publish {task['id']}"


RECOVERABLE = (*WORKING, "interrupted", "blocked")


MAX_FEEDBACK = 4000


def rework(task_id: str, feedback: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """The person reviewed a finished (`to_merge`) task and requests changes: close the last
    attempt, open a new one with its claim and return the task to `in_progress`, in the same
    workspace and branch. A new lead agent is launched next and reads the feedback."""
    feedback = feedback.strip()
    if not feedback:
        raise FactoryError("feedback_missing", "say what to change: --feedback '<their words>'", EXIT_USAGE)
    if len(feedback) > MAX_FEEDBACK:
        raise FactoryError("usage_error", f"the feedback has {len(feedback)} characters; the limit is {MAX_FEEDBACK}",
                           EXIT_USAGE)
    task, record = _started(task_id, ctx)
    warnings = record_merges(ctx)
    record = ctx.store.read_task(task_id) or record
    if record["state"] == "done":
        raise FactoryError("already_merged", f"{task_id} was merged: ask for a new change or a quick fix instead",
                           EXIT_PRECONDITION)
    _require(record, ("to_merge",), "request changes on")
    if not workspaces.exists(workspace_path(record)):
        raise FactoryError("workspace_missing", f"the workspace of {task_id} no longer exists",
                           EXIT_PRECONDITION)
    number = len(record["attempts"]) + 1
    ctx.store.create_claim(task_id, number)

    def apply(state: State) -> State:
        _require(state, ("to_merge",), "request changes on")
        last = state["attempts"][-1]
        last.update(ended_at=now(), result="rework")
        inherited = {key: last.get(key) for key in AGENT_CHOICES}
        state["attempts"].append({**new_attempt(number), **inherited, "inherited": True})
        rounds = state.get("rework") or []
        commits = state.get("commits") or []
        rounds.append({"round": len(rounds) + 1, "at": now(), "feedback": feedback, "attempt": number,
                       "commit": commits[-1] if commits else None})
        state["rework"] = rounds
        return transition(state, "rework")

    try:
        previous = record["attempts"][-1]
        updated = ctx.store.update_task(task_id, apply, "rework")
    except Exception:
        ctx.store.release_claim(task_id)
        raise
    warnings += _card(task, updated, ctx)
    data = {"task": task_id, "state": "in_progress", "attempt": number, "round": len(updated["rework"]),
            "previous": {k: previous.get(k) for k in ("agent", "model", "effort", "reviewer", "reviewer_model",
                                                     "reviewer_effort")},
            "next_step": (f"swfactory task launch {task_id} --agent <{'|'.join(config.AGENT_NAMES)}>: "
                          "the new lead reads the feedback")}
    return data, warnings


def recover(task_id: str, confirm: bool, ctx: Context, replace: bool = False) -> tuple[dict[str, Any], list[str]]:
    """Gather what an interrupted or blocked task left. With `confirm` (after the person agrees),
    close the previous attempt, open a new one and reassign the claim, so another agent (or
    provider) takes over. `replace` is the person saying the previous session is abandoned even if
    its terminal is still open (an agent out of quota, for example). Files are never touched and
    nothing is launched."""
    task, _ = _started(task_id, ctx)
    liveness, current = _liveness_and_interrupt(task, ctx)
    assert current is not None
    record = current
    _require(record, RECOVERABLE, "recover")
    if record["state"] == "blocked" and record["blocked_reason"] in DESIGN_BLOCK_REASONS:
        _reject(record, "recover", "it is blocked by a design change: approve the design again first")
    if record["state"] in ("interrupted", "blocked"):
        liveness = runs.liveness_of(ctx.store.root, record["attempts"][-1].get("run"))
    broken = _broken_link(record)

    if not confirm:
        return _recovery_report(task, record, liveness, broken, ctx), []
    if liveness == "alive" and not replace:
        message = (f"the lead agent of {task_id} is still alive: continue in it, or, if the person says it is "
                   f"abandoned (out of quota, stuck), confirm with --replace to stop it")
        raise FactoryError("session_alive", message, EXIT_PRECONDITION)
    if broken:
        raise FactoryError("workspace_missing", f"the workspace of {task_id} no longer exists",
                           EXIT_PRECONDITION)

    if ctx.store.read_claim(task_id) is None:
        raise FactoryError("not_claimed", f"{task_id} has no claim to reassign", EXIT_PRECONDITION,
                           next=f"swfactory task show {task_id}")
    # A run that never started (unknown) is ended too, so a launcher that comes late is refused.
    if liveness != "finished" and not launcher.stop(ctx.store.root, record["attempts"][-1].get("run")):
        raise FactoryError("session_alive", f"the lead agent of {task_id} did not stop: close its terminal, "
                           "then try again", EXIT_PRECONDITION)

    def apply(state: State) -> State:
        _require(state, RECOVERABLE, "recover")
        if state["state"] == "blocked" and state["blocked_reason"] == REVIEW_NOT_CONVERGING:
            state["review_period"] = state.get("review_period", 0) + 1
            state["review_diagnosis"] = None
        state["attempts"][-1].update(ended_at=now(), result="replaced" if state["state"] == "blocked" or replace
                                     else "interrupted")
        state["attempts"].append(new_attempt(len(state["attempts"]) + 1))
        return transition(state, "recover")

    updated = ctx.store.update_task(task_id, apply, "recover")
    attempt = updated["attempts"][-1]["id"]
    ctx.store.reassign_claim(task_id, attempt)
    warnings = _card(task, updated, ctx)
    data = {"task": task_id, "state": updated["state"], "attempt": attempt,
            "next_step": f"swfactory task launch {task_id} --agent <{'|'.join(config.AGENT_NAMES)}>: "
                         "it continues from the last checkpoint"}
    return data, warnings


def recover_preview(task_id: str, ctx: Context, agent: str | None = None) -> dict[str, Any]:
    """What `recover --confirm` would do, for the board to show before the person agrees: the
    recovery report plus `steps` in plain words, `needs_replace` (the previous agent is alive, so
    confirming stops it) and `refusal` (why confirming would fail now). Changes nothing."""
    task, _ = _started(task_id, ctx)
    liveness, current = _liveness_and_interrupt(task, ctx, persist=False)
    assert current is not None
    record = current
    _require(record, RECOVERABLE, "recover")
    if record["state"] == "blocked" and record["blocked_reason"] in DESIGN_BLOCK_REASONS:
        _reject(record, "recover", "it is blocked by a design change: approve the design again first")
    if record["state"] in ("interrupted", "blocked"):
        liveness = runs.liveness_of(ctx.store.root, record["attempts"][-1].get("run"))
    broken = _broken_link(record)
    report = _recovery_report(task, record, liveness, broken, ctx)
    refusal: dict[str, str] | None = None
    if broken:
        refusal = {"code": "workspace_missing", "message": f"the workspace of {task_id} no longer exists"}
    elif ctx.store.read_claim(task_id) is None:
        refusal = {"code": "not_claimed", "message": f"{task_id} has no claim to reassign"}
    attempt = record["attempts"][-1]
    previous = {k: attempt.get(k) for k in ("agent", "model", "reviewer")}
    chosen_agent = agent or previous["agent"]
    files = len(report["git_status"] or [])
    commits = len(report["commits"] or [])
    steps: list[str] = []
    if liveness == "alive":
        steps.append("Stop the previous agent: it is still running, and it will be stopped.")
    elif liveness != "finished":
        steps.append("Stop the previous agent if it is still running (swfactory cannot tell).")
    if record["state"] == "blocked":
        steps.append(f"Clear the block ('{record['blocked_reason']}').")
    steps.append(f"Close attempt {attempt['id']} and open attempt {len(record['attempts']) + 1} on branch "
                 f"{report['branch']}, in the same workspace: {files} uncommitted file{'s' if files != 1 else ''} "
                 f"and {commits} commit{'s' if commits != 1 else ''} stay as they are.")
    steps.append(f"Start a new {chosen_agent or 'lead'} agent there; it continues from the last checkpoint.")
    return {**report, "needs_replace": liveness == "alive", "refusal": refusal, "steps": steps}


def unblock_preview(task_id: str, ctx: Context) -> dict[str, Any]:
    """What `unblock` would do, for the board to show before the person agrees: where the task
    returns to, what else changes, and `refusal` when it would be refused now. Changes nothing."""
    task, record = _started(task_id, ctx)
    _require(record, ("blocked",), "unblock")
    reason, returns_to = record["blocked_reason"], record["blocked_from"]
    refusal: dict[str, str] | None = None
    if not task["approved"]:
        refusal = {"code": "approval_not_valid",
                   "message": f"{task['change']} is awaiting approval: approve the design again before unblocking"}
    liveness = runs.liveness_of(ctx.store.root, record["attempts"][-1].get("run"))
    steps = [f"Return the task to '{returns_to}'."]
    if reason == REVIEW_NOT_CONVERGING:
        steps.append("The reviews count again from zero: a new review period starts.")
    steps.append("Nothing is launched: " + (
        "its agent is still running; tell it in its terminal to continue." if liveness == "alive"
        else "its agent is not running; recover the task afterwards to start a new one."))
    return {"task": task_id, "state": record["state"], "blocked_reason": reason, "returns_to": returns_to,
            "approved": task["approved"], "liveness": liveness, "refusal": refusal, "steps": steps}


def _recovery_report(
    task: dict[str, Any], record: State, liveness: str | None, broken: bool | None, ctx: Context
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "task": task["id"],
        "state": record["state"],
        "blocked_reason": record.get("blocked_reason"),
        "previous_agent": {k: record["attempts"][-1].get(k) for k in ("agent", "model", "reviewer")},
        "liveness": liveness,
        "broken_link": broken,
        "workspace": str(workspace_path(record)),
        "branch": record["workspace"]["branch"],
        "last_checkpoint": record.get("last_checkpoint"),
        "acceptance": record.get("acceptance"),
        "missing_acceptance": _unverified(task, record),
        "reviews": [{k: r[k] for k in ("type", "round", "verdict", "commit")} for r in record.get("reviews", [])],
        "git_status": None,
        "commits": None,
    }
    cwd = workspace_path(record)
    if not broken and cwd.is_dir():
        report["git_status"] = git.run(["status", "--porcelain"], cwd).splitlines()
        base = ctx.base()
        if base:
            report["commits"] = git.run(["log", "--oneline", f"{base}..HEAD"], cwd).splitlines()
    if liveness == "alive":
        report["proposal"] = ("the previous session is alive: continue in its terminal, or, if the "
                              "person says it is abandoned, confirm with --replace to launch another agent")
    elif liveness == "unknown":
        report["proposal"] = ("swfactory cannot say whether the previous session is alive; if it is gone, confirm "
                              "to launch a new agent in the same workspace")
    else:
        report["proposal"] = "launch a new agent in the same workspace (confirm first, with --confirm)"
    return report
