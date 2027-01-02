"""The person's text to the agent of a run (a lead or a designer that asks or is idle), from the CLI.

A run whose launcher is alive gets it through `run_control.reply` (the agent stops and resumes the
same session in the same terminal). A run that is not alive but left a session is resumed in a new run, in the
terminal opener of the old one (a manual opener returns the command to run). The text is never kept: the run
holds a short masked excerpt (`runs.note_reply`), and no message names it.

Raises FactoryError with the codes of `run_control.reply`, plus run_not_found and session_unknown.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from swfactory.app import task_context
from swfactory.app.agents import run_control, spawn
from swfactory.core import system
from swfactory.core.output import EXIT_PRECONDITION, EXIT_UNAVAILABLE, EXIT_USAGE, FactoryError
from swfactory.domain.records import RunReplyBy, RunReplyKind
from swfactory.store import runs

if TYPE_CHECKING:
    from swfactory.app.task_context import Context


def resume_in_new_run(ctx: Context, run: runs.Run, prompt: str) -> runs.Run:
    """A new run that goes on with the session of `run` (not alive) and `prompt`, in the opener of the old
    one. The new run's record."""
    if not run.get("session_id"):
        why = "never started" if run["status"] == "created" else "ended without telling its session"
        raise FactoryError("session_unknown", f"{run['id']} {why}, so it cannot be resumed", EXIT_PRECONDITION)
    terminal = run.get("terminal")
    where = task_context.opener(ctx, terminal.get("opener") if terminal else None)
    spec = runs.RunSpec(run["subject"], run["role"], run["provider"], prompt, run["cwd"], run["title"],
                        run.get("model"), run.get("effort"), review_id=run.get("review_id"),
                        attempt=run.get("attempt"), resume_session=run["session_id"], mcp=run.get("mcp", "all"))
    return spawn.start(ctx.store.root, spec, where)


def _subject_lock(root: Path, run: runs.Run) -> Any:
    subject = run["subject"]
    slug = re.sub(r"[^A-Za-z0-9._-]", "-", f"{subject.get('kind', '')}-{subject.get('id', '')}")
    return system.exclusive_lock(root / "locks" / f".team-reply-{slug}.mutex")


def send(root: Path, context: Callable[[], Context], run_id: str, text: str, kind: str = "answer",
         by: str = "cli", expect: str | None = None,
         verify: Callable[[runs.Run], None] | None = None) -> dict[str, Any]:
    """Give `text` to the agent of the run `run_id`. `{"run", "mode": "restarted" | "new_run", "new_run"?,
    "terminal"?, "command"?}`: `restarted` in the run's own terminal, `new_run` in another that resumed the
    session (`command` when it is manual and waits for the person to run it). `root` is the state folder;
    `context` makes the task context, only if a new run is needed."""
    problem = run_control.check_text(text)
    if problem or kind not in run_control.REPLY_KINDS:
        raise FactoryError("usage_error", problem or f"kind must be one of {', '.join(run_control.REPLY_KINDS)}",
                           EXIT_USAGE)
    run = runs.read(root, run_id)
    if run is None:
        raise FactoryError("run_not_found", f"no run '{run_id}'", EXIT_PRECONDITION,
                           next="swfactory agent status <run>")
    guarded = run_control.is_board_stamp(expect) or verify is not None
    lock = _subject_lock(root, run) if guarded else contextlib.nullcontext()
    with lock:
        if guarded:
            run = runs.read(root, run_id)
            if run is None:
                raise FactoryError("run_not_found", f"no run '{run_id}'", EXIT_PRECONDITION,
                                   next="swfactory agent status <run>")
            if verify is not None:
                verify(run)
        if runs.liveness(run) == "alive":
            try:
                run_control.reply(root, run_id, text, kind, by, expect)
                return {"run": run_id, "mode": "restarted"}
            except FactoryError as exc:
                if exc.unconfirmed:
                    raise FactoryError("could_not_confirm",
                                       f"{run_id}: could not confirm whether the reply was delivered",
                                       EXIT_UNAVAILABLE) from exc
                if exc.code != "run_unreachable" or not run.get("session_id"):
                    raise
                reloaded = runs.read(root, run_id)
                if reloaded is None:
                    raise FactoryError("run_not_found", f"no run '{run_id}'", EXIT_PRECONDITION) from exc
                if runs.liveness(reloaded) != "finished":
                    raise
                run = reloaded
                if verify is not None:
                    verify(run)
        refusal = run_control.reply_refusal(run, expect, alive=False)
        if refusal is None and not run.get("session_id"):
            refusal = "session_unknown"
        if refusal:
            raise run_control.reply_error(run_id, refusal)
        try:
            started = resume_in_new_run(context(), run, run_control.frame_reply(kind, run_id, text))
        except FactoryError as exc:
            if exc.unconfirmed:
                raise FactoryError("could_not_confirm",
                                   f"{run_id}: could not confirm whether the replacement run started",
                                   EXIT_UNAVAILABLE) from exc
            raise
    # The new record keeps a masked excerpt of what was said, as the old one does: not the text.
    excerpt = run_control.frame_reply(kind, run_id, runs.short(text, runs.REPLY_EXCERPT))

    def set_prompt(current: runs.Run) -> None:
        current["prompt"] = excerpt

    runs.update(root, started["id"], set_prompt)
    reply_kind = cast(RunReplyKind, kind)
    reply_by = cast(RunReplyBy, by)
    runs.add_reply(root, run_id, reply_kind, reply_by, text, "new_run")
    shown = runs.read(root, started["id"]) or started
    return {"run": run_id, "mode": "new_run", "new_run": started["id"], **spawn.receipt(shown)}
