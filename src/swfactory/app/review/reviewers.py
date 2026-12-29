"""Which agent reviews a task (and why), and the lead and reviewer choices of a launch."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from swfactory.adapters.names import NAMES
from swfactory.app import task_context
from swfactory.app.agents import models
from swfactory.app.task_context import Context
from swfactory.core.output import EXIT_USAGE, FactoryError
from swfactory.domain.records import ReviewRun
from swfactory.store import config
from swfactory.store import pilot as store_pilot
from swfactory.store.state import State


def resolve_reviewer(
    explicit: str | None = None,
    *,
    attempt: Mapping[str, Any] | None = None,
    previous: Mapping[str, Any] | None = None,
    cfg: dict[str, Any] | None = None,
    lead: str | None = None,
) -> tuple[str | None, str | None]:
    """Resolve the reviewer provider and where it came from (`config`, `chosen`, `previous`, `lead`, or None)."""
    configured = ((cfg or {}).get("agents") or {}).get("reviewer") or None
    if explicit:
        return explicit, ("config" if configured and explicit == configured else "chosen")
    if attempt and attempt.get("reviewer"):
        return str(attempt["reviewer"]), attempt.get("reviewer_source")
    if previous and previous.get("reviewer"):
        return str(previous["reviewer"]), "previous"
    if configured:
        return str(configured), "config"
    if lead:
        return str(lead), "lead"
    return None, None


def _why(agent: str | None, source: str | None, configured: str | None, *, at_review: bool = False) -> str | None:
    if not agent or not source:
        return None
    cfg_name = NAMES.get(configured, configured) if configured else None
    if source == "config":
        return "configured in [agents] reviewer"
    if source == "chosen":
        where = "chosen at review" if at_review else "chosen at launch"
        return f"{where}; config says {cfg_name}" if cfg_name and configured != agent else where
    if source == "machine":
        return "chosen for this computer in ⚙ Config"
    if source == "previous":
        return (f"kept from previous attempt; config says {cfg_name}"
                if cfg_name and configured != agent else "kept from previous attempt")
    if source == "lead":
        return "same as lead; no [agents] reviewer configured"
    return None


def review_agent(record: State | None, cfg: dict[str, Any]) -> dict[str, Any]:
    """The reviewer agent that a task uses (or would use), where it came from, and a one-line why."""
    configured = ((cfg or {}).get("agents") or {}).get("reviewer") or None
    if record is None:
        if configured:
            return {"agent": configured, "source": "config", "config": configured,
                    "why": "configured in [agents] reviewer"}
        return {"agent": None, "source": None, "config": None, "why": None}

    attempts = record.get("attempts") or []
    attempt = attempts[-1] if attempts else None
    attempt_id = attempt.get("id") if attempt else None
    runs_for_attempt: list[ReviewRun] = [r for r in record.get("review_runs") or [] if r.get("attempt") == attempt_id]
    latest_run = runs_for_attempt[-1] if runs_for_attempt else None

    if latest_run and latest_run.get("agent"):
        agent: str | None = str(latest_run["agent"])
        source: str | None = latest_run.get("agent_source")
        at_review = bool(attempt and attempt.get("reviewer") and agent != attempt.get("reviewer"))
    elif attempt and attempt.get("reviewer"):
        agent = str(attempt["reviewer"])
        source = attempt.get("reviewer_source")
        at_review = False
    else:
        agent, source = resolve_reviewer(None, cfg=cfg, lead=attempt.get("agent") if attempt else None)
        at_review = False
        if agent and len(attempts) > 1 and (attempt is None or attempt.get("reviewer") is None):
            why = ("no reviewer on this attempt after recover; falls back to [agents] reviewer"
                   if source == "config" else
                   "no reviewer on this attempt after recover; falls back to lead")
            return {"agent": agent, "source": source, "config": configured, "why": why}

    return {"agent": agent, "source": source, "config": configured,
            "why": _why(agent, source, configured, at_review=at_review)}


def launch_choices(agent: str | None, reviewer: str | None, ctx: Context,
                   previous: dict[str, Any] | None = None, *,
                   task: bool = True) -> tuple[dict[str, str | None], list[str]]:
    """The lead's and reviewer's provider, with the model id and effort `[models.<provider>]` gives
    each; a provider not given comes from `previous`, then this computer's choice (⚙ Config; for a `task` only,
    not a design or an analysis), then `[agents]`, and the reviewer's else is the lead's.
    Raises the usage error `launch` would give; the board checks this before claiming, so a bad choice claims
    nothing."""
    cfg = task_context.task_config(ctx)
    machine = store_pilot.read(ctx.store.root) if task else {}
    agent = agent or machine.get("lead") or cfg["agents"]["lead"] or None
    if not agent:
        raise FactoryError("agent_missing",
                           f"name the lead agent (--agent {'|'.join(config.AGENT_NAMES)}) or set agents.lead",
                           EXIT_USAGE)
    reviewer_source: str | None
    if not reviewer and not (previous or {}).get("reviewer") and machine.get("reviewer"):
        reviewer, reviewer_source = machine["reviewer"], "machine"
    else:
        reviewer, reviewer_source = resolve_reviewer(reviewer, previous=previous, cfg=cfg, lead=agent)
    assert reviewer is not None
    in_orca = task_context.orca_in_use(ctx)
    model, effort, warnings = models.for_role(cfg, agent, "lead", Path.home(), in_orca)
    reviewer_model, reviewer_effort, more = models.for_role(cfg, reviewer, "reviewer", Path.home(), in_orca)
    configured_reviewer = cfg["agents"]["reviewer"] or None
    if configured_reviewer and reviewer != configured_reviewer:
        warnings = warnings + [
            f"reviewer is {NAMES.get(reviewer, reviewer)} "
            f"(config says {NAMES.get(configured_reviewer, configured_reviewer)})"
        ]
    return {"agent": agent, "reviewer": reviewer, "reviewer_source": reviewer_source,
            "model": model, "effort": effort,
            "reviewer_model": reviewer_model, "reviewer_effort": reviewer_effort}, warnings + more
