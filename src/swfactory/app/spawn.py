"""Start an agent: create its run record and open a terminal that runs `swfactory agent run` (see
`supervisor/launcher.py`). Where the terminal opens is the `[terminal] open` setting (`resolve`): Orca
(`orca.OrcaTerminal`), an operating system terminal (`adapters/terminals.py`) or nowhere (`terminals.Manual`: the
person runs the command). Whatever opened it is stored in the run as `terminal = {"opener", "ref"}`,
and `focus` and a relaunch use that opener.

Raises what the opener raises. A failed opening leaves the run `finished` with end reason
`launch_failed`, except when Orca did not answer (an OrcaError without an Orca code): a terminal may
have opened and its launcher may still start the run, so the run is left `created` and, if nobody
starts it, `runs.liveness` calls it finished after a short grace.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from swfactory.adapters import hosts, terminals
from swfactory.adapters.agents import commands as agents
from swfactory.core.output import EXIT_ERROR, EXIT_PRECONDITION, EXIT_UNAVAILABLE, FactoryError
from swfactory.domain import language
from swfactory.domain.records import RunRole, RunSetup, RunSubject, RunTerminal
from swfactory.store import runs


def person_language_note(cfg: Mapping[str, Any]) -> str:
    """One shared sentence telling every launched agent how to write to the person."""
    name = language.display_name(str((cfg.get("language") or {}).get("person") or "en"))
    return (
        f"Write to the person in {name} and in plain functional words "
        "(explain what changes for the user or operator, without internal file, function, or test names)."
    )


def launch_prompt(prompt: str, provider: str, role: str, cfg: Mapping[str, Any], *extra: str | None) -> str:
    """Attach the person-language rule, any provider note for `role`, and non-empty `extra` notes."""
    parts = [prompt, person_language_note(cfg), agents.prompt_note(provider, role), *extra]
    return "\n".join(part for part in parts if part)


def launcher_argv(run_id: str) -> list[str]:
    """The command that supervises `run_id`: this `swfactory` (see `agents.swfactory_program`)."""
    return [*agents.swfactory_program(), "agent", "run", "--run", run_id]


def detect(preferred: str | None = None) -> terminals.Opener:
    """`terminals.detect`, behind a seam so the test suite can never open a real terminal."""
    return terminals.detect(preferred)


def named(name: str, min_version: str | None = None) -> terminals.Opener | None:
    """The opener called `name` if it can be used now (Orca running, the terminal installed), else None."""
    settings = {"orca": {"min_version": min_version}} if min_version is not None else None
    found_opener = hosts.opener(name, settings)
    if found_opener is not None and not hosts.is_os_opener(name):
        return found_opener if found_opener.available() else None
    try:
        found = detect(name)
    except FactoryError:
        return None
    return found if found.name == name else None


def resolve(setting: str, min_version: str | None = None, prefer: str | None = None) -> terminals.Opener:
    """The opener for `[terminal] open = setting`. `auto`: Orca when it is installed and running, else the
    operating system's terminal, else `manual`. `orca`: Orca or its error. A terminal's name: that terminal
    or `terminal_unavailable`. `prefer` (the opener of an earlier run) wins when it can still be used."""
    settings = {"orca": {"min_version": min_version}} if min_version is not None else None
    if prefer and (found := named(prefer, min_version)):
        return found
    if setting == "auto":
        for cls in hosts.AUTO_FIRST:
            candidate = cls(settings)
            if candidate.available():
                return candidate
        try:
            return detect()
        except FactoryError:  # no terminal, or no graphical session (SSH): the person opens it
            return terminals.Manual()
    registered = hosts.opener(setting, settings)
    if registered is not None and not hosts.is_os_opener(setting):
        registered.require()
        return registered
    found = detect(setting)  # no_graphical_session when there is no desktop
    if found.name != setting:
        raise FactoryError("terminal_unavailable", f"the terminal '{setting}' is not available here",
                           EXIT_UNAVAILABLE, next=terminals.open_choices_hint())
    return found


def command_for(run: runs.Run) -> str:
    """The line that runs the agent of `run` in any terminal (what a manual run shows), whatever folder that
    terminal is in."""
    return terminals.command_line([*launcher_argv(run["id"]), "--repo", str(run["cwd"])])


def message(run: runs.Run, conversation: bool = False) -> str:
    """Where the person finds the agent, named by the opener the run really used. With `conversation`,
    where they answer its questions (a design)."""
    terminal = run.get("terminal")
    opener_name = terminal.get("opener") if terminal else None
    if opener_name == "manual":
        return f"run this in any terminal{' to answer its questions' if conversation else ''}: {command_for(run)}"
    found = hosts.opener(str(opener_name or hosts.LEGACY_OPENER))
    if found is not None:
        return found.conversation_message() if conversation else found.opened_message()
    label = str(opener_name)
    return f"answer its questions in the {label} it opened in" if conversation else f"it opened in {label}"


def receipt(run: runs.Run) -> dict[str, Any]:
    """What a command tells about where its agent runs: `terminal` (the opener's reference), `opener`
    and, for a manual run, the `command` to run."""
    terminal = run.get("terminal")
    opener = terminal.get("opener") if terminal else None
    shown: dict[str, Any] = {"terminal": terminal.get("ref") if terminal else None, "opener": opener}
    if opener == "manual":
        shown["command"] = command_for(run)
    return shown


def focus(run: runs.Run | None, handle: str | None = None) -> tuple[bool, str]:
    """Bring the terminal of `run` to the front with the opener that opened it: whether it worked, and what to
    tell the person. `handle` is an Orca terminal from a record that predates runs."""
    terminal = run.get("terminal") if run else None
    opener_name = str((terminal.get("opener") if terminal else None) or hosts.LEGACY_OPENER)
    ref = (terminal.get("ref") if terminal else None) or handle
    registered = hosts.opener(opener_name)
    label = registered.label if registered is not None else opener_name
    if opener_name == "manual":
        again = f" (or run: {command_for(run)})" if run else ""
        return False, f"it was not opened by swfactory: go to the terminal you ran it in{again}"
    if ref:
        found = named(opener_name) if (registered is None or hosts.is_os_opener(opener_name)) else registered
        if found is not None and found.focus(str(ref)):
            return True, f"brought to the front in {label}"
    return False, f"{label} cannot bring that window to the front: switch to it yourself"


def close(run: runs.Run | None, handle: str | None = None) -> bool:
    """Close the terminal of `run` if its opener supports it. Terminals opened outside Orca are left to
    the person: a terminal window may hold other tabs. Never raises: returns whether it was closed."""
    terminal = run.get("terminal") if run else None
    opener_name = str((terminal.get("opener") if terminal else None) or hosts.LEGACY_OPENER)
    ref = (terminal.get("ref") if terminal else None) or handle
    if not ref:
        return False
    found = hosts.opener(opener_name)
    return found.close(str(ref)) if found is not None else False


def start(root: Path, subject: RunSubject, role: RunRole, provider: str, prompt: str, cwd: str, title: str,
          model: str | None, effort: str | None, opener: terminals.Opener, review_id: str | None = None,
          attempt: int | None = None, resume_session: str | None = None,
          setup: RunSetup | None = None, mcp: str | list[str] = "all") -> runs.Run:
    """Create the run and open its terminal in the folder `cwd` with `opener` (nothing for a manual one);
    with `setup` the launcher runs that hook before the agent. The run, with the opener and the terminal's
    reference stored in it."""
    try:
        run = runs.create(root, subject, role, provider, prompt, cwd, title, model, effort, review_id, attempt,
                          resume_session, setup, mcp=mcp)
    except OSError as exc:
        raise FactoryError("launch_failed", f"the run could not be recorded: {exc}", EXIT_ERROR) from exc
    run_id = run["id"]
    try:
        try:
            runs.put_prompt(root, run_id, prompt)
            handle = opener.open(title, Path(cwd), launcher_argv(run_id), run_id)
        except OSError as exc:
            raise FactoryError("launch_failed", f"the agent could not be started: {exc}", EXIT_ERROR) from exc
    except FactoryError as exc:
        message = exc.message
        if not exc.unconfirmed:
            runs.drop_prompt(root, run_id)

            def failed(current: runs.Run) -> None:
                if current["status"] == "created":  # a launcher that already started it owns the record
                    current["status"] = "finished"
                    current["ended_at"] = runs.now()
                    current["end_reason"] = "launch_failed"
                    current["error"] = runs.short(message, 300)

            runs.update(root, run_id, failed)
        raise

    def set_terminal(current: runs.Run) -> None:
        current["terminal"] = {"opener": opener.name, "ref": handle}

    return runs.update(root, run_id, set_terminal)


def reopen(root: Path, run_id: str, opener: terminals.Opener) -> runs.Run:
    """Open a terminal again for a run nobody has started (`created`): a manual run, or a window that was
    closed or never appeared. The run, with the new terminal stored in it."""
    run = runs.read(root, run_id)
    if run is None:
        raise FactoryError("run_not_found", f"no run '{run_id}'", EXIT_PRECONDITION)
    if run["status"] != "created":
        raise FactoryError("run_started", f"{run_id} is {run['status']}: only a run nobody has started can be "
                           "opened again", EXIT_PRECONDITION, next=f"swfactory agent status {run_id}")
    before_terminal: RunTerminal | None = None
    before_opened_at: str | None = None

    def claim(current: runs.Run) -> None:
        nonlocal before_terminal, before_opened_at
        if current["status"] != "created" or current.get("wrapper"):  # a launcher got there first
            raise FactoryError("run_started", f"{run_id} is {current['status']}: only a run nobody has started "
                               "can be opened again", EXIT_PRECONDITION, next=f"swfactory agent status {run_id}")
        before_terminal = current.get("terminal")
        before_opened_at = current.get("opened_at")
        current["terminal"] = {"opener": opener.name, "ref": None}
        current["opened_at"] = runs.now()

    runs.update(root, run_id, claim)  # holds the record for us: a launcher that starts meanwhile only claims it
    try:
        handle = opener.open(run["title"], Path(run["cwd"]), launcher_argv(run_id), run_id)
    except FactoryError:
        def restore(current: runs.Run) -> None:
            current["terminal"] = before_terminal
            current["opened_at"] = before_opened_at

        runs.update(root, run_id, restore)
        raise

    def keep(current: runs.Run) -> None:
        terminal = current.get("terminal")
        if terminal and terminal.get("opener") == opener.name:
            current["terminal"] = {"opener": opener.name, "ref": handle}

    return runs.update(root, run_id, keep)


def find(root: Path, subject: RunSubject, role: RunRole, attempt: int | None = None,
         review_id: str | None = None) -> runs.Run | None:
    """The newest run of that subject, role and attempt (or review): one whose opening was not
    confirmed, to which the caller never got a receipt."""
    matching = [r for r in runs.list_runs(root, subject)
                if r["role"] == role and (attempt is None or r.get("attempt") == attempt)
                and (review_id is None or r.get("review_id") == review_id)]
    return matching[-1] if matching else None
