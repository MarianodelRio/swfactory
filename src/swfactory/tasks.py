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
- manual_evidence_stale (EXIT_PRECONDITION): a review while a `manual` AC's evidence is
  missing or stale; `details` lists the ids (from swfactory.reviews).
- review_invalid (EXIT_PRECONDITION): the reviewer JSON does not follow the reviewer JSON contract.
- agent_missing (EXIT_USAGE): `task launch` without `--agent` and without `agents.lead` in the config.
- review_agent_missing (EXIT_USAGE): a review without `--agent`, a recorded reviewer or lead.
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
Plus the codes of factory.orca (Orca unavailable, not local, ...) and factory.models (model_unknown, ...).
"""

from __future__ import annotations

import contextlib
import copy
import json
from pathlib import Path
from typing import Any

from swfactory import (
    activity,
    agents,
    config,
    design,
    design_model,
    file_policy,
    git,
    launcher,
    limit_text,
    limits,
    locks,
    models,
    orca,
    planning,
    review_policy,
    review_status,
    reviewers,
    runs,
    spawn,
    sync,
    system,
    task_approvals,
    task_branch,
    task_cards,
    task_catalog,
    task_cleanup,
    task_context,
    task_evidence,
    task_merges,
    task_remote_checks,
    task_states,
    task_views,
    workspaces,
)
from swfactory import memory as project_memory
from swfactory.output import (
    EXIT_CONFLICT,
    EXIT_PRECONDITION,
    EXIT_UNAVAILABLE,
    EXIT_USAGE,
    FactoryError,
    mask_secrets,
)
from swfactory.records import RunSubject
from swfactory.state import State, now
from swfactory.task_context import Context

_review_status = review_status

BLOCK_SUGGESTIONS = ("continue", "set_aside", "change_design")


def list_tasks(ctx: Context, observe: bool = True) -> dict[str, Any]:
    """Without `observe`, only what is on disk: no git, `gh` or Orca."""
    if observe:
        task_merges.record_merges(ctx)
        task_remote_checks.record_deploys(ctx)
    all_tasks = task_catalog.catalog(ctx)
    return {"tasks": [task_views.view(task, ctx, ask=observe) for task in all_tasks.values()]}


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
    task_merges.record_merges(ctx)
    task_remote_checks.record_deploys(ctx)
    task = task_catalog.find_task(task_id, ctx)
    limits.refresh(task_id, ctx)
    shown = task_views.view(task, ctx)
    shown.update(_verify_lock(task_id, ctx))
    definition = {k: v for k, v in task.items() if k not in ("change", "approved")}
    record = ctx.store.read_task(task_id)
    cfg = task_context.task_config(ctx)
    attempts = (record or {}).get("attempts") or []
    if attempts and attempts[-1].get("relaunched_after"):
        shown["previous_limit"] = attempts[-2].get("limit")
    try:
        mode, why = task_evidence.ci_mode(task, record, cfg, ctx)
    except FactoryError as exc:  # showing a task never fails for this
        mode, why = "local", f"sensitive categories cannot be checked: {exc.message}"
    judge = task_context.freshness_judge(task, record, cfg, ctx) if record else None
    owed_checks, owed_acceptance = task_evidence.deferred_to_ci(record, judge) if record else ([], [])
    return {**definition, **shown, **_brief_parts(task), "record": record, "behind": _behind(record, ctx),
            "setup": setup_status(task_id, record, ctx) if record and record.get("workspace") else None,
            "models": _helper_models(attempts, cfg),
            "review_agent": reviewers.review_agent(record, cfg),
            "review_status": review_status.gates(task, record, cfg, ctx) if record else {},
            "review_integration": review_status.covers_whole_change(task, record, ctx),
            "freshness": (task_evidence.task_freshness(task, record, cfg, ctx)
                          if record and record["state"] in task_views.ACTIVE else None),
            "adr": project_memory.adr_settings(cfg["docs"]["adr"]), "language": cfg["language"]["artifacts"],
            "ci_checks": mode, **({"ci_checks_reason": why} if why else {}),
            **({"ci_owed": {"checks": owed_checks, "acceptance": owed_acceptance,
                            "summary": task_evidence.named_deferred(owed_checks, owed_acceptance)}}
               if owed_checks or owed_acceptance else {}),
            "sensitive": task_approvals.sensitive_shown(task_id, record, ctx),
            "unpublished": task_views.unpublished(task, record, cfg),
            **({"ci": task_remote_checks.ci_status(record, ctx)} if record and record.get("published_at") else {}),
            **({"code_scanning": scanning}
               if record and record.get("published_at")
               and (scanning := task_remote_checks.code_scanning_status(record, ctx)) else {})}


def brief_task(task_id: str, ctx: Context) -> dict[str, Any]:
    """`task show` without `--full`: what the lead needs to decide its next step, from the files.
    Nothing is observed or recorded. Only a claimed, unfinished task asks git (and Orca for the base
    branch), read-only, because whether its reviews and checks still cover the code depends on it."""
    task = task_catalog.find_task(task_id, ctx)
    record = ctx.store.read_task(task_id)
    stored: State = record or {}
    cfg = task_context.task_config(ctx)
    row = task_views.view(task, ctx, ask=False)
    state = row["state"]
    unfinished = state in task_views.ACTIVE
    statuses = review_status.gates(task, stored, cfg, ctx) if record and unfinished else {}
    pending = task_views.unverified(task, stored)
    workspace = stored.get("workspace")
    pull_request = stored.get("pull_request")
    data: dict[str, Any] = {
        "id": task_id, "title": task["title"], "state": state, "reason": row["reason"], "branch": row["branch"],
        "workspace_path": str(task_context.workspace_path(stored)) if workspace else None,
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
    if task_views.unpublished(task, record, cfg):
        data["unpublished"] = True
    if record and unfinished:
        data["sensitive"] = task_approvals.sensitive_shown(task_id, record, ctx)
        data["models"] = _helper_models(stored.get("attempts") or [], cfg)
        data["behind"] = _behind(record, ctx)
        data["freshness"] = task_evidence.task_freshness(task, record, cfg, ctx)
    if unfinished and (rework_round := task_cards.open_rework(stored)):
        data["rework"] = rework_round
    if task_states.limited(record):
        data["limit"] = stored.get("limit")
    data.update(_verify_lock(task_id, ctx))
    return data


def _verify_lock(task_id: str, ctx: Context) -> dict[str, Any]:
    """`verify_lock` of a task whose verify runs or waits its turn; nothing otherwise."""
    place = locks.verify_places(ctx.store.root).get(task_id)
    return {"verify_lock": place} if place else {}


def _brief_checks(task: dict[str, Any], record: State, cfg: dict[str, Any], ctx: Context,
                  unfinished: bool) -> str | None:
    """`pass`, `fail`, `not_run` or `stale` (code was committed after they ran)."""
    checks = record.get("checks")
    if not checks:
        return None
    if unfinished and record.get("workspace") and checks.get("commit"):
        cwd = task_context.workspace_path(record)
        base = ctx.base() if cwd.is_dir() else None
        try:
            last = git.last_code_commit(base, cwd, cfg) if base else None
            if last and last != checks["commit"] and not git.is_ancestor(last, checks["commit"], cwd):
                return "stale"
            judge = task_context.freshness_judge(task, record, cfg, ctx)
            if judge and task_evidence.stale_checks_reason(record, judge):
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


def _behind(record: State | None, ctx: Context) -> int | None:
    """Base commits the task's branch lacks, as last fetched; None without a workspace to ask."""
    base = ctx.base()
    if base is None or not record or not record.get("workspace"):
        return None
    cwd = task_context.workspace_path(record)
    if not cwd.is_dir():
        return None
    try:
        return git.behind(base, cwd)
    except FactoryError:
        return None  # showing a task never fails for this


# What `rework` carries to the new attempt, so reviews keep them until a new launch chooses again.
AGENT_CHOICES = ("agent", "model", "effort", "reviewer", "reviewer_model", "reviewer_effort")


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
    task = task_catalog.find_task(task_id, ctx)
    if ctx.store.read_claim(task_id) is not None:
        raise FactoryError("task_claimed", f"{task_id} is already claimed", EXIT_CONFLICT,
                           next=f"swfactory task show {task_id}")
    base = ctx.base_or_raise()
    synced = task_branch.sync_repo(ctx)
    shown = task_views.view(task, ctx)
    if shown["state"] != "ready":
        raise FactoryError("task_not_ready", f"{task_id} is {shown['state']}: {shown['reason']}", EXIT_PRECONDITION,
                           next=f"swfactory task show {task_id}")
    start_ref = _approved_start(task["change"], base, ctx)

    ctx.store.create_claim(task_id, 1)
    try:
        name = f"{task_id.lower()}-{design.slugify(task['title'])}"  # the workspace and its branch
        workspace = workspaces.create(name, start_ref, ctx.main_checkout, task_context.task_config(ctx))
        try:
            def start(state: State) -> State:
                state = task_states.transition(state, "claim", current="ready")
                state["workspace"] = {"path": workspace["path"], "branch": workspace["branch"]}
                state["attempts"] = [task_context.new_attempt(1)]
                return state

            ctx.store.update_task(task_id, start, "claim")
        except BaseException:  # the worktree was made for nothing
            _discard_workspace(workspace, ctx)
            raise
    except BaseException:  # also Ctrl-C and SIGTERM: no claim without a task
        ctx.store.release_claim(task_id)  # the task goes back to ready
        raise
    synced += _off_todo(task_id, ctx) + task_branch.push_quietly(workspace["branch"], ctx)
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
    if not orca.ready(task_context.min_version(ctx)):
        return []
    try:
        orca.show_external_worktrees(ctx.main_checkout)
    except FactoryError as exc:
        return [f"Orca was not set to show the workspaces ({exc.message}); turn on external worktree "
                "visibility for this repo in Orca"]
    return []


SETUP_TIMEOUT = 30 * 60  # seconds, for `task setup`


def setup_status(task_id: str, record: State, ctx: Context) -> str | None:
    """`done`, `pending` or `failed` for the setup hook of the task's workspace; None without a hook."""
    if not record.get("workspace") or not workspaces.hook(ctx.main_checkout, task_context.task_config(ctx), "setup"):
        return None
    if task_context.setup_for(task_id, record, ctx) is None:
        return "done"
    latest = (record["workspace"].get("setup") or {}).get("exit_code")
    for run in reversed(runs.list_runs(ctx.store.root, {"kind": "task", "id": task_id})):
        run_setup = run.get("setup")
        if run_setup is not None and run_setup.get("exit_code") is not None and workspaces.same_folder(
                Path(run["cwd"]), task_context.workspace_path(record)):
            latest = run_setup["exit_code"]
            break
    return "failed" if latest is not None else "pending"


def setup(task_id: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Run the workspace's setup hook now, in the workspace, and record how it ended (the retry after a
    setup that failed before the lead agent started)."""
    _, record = task_catalog.started_task(task_id, ctx)
    command = workspaces.hook(ctx.main_checkout, task_context.task_config(ctx), "setup")
    if not command:
        raise FactoryError("no_setup_hook", "no setup hook is configured: set `setup` under [workspace] in "
                           ".factory/config.toml, or `scripts.setup` in orca.yaml", EXIT_PRECONDITION)
    path = task_context.workspace_path(record)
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


def launch(task_id: str, agent: str | None, reviewer: str | None, ctx: Context,
           note: str | None = None, terminal: str | None = None) -> tuple[dict[str, Any], list[str]]:
    """Open the lead agent in the task's workspace with the brief `/factory-build <id>`. Providers not
    given are those of the previous attempt, else `[agents]`; their models come from the config. `terminal`
    names the opener of an earlier run to reuse while it is usable."""
    task = task_catalog.find_task(task_id, ctx)
    if ctx.store.read_task(task_id) is None:
        task_states.reject({"task": task_id}, "launch", f"it is {task_views.view(task, ctx)['state']}; claim it first")
    attempts = (ctx.store.read_task(task_id) or {}).get("attempts") or []
    previous: dict[str, Any] = next((a for a in reversed(attempts) if a.get("agent")), {})
    chosen, warnings = reviewers.launch_choices(agent or previous.get("agent"), reviewer, ctx, previous=previous)
    agent, reviewer = str(chosen["agent"]), str(chosen["reviewer"])
    reviewer_source = chosen["reviewer_source"]
    model, effort = chosen["model"], chosen["effort"]
    reviewer_model, reviewer_effort = chosen["reviewer_model"], chosen["reviewer_effort"]
    where = task_context.opener(ctx, terminal)

    before: dict[str, Any] = {}

    def mark(state: State) -> State:
        """Take the attempt for this launch inside the task lock, so two launches never both start."""
        if state["state"] != "in_progress":
            how = (f"swfactory task recover {task_id} --confirm, then launch" if state["state"] == "interrupted"
                   else "only a task in progress is launched")
            task_states.reject(state, "launch", f"it is {state['state']}; {how}")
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
    if provider_note := agents.prompt_note(agent, "lead"):
        prompt += f"\n{provider_note}"
    if note:
        prompt += f"\n{note}"
    subject: RunSubject = {"kind": "task", "id": task_id}
    number = record["attempts"][-1]["id"]
    mcp = task_context.task_config(ctx)["agents"]["mcp"]
    warnings += agents.warnings(agent, mcp, task_context.workspace_path(record))
    try:
        launched = spawn.start(ctx.store.root, subject, "lead", agent, prompt, str(task_context.workspace_path(record)),
                               f"{task_context.short_id(task_id)} · lead", model, effort, where,
                               attempt=number, setup=task_context.setup_for(task_id, record, ctx), mcp=mcp)
    except orca.OrcaError as exc:
        if exc.orca_code is None:
            unconfirmed = spawn.find(ctx.store.root, subject, "lead", number)
            if unconfirmed:  # its launcher may still start: keep the run, so liveness can tell
                task_context.set_attempt(ctx, task_id, {"run": unconfirmed["id"]}, "launch_unconfirmed")
            message = (f"Orca did not confirm the launch ({exc.message}); an agent may have started. "
                       f"Check the workspace's terminal; if no agent is there, use swfactory task recover {task_id}")
            raise FactoryError("launch_unconfirmed", message, EXIT_UNAVAILABLE) from exc
        task_context.set_attempt(ctx, task_id, before, "launch_failed",
                     drop=() if "reviewer_source" in before else ("reviewer_source",))
        raise
    except FactoryError:
        task_context.set_attempt(ctx, task_id, before, "launch_failed",
                     drop=() if "reviewer_source" in before else ("reviewer_source",))
        raise
    task_context.set_attempt(ctx, task_id, {"run": launched["id"]}, "launched")
    warnings += orca.update_card(task_context.workspace_path(record), task_id, task["title"], "in_progress",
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


def open_run(run_id: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Open a terminal again for a run nobody has started (a manual run returns the command to run)."""
    run = spawn.reopen(ctx.store.root, run_id, task_context.opener(ctx))
    return {"run": run["id"], **spawn.receipt(run), "message": spawn.message(run)}, []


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


def checkpoint(task_id: str, done: str, next_step: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Record progress and hand over the person's unread notes, marking them read. A pause note
    moves the task to `blocked` (`paused`)."""
    task, _ = task_catalog.started_task(task_id, ctx)
    delivered: list[dict[str, Any]] = []

    def apply(state: State) -> State:
        task_states.require(state, task_states.WORKING, "checkpoint")
        state["last_checkpoint"] = {"at": now(), "done": [done], "next": next_step}
        return task_states.deliver_notes(state, delivered)

    record = ctx.store.update_task(task_id, apply, "checkpoint")
    paused = record["state"] == "blocked"
    data = {"task": task_id, "state": record["state"], "notes": delivered, "paused": paused}
    if paused:
        data["message"] = "paused by the person: stop here; they continue with swfactory task unblock"
    return data, task_cards.card(task, record, ctx)


def block(task_id: str, reason: str, ctx: Context, suggest: str | None = None) -> tuple[dict[str, Any], list[str]]:
    if suggest is not None and suggest not in BLOCK_SUGGESTIONS:
        raise FactoryError("usage_error", f"--suggest must be one of {', '.join(BLOCK_SUGGESTIONS)}", EXIT_USAGE)
    task, _ = task_catalog.started_task(task_id, ctx)

    def apply(state: State) -> State:
        updated = task_states.transition(state, "block", reason=reason)
        if suggest is not None:
            updated["blocked_suggestion"] = suggest
        return updated

    record = ctx.store.update_task(task_id, apply, "block")
    return {"task": task_id, "state": "blocked", "reason": reason,
            "suggestion": suggest}, task_cards.card(task, record, ctx)


def redesign(task_id: str, reason: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Ask the change's designer to revise the design and keep the task blocked with
    `design_change_requested` until the new design is approved."""
    problem = launcher.check_text(reason)
    if problem:
        raise FactoryError("usage_error", problem, EXIT_USAGE)
    task, record = task_catalog.started_task(task_id, ctx)
    task_states.require(record, ("in_progress", "blocked"), "redesign")
    if record["state"] == "blocked" and record.get("blocked_reason") == task_states.REASON:
        task_states.reject(record, "redesign", "it is blocked by a usage limit")
    change = str(task["change"])
    folder = design_model.change_folder(ctx.changes_dir, change)
    if folder is None:
        raise FactoryError("change_not_found", f"there is no change {change}", EXIT_PRECONDITION)

    designer, warnings = planning.request_redesign(change, task_id, reason, ctx)

    def apply(state: State) -> State:
        if state["state"] == "blocked":
            updated = copy.deepcopy(state)
            updated["blocked_reason"] = task_states.DESIGN_CHANGE_REQUESTED
            updated.pop("blocked_suggestion", None)
        else:
            updated = task_states.transition(state, "block", reason=task_states.DESIGN_CHANGE_REQUESTED)
        updated["blocked_detail"] = reason
        return updated

    updated = ctx.store.update_task(task_id, apply, "redesign")
    warnings += task_cards.card(task, updated, ctx)
    return {
        "task": task_id,
        "state": "blocked",
        "reason": task_states.DESIGN_CHANGE_REQUESTED,
        "designer": designer,
    }, warnings


def unblock(task_id: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Return a blocked task to its previous state, only while the change's approval is valid."""
    task, _ = task_catalog.started_task(task_id, ctx)
    if not task["approved"]:
        message = f"{task['change']} is awaiting approval: approve the design again before unblocking"
        raise FactoryError("approval_not_valid", message, EXIT_PRECONDITION)
    def apply(state: State) -> State:
        review_stop = state["blocked_reason"] == task_states.REVIEW_NOT_CONVERGING
        state = task_states.transition(state, "unblock")
        if review_stop:
            state["review_period"] = state.get("review_period", 0) + 1
            state["review_diagnosis"] = None
        return state

    record = ctx.store.update_task(task_id, apply, "unblock")
    return {"task": task_id, "state": record["state"]}, task_cards.card(task, record, ctx)


STALE_MINUTES = 10


def status(ctx: Context, full: bool = False) -> tuple[dict[str, Any], list[str]]:
    """Summary, every task and what needs attention, with liveness from Orca. Fetches and looks
    for merges, deploys and usage limits first, at most once a minute (`full`: looks always)."""
    synced = sync.refresh(ctx.main_checkout, ctx.store.root, ctx.base(), force=False)
    observe = sync.observation_due(ctx.store.root) or full
    if observe:
        synced += task_merges.record_merges(ctx) + task_remote_checks.record_deploys(ctx)
    all_tasks = task_catalog.catalog(ctx)
    cfg = task_context.task_config(ctx)
    rows: list[dict[str, Any]] = []
    attention: list[str] = []
    run_index = runs.by_subject(ctx.store.root)
    awaiting = awaiting_approval(ctx)
    attention += [f"{change} is awaiting approval" for change in awaiting]

    places = locks.verify_places(ctx.store.root)
    for task in all_tasks.values():
        liveness, record = task_views.liveness_and_interrupt(task, ctx)
        if observe:
            record = limits.refresh(task["id"], ctx)
        row = task_row(task, record, liveness, task_views.broken_link(record), cfg, ctx)
        reviewing = record is not None and row["state"] == "in_review" and (
            row["review_status"].get("review") in ("running", "pending"))
        needing = (activity.task_needing(task["id"], record, ctx.store.root, run_index, reviewing)
                   if record and record["state"] in task_views.ACTIVE else None)
        if record and row["state"] == "to_merge" and record.get("published_at") and (
                scanning := task_remote_checks.code_scanning_status(record, ctx)):
            row["code_scanning"] = scanning
            if scanning["count"]:
                line = task_remote_checks.scanning_line(scanning, record["pull_request"]["number"])
                attention.append(f"{task['id']}: {line}")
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
    row = task_views.view(task, ctx)
    statuses = _review_status.gates(task, record, cfg, ctx) if record and review_status else None
    attempt = task_cards.last_attempt(record)
    checkpoint = (record or {}).get("last_checkpoint")
    row.update(
        agent=attempt.get("agent"),
        model=attempt.get("model"),
        reviewer=attempt.get("reviewer"),
        reviewer_model=attempt.get("reviewer_model"),
        review_agent=reviewers.review_agent(record, cfg),
        liveness=liveness,
        last_checkpoint=checkpoint,
        minutes_since_checkpoint=task_views.minutes_since((checkpoint or {}).get("at") or attempt.get("started_at")),
        acceptance={"verified": task_cards.verified_count(record), "total": len(task["acceptance"])},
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
        unpublished=task_views.unpublished(task, record, cfg),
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
    if state == "blocked" and reason == task_states.REASON:
        notes.append(f"{task}: {limit_text.describe(row.get('limit'))}; resume it with swfactory task resume {task}")
    elif state == "blocked":
        notes.append(f"{task} is blocked: {reason}")
    if state == "interrupted" and not row.get("needs_you"):
        notes.append(f"{task} is interrupted: recover it with /factory-status")
    if row.get("needs_you") and not (state == "blocked" and reason == task_states.REASON):  # that one says it already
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
        run_id = task_cards.last_attempt(record).get("run") if record else None
        lead = runs.read(ctx.store.root, str(run_id)) if run_id else None
        if lead and runs.liveness(lead) == "finished":
            return f"its lead agent ended: swfactory task resume {task['id']}, or recover it"
        return (task_cards.card_detail(record) or "") if record else ""
    if state == "in_review":
        if statuses is None:
            statuses = review_status.gates(task, record, cfg, ctx) if record else {}
        if statuses.get(review_policy.REVIEW) == "reviewer_ended":
            return ("the reviewer ended without a result: cancel that review (swfactory task review-cancel "
                    f"{task['id']} --review <id>) and request another")
        return f"review: {statuses.get(review_policy.REVIEW, 'not required')}, then finish"
    if state == "blocked" and row["reason"] == task_states.REASON:
        return (f"after the reset: swfactory task resume {task['id']} (or, with another account active in Orca, "
                "--relaunch)")
    if state == "blocked":
        return f"resolve '{row['reason']}', then swfactory task unblock {task['id']}"
    if state == "interrupted":
        return f"swfactory task recover {task['id']}"
    if state == "to_merge" and record:
        return _after_finish(record, task, ctx, ask)
    if state == "done":
        if task_cleanup.cleanup_pending(record, cfg):
            if cfg["git"]["cleanup"] == "always":
                return f"merged: cleanup pending (swfactory task cleanup {task['id']})"
            return f"merged: remove its workspace? (swfactory task cleanup {task['id']}, or --keep)"
        return f"nothing: merged into {task_views.base_name(ctx, ask)}"
    return "nothing"


def _after_finish(record: State, task: dict[str, Any], ctx: Context, ask: bool = True) -> str:
    """Next step of a finished task: publish it, then the person merges it (or its PR)."""
    base = task_views.base_name(ctx, ask)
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


RECOVERABLE = (*task_states.WORKING, "interrupted", "blocked")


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
    task, record = task_catalog.started_task(task_id, ctx)
    warnings = task_merges.record_merges(ctx)
    record = ctx.store.read_task(task_id) or record
    if record["state"] == "done":
        raise FactoryError("already_merged", f"{task_id} was merged: ask for a new change or a quick fix instead",
                           EXIT_PRECONDITION)
    task_states.require(record, ("to_merge",), "request changes on")
    if not workspaces.exists(task_context.workspace_path(record)):
        raise FactoryError("workspace_missing", f"the workspace of {task_id} no longer exists",
                           EXIT_PRECONDITION)
    number = len(record["attempts"]) + 1
    ctx.store.create_claim(task_id, number)

    def apply(state: State) -> State:
        task_states.require(state, ("to_merge",), "request changes on")
        last = state["attempts"][-1]
        last.update(ended_at=now(), result="rework")
        inherited = {key: last.get(key) for key in AGENT_CHOICES}
        state["attempts"].append({**task_context.new_attempt(number), **inherited, "inherited": True})
        rounds = state.get("rework") or []
        commits = state.get("commits") or []
        rounds.append({"round": len(rounds) + 1, "at": now(), "feedback": feedback, "attempt": number,
                       "commit": commits[-1] if commits else None})
        state["rework"] = rounds
        return task_states.transition(state, "rework")

    try:
        previous = record["attempts"][-1]
        updated = ctx.store.update_task(task_id, apply, "rework")
    except Exception:
        ctx.store.release_claim(task_id)
        raise
    warnings += task_cards.card(task, updated, ctx)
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
    task, _ = task_catalog.started_task(task_id, ctx)
    liveness, current = task_views.liveness_and_interrupt(task, ctx)
    assert current is not None
    record = current
    task_states.require(record, RECOVERABLE, "recover")
    if record["state"] == "blocked" and record["blocked_reason"] in task_states.DESIGN_BLOCK_REASONS:
        task_states.reject(record, "recover", "it is blocked by a design change: approve the design again first")
    if record["state"] in ("interrupted", "blocked"):
        liveness = runs.liveness_of(ctx.store.root, record["attempts"][-1].get("run"))
    broken = task_views.broken_link(record)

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
        task_states.require(state, RECOVERABLE, "recover")
        if state["state"] == "blocked" and state["blocked_reason"] == task_states.REVIEW_NOT_CONVERGING:
            state["review_period"] = state.get("review_period", 0) + 1
            state["review_diagnosis"] = None
        state["attempts"][-1].update(ended_at=now(), result="replaced" if state["state"] == "blocked" or replace
                                     else "interrupted")
        state["attempts"].append(task_context.new_attempt(len(state["attempts"]) + 1))
        return task_states.transition(state, "recover")

    updated = ctx.store.update_task(task_id, apply, "recover")
    attempt = updated["attempts"][-1]["id"]
    ctx.store.reassign_claim(task_id, attempt)
    warnings = task_cards.card(task, updated, ctx)
    data = {"task": task_id, "state": updated["state"], "attempt": attempt,
            "next_step": f"swfactory task launch {task_id} --agent <{'|'.join(config.AGENT_NAMES)}>: "
                         "it continues from the last checkpoint"}
    return data, warnings


def recover_preview(task_id: str, ctx: Context, agent: str | None = None) -> dict[str, Any]:
    """What `recover --confirm` would do, for the board to show before the person agrees: the
    recovery report plus `steps` in plain words, `needs_replace` (the previous agent is alive, so
    confirming stops it) and `refusal` (why confirming would fail now). Changes nothing."""
    task, _ = task_catalog.started_task(task_id, ctx)
    liveness, current = task_views.liveness_and_interrupt(task, ctx, persist=False)
    assert current is not None
    record = current
    task_states.require(record, RECOVERABLE, "recover")
    if record["state"] == "blocked" and record["blocked_reason"] in task_states.DESIGN_BLOCK_REASONS:
        task_states.reject(record, "recover", "it is blocked by a design change: approve the design again first")
    if record["state"] in ("interrupted", "blocked"):
        liveness = runs.liveness_of(ctx.store.root, record["attempts"][-1].get("run"))
    broken = task_views.broken_link(record)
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
    task, record = task_catalog.started_task(task_id, ctx)
    task_states.require(record, ("blocked",), "unblock")
    reason, returns_to = record["blocked_reason"], record["blocked_from"]
    refusal: dict[str, str] | None = None
    if not task["approved"]:
        refusal = {"code": "approval_not_valid",
                   "message": f"{task['change']} is awaiting approval: approve the design again before unblocking"}
    liveness = runs.liveness_of(ctx.store.root, record["attempts"][-1].get("run"))
    steps = [f"Return the task to '{returns_to}'."]
    if reason == task_states.REVIEW_NOT_CONVERGING:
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
        "workspace": str(task_context.workspace_path(record)),
        "branch": record["workspace"]["branch"],
        "last_checkpoint": record.get("last_checkpoint"),
        "acceptance": record.get("acceptance"),
        "missing_acceptance": task_views.unverified(task, record),
        "reviews": [{k: r[k] for k in ("type", "round", "verdict", "commit")} for r in record.get("reviews", [])],
        "git_status": None,
        "commits": None,
    }
    cwd = task_context.workspace_path(record)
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
