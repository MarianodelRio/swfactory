"""What runs in each task workspace: the agents swfactory started (from their run records, which
swfactory's own hooks keep up to date) and the subagents of Claude and Codex. Read-only and best
effort: a source that cannot be read is skipped, never raised. The agents' session folders are
internal formats of those tools, so every field is read defensively. Nothing here asks Orca."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from swfactory.adapters import agents as agent_providers
from swfactory.adapters.agents.base import clean_text as _text
from swfactory.adapters.names import NAMES
from swfactory.app import run_control, workspaces
from swfactory.store import runs as run_records
from swfactory.store.state import State

NEEDS_YOU = ("unstarted", "waiting", "asking", "limited", "error", "setup_failed")  # live, and waiting for the person
# by the run's end reason; else "ended"
ENDED_STATES = {"stopped": "stopped", "launch_failed": "launch_failed", "setup_failed": "setup_failed"}
ENDED_LIKE = ("ended", *ENDED_STATES.values())  # a run in one of these states is not live
REVIEW_RUNS = 4  # review runs of past attempts are not listed; the current ones and live ones are


# --- The task and its agents (swfactory's run records) ------------------------------------------


def liveness(record: State, root: Path) -> str:
    """Whether the lead agent of the task's last attempt runs, from its run record (never from the
    terminal); "unknown" for a record from before runs."""
    return run_records.liveness_of(root, record["attempts"][-1].get("run") if record["attempts"] else None)


def workspace_path(record: State) -> Path | None:
    """The folder of the task's workspace (a record from before 4.0 has an Orca id), or None for none."""
    try:
        ws = record.get("workspace")
        return workspaces.path_of(ws) if ws else None
    except KeyError:
        return None


def workspace_missing(record: State) -> bool:
    """True when the task's workspace folder is gone: a plain look at the disk, no Orca."""
    path = workspace_path(record)
    return path is not None and not workspaces.exists(path)


def run_state(run: run_records.Run) -> str:
    """What the run's agent is doing: the state its hooks last reported while it lives, else how it ended."""
    if run["status"] == "finished" or run_records.liveness(run) == "finished":
        return ENDED_STATES.get(str(run.get("end_reason")), "ended")
    terminal = run.get("terminal")
    if run["status"] == "created" and (terminal.get("opener") if terminal else None) == "manual":
        return "unstarted"  # no terminal was opened: the person has its command
    return str(run.get("agent_state") or "starting")


def task_runs(task_id: str, record: State, state_root: Path,
              index: dict[tuple[str, str], list[run_records.Run]] | None = None) -> list[run_records.Run]:
    """The runs worth showing for a task: its last lead and the reviewers of the current attempt (or still
    alive), the lead first. `index` is `runs.by_subject`, read once for many tasks."""
    mine = (run_records.for_subject(state_root, "task", task_id) if index is None
            else index.get(("task", task_id), []))
    attempt = record["attempts"][-1]["id"] if record.get("attempts") else None
    leads = [r for r in mine if r["role"] == "lead"][-1:]
    reviewers = [r for r in mine if r["role"] == "reviewer"
                 and (r.get("attempt") == attempt or run_records.liveness(r) == "alive")]
    return leads + reviewers[-REVIEW_RUNS:]


def _agent(run: run_records.Run) -> dict[str, Any]:
    state = run_state(run)
    live = state not in ENDED_LIKE
    if state == "waiting":
        detail = run.get("notification")
    elif state == "asking":
        detail = run.get("question") or run.get("last_message")
    elif state in ("limited", "error", "setup_failed"):
        detail = ((run.get("last_message") or run.get("error")) if run.get("error_kind") == "account"
                  else (run.get("error") or run.get("last_message")))
    else:
        detail = run.get("last_message")
    can_reply = _can_reply(run)
    return {"kind": "agent", "run": run["id"], "role": run["role"], "provider": run["provider"],
            "model": run.get("model"), "label": _text(run.get("title")), "state": state, "status": run["status"],
            "task": (run.get("subject") or {}).get("id"),
            "since": run.get("started_at") or run["created_at"], "last_activity": run.get("last_event_at"),
            "detail": _text(detail), "error_kind": run.get("error_kind"), "terminal": run.get("terminal"),
            "active": live, "subagent_running": live and run_records.has_open_subagent(run),
            "can_reply": can_reply, "event_at": run.get("last_event_at") if can_reply else None}


def _can_reply(run: run_records.Run) -> bool:
    """Whether a change request can go to this run's designer now (`planning.request_changes`): a designer that
    asks or has ended its turn, or that ended with a known session. Only then is `event_at` given (the `expect`
    of the request), so a busy agent's every event does not change what the page downloads."""
    if not run.get("session_id"):
        return False
    return run_control.reply_refusal(run, None, alive=run_records.liveness(run) == "alive") is None


def task_needing(task_id: str, record: State, state_root: Path,
                 index: dict[tuple[str, str], list[run_records.Run]] | None = None,
                 reviewing: bool = False) -> dict[str, Any] | None:
    """`needing` for the task's runs, without the subagents (cheap enough for `swfactory status`)."""
    found = [_agent(run) for run in task_runs(task_id, record, state_root, index)]
    return needing(wait_for_review(found) if reviewing else found)


def wait_for_review(found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A lead that ended its turn while its review runs waits for the review: it neither finished nor asks."""
    for agent in found:
        if agent["kind"] == "agent" and agent["role"] == "lead" and agent["state"] in ("idle", "asking"):
            agent["state"] = "waiting_review"
    return found


def designer(index: dict[tuple[str, str], list[run_records.Run]], idea_id: str | None,
             change_id: str | None = None) -> dict[str, Any] | None:
    """The agent that designs an idea (its last designer run), or of the change itself, or None."""
    if idea_id:
        mine = [r for r in index.get(("idea", str(idea_id)), []) if r["role"] == "designer"]
        if mine:
            return _agent(mine[-1])
    if change_id:
        mine = [r for r in index.get(("change", str(change_id)), []) if r["role"] == "designer"]
        if mine:
            return _agent(mine[-1])
    return None


def analyst(index: dict[tuple[str, str], list[run_records.Run]]) -> dict[str, Any] | None:
    """The latest analyst run for the repository, or None."""
    mine = [r for r in index.get(("improve", "repo"), []) if r["role"] == "analyst"]
    return _agent(mine[-1]) if mine else None


def needing(found: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The first live agent that waits for the person (a permission, a question), hit a usage limit or
    failed; its `state` and `detail` say which."""
    return next((r for r in found if r["kind"] == "agent" and r["state"] in NEEDS_YOU), None)


def needs_words(agent: dict[str, Any], who: str = "An agent") -> str:
    """What the person is told about an agent that needs them, by its state."""
    return str(needs_say(agent, who)["text"])


def needs_say(agent: dict[str, Any], who: str = "An agent") -> dict[str, Any]:
    """Return `{"text": ..., "msg": ...}` for an agent that needs the person, by its state."""
    from swfactory.core.languages import say

    state = agent["state"]
    detail = agent.get("detail")
    if state == "setup_failed":
        return say(
            "The setup hook failed, so its agent never started: fix the cause and run swfactory task setup {task}",
            task=agent.get("task"),
        )
    if state == "error" and agent.get("error_kind") == "account":
        name = NAMES.get(str(agent.get("provider")), who)
        if detail:
            return say(
                "{name} cannot use your account: {detail}. Fix the account, or continue with another agent",
                name=name,
                detail=detail,
            )
        return say(
            "{name} cannot use your account: account error. Fix the account, or continue with another agent",
            name=name,
        )
    if who == "The designer":
        if state == "unstarted":
            return say(
                "The designer waits for you to start it: run `swfactory agent open {run}` to see its command",
                run=agent["run"],
            )
        if state == "waiting":
            return say("The designer is waiting for you in its terminal: open it and answer")
        if state == "asking":
            return (say("The designer asks you: {detail}", detail=detail) if detail
                    else say("The designer asks you: open its terminal and answer it"))
        if state == "limited":
            return say("The designer stopped at a usage limit")
        return (say("The designer failed: {detail}", detail=detail) if detail
                else say("The designer failed: unknown error"))
    if who == "The analyst":
        if state == "unstarted":
            return say(
                "The analyst waits for you to start it: run `swfactory agent open {run}` to see its command",
                run=agent["run"],
            )
        if state == "waiting":
            return say("The analyst is waiting for you in its terminal: open it and answer")
        if state == "asking":
            return (say("The analyst asks you: {detail}", detail=detail) if detail
                    else say("The analyst asks you: open its terminal and answer it"))
        if state == "limited":
            return say("The analyst stopped at a usage limit")
        return (say("The analyst failed: {detail}", detail=detail) if detail
                else say("The analyst failed: unknown error"))
    if state == "unstarted":
        return say(
            "An agent waits for you to start it: run `swfactory agent open {run}` to see its command",
            run=agent["run"],
        )
    if state == "waiting":
        return say("An agent is waiting for you in its terminal: open it and answer")
    if state == "asking":
        return (say("An agent asks you: {detail}", detail=detail) if detail
                else say("An agent asks you: open its terminal and answer it"))
    if state == "limited":
        return say("An agent stopped at a usage limit")
    return (say("An agent failed: {detail}", detail=detail) if detail
            else say("An agent failed: unknown error"))


# --- Everything that runs in one workspace --------------------------------------------------------


def runs(task_id: str, record: State, home: Path, state_root: Path, roots: list[Path] | None = None,
         index: dict[tuple[str, str], list[run_records.Run]] | None = None,
         scan_subagents: bool = True) -> list[dict[str, Any]]:
    """The task's agents (from their run records), then its subagents: the ones their hooks reported and
    the ones providers keep in their own session folders."""
    selected = task_runs(task_id, record, state_root, index)
    found = [_agent(run) for run in selected]
    workspace = workspace_path(record) if scan_subagents else None
    return found + _subagents(selected, workspace, home, roots)


def _subagents(selected: list[run_records.Run], workspace: Path | None, home: Path,
               roots: list[Path] | None) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for run in selected:
        for sub in run.get("subagents") or []:
            if not isinstance(sub, dict) or not sub.get("id"):
                continue
            ended = bool(sub.get("ended")) or run_state(run) in ENDED_LIKE
            merged[str(sub["id"]).removeprefix("agent-")] = {
                "kind": "subagent", "provider": run["provider"], "type": sub.get("type"), "label": None,
                "state": "done" if ended else "running", "started": sub.get("started"),
                "last_activity": sub.get("ended") or sub.get("started"), "detail": _text(sub.get("last"))}
    if workspace is None:
        return sorted(merged.values(), key=lambda s: s["started"] or "")
    for provider in agent_providers.PROVIDERS:
        for found in provider.subagents(home, workspace, roots=roots):
            sid = found["id"]
            if sid not in merged:
                merged[sid] = {
                    "kind": "subagent", "provider": provider.name, "type": found.get("type"),
                    "label": found.get("label"), "state": "running" if found["running"] else "done",
                    "started": found.get("started"), "last_activity": found.get("last_activity"), "detail": None,
                }
            elif found.get("finished") is not None:
                item = merged[sid]
                item["label"] = found.get("label") or item["label"]
                item["started"] = item["started"] or found.get("started")
                item["last_activity"] = item["last_activity"] or found.get("last_activity")
                if found["finished"]:
                    item["state"] = "done"
    return sorted(merged.values(), key=lambda s: s["started"] or "")
