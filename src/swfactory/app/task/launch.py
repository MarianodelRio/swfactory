"""Task setup and lead agent launch.

Raises FactoryError with these codes:
- invalid_transition (EXIT_PRECONDITION): the action is not allowed from the task's state.
- task_not_found (EXIT_PRECONDITION): no approved change has a task with that id.
- task_not_started (EXIT_PRECONDITION): the task has no state yet (it was never claimed).
- already_launched (EXIT_CONFLICT): the current attempt already has a lead agent, or a launch
  whose result is unknown.
- launch_unconfirmed (EXIT_UNAVAILABLE): a workspace host did not answer a launch; an agent may have started.
- agent_missing (EXIT_USAGE): `task launch` without `--agent` and without `agents.lead` in the config.
- no_setup_hook (EXIT_PRECONDITION): `task setup` without a setup hook configured.
- workspace_missing (EXIT_PRECONDITION): `task setup` when the workspace no longer exists.
- setup_failed (EXIT_PRECONDITION): the setup hook failed or timed out.
Plus the codes of workspace hosts via `adapters/hosts.py` (for example `adapters/orca.py`:
Orca unavailable, not local, ...) and `app/models.py` (model_unknown, ...).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from swfactory.adapters import hosts
from swfactory.adapters.agents import commands as agents
from swfactory.app import task_context, workspaces
from swfactory.app.agents import spawn
from swfactory.app.review import reviewers
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import cleanup as task_cleanup
from swfactory.app.task import views as task_views
from swfactory.app.task_context import Context
from swfactory.core import system
from swfactory.core.output import EXIT_CONFLICT, EXIT_PRECONDITION, EXIT_UNAVAILABLE, FactoryError
from swfactory.domain import task_states
from swfactory.domain.records import RunSubject
from swfactory.store import runs
from swfactory.store.state import State, empty_state, now

# What `rework` carries to the new attempt, so reviews keep them until a new launch chooses again.
AGENT_CHOICES = ("agent", "model", "effort", "reviewer", "reviewer_model", "reviewer_effort")
TIMEOUT_EXIT_CODE = 124


def setup_status(task_id: str, record: State, ctx: Context) -> str | None:
    """`done`, `pending` or `failed` for the setup hook of the task's workspace; None without a hook."""
    ws = record.get("workspace")
    if not ws or not workspaces.hook(ctx.main_checkout, task_context.task_config(ctx), "setup"):
        return None
    if task_context.setup_for(task_id, record, ctx) is None:
        return "done"
    ws_setup = ws.get("setup")
    latest = ws_setup.get("exit_code") if ws_setup else None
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
    ws = record["workspace"]
    assert ws is not None
    env = workspaces.hook_env(ctx.main_checkout, path, str(ws["branch"]), task_context.task_config(ctx), task_id)
    with system.exclusive_lock(workspaces.setup_lock(path)):  # not while a launcher runs it too
        done = workspaces.run_hook(command, path, env, workspaces.SETUP_TIMEOUT)
    code = TIMEOUT_EXIT_CODE if done.exit_code is None else done.exit_code

    def apply(state: State) -> State:
        ws = state["workspace"]
        assert ws is not None
        ws["setup"] = {"exit_code": code, "at": now()}
        return state

    ctx.store.update_task(task_id, apply, "setup")
    if code != 0:
        why = (f"did not end in {workspaces.SETUP_TIMEOUT // 60} minutes"
               if done.exit_code is None else f"failed (exit {code})")
        raise FactoryError("setup_failed", f"the setup hook of {task_id} {why}: {done.output.strip()}",
                           EXIT_PRECONDITION, next=f"fix the cause and run swfactory task setup {task_id} again")
    return {"task": task_id, "setup": "done"}, []


def launch(task_id: str, agent: str | None, reviewer: str | None, ctx: Context,
           note: str | None = None, terminal: str | None = None) -> tuple[dict[str, Any], list[str]]:
    """Open the lead agent in the task's workspace with the brief `/factory-build <id>`. Providers not
    given are those of the previous attempt, else this computer's (⚙ Config), else `[agents]`; their models come
    from the config. `terminal` names the opener of an earlier run to reuse while it is usable."""
    task = task_catalog.find_task(task_id, ctx)
    if (existing := ctx.store.read_task(task_id)) is None:
        task_states.reject(empty_state(task_id), "launch",
                           f"it is {task_views.view(task, ctx)['state']}; claim it first")
    attempts = (existing.get("attempts") if existing else None) or []
    previous: dict[str, Any] = dict(next((a for a in reversed(attempts) if a.get("agent")), {}))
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
        attempt["agent"] = agent
        attempt["reviewer"] = reviewer
        attempt["reviewer_source"] = reviewer_source
        attempt["model"] = model
        attempt["effort"] = effort
        attempt["reviewer_model"] = reviewer_model
        attempt["reviewer_effort"] = reviewer_effort
        return state

    record = ctx.store.update_task(task_id, mark, "launch")
    cfg = task_context.task_config(ctx)
    prompt = spawn.launch_prompt(f"/{_build_skill(ctx)} {task_id} --reviewer {reviewer}", agent, "lead", cfg, note)
    subject: RunSubject = {"kind": "task", "id": task_id}
    number = record["attempts"][-1]["id"]
    mcp = cfg["agents"]["mcp"]
    warnings += agents.warnings(agent, mcp, task_context.workspace_path(record))
    task_cleanup.retire_idle_agents(ctx.store.root, task_id)
    try:
        spec = runs.RunSpec(subject, "lead", agent, prompt, str(task_context.workspace_path(record)),
                            f"{task_context.short_id(task_id)} · lead", model, effort,
                            attempt=number, setup=task_context.setup_for(task_id, record, ctx), mcp=mcp)
        launched = spawn.start(ctx.store.root, spec, where)
    except FactoryError as exc:
        if exc.unconfirmed:
            unconfirmed = spawn.find(ctx.store.root, subject, "lead", number)
            if unconfirmed:  # its launcher may still start: keep the run, so liveness can tell
                task_context.set_attempt(ctx, task_id, {"run": unconfirmed["id"]}, "launch_unconfirmed")
            label = getattr(where, "label", where.name)
            message = (f"{label} did not confirm the launch ({exc.message}); an agent may have started. "
                       f"Check the workspace's terminal; if no agent is there, use swfactory task recover {task_id}")
            raise FactoryError("launch_unconfirmed", message, EXIT_UNAVAILABLE) from exc
        task_context.set_attempt(ctx, task_id, before, "launch_failed",
                     drop=() if "reviewer_source" in before else ("reviewer_source",))
        raise
    task_context.set_attempt(ctx, task_id, {"run": launched["id"]}, "launched")
    warnings += hosts.update_card(task_context.workspace_path(record), task_id, task["title"], "in_progress",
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
