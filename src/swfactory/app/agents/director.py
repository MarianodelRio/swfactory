"""Start the read-only Director agent in the main checkout (one live run at a time)."""

from __future__ import annotations

from importlib import resources
from pathlib import Path
from typing import Any

from swfactory.app import task_context
from swfactory.app.agents import run_control, spawn
from swfactory.app.review import reviewers
from swfactory.app.task_context import Context
from swfactory.core import system
from swfactory.core.output import EXIT_USAGE, FactoryError
from swfactory.domain import records
from swfactory.store import runs

SUBJECT: records.RunSubject = {"kind": "director", "id": "repo"}
ROLE: records.RunRole = "director"
TITLE = "Director"


def _role_prompt() -> str:
    text = resources.files("swfactory").joinpath("templates/roles/director.md").read_text(encoding="utf-8")
    return text.partition("\n")[2].strip()


def _existing_alive(root: Path) -> runs.Run | None:
    for run in reversed(runs.for_subject(root, SUBJECT["kind"], SUBJECT["id"])):
        if run.get("role") == ROLE and runs.liveness_of(root, run["id"]) != "finished":
            return run
    return None


def _receipt(run: runs.Run, *, existing: bool) -> dict[str, Any]:
    verb = "already running" if existing else "started"
    return {
        "run": run["id"],
        "agent": run["provider"],
        "model": run.get("model"),
        "existing": existing,
        **spawn.receipt(run),
        "message": f"director {verb}; {spawn.message(run, conversation=True)}",
    }


def start(ctx: Context, *, agent: str | None = None, question: str | None = None) -> tuple[dict[str, Any], list[str]]:
    """Start the read-only Director in the main checkout, or return the existing live Director run."""
    if question is not None:
        if problem := run_control.check_text(question):
            raise FactoryError("usage_error", problem, EXIT_USAGE)
    if existing := _existing_alive(ctx.store.root):
        return _receipt(existing, existing=True), []

    cfg = task_context.task_config(ctx)
    override = str((cfg.get("agents") or {}).get("director") or "").strip() or None
    chosen, warnings = reviewers.launch_choices(agent or override, None, ctx, task=False)
    provider = chosen["agent"]
    assert provider is not None

    where = task_context.opener(ctx)
    ctx.store.root.mkdir(parents=True, exist_ok=True)
    with system.exclusive_lock(ctx.store.root / ".director.mutex"):
        if existing := _existing_alive(ctx.store.root):
            return _receipt(existing, existing=True), []
        body = _role_prompt()
        if question is not None:
            body = f"{body}\n\nQuestion from the person:\n{question.strip()}"
        prompt = spawn.launch_prompt(body, provider, ROLE, cfg)
        spec = runs.RunSpec(
            SUBJECT.copy(),
            ROLE,
            provider,
            prompt,
            str(ctx.main_checkout),
            TITLE,
            chosen["model"],
            chosen["effort"],
            mcp="none",
        )
        launched = spawn.start(ctx.store.root, spec, where)
        return _receipt(launched, existing=False), warnings
