"""Pure deterministic explanation ("why") for changes and ideas."""

from __future__ import annotations

from dataclasses import dataclass

from swfactory.core.languages import say
from swfactory.domain.why import (
    RunFact,
    Why,
    WhyRef,
    clean_param,
    limit_text,
    limit_who,
    make_why,
)


@dataclass(frozen=True)
class ChangeFacts:
    id: str
    phase: str  # "in_design" | "awaiting_approval" | "approved" | "in_development" | "done" | "rejected"
    rejected_reason: str | None = None
    reapproval: bool = False
    revising: bool = False
    critique_running: bool = False
    blockers_count: int = 0
    designer: RunFact | None = None
    designer_limit_name: str | None = None
    designer_limit_until: str | None = None
    designer_limit_resets_at: str | None = None
    designer_limit_seen_at: str | None = None
    tasks: tuple[tuple[str, Why], ...] = ()


@dataclass(frozen=True)
class IdeaFacts:
    id: str
    state: str  # "open" | "designing"
    designer: RunFact | None = None
    designer_limit_name: str | None = None
    designer_limit_until: str | None = None
    designer_limit_resets_at: str | None = None
    designer_limit_seen_at: str | None = None


CHANGE_CODES: frozenset[str] = frozenset({
    "change_rejected", "change_done",
    "designer_asks", "designer_permission", "designer_unstarted", "designer_error", "designer_limit",
    "design_revising", "design_changed", "critique_running", "awaiting_approval",
    "designer_idle", "designing", "designer_closed",
    "tasks_need_you", "tasks_moving", "tasks_waiting", "unknown",
})

IDEA_CODES: frozenset[str] = frozenset({
    "idea_new",
    "designer_asks", "designer_permission", "designer_unstarted", "designer_error", "designer_limit",
    "designer_idle", "designing", "designer_closed", "unknown",
})


# Codes that name the person without asking anything of them yet.
_PASSIVE = frozenset({"ready_to_start", "not_queued", "merged_cleanup", "waiting_dependency"})


def _designer_busy(designer: RunFact | None) -> bool:
    return (
        designer is not None
        and designer.liveness == "alive"
        and (designer.state in ("starting", "working") or designer.subagent_running)
    )


def _designer_why(
    designer: RunFact | None,
    *,
    limit_name: str | None = None,
    limit_until: str | None = None,
    limit_resets_at: str | None = None,
    limit_seen_at: str | None = None,
    at: str,
) -> Why | None:
    if designer is None:
        return None
    refs: list[WhyRef] = [{"type": "run", "id": designer.id}]
    if designer.state == "limited" or limit_name is not None:
        who = limit_who(None, limit_resets_at, at)
        name = limit_name or designer.provider_name
        return make_why(
            "designer_limit", who,
            limit_text(name, limit_until),
            say("Nothing resumes on its own: resume after the reset, or relaunch on another account."),
            since=limit_seen_at or designer.last_event_at,
            refs=refs,
        )
    if designer.liveness != "alive":
        return None
    if designer.state == "asking":
        return make_why(
            "designer_asks", "person",
            say("The designer asks: {question}", question=clean_param(designer.question or designer.detail or "…")),
            say("Answer in its terminal."),
            since=designer.last_event_at,
            refs=refs,
        )
    if designer.state == "waiting":
        return make_why(
            "designer_permission", "person",
            say("The designer waits for your permission."),
            say("Answer in its terminal."),
            since=designer.last_event_at,
            refs=refs,
        )
    if designer.state == "unstarted":
        return make_why(
            "designer_unstarted", "person",
            say("The designer waits for you to start it."),
            say("Run its command in a terminal."),
            since=designer.created_at,
            refs=refs,
        )
    if designer.state == "error":
        return make_why(
            "designer_error", "person",
            say("The designer failed: {detail}", detail=clean_param(designer.detail or "unknown error")),
            say("Open its terminal, or recover."),
            since=designer.last_event_at,
            refs=refs,
        )
    return None


def explain_change(f: ChangeFacts, at: str) -> Why:
    """First matching explanation for a change."""
    if f.phase == "rejected":
        text_msg = (say("Rejected: {reason}", reason=clean_param(f.rejected_reason))
                    if f.rejected_reason else say("Rejected."))
        return make_why("change_rejected", "nobody", text_msg, say("Nothing."))
    if f.phase == "done" or (f.tasks and all(w["code"] in ("done", "merged_cleanup") for _, w in f.tasks)):
        return make_why("change_done", "nobody", say("All tasks merged."), say("Nothing."))
    post_approval = f.phase in ("approved", "in_development") and not f.revising
    # After approval only a permission prompt of its own is still the person's business.
    waiting = f.designer is not None and f.designer.liveness == "alive" and f.designer.state == "waiting"
    if d_why := _designer_why(
        None if post_approval and not waiting else f.designer,
        limit_name=f.designer_limit_name,
        limit_until=f.designer_limit_until,
        limit_resets_at=f.designer_limit_resets_at,
        limit_seen_at=f.designer_limit_seen_at,
        at=at,
    ):
        return d_why
    if f.revising:
        return make_why(
            "design_revising", "agent",
            say("The designer is revising the design."),
            say("Approve when it is done."),
            since=f.designer.last_event_at if f.designer else None,
        )
    if f.critique_running:
        return make_why(
            "critique_running", "agent",
            say("The design is being reviewed."),
            say("You can approve after it."),
        )
    if f.phase == "awaiting_approval" and _designer_busy(f.designer):
        assert f.designer is not None
        refs: list[WhyRef] = [{"type": "run", "id": f.designer.id}]
        if f.reapproval:
            return make_why(
                "design_revising", "agent",
                say("The designer is revising the design."),
                say("Approve when it is done."),
                since=f.designer.last_event_at,
                refs=refs,
            )
        return make_why(
            "designing", "agent",
            say("The design is being written."),
            say("Then you approve it."),
            since=f.designer.created_at,
            refs=refs,
        )
    if f.phase == "awaiting_approval" and f.reapproval:
        return make_why(
            "design_changed", "person",
            say("The approved design changed."),
            say("Read it and approve again."),
            command=f"swfactory design approve {f.id}",
        )
    if f.phase == "awaiting_approval":
        text_msg = (say("The design waits for your approval. {count} blocker(s) open.", count=f.blockers_count)
                    if f.blockers_count > 0 else say("The design waits for your approval."))
        return make_why(
            "awaiting_approval", "person",
            text_msg,
            say("Approve, request changes or reject."),
            command=f"swfactory design approve {f.id}",
        )
    if f.phase == "in_design" and f.designer is not None and f.designer.liveness == "alive":
        if f.designer.state == "idle" and not f.designer.subagent_running:
            return make_why(
                "designer_idle", "person",
                say("The designer waits for you."),
                say("Open its terminal."),
                since=f.designer.last_event_at,
                refs=[{"type": "run", "id": f.designer.id}],
            )
        return make_why(
            "designing", "agent",
            say("The design is being written."),
            say("Then you approve it."),
            since=f.designer.created_at,
            refs=[{"type": "run", "id": f.designer.id}],
        )
    if f.phase == "in_design":
        return make_why(
            "designer_closed", "person",
            say("Not finished and no designer is running."),
            say("Start a new designer."),
        )
    need = [(tid, w) for tid, w in f.tasks if w["who"] == "person" and w["code"] not in _PASSIVE]
    if need:
        return make_why(
            "tasks_need_you", "person",
            say("{count} task(s) need you.", count=len(need)),
            say("{task}: {next}", task=need[0][0],
                next={"text": need[0][1]["next"], "msg": need[0][1]["next_msg"]}),
            refs=[{"type": "task", "id": tid} for tid, _ in need],
        )
    moving = [(tid, w) for tid, w in f.tasks
              if w["code"] != "waiting_dependency"
              and (w["who"] in ("agent", "factory", "ci") or w["code"] == "usage_limit")]
    if moving:
        return make_why(
            "tasks_moving", moving[0][1]["who"],
            say("{count} task(s) in progress.", count=len(moving)),
            say("{task}: {next}", task=moving[0][0],
                next={"text": moving[0][1]["next"], "msg": moving[0][1]["next_msg"]}),
            refs=[{"type": "task", "id": tid} for tid, _ in moving],
        )
    if any(w["code"] == "ready_to_start" for _, w in f.tasks):
        return make_why(
            "tasks_waiting", "person",
            say("Approved; tasks ready to start."),
            say("Start them, or let the pilot start them."),
        )
    if f.tasks:
        return make_why(
            "tasks_waiting", "person",
            say("Approved; no task started."),
            say("Send tasks to To do."),
        )
    return make_why("unknown", "nobody", say("No reason recorded."), say("Run status."))


def explain_idea(f: IdeaFacts, at: str) -> Why:
    """First matching explanation for an idea."""
    if f.state == "open" and f.designer is None:
        return make_why(
            "idea_new", "person",
            say("Not designed yet."),
            say("Start its design."),
            command=f"swfactory idea design {f.id}",
        )
    if d_why := _designer_why(
        f.designer,
        limit_name=f.designer_limit_name,
        limit_until=f.designer_limit_until,
        limit_resets_at=f.designer_limit_resets_at,
        limit_seen_at=f.designer_limit_seen_at,
        at=at,
    ):
        return d_why
    if f.designer is not None and f.designer.liveness == "alive":
        if f.designer.state == "idle" and not f.designer.subagent_running:
            return make_why(
                "designer_idle", "person",
                say("The designer waits for you."),
                say("Open its terminal."),
                since=f.designer.last_event_at,
                refs=[{"type": "run", "id": f.designer.id}],
            )
        return make_why(
            "designing", "agent",
            say("The design is being written."),
            say("Then you approve it."),
            since=f.designer.created_at,
            refs=[{"type": "run", "id": f.designer.id}],
        )
    if f.state == "designing":
        return make_why(
            "designer_closed", "person",
            say("Not finished and no designer is running."),
            say("Start a new designer."),
        )
    return make_why("unknown", "nobody", say("No reason recorded."), say("Run status."))
