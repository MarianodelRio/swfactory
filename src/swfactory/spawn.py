"""Start an agent: create its run record and open a terminal that runs `swfactory agent run` (see
`launcher.py`). Orca is the only terminal for now (`orca.open_terminal`).

Raises what `orca.open_terminal` raises. A failed opening leaves the run `finished` with end reason
`launch_failed`, except when Orca did not answer (an OrcaError without an Orca code): a terminal may
have opened and its launcher may still start the run, so the run is left `created` and, if nobody
starts it, `runs.liveness` calls it finished after a short grace.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Any

from swfactory import orca, runs
from swfactory.output import EXIT_ERROR, FactoryError


def launcher_argv(run_id: str) -> list[str]:
    """The command that supervises `run_id`: the `swfactory` that is running now, else the one on PATH,
    else this Python's module."""
    name = Path(sys.argv[0]) if sys.argv and sys.argv[0] else None
    if name is not None and name.stem.lower() == "swfactory" and name.is_file():
        program = [str(name.resolve())]
    elif name is not None and name.stem == "__main__":  # `python -m swfactory`: PATH may hold another copy
        program = [sys.executable, "-m", "swfactory"]
    elif found := shutil.which("swfactory"):
        program = [found]
    else:
        program = [sys.executable, "-m", "swfactory"]
    return [*program, "agent", "run", "--run", run_id]


def start(root: Path, subject: dict[str, str], role: str, provider: str, prompt: str, cwd: str, title: str,
          model: str | None, effort: str | None, where: str, review_id: str | None = None,
          attempt: int | None = None, resume_session: str | None = None,
          setup: dict[str, Any] | None = None) -> runs.Run:
    """Create the run and open its terminal in the Orca worktree `where` (`path:<folder>`); with `setup`
    the launcher runs that hook before the agent. The run, with the terminal's reference stored in it."""
    try:
        run = runs.create(root, subject, role, provider, prompt, cwd, title, model, effort, review_id, attempt,
                          resume_session, setup)
    except OSError as exc:
        raise FactoryError("launch_failed", f"the run could not be recorded: {exc}", EXIT_ERROR) from exc
    run_id = run["id"]
    try:
        try:
            runs.put_prompt(root, run_id, prompt)
            handle = orca.open_terminal(where, title, launcher_argv(run_id))
        except OSError as exc:
            raise FactoryError("launch_failed", f"the agent could not be started: {exc}", EXIT_ERROR) from exc
    except FactoryError as exc:
        message = exc.message
        unknown = isinstance(exc, orca.OrcaError) and exc.orca_code is None
        if not unknown:
            runs.drop_prompt(root, run_id)

            def failed(current: runs.Run) -> None:
                if current["status"] == "created":  # a launcher that already started it owns the record
                    current.update(status="finished", ended_at=runs.now(), end_reason="launch_failed",
                                   error=runs.short(message, 300))

            runs.update(root, run_id, failed)
        raise
    return runs.update(root, run_id, lambda current: current.update(terminal={"opener": "orca", "ref": handle}))


def find(root: Path, subject: dict[str, str], role: str, attempt: int | None = None,
         review_id: str | None = None) -> runs.Run | None:
    """The newest run of that subject, role and attempt (or review): one whose opening was not
    confirmed, to which the caller never got a receipt."""
    matching = [r for r in runs.list_runs(root, subject)
                if r["role"] == role and (attempt is None or r.get("attempt") == attempt)
                and (review_id is None or r.get("review_id") == review_id)]
    return matching[-1] if matching else None
