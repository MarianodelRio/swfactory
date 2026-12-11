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
- manual_evidence_stale (EXIT_PRECONDITION): a conformance review while a `manual` AC's evidence is
  missing or stale; `details` lists the ids (from swfactory.reviews).
- review_invalid (EXIT_PRECONDITION): the reviewer JSON does not follow the reviewer JSON contract.
- agent_missing (EXIT_USAGE): `task launch` without `--agent` and without `agents.lead` in the config.
- review_agent_missing (EXIT_USAGE): a conformance review without `--agent` or a recorded reviewer.
- gates_not_met (EXIT_PRECONDITION): `finish` with closing criteria unmet; `details` lists them.
- workspace_not_clean (EXIT_PRECONDITION): `task cleanup` of a workspace with uncommitted files, or `task update`
  with uncommitted changes (or a merge in progress).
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
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, NoReturn

import yaml

from swfactory import (
    config,
    design,
    file_policy,
    git,
    limits,
    locks,
    models,
    orca,
    planning,
    proof,
    review_policy,
    reviews,
    runner,
    sync,
    system,
    verification,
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
from swfactory.state import State, TaskStore, now

# Reasons for `blocked` that the CLI sets itself; any other text comes from `task block --reason`.
PAUSED = "paused"
DESIGN_CHANGED = "design_changed"
REVIEW_NOT_CONVERGING = "review_not_converging"

# (state, action) -> next state. `block` records the previous state in
# `blocked_from`; `unblock` and `reapprove` return to it. The callers check the conditions
# that are not about states: a valid approval for `unblock`, liveness for `recover`.
TRANSITIONS: dict[tuple[str, str], str] = {
    ("ready", "claim"): "in_progress",  # swfactory task claim
    ("interrupted", "recover"): "in_progress",  # swfactory task recover --confirm
    ("in_progress", "recover"): "in_progress",  # only when liveness is unknown
    ("in_review", "recover"): "in_progress",  # also only when unknown; the new lead submits again
    ("blocked", "recover"): "in_progress",  # a new agent takes over (not for design_changed)
    ("in_progress", "submit"): "in_review",  # swfactory task submit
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
        if action == "reapprove" and task["blocked_reason"] != DESIGN_CHANGED:
            _reject(task, action, f"it is blocked for '{task['blocked_reason']}', not by a design change")
        result.update(state=task["blocked_from"], blocked_reason=None, blocked_from=None)
        return result

    target = TRANSITIONS.get((state, action))
    if target is None:
        _reject(task, action, f"not allowed from '{state}'")
    if state == "blocked" and action == "recover":
        if task["blocked_reason"] == DESIGN_CHANGED:
            _reject(task, action, "it is blocked by a design change: approve the design again first")
        result.update(blocked_reason=None, blocked_from=None)
    if action == "block":
        if not reason:
            _reject(task, action, "a reason is required")
        result.update(blocked_reason=reason, blocked_from=state)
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


def sync_with_design(task_ids: list[str], approved: bool, store: TaskStore) -> None:
    """Keep the approved tasks of a change in step with its design: while the design does not match its
    approval, tasks in progress are blocked (`design_changed`); once it matches again (re-approval
    or a reverted edit), those tasks return to their previous state. `done` tasks are not touched."""
    for task_id in task_ids:
        stored = store.read_task(task_id)
        if stored is None:
            continue
        if not approved and stored["state"] in BLOCKED_BY_DESIGN_CHANGE:
            block = _if_state(BLOCKED_BY_DESIGN_CHANGE, "block", DESIGN_CHANGED)
            store.update_task(task_id, block, "design_changed")
        elif approved and stored["state"] == "blocked" and stored["blocked_reason"] == DESIGN_CHANGED:
            store.update_task(task_id, _if_state(("blocked",), "reapprove", None), "reapproved")


def _if_state(states: tuple[str, ...], action: str, reason: str | None) -> Callable[[State], State]:
    """A transition applied inside the task lock only if the state is still one of `states`."""

    def apply(task: State) -> State:
        if task["state"] not in states:
            return task
        if action == "reapprove" and task["blocked_reason"] != DESIGN_CHANGED:
            return task
        return transition(task, action, reason=reason)

    return apply


class Context:
    """What computing task states needs: the main checkout (owner of the approved changes and the
    shared state) and the base branch, read from Orca once and only when a dependency needs it."""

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

    def base(self) -> str | None:
        if self._base is None and self._base_error is None:
            try:
                self._base = orca.base_branch(self.main_checkout)
            except FactoryError as exc:
                self._base_error = exc.message
        return self._base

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
    for change_id, folder in design.change_folders(ctx.changes_dir):
        tasks_file = folder / "tasks.yaml"
        if not tasks_file.exists() or (folder / "rejection.json").exists():
            continue
        if sync:
            design.sync_with_main(change_id, ctx.changes_dir, ctx.store)
        approval = design.approval_of(folder)
        current = design.digest((folder / "design.md").read_text(encoding="utf-8"))
        approved = approval is not None and approval.get("design_digest") == current
        data = yaml.safe_load(tasks_file.read_text(encoding="utf-8")) or {}
        for task in data.get("tasks", []):
            tasks[str(task["id"])] = {**task, "change": change_id, "approved": approved,
                                      "design": f".factory/changes/{folder.name}/design.md",
                                      "design_path": str(folder / "design.md")}
    return tasks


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
        "workspace": workspace.get("orca_id"),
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
            base = ctx.base() if ask else ctx.known_base()
            return "pending", f"waiting for {dep} to be merged into {base or 'the base branch'}"
        if record is None or record["state"] != "done":
            return "pending", f"waiting for {dep} to be done"
    return "ready", None


def _merged(record: State, base: str, cwd: Path) -> tuple[str, str] | None:
    """(tip, ref) when the task's last commit is in the base branch (`ref`, local or remote). A
    squashed or rebased merge is not: the pull request's state tells those."""
    branch = (record.get("workspace") or {}).get("branch")
    tip = branch if branch and git.ref_exists(branch, cwd) else (record.get("commits") or [None])[-1]
    if not tip:
        return None
    targets = [ref for ref in (f"origin/{base}", base) if git.ref_exists(ref, cwd)]
    return next(((tip, ref) for ref in targets if git.is_ancestor(tip, ref, cwd)), None)


def _merge_time(record: State, found: tuple[str, str] | None, cwd: Path) -> str:
    """When the commits `_merged` found reached the base; now if git cannot tell. A task without
    commits of its own has no merge to date."""
    when = git.merged_at(*found, cwd) if found and record.get("commits") else None
    return when or now()


def _pull_request_state(record: State, ctx: Context) -> dict[str, Any] | None:
    """What GitHub says of the task's pull request; None without one or without a usable `gh`."""
    pull_request = record.get("pull_request")
    if not pull_request:
        return None
    try:
        return git.pr_state(int(pull_request["number"]), ctx.main_checkout)
    except FactoryError:
        return None  # the commits tell


def _merge_status(record: State, base: str | None, ctx: Context) -> tuple[bool, str | None, bool]:
    """(merged, when, pull request closed without merging) for a finished task: merged if its pull
    request is (GitHub knows about squash and rebase merges) or if its commits are in the base."""
    state = _pull_request_state(record, ctx)
    if state and state.get("state") == "MERGED":
        return True, state.get("mergedAt") or now(), False
    found = _merged(record, base, ctx.main_checkout) if base else None
    if found:
        return True, _merge_time(record, found, ctx.main_checkout), False
    return False, None, bool(state and state.get("state") == "CLOSED")


def record_merges(ctx: Context) -> list[str]:
    """Move each `to_merge` task whose work reached the base branch to `done`. A task finished
    before `to_merge` existed (`done` without `merged_at`) gets its merge date, or goes back to
    `to_merge` if it is not merged yet. Returns warnings (never raises for one task)."""
    warnings: list[str] = []
    if ctx.base() is None:
        return [f"cannot check which tasks are merged: {ctx.base_error()}"]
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
    return warnings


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
    workspace = (record.get("workspace") or {}).get("orca_id")
    task = catalog(ctx, sync=False).get(task_id)
    warnings = []
    if workspace and task:
        warnings += orca.update_card(workspace, task_id, task["title"], record["state"], card_detail(record))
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
        try:
            warnings += cleanup(task_id, ctx)[1]
        except FactoryError as exc:
            warnings.append(f"the workspace of {task_id} was kept: {exc.message}")
    return warnings


def _remove_workspace(task_id: str, workspace_id: str, ignore_hook_failure: bool) -> dict[str, Any] | None:
    try:
        return orca.remove_workspace(workspace_id, ignore_hook_failure)
    except orca.OrcaError as exc:
        if exc.orca_code != "worktree_archive_hook_failed":
            raise
        message = (
            f"the archive hook failed, so Orca kept the workspace of {task_id}. Fix the cause and run "
            f"`swfactory task cleanup {task_id}` again, or add --ignore-hook-failure to remove it anyway. "
            f"{mask_secrets(exc.message)}"
        )
        raise FactoryError("archive_hook_failed", message, EXIT_PRECONDITION) from exc


def cleanup(task_id: str, ctx: Context, keep: bool = False,
            ignore_hook_failure: bool = False) -> tuple[dict[str, Any], list[str]]:
    """Remove a merged task's Orca workspace and its local branch (or, with `keep`, record that the
    person keeps them). Refused while the workspace has uncommitted or untracked files, and when the
    repo's archive hook fails (unless `ignore_hook_failure`)."""
    _, record = _started(task_id, ctx)
    if record["state"] != "done":
        _reject(record, "clean up", f"it is {record['state']}; only a merged (done) task is cleaned up")
    if keep:
        ctx.store.update_task(task_id, lambda s: {**s, "cleanup": "kept"}, "cleanup_kept")
        return {"task": task_id, "kept": True}, []
    workspace = record.get("workspace") or {}
    path = workspace_path(record)
    if path.is_dir():
        leftovers = git.run(["status", "--porcelain"], path).splitlines()
        if leftovers:
            raise FactoryError("workspace_not_clean", f"the workspace of {task_id} has uncommitted files",
                               EXIT_PRECONDITION, leftovers[:20])
        waived = _remove_workspace(task_id, workspace["orca_id"], ignore_hook_failure)
    else:
        waived = None
    warnings: list[str] = []
    if waived:
        output = mask_secrets(str(waived.get("output") or "")).strip()
        warnings.append(f"the archive hook of {task_id} failed and was ignored: what it should have removed "
                        f"may be left behind{f' ({output})' if output else ''}")
    branch = workspace.get("branch")
    if branch and git.ref_exists(f"refs/heads/{branch}", ctx.main_checkout):
        try:
            git.run(["branch", "-q", "-D", branch], ctx.main_checkout)
        except FactoryError as exc:
            warnings.append(f"the local branch {branch} was kept: {exc.message}")

    ctx.store.update_task(task_id, lambda s: {**s, "cleanup": "done"}, "cleanup")
    data = {"task": task_id, "workspace_removed": not path.is_dir(), "branch": branch}
    if waived:
        data["archive_hook_failed"] = True
    return data, warnings


def cleanup_pending(record: State | None, cfg: dict[str, Any]) -> bool:
    """A merged task whose workspace is still there and the person has not been asked about."""
    return (record is not None and record["state"] == "done" and cfg["git"]["cleanup"] == "ask"
            and not record.get("cleanup") and bool(record.get("workspace")) and workspace_path(record).is_dir())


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
        found = _merged(record, base, ctx.main_checkout) if base else None
        when = _merge_time(record, found, ctx.main_checkout)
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


def show_task(task_id: str, ctx: Context) -> dict[str, Any]:
    record_merges(ctx)
    record_deploys(ctx)
    task = _task(task_id, ctx)
    limits.refresh(task_id, ctx)
    shown = view(task, ctx)
    definition = {k: v for k, v in task.items() if k not in ("change", "approved")}
    record = ctx.store.read_task(task_id)
    cfg = _config(ctx)
    attempts = (record or {}).get("attempts") or []
    if attempts and attempts[-1].get("relaunched_after"):
        shown["previous_limit"] = attempts[-2].get("limit")
    return {**definition, **shown, "record": record, "behind": _behind(record, ctx),
            "models": _helper_models(attempts, cfg),
            "review_status": reviews.gates(task, record, cfg, ctx) if record else {},
            "adr": project_memory.adr_settings(cfg["docs"]["adr"]), "language": cfg["language"]["artifacts"],
            **_shown_ci_mode(task, record, cfg, ctx),
            **({"ci": ci_status(record, ctx)} if record and record.get("published_at") else {})}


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
    acceptance = stored.get("acceptance") or {}
    pending = [ac for ac in task["acceptance"] if (acceptance.get(ac) or {}).get("status") != "verified"]
    workspace = stored.get("workspace")
    pull_request = stored.get("pull_request")
    data: dict[str, Any] = {
        "id": task_id, "title": task["title"], "state": state, "reason": row["reason"], "branch": row["branch"],
        "workspace_path": str(workspace_path(stored)) if workspace else None,
        "next_step": _next_step(row, record, task, cfg, ctx, ask=False, statuses=statuses),
        "acceptance": {"verified": len(task["acceptance"]) - len(pending), "total": len(task["acceptance"]),
                       "pending": pending},
        "review_status": statuses,
        "checks": _brief_checks(stored, cfg, ctx, unfinished),
        "pr": {"number": pull_request["number"], "url": pull_request.get("url"),
               "state": "merged" if stored.get("merged_at") else "closed" if pull_request.get("closed")
               else "open"} if pull_request else None,
        "last_checkpoint": stored.get("last_checkpoint"),
    }
    if record and unfinished:
        data["models"] = _helper_models(stored.get("attempts") or [], cfg)
    rounds, attempts = stored.get("rework") or [], stored.get("attempts") or []
    if unfinished and rounds and attempts and rounds[-1]["attempt"] == attempts[-1]["id"]:
        data["rework"] = rounds[-1]
    if limits.limited(record):
        data["limit"] = stored.get("limit")
    return data


def _brief_checks(record: State, cfg: dict[str, Any], ctx: Context, unfinished: bool) -> str | None:
    """`pass`, `fail`, `not_run` or `stale` (code was committed after they ran)."""
    checks = record.get("checks")
    if not checks:
        return None
    if unfinished and record.get("workspace") and checks.get("commit"):
        cwd = workspace_path(record)
        base = ctx.base() if cwd.is_dir() else None
        try:
            if base and not git.is_ancestor(git.last_code_commit(base, cwd, cfg), checks["commit"], cwd):
                return "stale"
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


def _shown_ci_mode(task: dict[str, Any], record: State | None, cfg: dict[str, Any], ctx: Context) -> dict[str, str]:
    try:
        mode, reason = ci_mode(task, record, cfg, ctx)
    except FactoryError as exc:  # showing a task never fails for this
        mode, reason = "local", f"sensitive categories cannot be checked: {exc.message}"
    return {"ci_checks": mode, **({"ci_checks_reason": reason} if reason else {})}


def deferred_to_ci(record: State) -> tuple[list[str], list[str]]:
    """The checks and ACs the last verification left to the PR's CI."""
    runs = [run for run in record.get("verification_runs", []) if run["status"] == "ci"]
    return [name for run in runs for name in run["checks"]], sorted(ac for run in runs for ac in run["acceptance"])


def _named_deferred(checks: list[str], acceptance: list[str]) -> str:
    return f"checks {', '.join(checks)}" + (f"; {', '.join(acceptance)}" if acceptance else "")


CI_TIMEOUT_SHOW = 10.0
CI_TIMEOUT_PUBLISH = 30.0
CI_POLL_SECONDS = 30
# Right after a push GitHub may not have registered the PR's checks yet: "no checks" this soon is
# treated as still pending, so a fresh push is never merged before its CI starts.
CI_GRACE_SECONDS = 90


def ci_status(record: State, ctx: Context) -> dict[str, Any] | None:
    """The CI of a published task's PR, read live; None without a PR or a usable `gh`."""
    pull_request = record.get("pull_request")
    if not pull_request:
        return None
    try:
        return git.pr_checks(int(pull_request["number"]), ctx.main_checkout, CI_TIMEOUT_SHOW)
    except FactoryError:
        return None


def _wait_for_ci(number: int, minutes: int, ctx: Context, pushed: float) -> tuple[dict[str, Any] | None, str]:
    """The PR's CI, polled while it is pending (or unreadable) for up to `minutes`. Returns the last
    answer, or None and why it could not be read. `pushed` is when the branch was pushed
    (`time.monotonic()`): no checks within `CI_GRACE_SECONDS` of it counts as pending."""
    deadline = time.monotonic() + minutes * 60
    while True:
        ci, error = None, ""
        try:
            ci = git.pr_checks(number, ctx.main_checkout, CI_TIMEOUT_PUBLISH)
        except FactoryError as exc:
            error = exc.message
        if ci and ci["status"] == "none" and time.monotonic() - pushed < CI_GRACE_SECONDS:
            ci = {**ci, "status": "pending", "pending": ["(no checks registered yet)"]}
        remaining = deadline - time.monotonic()
        if (ci and ci["status"] != "pending") or remaining <= 0:
            return ci, error
        time.sleep(min(CI_POLL_SECONDS, remaining))


def _ci_blocker(number: int, ci: dict[str, Any] | None, error: str, deferred: str = "") -> str | None:
    """Why the PR must not be merged given its CI, or None when it may. `deferred` names what the
    task left to CI: then a PR without checks is not merged, since nothing proved it."""
    again = f"run swfactory task publish again (it reuses PR #{number}), or wait with --wait-ci <minutes>"
    if ci is None:
        return f"PR #{number} was not merged: its CI could not be read ({error}); {again}"
    if ci["status"] == "failed":
        return (f"PR #{number} was not merged: CI failed ({', '.join(ci['failed'])}); fix the task, "
                "do not merge it by hand")
    if ci["status"] == "pending":
        return f"PR #{number} was not merged: CI is still running ({', '.join(ci['pending'])}); {again}"
    if ci["status"] == "none" and deferred:
        return (f"PR #{number} was not merged: it has no CI checks, but this task left {deferred} to CI; "
                "check the repository's CI, then publish again")
    return None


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


def update(task_id: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Fetch and merge the base branch into the task's branch (never a rebase). Conflicts are left
    in progress for the person or the lead; approvals and task state are not touched."""
    _, record = _started(task_id, ctx)
    cwd = workspace_path(record) if record.get("workspace") else None
    if cwd is None or not cwd.is_dir():
        raise FactoryError("workspace_missing", f"{task_id} has no workspace to update", EXIT_PRECONDITION)
    base = orca.base_branch(ctx.main_checkout)
    changed, _untracked = git.uncommitted(cwd)
    if changed or git.ref_exists("MERGE_HEAD", cwd):
        raise FactoryError("workspace_not_clean", f"the workspace of {task_id} has uncommitted changes: commit or "
                           "discard them (or finish the merge) before updating", EXIT_PRECONDITION, changed[:20])
    warnings = sync.fetch(ctx.main_checkout, ctx.store.root, force=True)
    ref = git.base_ref(base, cwd)
    conflicts = git.merge(ref, cwd)
    data: dict[str, Any] = {"task": task_id, "base": ref, "conflicts": conflicts,
                            "commit": None if conflicts else git.run(["rev-parse", "HEAD"], cwd),
                            "behind": git.behind(base, cwd)}
    if conflicts:
        data["next"] = ("resolve the conflicts, `git add` the files, `git commit`, "
                        f"then run swfactory task verify {task_id} again")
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
        "operation_id": None,
        "terminal": None,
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
    """Claim a ready task and create its Orca workspace from the latest base branch (fetched first,
    so the work starts from what is on the remote)."""
    task = _task(task_id, ctx)
    if ctx.store.read_claim(task_id) is not None:
        raise FactoryError("task_claimed", f"{task_id} is already claimed", EXIT_CONFLICT,
                           next=f"swfactory task show {task_id}")
    orca.check(_min_version(ctx))
    base = orca.base_branch(ctx.main_checkout)
    synced = sync_repo(ctx)
    shown = view(task, ctx)
    if shown["state"] != "ready":
        raise FactoryError("task_not_ready", f"{task_id} is {shown['state']}: {shown['reason']}", EXIT_PRECONDITION,
                           next=f"swfactory task show {task_id}")
    start_ref = _approved_start(task["change"], base, ctx)

    ctx.store.create_claim(task_id, 1)
    try:
        name = f"{task_id.lower()}-{design.slugify(task['title'])}"  # Orca's workspace and branch name
        workspace = orca.create_workspace(name, start_ref, ctx.main_checkout)

        def start(state: State) -> State:
            state = transition(state, "claim", current="ready")
            state["workspace"] = {"orca_id": workspace["id"], "branch": workspace["branch"]}
            state["attempts"] = [new_attempt(1)]
            state["proof_required"] = task.get("complexity") != "trivial"
            return state

        ctx.store.update_task(task_id, start, "claim")
    except Exception:
        ctx.store.release_claim(task_id)  # the task goes back to ready
        raise
    synced += _off_todo(task_id, ctx) + _push_quietly(workspace["branch"], ctx)
    next_action = f"launch the lead agent (swfactory task launch {task_id})"
    warnings = synced + orca.update_card(workspace["id"], task_id, task["title"], "in_progress", next_action)
    data = {"task": task_id, "state": "in_progress", "workspace": workspace["id"], "path": workspace["path"],
            "branch": workspace["branch"], "base": start_ref, "attempt": 1}
    return data, warnings


def launch_choices(agent: str | None, reviewer: str | None, ctx: Context) -> tuple[dict[str, str | None], list[str]]:
    """The lead's and reviewer's provider, with the model id and effort `[models.<provider>]` gives
    each; a provider not given comes from `[agents]`, and the reviewer's else is the lead's. Raises the
    usage error `launch` would give; the board checks this before claiming, so a bad choice claims
    nothing."""
    cfg = _config(ctx)
    agent = agent or cfg["agents"]["lead"] or None
    if not agent:
        raise FactoryError("agent_missing", "name the lead agent (--agent claude|codex) or set agents.lead",
                           EXIT_USAGE)
    reviewer = reviewer or cfg["agents"]["reviewer"] or agent
    model, effort, warnings = models.for_role(cfg, agent, "lead", Path.home())
    reviewer_model, reviewer_effort, more = models.for_role(cfg, reviewer, "reviewer", Path.home())
    return {"agent": agent, "reviewer": reviewer, "model": model, "effort": effort,
            "reviewer_model": reviewer_model, "reviewer_effort": reviewer_effort}, warnings + more


def launch(task_id: str, agent: str | None, reviewer: str | None, ctx: Context,
           note: str | None = None) -> tuple[dict[str, Any], list[str]]:
    """Open the lead agent in the task's workspace with the brief `/factory-build <id>`. Providers not
    given are those of the previous attempt, else `[agents]`; their models come from the config."""
    task = _task(task_id, ctx)
    if ctx.store.read_task(task_id) is None:
        _reject({"task": task_id}, "launch", f"it is {view(task, ctx)['state']}; claim it first")
    attempts = (ctx.store.read_task(task_id) or {}).get("attempts") or []
    previous: dict[str, Any] = next((a for a in reversed(attempts) if a.get("agent")), {})
    chosen, warnings = launch_choices(agent or previous.get("agent"), reviewer or previous.get("reviewer"), ctx)
    agent, reviewer = str(chosen["agent"]), str(chosen["reviewer"])
    model, effort = chosen["model"], chosen["effort"]
    reviewer_model, reviewer_effort = chosen["reviewer_model"], chosen["reviewer_effort"]
    orca.check(_min_version(ctx))

    before: dict[str, Any] = {}

    def mark(state: State) -> State:
        """Take the attempt for this launch inside the task lock, so two launches never both start."""
        if state["state"] != "in_progress":
            _reject(state, "launch", f"it is {state['state']}; claim it first")
        attempt = state["attempts"][-1]
        if attempt["agent"] is not None and not attempt.get("inherited"):
            message = f"attempt {attempt['id']} of {task_id} already has a lead agent"
            raise FactoryError("already_launched", message, EXIT_CONFLICT)
        before.update({key: attempt.get(key) for key in (*AGENT_CHOICES, "inherited") if key in attempt})
        attempt.pop("inherited", None)
        attempt.update(agent=agent, reviewer=reviewer, model=model, effort=effort,
                       reviewer_model=reviewer_model, reviewer_effort=reviewer_effort)
        return state

    record = ctx.store.update_task(task_id, mark, "launch")
    prompt = f"/{_build_skill(ctx)} {task_id} --reviewer {reviewer}"
    if note:
        prompt += f"\n{note}"
    workspace_id = record["workspace"]["orca_id"]
    try:
        launched = orca.launch_agent(workspace_id, agent, prompt, model, effort)
    except orca.OrcaError as exc:
        if exc.orca_code is None:
            message = (f"Orca did not confirm the launch ({exc.message}); an agent may have started. "
                       f"Check the workspace in Orca; if no agent is there, use swfactory task recover {task_id}")
            raise FactoryError("launch_unconfirmed", message, EXIT_UNAVAILABLE) from exc
        _set_attempt(ctx, task_id, before, "launch_failed")
        raise
    except FactoryError:
        _set_attempt(ctx, task_id, before, "launch_failed")
        raise
    _set_attempt(ctx, task_id, {"operation_id": launched["operation_id"], "terminal": launched["terminal"]},
                 "launched")
    warnings += orca.update_card(workspace_id, task_id, task["title"], "in_progress", f"lead agent {agent} working")
    data = {"task": task_id, "agent": agent, "reviewer": reviewer, "model": model, "effort": effort,
            "reviewer_model": reviewer_model,
            "operation_id": launched["operation_id"], "terminal": launched["terminal"],
            "message": f"{task_id} launched; open it from the Orca sidebar"}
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


def _set_attempt(ctx: Context, task_id: str, fields: dict[str, Any], event: str) -> None:
    def apply(state: State) -> State:
        state["attempts"][-1].update(fields)
        return state

    ctx.store.update_task(task_id, apply, event)


def _min_version(ctx: Context) -> str:
    return str(_config(ctx)["orca"]["min_version"])


def min_version(ctx: Context) -> str:
    """The Orca version the config requires."""
    return _min_version(ctx)


def _approved_start(change_id: str, base: str, ctx: Context) -> str:
    """The ref a task workspace starts from: `origin/<base>` when the approval is already there,
    else the local base branch (an approval that could not be pushed yet)."""
    folder = design.change_folder(ctx.changes_dir, change_id)
    approval = (design.approval_of(folder) if folder else None) or {}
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


def pending_reviews(task: dict[str, Any], record: State, cfg: dict[str, Any],
                    ctx: Context | None = None) -> list[str]:
    """Required review types whose latest verdict is not `pass`."""
    if ctx is not None:
        return [kind for kind, status in reviews.gates(task, record, cfg, ctx).items() if status != "passed"]
    pending = []
    for kind in effective_reviews(task, cfg):
        latest = [r for r in record.get("reviews", []) if r["type"] == kind]
        if not latest or latest[-1]["verdict"] != "pass":
            pending.append(kind)
    return pending


def card_detail(record: State, pending: list[str] | None = None) -> str | None:
    """The card comment for the task's state."""
    state = record["state"]
    if state == "in_progress":
        checkpoint = record.get("last_checkpoint") or {}
        rounds = record.get("rework") or []
        attempts = record.get("attempts") or []
        if (rounds and attempts and rounds[-1]["attempt"] == attempts[-1]["id"]
                and (checkpoint.get("at") or "") <= (attempts[-1].get("started_at") or "")):
            return "changes requested: " + str(rounds[-1]["feedback"])[:80]
        return checkpoint.get("next") or "lead agent working"
    if state == "in_review":
        return ("pending reviews: " + ", ".join(pending)) if pending else "reviews passed: finish"
    if state == "blocked":
        if record["blocked_reason"] == limits.REASON:
            return limits.describe(record.get("limit"))
        return str(record["blocked_reason"])
    if state in ("to_merge", "done"):
        acceptance = record.get("acceptance") or {}
        verified = sum(1 for ac in acceptance.values() if ac.get("status") == "verified")
        pr = (record.get("pull_request") or {}).get("number")
        return orca.done_comment(verified, len(acceptance), pr, merged=state == "done")
    return None


def _card(task: dict[str, Any], record: State, ctx: Context) -> list[str]:
    workspace = record["workspace"]["orca_id"]
    pending = pending_reviews(task, record, _config(ctx), ctx) if record["state"] == "in_review" else None
    return orca.update_card(workspace, task["id"], task["title"], record["state"], card_detail(record, pending))


def checkpoint(task_id: str, done: str, next_step: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Record progress and hand over the person's unread notes, marking them read. A pause note
    moves the task to `blocked` (`paused`)."""
    task, _ = _started(task_id, ctx)
    delivered: list[dict[str, Any]] = []

    def apply(state: State) -> State:
        if state["state"] not in ("in_progress", "in_review"):
            _reject(state, "checkpoint", f"it is {state['state']}")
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
    `submit`."""
    _started(task_id, ctx)

    def apply(state: State) -> State:
        state["notes"].append({"at": now(), "text": text, "pause": pause, "read": False})
        return state

    ctx.store.update_task(task_id, apply, "pause_note" if pause else "note")
    return {"task": task_id, "note": text, "pause": pause}, []


def block(task_id: str, reason: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    task, _ = _started(task_id, ctx)
    record = ctx.store.update_task(task_id, lambda s: transition(s, "block", reason=reason), "block")
    return {"task": task_id, "state": "blocked", "reason": reason}, _card(task, record, ctx)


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
    return Path(str(record["workspace"]["orca_id"]).split("::", 1)[1])


def proof_plan(task_id: str, path: Path, evidence: list[Path], ctx: Context) -> dict[str, Any]:
    task, _ = _started(task_id, ctx)
    text = (ctx.main_checkout / task["design"]).read_text(encoding="utf-8")
    cfg = _config(ctx)
    plan_digest = verification.digest(verification.plan(task, cfg["checks"]))
    data = proof.validate_plan(proof.read_json(path), proof.requirements(text, task),
                               proof.execution_ids(task, cfg["checks"]))
    paths = []
    for source in evidence:
        if is_secret_file(str(source)):
            raise FactoryError("secret_file_refused", "a secret file cannot be proof evidence", EXIT_PRECONDITION)
        try:
            contents = source.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise proof.invalid(f"proof evidence must be readable UTF-8 text: {source}") from exc
        target = _evidence_dir(task_id, ctx) / "proof.txt"
        target.write_text(mask_secrets(contents), encoding="utf-8")
        paths.append(target.relative_to(ctx.store.root).as_posix())

    def apply(state: State) -> State:
        if state["state"] not in ("in_progress", "in_review"):
            _reject(state, "record proof plan", f"it is {state['state']}")
        previous = state.get("proof_plan") or {}
        retained = previous.get("evidence", []) if previous.get("design_digest") == design.digest(text) else []
        state["proof_plan"] = {"requirements": data, "design_digest": design.digest(text),
                               "plan_digest": plan_digest, "evidence": [*retained, *paths], "at": now()}
        return state

    return ctx.store.update_task(task_id, apply, "proof_plan")["proof_plan"]  # type: ignore[no-any-return]


def proof_plan_template(task_id: str, ctx: Context) -> dict[str, Any]:
    """An empty proof plan keyed by exactly what `proof_plan` will require. Records nothing."""
    task, _ = _started(task_id, ctx)
    text = (ctx.main_checkout / task["design"]).read_text(encoding="utf-8")
    required = proof.requirements(text, task)
    return {"task": task_id, "plan": {key: dict.fromkeys(proof.PLAN_FIELDS, "") for key in required},
            "verifications": proof.verification_ids(proof.execution_ids(task, _config(ctx)["checks"]))}


def verify(task_id: str, ctx: Context, only: list[str] | None = None,
           force: bool = False) -> tuple[dict[str, Any], list[str]]:
    """Run, in the task's workspace, the project checks and AC commands that are not proven for the
    code as it is; the others are reused. `force` runs all of them. An AC is `verified`
    only on exit code 0; a command that cannot run is `not_run`, never passed. In `ci_mode`
    `defer`, a `ci = true` check is not run: it is `ci` and its ACs `deferred`, unless `only`
    names it.

    `only` (execution ids or check names) runs just those and keeps the other results with the
    commit they ran on, so one that no longer covers the code is `stale`."""
    task, record = _verifiable(task_id, ctx)
    cfg = _config(ctx)
    entries = verification.plan(task, cfg["checks"])
    if only is not None:
        _selected(only, entries)  # an unknown id is refused before waiting for any lock
    shared = (locks.shared_verify(ctx.store.root, task_id) if cfg["verify"]["exclusive"]
              else contextlib.nullcontext())
    with locks.task_verify(ctx.store.root, task_id), shared:
        return _run_verify(task_id, ctx, only, force)


def _verifiable(task_id: str, ctx: Context) -> tuple[dict[str, Any], State]:
    task, record = _started(task_id, ctx)
    if record["state"] not in ("in_progress", "in_review"):
        _reject(record, "verify", f"it is {record['state']}")
    return task, record


def _run_verify(task_id: str, ctx: Context, only: list[str] | None,
                force: bool) -> tuple[dict[str, Any], list[str]]:
    """`verify` once its locks are held: everything is read again, as the wait may have been long."""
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

    def current(run: dict[str, Any]) -> bool:
        """Whether a result still speaks for the branch: taken on `HEAD`, or on committed code of
        this branch with only memory or docs committed since."""
        return run["commit"] == commit or (covers_behavior(run, code_commit, cwd)
                                           and git.is_ancestor(run["commit"], commit, cwd))

    kept_before = _kept_runs(record, plan_digest, policy_digest, ctx) if partial else {}
    if selected is None and not force:
        # Nothing is proven for code that is edited and not committed.
        edited = any(file_policy.behavioral(path, cfg) for path in changed)
        proven = {key for key, run in kept_before.items()
                  if not edited and run["status"] == "passed" and not run["dirty"] and current(run)}
        # A deferred check runs again only when it was run here and did not pass.
        selected = {entry["id"] for entry in entries
                    if (kept_before.get(entry["id"], {}).get("status") in ("failed", "not_run")
                        if entry["id"] in deferrable else entry["id"] not in proven)}
    numbered = list(enumerate(entries, start=1))
    to_run = [(number, entry) for number, entry in numbered
              if (entry["id"] not in deferrable if selected is None else entry["id"] in selected)]
    running = {entry["id"] for _, entry in to_run}
    to_defer = [(number, entry) for number, entry in numbered
                if entry["id"] in deferrable - running
                and not (entry["id"] in kept_before and current(kept_before[entry["id"]]))]
    if to_run:
        _require_ready(cfg, cwd, evidence_of_ready)
    reasons: dict[str, str] = {}  # why each execution run now did not pass
    ran: dict[str, dict[str, Any]] = {}
    deferred: dict[str, dict[str, Any]] = {}
    evidence_dir = _evidence_dir(task_id, ctx) if to_run or to_defer else None
    for number, entry in to_defer:
        assert evidence_dir is not None
        output = evidence_dir / f"execution-{number}.txt"
        output.write_text(mask_secrets(f"command: {entry['command']}\nnot run: left to the PR's CI (ci = true)\n"),
                          encoding="utf-8")
        deferred[entry["id"]] = {**entry, "status": "ci", "commit": commit,
                                 "evidence": output.relative_to(ctx.store.root).as_posix()}
    for number, entry in to_run:
        assert evidence_dir is not None
        output = evidence_dir / f"execution-{number}.txt"
        _announce(f"verify: running {entry['id']} (output: {output})")
        done = runner.run(entry["command"], cwd, entry.get("cwd", ""), output, _timeout_minutes(entry, cfg))
        ran[entry["id"]] = {**entry, "status": done.status, "commit": commit,
                            "evidence": output.relative_to(ctx.store.root).as_posix()}
        if done.status != "passed":
            reasons[entry["id"]] = ("not run" if done.status == "not_run" else
                                    "timed out" if done.timed_out else f"exit {done.exit_code}")
            tail = "\n".join(done.output.splitlines()[-FAILURE_LINES:])
            _announce(f"verify: {entry['id']} {reasons[entry['id']]}, last lines:\n{tail}")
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
        if state["state"] not in ("in_progress", "in_review"):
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
    return {"task": task_id, "status": "fail" if failures else "pass",
            "ran": list(ran), "reused": [e["id"] for e in entries if e["id"] in passed - set(ran) - set(deferred)],
            "failed": failures, "seconds": round(time.monotonic() - started),
            "checks": updated["checks"], "acceptance": updated["acceptance"], "executions": executions}, warnings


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


def _run_ready_command(command: str, root: Path, subdir: str,
                 timeout: float | None = None) -> subprocess.CompletedProcess[str] | str:
    """Run one check or AC command (an argument list, never a shell) in `root/subdir`; the reason,
    as text, when it cannot run or takes longer than `timeout` seconds."""
    if reason := system.shell_only(command):
        return reason
    if subdir and not (root / subdir).is_dir():
        return f"cwd `{subdir}` is not a folder in {root}"
    try:
        return subprocess.run(system.command_line(command), cwd=root / subdir, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return f"timed out after {timeout:g} s"
    except (ValueError, OSError) as exc:
        return str(exc)


def _require_ready(cfg: dict[str, Any], root: Path, details: Callable[[str], list[str]]) -> None:
    """Run `[verify] ready` in `root`; unless it exits 0, fail with `environment_not_ready`, with
    what `details` makes of its output."""
    ready = cfg["verify"].get("ready")
    if not ready:
        return
    command = ready["command"]
    done = _run_ready_command(command, root, ready["cwd"], timeout=READY_TIMEOUT_SECONDS)
    if isinstance(done, str):
        outcome = f"not run: {done}"
    elif done.returncode == 0:
        return
    else:
        outcome = f"exit code: {done.returncode}\n\n--- stdout ---\n{done.stdout}\n--- stderr ---\n{done.stderr}"
    message = f"the environment is not ready (`{command}` failed): start it, then verify again"
    raise FactoryError("environment_not_ready", mask_secrets(message), EXIT_PRECONDITION,
                       details(f"command: {command}\n{outcome}\n"))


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
    _require_ready(cfg, cwd, lambda report: [mask_secrets(report)[-3000:]])
    results: dict[str, dict[str, Any]] = {}
    defer = cfg["verify"]["ci_checks"] == "defer"
    skipped = [name for name, check in checks.items() if defer and check.get("ci")]
    folder = Path(tempfile.mkdtemp(prefix="swfactory-check-"))
    keep = False
    try:
        for number, (name, check) in enumerate(checks.items(), start=1):
            if name in skipped:
                continue
            log = folder / f"check-{number}.txt"
            _announce(f"check: running {name} (output: {log})")
            started = time.monotonic()
            done = runner.run(check["command"], cwd, check["cwd"], log,
                              _timeout_minutes({"checks": [name]}, cfg))
            kept = {"passed": "", "failed": done.output[-3000:], "not_run": done.output}[done.status]
            results[name] = {"command": check["command"], "status": done.status, "output": kept,
                             "seconds": round(time.monotonic() - started, 1)}
            if done.status != "passed":
                results[name]["log"], keep = str(log), True
    finally:
        if not keep:
            shutil.rmtree(folder, ignore_errors=True)
    warnings = [f"left to the PR's CI, not run: {', '.join(skipped)}"] if skipped else []
    data = {"passed": all(r["status"] == "passed" for r in results.values()), "checks": results, "skipped": skipped}
    return data, warnings


def _manual_ac(task_id: str, ac: str, ctx: Context) -> State:
    """The record of a started task whose `ac` is a `manual` one that can be recorded now."""
    task, record = _started(task_id, ctx)
    if record["state"] not in ("in_progress", "in_review"):
        _reject(record, "verify", f"it is {record['state']}")
    if ac not in task["acceptance"]:
        raise FactoryError("ac_not_in_task", f"{task_id} has no {ac}", EXIT_PRECONDITION)
    if task["acceptance"][ac] != "manual":
        message = f"{ac} is verified by its command; run swfactory task verify"
        raise FactoryError("ac_not_manual", message, EXIT_PRECONDITION)
    return record


def covers_behavior(entry: State, code_commit: str, cwd: Path) -> bool:
    """Whether an AC's evidence was taken on committed code at or after the last behavioral change."""
    return bool(entry.get("commit")) and not entry.get("dirty") and git.is_ancestor(code_commit, entry["commit"], cwd)


def outdated_manual_evidence(task: dict[str, Any], record: State, code_commit: str, cwd: Path,
                             ctx: Context) -> list[str]:
    """The task's `manual` ACs whose evidence is missing or stale."""
    outdated = []
    for ac, how in task["acceptance"].items():
        entry = record["acceptance"].get(ac) or {}
        if how == "manual" and not (entry.get("status") == "verified" and _evidence_exists(entry.get("evidence"), ctx)
                                    and covers_behavior(entry, code_commit, cwd)):
            outdated.append(ac)
    return outdated


def verify_manual(task_id: str, ac: str, evidence: Path, ctx: Context,
                  by: str = "agent") -> tuple[dict[str, Any], list[str]]:
    """Record a `manual` AC with the person's or agent's evidence file."""
    record = _manual_ac(task_id, ac, ctx)
    if not evidence.is_file():
        raise FactoryError("evidence_not_found", f"{evidence} does not exist", EXIT_PRECONDITION)
    if is_secret_file(str(evidence)):
        message = f"{evidence.name} looks like a secret (key or .env file) and cannot be evidence"
        raise FactoryError("secret_file_refused", message, EXIT_PRECONDITION)
    target = _evidence_dir(task_id, ctx) / f"{ac}{evidence.suffix}"
    cwd = workspace_path(record)
    commit = git.run(["rev-parse", "HEAD"], cwd)
    shutil.copyfile(evidence, target)
    relative = target.relative_to(ctx.store.root).as_posix()
    changed, _ = git.uncommitted(cwd)

    def apply(state: State) -> State:
        if state["state"] not in ("in_progress", "in_review"):
            _reject(state, "verify", "the task changed while attaching evidence")
        state["acceptance"][ac] = {"status": "verified", "evidence": relative, "commit": commit, "by": by,
                                   "dirty": bool(changed) or git.run(["rev-parse", "HEAD"], cwd) != commit}
        return state

    ctx.store.update_task(task_id, apply, "verify_manual")
    return {"task": task_id, "acceptance": {ac: {"status": "verified", "evidence": relative}}}, []


def refresh_manual(task_id: str, ac: str, reason: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Bind a `manual` AC's existing evidence to the current `HEAD`, recording why it still holds."""
    cwd = workspace_path(_manual_ac(task_id, ac, ctx))
    commit = git.run(["rev-parse", "HEAD"], cwd)
    changed, _ = git.uncommitted(cwd)
    dirty = bool(changed)
    refreshed: State = {}

    def apply(state: State) -> State:
        if state["state"] not in ("in_progress", "in_review"):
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


REVIEW_TYPES = ("quality", "conformance")
SEVERITIES = ("blocker", "major", "minor")
VERDICTS = ("pass", "fail")


def effective_reviews(task: dict[str, Any], cfg: dict[str, Any]) -> list[str]:
    """The task's `review` field, with the config's `always` / `never` applied."""
    chosen = set(task.get("review") or [])
    for kind in REVIEW_TYPES:
        if cfg["review"][kind] == "always":
            chosen.add(kind)
        elif cfg["review"][kind] == "never":
            chosen.discard(kind)
    return [kind for kind in REVIEW_TYPES if kind in chosen]


def _config(ctx: Context) -> dict[str, Any]:
    return config.load_config(ctx.main_checkout / ".factory" / "config.toml")


def submit(task_id: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Read the person's pending notes and move the task to `in_review`; a pause note blocks it
    instead."""
    task, _ = _started(task_id, ctx)
    delivered: list[dict[str, Any]] = []

    def apply(state: State) -> State:
        if state["state"] != "in_progress":
            _reject(state, "submit", f"it is {state['state']}")
        state = _deliver_notes(state, delivered)
        return state if state["state"] == "blocked" else transition(state, "submit")

    record = ctx.store.update_task(task_id, apply, "submit")
    reviews = effective_reviews(task, _config(ctx))
    paused = record["state"] == "blocked"
    data = {"task": task_id, "state": record["state"], "notes": delivered, "paused": paused, "reviews": reviews}
    return data, _card(task, record, ctx)


def review(task_id: str, kind: str, agent: str | None, ctx: Context, allow_empty_diff: bool = False,
           full: bool = False) -> tuple[dict[str, Any], list[str]]:
    return reviews.start(task_id, kind, agent, ctx, allow_empty_diff, full)


def record_review(task_id: str, path: Path, agent: str | None, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Store a reviewer's JSON with its round and the reviewed commit. `pass` only when the
    reviewer says `pass` and there is no `blocker` or `major` finding; a type that is not `pass`
    after `max_rounds` blocks the task with the findings kept."""
    task, record = _started(task_id, ctx)
    report = _review_report(path)
    kind = report["type"]
    reviewer = agent or (record["attempts"][-1].get("reviewer") if kind == "conformance" else None)
    reviewer = reviewer or f"{record['attempts'][-1].get('agent') or 'lead'}-subagent"
    serious = any(f["severity"] in ("blocker", "major") for f in report["findings"])
    verdict = "fail" if serious or report["verdict"] == "fail" else "pass"
    warnings = []
    if serious and report["verdict"] == "pass":
        warnings.append("the reviewer said pass but reported blocker or major findings: recorded as fail")
    elif not serious and report["verdict"] == "fail":
        warnings.append("the reviewer said fail without blocker or major findings: ask it what must change, "
                        "or fix its minor findings, before repeating the review")
    cwd = workspace_path(record)
    if not git.ref_exists(report["commit"], cwd) or not git.is_ancestor(report["commit"], "HEAD", cwd):
        message = f"the reviewed commit {report['commit']} is not on the branch of {task_id}"
        raise FactoryError("review_invalid", message, EXIT_PRECONDITION)
    commit = git.run(["rev-parse", report["commit"]], cwd)
    report = json.loads(mask_secrets(json.dumps(report)))
    report["commit"] = commit
    import_digest = design.digest(json.dumps(report, sort_keys=True))

    def apply(state: State) -> State:
        previous = next((r for r in state["reviews"] if r.get("import_digest") == import_digest), None)
        if previous:
            return state
        if state["state"] != "in_review":
            _reject(state, "record a review", f"it is {state['state']}")
        if any(r["type"] == kind for r in state.get("review_runs", [])):
            raise proof.invalid("deliver managed reports with review-complete; legacy imports cannot replace them")
        current = commit == git.run(["rev-parse", "HEAD"], cwd) and git.is_clean(cwd)
        # Legacy quality/manual reviews remain usable; bare conformance cannot prove coverage.
        if kind == "conformance" and verdict == "pass" and current:
            raise proof.invalid("a conformance pass requires a reserved review with requirement coverage")
        number = 1 + sum(r["type"] == kind for r in state["reviews"])
        prepared = review_policy.prepare({**report, "verdict": verdict}, f"legacy-{kind}-{number}", state, False,
                                         {} if not current else None)
        saved = {**prepared, "type": kind, "reviewer": reviewer, "round": number, "commit": commit,
                 "historical": not current, "period": state.get("review_period", 0), "at": now(),
                 "import_digest": import_digest}
        return review_policy.append(state, saved, _config(ctx))

    updated = ctx.store.update_task(task_id, apply, "review")
    saved = next(r for r in updated["reviews"] if r.get("import_digest") == import_digest)
    data = {"task": task_id, "state": updated["state"], "review": saved}
    return data, warnings + _card(task, updated, ctx)


def _review_report(path: Path) -> dict[str, Any]:
    problems: list[str] = []
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FactoryError("review_invalid", f"{path} is not a readable JSON file: {exc}", EXIT_PRECONDITION) from exc
    if not isinstance(report, dict):
        problems.append("the review must be a JSON object")
        report = {}
    if report.get("type") not in REVIEW_TYPES:
        problems.append(f"type must be one of {', '.join(REVIEW_TYPES)}")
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
        if not isinstance(finding.get("problem"), str) or not finding["problem"].strip():
            problems.append(f"finding {number}: problem is required")
    if problems:
        raise FactoryError("review_invalid", f"{path} is not a valid review", EXIT_PRECONDITION, problems)
    return {key: report[key] for key in ("type", "commit", "verdict", "findings", "coverage", "deviations",
                                        "finding_status", "diagnosis") if key in report}


def finish(task_id: str, memory: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Move the task to `to_merge` only if every closing criterion holds; it becomes `done` once
    its work is merged into the base branch."""
    task, _ = _started(task_id, ctx)
    delivered: list[dict[str, Any]] = []

    def read_notes(state: State) -> State:
        """Like `submit`, `finish` hands over unread notes first; a pause blocks the task."""
        if state["state"] not in ("in_progress", "in_review"):
            _reject(state, "finish", f"it is {state['state']}")
        return _deliver_notes(state, delivered)

    record = ctx.store.update_task(task_id, read_notes, "finish_notes")
    if record["state"] == "blocked":
        data = {"task": task_id, "state": "blocked", "notes": delivered, "paused": True,
                "message": "paused by the person before finishing: stop here"}
        return data, _card(task, record, ctx)
    base = orca.base_branch(ctx.main_checkout)
    cwd = workspace_path(record)
    problems: list[str] = []
    code_commit = git.last_code_commit(base, cwd, _config(ctx))
    if record.get("proof_required"):
        plan = record.get("proof_plan") or {}
        if (plan.get("design_digest") != reviews.digest(task, ctx)
                or plan.get("plan_digest") != verification.digest(verification.plan(task, _config(ctx)["checks"]))):
            problems.append("record a current task proof-plan before finishing this nontrivial task")

    mode, why = ci_mode(task, record, _config(ctx), ctx)
    left_checks, left_acceptance = deferred_to_ci(record)
    if mode == "local" and left_checks:
        problems.append(f"{', '.join(f'check:{name}' for name in left_checks)} was left to CI but must pass locally "
                        f"({why}): run swfactory task verify {task_id} again")
    for ac in task["acceptance"]:
        entry = record["acceptance"].get(ac) or {}
        status = entry.get("status", "pending")
        if status != "verified" and not (status == "deferred" and mode == "defer"):
            problems.append(f"{ac} is {status}, not verified")
        elif not _evidence_exists(entry.get("evidence"), ctx):
            problems.append(f"the evidence of {ac} is missing: verify it again")
        elif not covers_behavior(entry, code_commit, cwd):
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
    checks = record.get("checks") or {}
    if checks.get("policy_digest", file_policy.digest(_config(ctx))) != file_policy.digest(_config(ctx)):
        problems.append("memory/freshness policy changed: verify again")
    if checks.get("status", "not_run") != "passed":
        problems.append(f"the project checks are {checks.get('status', 'not_run')}, not passed")
    elif checks.get("dirty"):
        problems.append("the project checks ran with uncommitted changes: commit them and verify again")
    elif not git.is_ancestor(code_commit, checks["commit"], cwd):
        problems.append("the project checks passed on an older commit: run swfactory task verify again")
    else:
        problems += [f"the evidence of the {name} check is missing: verify again"
                     for name, path in (checks.get("evidence") or {}).items() if not _evidence_exists(path, ctx)]
    if checks.get("plan_digest"):
        try:
            current_plan = verification.digest(verification.plan(task, _config(ctx)["checks"]))
        except FactoryError as exc:
            problems.append(exc.message)
        else:
            if checks["plan_digest"] != current_plan:
                problems.append("verification commands or acceptance bindings changed: verify again")
    for kind, status in reviews.gates(task, record, _config(ctx), ctx).items():
        if status == "stale":
            problems.append(f"the {kind} review does not cover the last commit with code or current design")
        elif status != "passed":
            problems.append(f"the {kind} review has no current pass verdict ({status})")
    if not memory.strip():
        problems.append("memory was not evaluated: pass --memory '<summary>' or --memory none")
    if not task["approved"]:
        problems.append(f"the approval of {task['change']} is no longer valid")
    changed_files = git.changed_files(base, cwd)
    problems += _unapproved_categories(task_id, record, changed_files, base, cwd, _config(ctx))
    if problems:
        raise FactoryError("gates_not_met", f"{task_id} cannot be done yet", EXIT_PRECONDITION, problems,
                           next=f"fix each item in details, then swfactory task finish {task_id} --memory <summary>")

    out_of_scope = _outside_scope(task, changed_files, _config(ctx))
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
    if left_checks:
        warnings.append(f"proven by the PR's CI, not run here ({_named_deferred(left_checks, left_acceptance)}): "
                        "do not merge on red")
    warnings += _untracked_warning(untracked)
    if behind:
        warnings.append(f"the base moved {behind} commit{'s' if behind != 1 else ''} since this branch: "
                        "run `swfactory task update` and verify again")
    warnings += _card(task, updated, ctx)
    warnings += _push_quietly(updated["workspace"]["branch"], ctx)
    data = {"task": task_id, "state": "to_merge", "memory": memory, "scope_warnings": out_of_scope,
            "notes": delivered}
    return data, warnings


def _evidence_exists(relative: str | None, ctx: Context) -> bool:
    return bool(relative) and (ctx.store.root / str(relative)).is_file()


def _unapproved_categories(task_id: str, record: State, files: list[str], base: str, cwd: Path,
                           cfg: dict[str, Any]) -> list[str]:
    """A `finish` problem for each sensitive category the branch touches without its explicit
    approval."""
    approved = {entry.get("category") for entry in record.get("category_approvals") or []}
    problems = []
    for name in _touched_categories(files, base, cwd, cfg):
        if name in approved:
            continue
        category = cfg["approvals"]["categories"][name]
        about = f" ({category['description']})" if category.get("description") else ""
        problems.append(f"the change touches the sensitive category '{name}'{about}: the person approves it "
                        f"with swfactory task approve-category {task_id} {name} --note '<why>'")
    return problems


def _touched_categories(files: list[str], base: str, cwd: Path, cfg: dict[str, Any]) -> list[str]:
    """The sensitive categories (`approvals.categories`) the branch touches: a changed file matches
    its `paths` and, when it has `content_patterns`, an added or removed line of those files matches
    one of them."""
    touched = []
    for name, category in cfg["approvals"]["categories"].items():
        matched = [path for path in files if any(fnmatch.fnmatch(path, glob) for glob in category["paths"])]
        patterns = category.get("content_patterns") or []
        if matched and patterns:
            lines = git.changed_lines(base, matched, cwd)
            matched = matched if any(re.search(p, line) for p in patterns for line in lines) else []
        if matched:
            touched.append(name)
    return touched


def approve_category(task_id: str, category: str, note_text: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Record the person's explicit approval of a sensitive category for this task, independent of
    and in addition to the design approval. A category not in the config is refused."""
    _started(task_id, ctx)
    categories = _config(ctx)["approvals"]["categories"]
    if category not in categories:
        known = ", ".join(sorted(categories)) or "none"
        raise FactoryError("category_unknown", f"no approval category '{category}' in .factory/config.toml "
                           f"(known: {known})", EXIT_PRECONDITION)
    entry = {"category": category, "approved_at": now(), "note": note_text}

    def apply(state: State) -> State:
        if state["state"] not in ACTIVE:
            _reject(state, "approve a category for", f"it is {state['state']}")
        state["category_approvals"] = [*(state.get("category_approvals") or []), entry]
        return state

    record = ctx.store.update_task(task_id, apply, "category_approved")
    return {"task": task_id, "approval": entry, "category_approvals": record["category_approvals"]}, []


def _outside_scope(task: dict[str, Any], files: list[str], cfg: dict[str, Any] | None = None) -> list[str]:
    """Files outside the task's `scope` globs, ignoring `docs/` and `.factory/`."""
    scope = task.get("scope")
    if not scope:
        return []
    return [
        path for path in files
        if not path.startswith(".factory/") and not file_policy.memory(path, cfg or {})
        and not any(fnmatch.fnmatch(path, g) for g in scope)
    ]


def publish(task_id: str, ctx: Context, wait_ci: int = 0) -> tuple[dict[str, Any], list[str]]:
    """Push the task branch (only it, never forced) and open its PR against the base branch, or
    reuse the open one; a task that integrates by `merge` has its PR merged right away, unless its
    CI failed or is still running after `wait_ci` minutes. Without a usable `gh` the PR (and the
    merge) is left to the person."""
    if wait_ci < 0:
        raise FactoryError("usage_error", "--wait-ci takes minutes, 0 or more", EXIT_USAGE)
    task, record = _started(task_id, ctx)
    if record["state"] != "to_merge":
        _reject(record, "publish", f"it is {record['state']}; only a finished task waiting to be merged is published")
    base = orca.base_branch(ctx.main_checkout)
    branch = record["workspace"]["branch"]
    git.push_branch(branch, ctx.main_checkout)
    pushed = time.monotonic()

    warnings: list[str] = []
    pull_request = None
    try:
        git.gh_version(ctx.main_checkout)
        pull_request = git.pr_for_branch(branch, ctx.main_checkout) or git.pr_create(
            base, branch, f"{task_id}: {task['title']}", mask_secrets(pr_body(task, record)), ctx.main_checkout
        )
    except FactoryError as exc:
        if exc.code not in ("gh_unavailable", "gh_failed"):
            raise
        warnings.append(f"{exc.message}: the branch {branch} is pushed; open the PR against {base} yourself")

    mode = integration(task, _config(ctx))
    merged, merged_at = False, None
    ci: dict[str, Any] | None = None

    def apply(state: State) -> State:
        state["pull_request"] = pull_request or state.get("pull_request")
        state["published_at"] = now()
        return state

    record = ctx.store.update_task(task_id, apply, "publish")
    warnings += _card(task, record, ctx)
    if pull_request:
        warnings += orca.link_pull_request(record["workspace"]["orca_id"], pull_request["number"])
        if mode == "merge":
            ci, error = _wait_for_ci(pull_request["number"], wait_ci, ctx, pushed)
            left_checks, left_acceptance = deferred_to_ci(record)
            deferred = _named_deferred(left_checks, left_acceptance) if left_checks or left_acceptance else ""
            blocker = _ci_blocker(pull_request["number"], ci, error, deferred)
            if blocker:
                warnings.append(blocker)
            else:
                try:
                    git.pr_merge(pull_request["number"], ctx.main_checkout)
                    merged = True
                except FactoryError as exc:
                    warnings.append(f"PR #{pull_request['number']} could not be merged ({exc.message}); "
                                    "it stays open for the person")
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
    return data, warnings


def integration(task: dict[str, Any], cfg: dict[str, Any]) -> str:
    """How the task's work reaches the base branch: `pr` (the person merges) or `merge`."""
    return str(task.get("integrate") or cfg["git"]["integrate"])


def pr_body(task: dict[str, Any], record: State) -> str:
    """PR description from the task: change, AC with evidence, reviews with every finding, memory
    and what remains pending."""
    lines = [f"Task {task['id']} of change {task['change']} "
             f"(design: `{task['design']}`).", "", "## Acceptance criteria", ""]
    for ac, how in task["acceptance"].items():
        entry = record["acceptance"].get(ac) or {}
        evidence = Path(entry["evidence"]).name if entry.get("evidence") else "no evidence"
        lines.append(f"- {ac} ({verification.describe(how)}): {entry.get('status', 'pending')} — evidence `{evidence}`")
    checks = record.get("checks") or {}
    lines += ["", f"Project checks: {checks.get('status', 'not run')}."]
    left_checks, left_acceptance = deferred_to_ci(record)
    if left_checks:
        lines += ["", f"**Proven by this PR's CI** ({_named_deferred(left_checks, left_acceptance)}), not run "
                      "locally: do not merge it on red."]
    lines += ["", "## Reviews", ""]
    if not record["reviews"]:
        lines.append("- none required")
    for review in record["reviews"]:
        lines.append(f"- {review['type']} by {review['reviewer']}, round {review['round']}: {review['verdict']}")
        for finding in review["findings"]:
            where = f"{finding.get('file', '')}:{finding.get('line', '')}".strip(":")
            lines.append(f"  - {finding['severity']} {where}: {finding['problem']}")
    lines += ["", "## Memory", "", str(record.get("memory") or "none"), "", "## Pending", ""]
    pending = [f"changed outside the task scope: `{p}`" for p in record.get("scope_warnings") or []]
    lines += [f"- {p}" for p in pending] or ["- nothing"]
    return "\n".join(lines) + "\n"


STALE_MINUTES = 10
ACTIVE = ("in_progress", "in_review", "blocked", "interrupted")
# States whose lead agent must still be running: liveness is checked and recover is allowed.
WORKING = ("in_progress", "in_review")


def _liveness_and_interrupt(task: dict[str, Any], ctx: Context) -> tuple[str | None, State | None]:
    """Ask Orca about the lead agent of an `in_progress` or `in_review` task; a session that
    finished before `finish` moves the task to `interrupted` now."""
    record = ctx.store.read_task(task["id"])
    if record is None or record["state"] not in WORKING:
        return None, record
    attempt = record["attempts"][-1]["id"]
    liveness = orca.session_liveness(record["attempts"][-1].get("terminal"))
    if liveness == "finished":
        def interrupt(state: State) -> State:
            if state["state"] not in WORKING or state["attempts"][-1]["id"] != attempt:
                return state  # something else changed the task meanwhile
            return transition(state, "interrupt")

        record = ctx.store.update_task(task["id"], interrupt, "interrupted")
        _card(task, record, ctx)
    return liveness, record


def _broken_link(record: State | None) -> bool | None:
    """True if the task's workspace no longer exists in Orca; None when Orca cannot say."""
    if record is None or record["state"] not in ACTIVE or not record.get("workspace"):
        return False
    try:
        return not orca.workspace_exists(record["workspace"]["orca_id"])
    except FactoryError:
        return None


def _minutes_since(timestamp: str | None) -> int | None:
    if not timestamp:
        return None
    then = datetime.datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.UTC)
    return int((datetime.datetime.now(datetime.UTC) - then).total_seconds() // 60)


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
    awaiting = awaiting_approval(ctx)
    attention += [f"{change} is awaiting approval" for change in awaiting]

    for task in all_tasks.values():
        liveness, record = _liveness_and_interrupt(task, ctx)
        if observe:
            record = limits.refresh(task["id"], ctx)
        row = task_row(task, record, liveness, _broken_link(record), cfg, ctx)
        rows.append(row)
        attention += _attention(row)

    counts: dict[str, int] = {}
    for row in rows:
        counts[row["state"]] = counts.get(row["state"], 0) + 1
    summary = {"awaiting_approval": awaiting, "tasks": counts}
    return {"summary": summary, "tasks": rows, "attention": attention}, synced


def task_row(task: dict[str, Any], record: State | None, liveness: str | None, broken: bool | None,
             cfg: dict[str, Any], ctx: Context, next_step: str | None = None,
             review_status: bool = True) -> dict[str, Any]:
    """One task as `status` shows it, from its record and what Orca said about it. `next_step`
    skips computing it (the board reuses a done task's, which costs git calls); `review_status`
    False skips the review gates (git calls too) for a task whose reviews no longer matter."""
    row = view(task, ctx)
    attempt = record["attempts"][-1] if record and record["attempts"] else {}
    checkpoint = (record or {}).get("last_checkpoint")
    acceptance = (record or {}).get("acceptance") or {}
    row.update(
        agent=attempt.get("agent"),
        model=attempt.get("model"),
        reviewer=attempt.get("reviewer"),
        reviewer_model=attempt.get("reviewer_model"),
        liveness=liveness,
        last_checkpoint=checkpoint,
        minutes_since_checkpoint=_minutes_since((checkpoint or {}).get("at") or attempt.get("started_at")),
        acceptance={"verified": sum(1 for a in acceptance.values() if a.get("status") == "verified"),
                    "total": len(task["acceptance"])},
        reviews=[{k: r[k] for k in ("type", "round", "verdict", "commit")} for r in (record or {}).get("reviews", [])],
        review_status=reviews.gates(task, record, cfg, ctx) if record and review_status else {},
        review_runs=(record or {}).get("review_runs", []),
        review_diagnosis=(record or {}).get("review_diagnosis"),
        finding_status=review_policy.findings(record or {}),
        proof_plan=(record or {}).get("proof_plan"),
        proof_required=(record or {}).get("proof_required", False),
        memory_policy=file_policy.settings(cfg),
        pull_request=(record or {}).get("pull_request"),
        rework=(record or {}).get("rework") or [],
        broken_link=broken,
        limit=(record or {}).get("limit"),
        next_step=next_step or _next_step(row, record, task, cfg, ctx),
    )
    return row


def awaiting_approval(ctx: Context) -> list[str]:
    waiting = []
    for change_id, folder in design.change_folders(ctx.changes_dir):
        if not (folder / "design.md").exists() or (folder / "rejection.json").exists():
            continue
        approval = design.approval_of(folder)
        current = design.digest((folder / "design.md").read_text(encoding="utf-8"))
        if approval is None or approval.get("design_digest") != current:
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
    if state == "interrupted":
        notes.append(f"{task} is interrupted: recover it with /factory-status")
    if state == "pending" and reason and "merged into" in reason:
        notes.append(f"{task} is pending: {reason}")
    if state == "to_merge" and (row.get("pull_request") or {}).get("closed"):
        notes.append(f"{task}: its PR was closed without merging")
    if state == "in_progress" and (row["minutes_since_checkpoint"] or 0) > STALE_MINUTES:
        notes.append(f"{task}: no checkpoint for {row['minutes_since_checkpoint']} minutes (only a warning)")
    if row["broken_link"]:
        notes.append(f"{task} has a broken link: its Orca workspace no longer exists")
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
        return (card_detail(record) or "") if record else ""
    if state == "in_review":
        if statuses is None:
            statuses = reviews.gates(task, record, cfg, ctx) if record else {}
        return "reviews: " + (", ".join(f"{k} {v}" for k, v in statuses.items()) or "none required") + ", then finish"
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
            return f"merged: remove its workspace? (swfactory task cleanup {task['id']}, or --keep)"
        return f"nothing: merged into {(ctx.base() if ask else ctx.known_base()) or 'the base branch'}"
    return "nothing"


def _after_finish(record: State, task: dict[str, Any], ctx: Context, ask: bool = True) -> str:
    """Next step of a finished task: publish it, then the person merges it (or its PR)."""
    base = ctx.base() if ask else ctx.known_base()
    branch = record["workspace"]["branch"]
    pull_request = record.get("pull_request")
    if pull_request and pull_request.get("closed"):
        return (f"PR #{pull_request['number']} was closed without merging: reopen it, or tell the Factory "
                f"it is merged (swfactory task merged {task['id']})")
    if pull_request:
        return f"merge PR #{pull_request['number']} when ready (the person decides)"
    if record.get("published_at"):
        return f"{branch} is pushed: open its PR or merge it into {base or 'the base branch'} (the person decides)"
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
    if record["state"] != "to_merge":
        _reject(record, "request changes on", f"it is {record['state']}")
    if not orca.workspace_exists(record["workspace"]["orca_id"]):
        raise FactoryError("workspace_missing", f"the workspace of {task_id} no longer exists in Orca",
                           EXIT_PRECONDITION)
    number = len(record["attempts"]) + 1
    ctx.store.create_claim(task_id, number)

    def apply(state: State) -> State:
        if state["state"] != "to_merge":
            _reject(state, "request changes on", f"it is {state['state']}")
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
            "next_step": f"swfactory task launch {task_id} --agent <claude|codex>: the new lead reads the feedback"}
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
    if record["state"] not in RECOVERABLE:
        _reject(record, "recover", f"it is {record['state']}")
    if record["state"] == "blocked" and record["blocked_reason"] == DESIGN_CHANGED:
        _reject(record, "recover", "it is blocked by a design change: approve the design again first")
    if record["state"] in ("interrupted", "blocked"):
        liveness = orca.session_liveness(record["attempts"][-1].get("terminal"))
    broken = _broken_link(record)

    if not confirm:
        return _recovery_report(task, record, liveness, broken, ctx), []
    if liveness == "alive" and not replace:
        message = (f"the lead agent of {task_id} is still alive: continue in it, or, if the person says it is "
                   f"abandoned (out of quota, stuck), confirm with --replace and close its terminal in Orca")
        raise FactoryError("session_alive", message, EXIT_PRECONDITION)
    if broken:
        raise FactoryError("workspace_missing", f"the workspace of {task_id} no longer exists in Orca",
                           EXIT_PRECONDITION)

    if ctx.store.read_claim(task_id) is None:
        raise FactoryError("not_claimed", f"{task_id} has no claim to reassign", EXIT_PRECONDITION,
                           next=f"swfactory task show {task_id}")

    def apply(state: State) -> State:
        if state["state"] not in RECOVERABLE:
            _reject(state, "recover", f"it is {state['state']}")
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
            "next_step": f"swfactory task launch {task_id} --agent <claude|codex>: "
                         "it continues from the last checkpoint"}
    return data, warnings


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
        "workspace": record["workspace"]["orca_id"],
        "branch": record["workspace"]["branch"],
        "last_checkpoint": record.get("last_checkpoint"),
        "acceptance": record.get("acceptance"),
        "missing_acceptance": [ac for ac in task["acceptance"]
                               if (record["acceptance"].get(ac) or {}).get("status") != "verified"],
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
        report["proposal"] = ("the previous session is alive: continue in it from the Orca sidebar, or, if the "
                              "person says it is abandoned, confirm with --replace to launch another agent")
    elif liveness == "unknown":
        report["proposal"] = ("Orca cannot say whether the previous session is alive; if it is gone, confirm to "
                              "launch a new agent in the same workspace")
    else:
        report["proposal"] = "launch a new agent in the same workspace (confirm first)"
    return report
