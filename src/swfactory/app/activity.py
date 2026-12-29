"""What runs in each task workspace: the agents swfactory started (from their run records, which
swfactory's own hooks keep up to date) and the subagents of Claude and Codex. Read-only and best
effort: a source that cannot be read is skipped, never raised. The agents' session folders are
internal formats of those tools, so every field is read defensively. Nothing here asks Orca."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from swfactory.adapters import agents as agent_providers
from swfactory.adapters.agents.base import clean_text as _text
from swfactory.adapters.names import NAMES
from swfactory.app import workspaces
from swfactory.app.agents import run_control
from swfactory.core.languages import Said, say
from swfactory.domain.why_base import Voice, attention_sentence
from swfactory.store import runs as run_records
from swfactory.store.state import State

# Live, and waiting for the person: the states hooks report (NEEDS_PERSON) and the two that `run_state` derives,
# which no hook can report: no terminal was opened, and the workspace setup failed.
NEEDS_YOU = ("unstarted", *run_records.NEEDS_PERSON, "setup_failed")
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


def lead_run(record: State | None, runs_of_task: Sequence[run_records.Run]) -> run_records.Run | None:
    """The lead run for a task: the current attempt's recorded run if present, else the newest `lead` run."""
    run_id = record["attempts"][-1].get("run") if record and record.get("attempts") else None
    if run_id:
        found = next((r for r in runs_of_task if r["id"] == run_id), None)
        if found is not None:
            return found
    leads = [r for r in runs_of_task if r["role"] == "lead"]
    return leads[-1] if leads else None


def task_runs(task_id: str, record: State, state_root: Path,
              index: dict[tuple[str, str], list[run_records.Run]] | None = None) -> list[run_records.Run]:
    """The runs worth showing for a task: its last lead and the reviewers of the current attempt (or still
    alive), the lead first. `index` is `runs.by_subject`, read once for many tasks."""
    mine = (run_records.for_subject(state_root, "task", task_id) if index is None
            else index.get(("task", task_id), []))
    attempt = record["attempts"][-1]["id"] if record.get("attempts") else None
    lead = lead_run(record, mine)
    leads = [lead] if lead is not None else []
    reviewers = [r for r in mine if r["role"] == "reviewer"
                 and (r.get("attempt") == attempt or run_records.liveness(r) == "alive")]
    return leads + reviewers[-REVIEW_RUNS:]


def run_detail(run: run_records.Run, state: str | None = None) -> str | None:
    """The primary detail text for a run in its current state."""
    current = run_state(run) if state is None else state
    if current == "waiting":
        detail = run.get("notification")
    elif current == "asking":
        detail = run.get("question") or run.get("last_message")
    elif current in ("limited", "error", "setup_failed"):
        detail = ((run.get("last_message") or run.get("error")) if run.get("error_kind") == "account"
                  else (run.get("error") or run.get("last_message")))
    else:
        detail = run.get("last_message")
    return str(detail) if detail is not None else None


def _agent(run: run_records.Run) -> dict[str, Any]:
    state = run_state(run)
    live = state not in ENDED_LIKE
    detail = run_detail(run, state)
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


def waiting_review_state(role: str, state: str) -> str:
    """A lead that ended its turn while its review runs waits for the review: it neither finished nor asks."""
    return "waiting_review" if role == "lead" and state in ("idle", "asking") else state


def wait_for_review(found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A lead that ended its turn while its review runs waits for the review: it neither finished nor asks."""
    for agent in found:
        if agent["kind"] == "agent":
            agent["state"] = waiting_review_state(agent["role"], agent["state"])
    return found


def designer_run(index: Mapping[tuple[str, str], list[run_records.Run]], idea_id: str | None = None,
                 change_id: str | None = None) -> run_records.Run | None:
    """The latest designer run for a change (preferred when both exist), or for the idea it came from."""
    for kind, subject_id in (("change", change_id), ("idea", idea_id)):
        if subject_id:
            mine = [r for r in index.get((kind, str(subject_id)), []) if r["role"] == "designer"]
            if mine:
                return mine[-1]
    return None


def designer(index: Mapping[tuple[str, str], list[run_records.Run]], idea_id: str | None,
             change_id: str | None = None) -> dict[str, Any] | None:
    """The agent that designs a change (its last designer run), or of the idea it came from, or None."""
    run = designer_run(index, idea_id=idea_id, change_id=change_id)
    return _agent(run) if run is not None else None


def analyst(index: dict[tuple[str, str], list[run_records.Run]]) -> dict[str, Any] | None:
    """The latest analyst run for the repository, or None."""
    mine = [r for r in index.get(("improve", "repo"), []) if r["role"] == "analyst"]
    return _agent(mine[-1]) if mine else None


def needing(found: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The first live agent that waits for the person (a permission, a question), hit a usage limit or
    failed; its `state` and `detail` say which."""
    return next((r for r in found if r["kind"] == "agent" and r["state"] in NEEDS_YOU), None)


def needs_say(agent: dict[str, Any]) -> Said:
    """Return `{"text": ..., "msg": ...}` for an analyst that needs the person, by its state."""
    state = agent["state"]
    detail = agent.get("detail")
    if state == "error" and agent.get("error_kind") == "account":
        name = NAMES.get(str(agent.get("provider")), "The analyst")
        if detail:
            return say("{name} cannot use your account: {detail}. Fix the account, or continue with another agent",
                       name=name, detail=detail)
        return say("{name} cannot use your account: account error. Fix the account, or continue with another agent",
                   name=name)
    if state == "limited":
        return say("The analyst stopped at a usage limit")

    def failed(error: str) -> Said:
        return (say("The analyst failed: {detail}", detail=error) if error
                else say("The analyst failed: unknown error"))

    voice = Voice(
        asks=lambda question: (say("The analyst asks you: {detail}", detail=question) if question
                               else say("The analyst asks you: open its terminal and answer it")),
        waits=lambda: say("The analyst is waiting for you in its terminal: open it and answer"),
        unstarted=lambda: say(
            "The analyst waits for you to start it: run `swfactory agent open {run}` to see its command",
            run=agent["run"]),
        failed=failed,
    )
    return attention_sentence(voice, state, detail or "") or failed(detail or "")


# --- Everything that runs in one workspace --------------------------------------------------------


def runs(task_id: str, record: State, home: Path, state_root: Path,
         roots: dict[str, list[Path]] | None = None,
         index: dict[tuple[str, str], list[run_records.Run]] | None = None,
         scan_subagents: bool = True) -> list[dict[str, Any]]:
    """The task's agents (from their run records), then its subagents: the ones their hooks reported and
    the ones providers keep in their own session folders."""
    selected = task_runs(task_id, record, state_root, index)
    found = [_agent(run) for run in selected]
    workspace = workspace_path(record) if scan_subagents else None
    return found + _subagents(selected, workspace, home, roots)


def _subagents(selected: list[run_records.Run], workspace: Path | None, home: Path,
               roots: dict[str, list[Path]] | None) -> list[dict[str, Any]]:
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
        for found in provider.subagents(home, workspace, roots=(roots or {}).get(provider.name)):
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
