"""The person's local planning data for the board's Planning tab: loose ideas, change groups and
the to-do list of tasks to start. Kept in `<state_dir>/planning.json`, written only here.

Every write is atomic (temp file + replace), happens under an exclusive lock with the whole
read-modify-write inside it, and goes through `redact_secrets`. Unknown keys are kept on rewrite.

Raises FactoryError with these codes:
- planning_corrupted (EXIT_ERROR): `planning.json` is unreadable or not a JSON object.
- usage_error (EXIT_USAGE): an idea or group name that is empty or too long.
- idea_not_found (EXIT_PRECONDITION): no idea has that id.
- idea_designing (EXIT_PRECONDITION): the idea is already being designed.
- change_not_found (EXIT_PRECONDITION): no change folder has that id.
- task_not_found / task_not_approved / task_started (EXIT_PRECONDITION): a task that cannot be
  put on the to-do list.
- the codes of `replies.send`: from asking a designer for changes.
- agent_missing (EXIT_USAGE) and the `orca_*` codes: from launching the agent.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from swfactory.adapters.agents import commands as agents
from swfactory.app import activity, task_context
from swfactory.app.agents import replies, run_control, spawn
from swfactory.app.review import reviewers
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task_context import Context
from swfactory.core import clock
from swfactory.core.output import (
    EXIT_PRECONDITION,
    EXIT_USAGE,
    FactoryError,
)
from swfactory.domain import design_model
from swfactory.domain.records import (
    DesignerRecord,
    IdeaOrigin,
    IdeaRecord,
    PlanningDocument,
    QuickIdea,
)
from swfactory.store import designs, runs
from swfactory.store import planning as store_planning
from swfactory.store.planning import SCHEMA_VERSION as SCHEMA_VERSION
from swfactory.store.planning import read as read
from swfactory.store.planning import update as _update
from swfactory.store.state import now

IDEA_MAX = design_model.IDEA_MAX
IDEA_TITLE_MAX = design_model.IDEA_TITLE_MAX
GROUP_MAX = 60
APPROVAL_CLOSE_GRACE = 300  # seconds after approval/last activity before an idle designer closes


def _find(data: PlanningDocument, idea_id: str) -> IdeaRecord:
    wanted = "I-" + idea_id.strip().upper().removeprefix("I-")
    for idea in data["ideas"]:
        if idea.get("id") == wanted:
            return idea
    raise FactoryError("idea_not_found", f"there is no idea {wanted}", EXIT_PRECONDITION, next="swfactory idea list")


def _idea_text(text: str) -> str:
    """The text with tidy spaces; its line breaks and blank lines between paragraphs are kept."""
    lines = "\n".join(" ".join(line.split()) for line in text.splitlines())
    clean = re.sub(r"\n{3,}", "\n\n", lines).strip()
    if not clean or len(clean) > IDEA_MAX:
        raise FactoryError("usage_error", f"an idea needs 1-{IDEA_MAX} characters (got {len(clean)})", EXIT_USAGE)
    return clean


def _idea_title(title: str | None) -> str | None:
    clean = (title or "").strip()
    if not clean:
        return None
    if "\n" in clean or "\r" in clean or len(clean) > IDEA_TITLE_MAX:
        raise FactoryError("usage_error",
                           f"an idea title is one line of 1-{IDEA_TITLE_MAX} characters", EXIT_USAGE)
    return clean


def _refuse_repeated(title: str | None, text: str) -> None:
    if title and " ".join(title.split()).casefold() == " ".join(text.split()).casefold():
        raise FactoryError("usage_error", "title and text must differ: a short headline in the title and the "
                           "details in the text", EXIT_USAGE)


def add_idea(state_dir: Path, text: str, title: str | None = None, from_task: str | None = None,
             file: str | None = None, run_id: str | None = None) -> tuple[IdeaRecord, list[str]]:
    """Save a loose idea: a text of 1-1000 characters, an optional short one-line title and its origin
    (`{agent, task, file}`; the agent is that of the run `run_id`, when an agent saves it)."""
    clean = _idea_text(text)
    clean_title = _idea_title(title)
    _refuse_repeated(clean_title, clean)
    origin: IdeaOrigin = {}
    run = runs.read(state_dir, run_id) if run_id else None
    if run is not None:
        origin["agent"] = run["provider"]
    if from_task is not None and from_task.strip():
        origin["task"] = design_model.full_id(from_task)
    if file is not None and file.strip():
        clean_file = file.strip()
        if "\n" in clean_file or "\r" in clean_file:
            raise FactoryError("usage_error", "an origin file must be one line", EXIT_USAGE)
        origin["file"] = clean_file

    def change(data: PlanningDocument) -> IdeaRecord:
        idea: IdeaRecord = {"id": f"I-{data['next_idea']}", "title": clean_title, "text": clean,
                            "created_at": now(), "state": "open", "designing": None}
        if origin:
            idea["origin"] = origin
        data["next_idea"] += 1
        data["ideas"].append(idea)
        return idea

    return _update(state_dir, change), []


def edit_idea(state_dir: Path, idea_id: str, *,
              text: str | None = None, title: str | None = None) -> tuple[IdeaRecord, list[str]]:
    """Update an idea's title and/or text. Passing an empty title clears it."""
    if text is None and title is None:
        raise FactoryError("usage_error", "pass --title or --text to edit an idea", EXIT_USAGE)
    clean_text = _idea_text(text) if text is not None else None
    clean_title = _idea_title(title) if title is not None else None

    def change(data: PlanningDocument) -> IdeaRecord:
        idea = _find(data, idea_id)
        if clean_text is not None:
            idea["text"] = clean_text
        if title is not None:
            idea["title"] = clean_title
        _refuse_repeated(idea.get("title"), idea["text"])
        return idea

    return _update(state_dir, change), []


def drop_idea(state_dir: Path, idea_id: str) -> tuple[dict[str, Any], list[str]]:
    """Remove an idea (`3`, `i-3` or `I-3`)."""

    def change(data: PlanningDocument) -> dict[str, Any]:
        idea = _find(data, idea_id)
        data["ideas"].remove(idea)
        return {"dropped": idea["id"]}

    return _update(state_dir, change), []


def design_idea(idea_id: str, agent: str | None, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Start `/factory-design <idea>` with an agent in the main checkout. The provider
    and its lead model are chosen like a lead launch does. If the terminal cannot be opened the idea stays open."""

    where = task_context.opener(ctx)  # before the idea lock: probing Orca can take seconds

    def start(data: PlanningDocument) -> tuple[dict[str, Any], list[str]]:
        idea = _find(data, idea_id)
        if idea["state"] == "designing":
            holder = idea.get("designing")
            run_id = holder.get("run") if holder else None
            if runs.liveness_of(ctx.store.root, run_id if isinstance(run_id, str) else None) != "finished":
                raise FactoryError("idea_designing", f"{idea['id']} is already being designed",
                                   EXIT_PRECONDITION)
        elif idea["state"] != "open":
            raise FactoryError("idea_designing", f"{idea['id']} is already being designed",
                               EXIT_PRECONDITION)
        chosen, warnings = reviewers.launch_choices(agent, None, ctx, task=False)
        lead = chosen["agent"]
        assert lead is not None  # launch_choices refuses a missing lead
        cfg = task_context.task_config(ctx)
        mcp = cfg["agents"]["mcp"]
        warnings += agents.warnings(lead, mcp, ctx.main_checkout)
        prompt = spawn.launch_prompt(design_brief(idea), lead, "designer", cfg)
        spec = runs.RunSpec({"kind": "idea", "id": idea["id"]}, "designer", lead, prompt, str(ctx.main_checkout),
                            f"{idea['id']} · design", chosen["model"], chosen["effort"], mcp=mcp)
        launched = spawn.start(ctx.store.root, spec, where)
        idea["state"] = "designing"
        idea["designing"] = {"agent": lead, "model": chosen["model"], "run": launched["id"],
                             "started_at": now()}
        shown = {"idea": idea, "agent": lead, "model": chosen["model"], "run": launched["id"],
                 **spawn.receipt(launched),
                 "message": f"design started; {spawn.message(launched, conversation=True)}"}
        return shown, warnings

    # The launch happens inside the lock so two designs of one idea never both start.
    return _update(ctx.store.root, start)


def design_brief(idea: IdeaRecord) -> str:
    """The prompt that starts designing an idea; `/factory-design` reserves the change with
    `--idea <id>`, which retires the idea (see `retire_idea`)."""
    title = idea.get("title")
    summary = f"{title}\n\n{idea['text']}" if isinstance(title, str) and title.strip() else idea["text"]
    return f"/factory-design {summary} (board idea {idea['id']}: reserve the change with --idea {idea['id']})"


def require_idea(state_dir: Path, idea_id: str) -> None:
    """Raises `idea_not_found` unless there is such an idea."""
    _find(read(state_dir), idea_id)


def retire_idea_record(state_dir: Path, idea_id: str, change_id: str | None = None) -> QuickIdea:
    """Take `idea_id` off the ideas and return `{id, text}`. Raises `idea_not_found` if missing."""

    def apply(data: PlanningDocument) -> QuickIdea:
        idea = _find(data, idea_id)
        data["ideas"].remove(idea)
        if change_id is not None:
            designers = data.get("designers")
            designers = designers if isinstance(designers, dict) else {}
            entry: DesignerRecord = {**(idea.get("designing") or {}), "idea": idea["id"], "text": idea["text"]}
            if idea.get("title"):
                entry["title"] = idea["title"]
            designers[change_id] = entry
            data["designers"] = designers
        return {"id": str(idea["id"]), "text": str(idea["text"])}

    return _update(state_dir, apply)


def retire_idea(state_dir: Path, idea_id: str, change_id: str) -> list[str]:
    """The idea became a change: take it off the ideas and remember who designs the change. Never
    fails the reservation that calls it: a problem is a warning."""
    try:
        retire_idea_record(state_dir, idea_id, change_id)
    except FactoryError as exc:
        return [f"the board idea was not retired: {exc.message}"]
    return []


def _designer_run(root: Path, change_id: str) -> runs.Run | None:
    """The last designer run of the change or of the idea it came from, or None."""
    designers = read(root).get("designers")
    holder = designers.get(change_id) if isinstance(designers, dict) else None
    idea = holder.get("idea") if isinstance(holder, dict) else None
    entries = runs.for_subject(root, "change", change_id)
    if isinstance(idea, str) and idea:
        entries += runs.for_subject(root, "idea", idea)
    return max((r for r in entries if r["role"] == "designer"),
               key=lambda r: (r["created_at"], r["id"]), default=None)


def _close_designer(root: Path, run: runs.Run) -> bool:
    """Stop a designer and, if it stopped, close its terminal when the opener supports it."""
    stopped = run_control.stop(root, run["id"])
    if stopped:
        spawn.close(run)
    return stopped


def finish_approval(root: Path, change_id: str) -> list[str]:
    """After an approval: close the change's idle designer, unless the approval ran inside it
    (`close_approved_designers` closes that one later)."""
    change = design_model.full_id(change_id)
    try:
        run = _designer_run(root, change)
    except FactoryError:  # the approval is done: a corrupted planning file must not fail it
        return []
    if run is None or os.environ.get(runs.RUN_VARIABLE) == run["id"] or not runs.is_idle(run):
        return []
    if not _close_designer(root, run):
        return [f"{change} was approved but its designer ({run['id']}) could not be stopped: close its terminal"]
    return []


def close_approved_designers(ctx: Context, *, at: str | None = None) -> None:
    """Close the designers that stayed idle for `APPROVAL_CLOSE_GRACE` after their design's approval."""
    current_time = clock.parse_time(at) or datetime.now(UTC)
    designers = read(ctx.store.root).get("designers")
    run_index = runs.by_subject(ctx.store.root)
    for change_id, folder in designs.change_folders(ctx.changes_dir):
        try:
            meta = designs.read_change_meta(folder)
            approval = meta.approval
            if not approval or meta.rejected or not meta.is_current:
                continue
            holder = designers.get(change_id) if isinstance(designers, dict) else None
            idea_id = holder.get("idea") if isinstance(holder, dict) and isinstance(holder.get("idea"), str) else None
            run = activity.designer_run(run_index, idea_id=idea_id, change_id=change_id)
            if run is None or not runs.is_idle(run, current_time):
                continue
            approved_at = str(approval.get("approved_at") or "")
            # Started or asked something after the approval: it is working on that, not left over.
            if max(run["created_at"], str(run.get("last_reply_at") or "")) > approved_at:
                continue
            quiet_since = clock.parse_time(max(approved_at, str(run.get("last_event_at") or "")))
            if quiet_since and (current_time - quiet_since).total_seconds() >= APPROVAL_CLOSE_GRACE:
                _close_designer(ctx.store.root, run)
        except (FactoryError, OSError):
            continue


def _ask_designer(ctx: Context, change: str, run: runs.Run, text: str) -> dict[str, Any]:
    """Send `text` to the change's designer as a `changes` reply (as `agent reply --kind changes`), or start a new
    designer on the change when it left no session to resume. The text is never in an error or an answer."""
    root = ctx.store.root
    if not run.get("session_id"):
        brief = spawn.launch_prompt(
            f"/factory-design revise {change}: the person asks for changes before approving: {text}",
            run["provider"], "designer", task_context.task_config(ctx),
        )
        terminal = run.get("terminal")
        where = task_context.opener(ctx, terminal.get("opener") if terminal else None)
        spec = runs.RunSpec(run["subject"], "designer", run["provider"], brief, run["cwd"], run["title"],
                            run.get("model"), run.get("effort"), mcp=run.get("mcp", "all"))
        started = spawn.start(root, spec, where)
        excerpt = f"/factory-design revise {change}: " + runs.short(text, runs.REPLY_EXCERPT)

        def set_prompt(current: runs.Run) -> None:
            current["prompt"] = excerpt

        runs.update(root, started["id"], set_prompt)
        runs.add_reply(root, run["id"], "changes", "board", text, "new_run")
        sent = {"run": run["id"], "mode": "new_run", "new_run": started["id"], **spawn.receipt(started)}
    else:
        sent = replies.send(root, lambda: ctx, run["id"], text, "changes", "board", None)

    return {**sent, "change": change}


def request_redesign(change_id: str, task_id: str, text: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Ask the change's designer to revise (used by `task redesign`): its designer when one is known,
    otherwise a fresh designer run on the change in the main checkout."""
    change = design_model.full_id(change_id)
    problem = run_control.check_text(text)
    if problem:
        raise FactoryError("usage_error", problem, EXIT_USAGE)
    root = ctx.store.root
    if (run := _designer_run(root, change)) is not None:  # say who asks, so the designer follows approved-edits
        asked = f"{change} is approved; {task_id}'s lead asks for this change: {text}"
        if problem := run_control.check_text(asked):
            raise FactoryError("usage_error", problem, EXIT_USAGE)
        return _ask_designer(ctx, change, run, asked), []
    where = task_context.opener(ctx)
    chosen, warnings = reviewers.launch_choices(None, None, ctx, task=False)
    lead = chosen["agent"]
    assert lead is not None
    cfg = task_context.task_config(ctx)
    mcp = cfg["agents"]["mcp"]
    warnings += agents.warnings(lead, mcp, ctx.main_checkout)
    brief = spawn.launch_prompt(
        f"/factory-design revise {change}: requested by {task_id}: {text}",
        lead, "designer", cfg,
    )
    spec = runs.RunSpec({"kind": "change", "id": change}, "designer", lead, brief, str(ctx.main_checkout),
                        f"{change} · design", chosen["model"], chosen["effort"], mcp=mcp)
    started = spawn.start(root, spec, where)
    excerpt = f"/factory-design revise {change}: " + runs.short(text, runs.REPLY_EXCERPT)

    def set_prompt(current: runs.Run) -> None:
        current["prompt"] = excerpt

    runs.update(root, started["id"], set_prompt)
    return {"mode": "new_run", "new_run": started["id"], **spawn.receipt(started), "change": change}, warnings


def _group_name(name: str | None) -> str | None:
    clean = (name or "").strip()
    if not clean:
        return None
    if "\n" in clean or "\r" in clean or len(clean) > GROUP_MAX:
        raise FactoryError("usage_error", f"a group name is one line of 1-{GROUP_MAX} characters", EXIT_USAGE)
    return clean


def set_group(change_id: str, name: str | None, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Name the group a change belongs to on the board; no name clears it."""
    change = design_model.full_id(change_id)
    if not design_model.CHANGE_ID.match(change) or designs.change_folder(ctx.changes_dir, change) is None:
        raise FactoryError("change_not_found", f"there is no change {change_id}", EXIT_PRECONDITION)
    group = _group_name(name)

    def apply(data: PlanningDocument) -> None:
        if group is None:
            data["groups"].pop(change, None)
        else:
            data["groups"][change] = group

    _update(ctx.store.root, apply)
    return {"change": change, "group": group}, []


def set_todo(task_id: str, remove: bool, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Add a task to the to-do list (approved and not started) or take it off."""
    task_id = design_model.full_id(task_id)
    if not remove:
        task = task_catalog.catalog(ctx, sync=False).get(task_id)
        if task is None:
            raise FactoryError("task_not_found", f"no approved change has a task {task_id}", EXIT_PRECONDITION)
        if not task["approved"]:
            raise FactoryError("task_not_approved", f"the approval of {task['change']} is not valid",
                               EXIT_PRECONDITION)
        record = ctx.store.read_task(task_id)
        if record is not None:
            raise FactoryError("task_started", f"{task_id} is already {record['state']}", EXIT_PRECONDITION)

    def apply(data: PlanningDocument) -> bool:
        if remove:
            if task_id not in data["todo"]:
                return False
            data["todo"].remove(task_id)
        elif task_id not in data["todo"]:
            data["todo"].append(task_id)
        return True

    changed = _update(ctx.store.root, apply)
    warnings = [f"{task_id} was not on the to-do list"] if remove and not changed else []
    return {"task": task_id, "todo": not remove}, warnings


def prune_todo(state_dir: Path, keep: Callable[[str], bool]) -> None:
    """Drop the to-do ids for which `keep` is False (e.g. tasks that have since been started)."""
    if not store_planning.file_path(state_dir).exists():
        return

    def apply(data: PlanningDocument) -> None:
        data["todo"] = [t for t in data["todo"] if keep(str(t))]

    _update(state_dir, apply)
