"""Start `/factory-improve` from the CLI or the board and report its state to the board."""

from __future__ import annotations

from typing import Any

from swfactory.app import activity, task_context
from swfactory.app.agents import spawn
from swfactory.app.improve import improve
from swfactory.app.review import reviewers
from swfactory.app.task_context import Context
from swfactory.core import languages, system
from swfactory.core.output import EXIT_PRECONDITION, EXIT_USAGE, FactoryError
from swfactory.domain import records
from swfactory.store import runs

SUBJECT: records.RunSubject = {"kind": "improve", "id": "repo"}
ROLE: records.RunRole = "analyst"
TITLE = "Analyze usage"
SHOWN_AGENT_KEYS = ("run", "role", "provider", "state", "status", "detail", "active", "last_activity",
                    "can_reply", "event_at")


def start(since: str | None, all_sessions: bool, agent: str | None,
          ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Start `/factory-improve` with an analyst agent in the main checkout."""
    if all_sessions and since is not None:
        raise FactoryError("usage_error", "--all cannot be combined with --since", EXIT_USAGE)
    if not all_sessions and not since:
        raise FactoryError("usage_error", "an analysis needs a start date or all sessions", EXIT_USAGE)
    if since is not None:
        improve.window(since, None, ctx.main_checkout)

    where = task_context.opener(ctx)  # before the lock: probing Orca can take seconds
    ctx.store.root.mkdir(parents=True, exist_ok=True)
    with system.exclusive_lock(ctx.store.root / ".improve.mutex"):
        for run in runs.for_subject(ctx.store.root, SUBJECT["kind"], SUBJECT["id"]):
            if run.get("role") == ROLE and runs.liveness_of(ctx.store.root, run["id"]) != "finished":
                raise FactoryError("improve_running", "an analysis is already running", EXIT_PRECONDITION)
        chosen, warnings = reviewers.launch_choices(agent, None, ctx, task=False)
        lead = chosen["agent"]
        assert lead is not None  # launch_choices refuses a missing lead
        cfg = task_context.task_config(ctx)
        mcp = cfg["agents"]["mcp"]
        scope = "all" if all_sessions else str(since)
        prompt = spawn.launch_prompt(
            "/factory-improve --all" if all_sessions else f"/factory-improve --since {since}",
            lead, ROLE, cfg,
        )
        spec = runs.RunSpec(SUBJECT.copy(), ROLE, lead, prompt, str(ctx.main_checkout), TITLE,
                            chosen["model"], chosen["effort"], mcp=mcp)
        launched = spawn.start(ctx.store.root, spec, where)
        shown = {"agent": lead, "model": chosen["model"], "run": launched["id"], "scope": scope,
                 **spawn.receipt(launched),
                 "message": f"analysis started; {spawn.message(launched, conversation=False)}"}
        return shown, warnings


def board_state(run_index: dict[tuple[str, str], list[runs.Run]]) -> dict[str, Any] | None:
    """The latest repository analysis run for `GET /api/board`, or None."""
    mine = [r for r in run_index.get((SUBJECT["kind"], SUBJECT["id"]), []) if r.get("role") == ROLE]
    if not mine:
        return None
    latest = mine[-1]
    agent = activity.analyst(run_index)
    if agent is None:
        return None
    attention: dict[str, Any] | None = None
    if needs := activity.needing([agent]):
        attention = {"kind": "needs_you", **activity.needs_say(needs)}
    elif agent.get("active") and agent.get("state") == "idle":
        attention = {"kind": "agent_stopped", **languages.say("The analyst is waiting for you")}
    last_at = latest.get("ended_at") or latest.get("started_at") or latest.get("created_at")
    return {
        "agent": {k: agent[k] for k in SHOWN_AGENT_KEYS},
        "attention": attention,
        "last_at": last_at,
    }
