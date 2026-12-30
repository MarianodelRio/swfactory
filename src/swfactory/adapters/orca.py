"""The only module that runs `orca`. Always with `--json` and argument lists.

Raises FactoryError (all EXIT_UNAVAILABLE) with these codes:
- orca_unavailable: `orca` is not installed or not on PATH.
- orca_failed: Orca answered with an error or with something that is not JSON (OrcaError, with
  Orca's own code in `orca_code`).
- orca_outdated: the Orca version is below `[orca] min_version`.
- orca_not_running: the Orca runtime cannot be reached.
- orca_not_local: a remote Orca was selected.
- orca_missing_command: a command or flag the Factory uses is not in `orca agent-context`.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TypeGuard

from swfactory.adapters import terminals, workspace_host
from swfactory.core import system
from swfactory.core.clock import iso
from swfactory.core.output import EXIT_UNAVAILABLE, FactoryError, redact_secrets

TIMEOUT = 120
ACCOUNTS_TIMEOUT = 10.0
WINDOWS_CLI = r"%LOCALAPPDATA%\Programs\orca\resources\bin"

# Commands and flags the CLI uses; `check` verifies them against `orca agent-context`.
REQUIRED: dict[str, tuple[str, ...]] = {
    "status": (),
    "agent-context": (),
    "repo show": ("repo",),
    "repo add": ("path",),
    "repo set": ("repo", "external-worktree-visibility"),
    "worktree set": ("worktree", "display-name", "comment", "workspace-status", "unread", "read"),
    "terminal create": ("worktree", "command", "title", "focus"),
}
REMOTE_VARIABLES = ("ORCA_PAIRING_CODE", "ORCA_ENVIRONMENT")


class OrcaTimeout(FactoryError):
    """A probe did not answer in time (only the non-raising `snapshot` bounds its probes)."""

    def __init__(self, message: str) -> None:
        super().__init__("orca_timeout", message, EXIT_UNAVAILABLE)


class OrcaError(FactoryError):
    def __init__(
        self, message: str, orca_code: str | None = None, error: dict[str, Any] | None = None
    ) -> None:
        super().__init__("orca_failed", message, EXIT_UNAVAILABLE)
        self.orca_code = orca_code
        self.error = error or {}
        self.unconfirmed = orca_code is None


def unavailable(code: str, message: str) -> FactoryError:
    return FactoryError(code, message, EXIT_UNAVAILABLE)


def _is_screen_reader(program: Path) -> bool:
    """Whether `program` is GNOME's screen reader, also called `orca` (Ubuntu installs it in /usr/bin): a Python
    script with its authors' header. Running it, with any argument, makes the computer talk."""
    try:
        with program.open("rb") as file:
            head = file.read(8192)
    except OSError:
        return False
    return head.startswith(b"#!") and b"python" in head.split(b"\n", 1)[0] and (
        b"The Orca Team" in head or b"atspi" in head.lower())


def _command() -> list[str] | None:
    """How to run Orca's CLI: `SWFACTORY_ORCA`, or the first `orca` on PATH that is not the screen reader;
    None when there is none."""
    command = system.tool_command("orca", "SWFACTORY_ORCA")
    if command != ["orca"]:
        return command if shutil.which(command[0]) else None
    for folder in os.get_exec_path():
        found = shutil.which("orca", path=folder) if folder else None
        if found and not _is_screen_reader(Path(found)):
            return [found]
    return None


def _exec(args: list[str], cwd: Path | None, timeout: float | None = None) -> subprocess.CompletedProcess[str]:
    """Run orca. `timeout=None` is the default bound (`TIMEOUT`, a plain OrcaError on expiry); an
    explicit `timeout` is a caller's own bound and raises OrcaTimeout."""
    command = _command()
    try:
        if command is None:
            raise FileNotFoundError("orca")
        system.check_batch_arguments(command, args)
        return subprocess.run([*command, *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=TIMEOUT if timeout is None else timeout)
    except FileNotFoundError as exc:
        message = "Orca is not installed or `orca` is not on PATH (or set SWFACTORY_ORCA"
        # Orca's Windows installer does not add its CLI to PATH.
        message += f"; it is usually in {WINDOWS_CLI})" if system.WINDOWS else ")"
        raise unavailable("orca_unavailable", message) from exc
    except OSError as exc:  # e.g. the arguments are too long for the system
        raise OrcaError(f"orca {' '.join(args[:2])} could not be started: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        if timeout is not None:
            raise OrcaTimeout(f"orca {' '.join(args)} did not answer in {timeout:g}s") from exc
        raise OrcaError(f"orca {' '.join(args)} did not answer in {TIMEOUT}s") from exc


def run(args: list[str], cwd: Path | None = None, timeout: float | None = None) -> Any:
    """Run `orca <args> --json` against the local Orca and return its `result` (or the whole
    answer if it has none)."""
    require_local()
    done = _exec([*args, "--json"], cwd, timeout)
    command = " ".join(args[:2])
    try:
        answer = json.loads(done.stdout)
    except json.JSONDecodeError as exc:
        detail = (done.stderr or done.stdout).strip()[:300]
        raise OrcaError(f"orca {command} did not answer JSON: {detail}") from exc
    if not isinstance(answer, dict):
        raise OrcaError(f"orca {command} answered an unexpected value")
    if answer.get("ok") is False or done.returncode != 0:
        error = answer.get("error") or {}
        code = error.get("code")
        detail = error.get("message") or code or done.stderr.strip()
        raise OrcaError(f"orca {command} failed: {detail}", code, error)
    return answer.get("result", answer)


def agent_models(agent: str, timeout: float = 15.0) -> dict[str, Any]:
    """`orca agent models`: the models Orca finds for an agent (`claude`, `codex`, `antigravity`)."""
    answer = run(["agent", "models", "--agent", agent], timeout=timeout)
    return answer if isinstance(answer, dict) else {}


def run_plain(args: list[str], cwd: Path | None = None) -> str:
    """Run an `orca` command that must not get `--json` (e.g. `skills install`)."""
    require_local()
    done = _exec(args, cwd)
    if done.returncode != 0:
        raise OrcaError(f"orca {' '.join(args[:2])} failed: {(done.stderr or done.stdout).strip()[:300]}")
    return done.stdout.strip()


def version(timeout: float | None = None) -> str:
    done = _exec(["--version"], None, timeout)
    if done.returncode != 0:
        raise OrcaError(f"orca --version failed: {done.stderr.strip()}")
    return done.stdout.strip()


def _version_tuple(text: str) -> tuple[int, ...]:
    parts = [int(part) for part in re.findall(r"\d+", text)[:3]]
    return tuple(parts + [0] * (3 - len(parts)))


def check(min_version: str, timeout: float | None = None) -> dict[str, Any]:
    """Orca is installed, recent enough, running, local and has every command the CLI uses. With
    `timeout`, each probe is bounded by it (OrcaTimeout); without, by the default bound."""
    require_local()

    installed = version(timeout)
    if _version_tuple(installed) < _version_tuple(min_version):
        raise unavailable("orca_outdated", f"Orca {installed} is older than the required {min_version}")

    try:
        status = run(["status"], timeout=timeout)
    except OrcaError as exc:
        raise unavailable("orca_not_running", f"Orca is not running: {exc.message}. Open Orca.") from exc
    try:
        reachable = status["runtime"]["reachable"]
        local = status["target"]["kind"] == "local"
        context = run(["agent-context"], timeout=timeout)["commands"]
        commands = {c["command"]: set(c.get("flags", [])) for c in context}
    except (KeyError, TypeError, AttributeError) as exc:
        raise OrcaError(f"Orca answered in an unexpected format ({exc!r})") from exc
    if not reachable:
        raise unavailable("orca_not_running", "the Orca runtime is not reachable. Open Orca.")
    if not local:
        raise unavailable("orca_not_local", "Orca reports a host that is not local")

    if missing := missing_commands(commands):
        first = missing[0].removeprefix("orca ")
        if " --" not in first:
            raise unavailable("orca_missing_command", f"this Orca has no `orca {first}` command")
        cmd = first.split(" --", 1)[0]
        flags_text = ", ".join(f"--{m.removeprefix(f'orca {cmd} --')}"
                               for m in missing if m.startswith(f"orca {cmd} --"))
        raise unavailable("orca_missing_command", f"`orca {cmd}` lacks {flags_text}")
    return {"version": installed, "local": True}


def installed() -> bool:
    """Whether an `orca` program can be found (on PATH, or `SWFACTORY_ORCA`), other than GNOME's
    screen reader of the same name. Runs nothing."""
    try:
        return _command() is not None
    except FactoryError:
        return False


READY_SECONDS = 5.0  # each probe of `ready`
READY_CACHE_SECONDS = 30.0  # how long an answer of `ready` is kept (a command lives far shorter)
_ready: dict[str, tuple[float, bool]] = {}  # by minimum version: (when, answer)


def reset_ready() -> None:
    """Forget the cached answer of `ready` (tests, and a person who has just started Orca)."""
    _ready.clear()


def ready(min_version: str | None = None) -> bool:
    """Whether Orca is installed and running and can be used (what `check` verifies), found with short
    probes and kept for a few seconds so one command asks once. Never raises: it is how swfactory
    decides to use Orca at all, and which of its extras to try."""
    key = min_version or "0"
    now = time.monotonic()
    # An answer for the same minimum is reused; a passing one for a real minimum also answers "any version".
    for known in (key, *(k for k in _ready if key == "0" and _ready[k][1])):
        at, ok = _ready.get(known, (None, False))
        if at is not None and now - at < READY_CACHE_SECONDS:
            return bool(ok)
    try:
        check(key, READY_SECONDS)
        found = True
    except (FactoryError, OSError):
        found = False
    _ready[key] = (now, found)
    return found


def missing_commands(commands: dict[str, set[str]]) -> list[str]:
    """Every command or flag in `REQUIRED` that `commands` (from `agent-context`) lacks."""
    missing = []
    for command, flags in REQUIRED.items():
        if command not in commands:
            missing.append(f"orca {command}")
        else:
            missing += [f"orca {command} --{f}" for f in flags if f not in commands[command]]
    return missing


def _probe_version(facts: dict[str, Any], problems: list[str], min_version: str, timeout: float) -> bool:
    try:
        installed = version(timeout)
    except OrcaTimeout:
        facts.update(installed=True, version="timeout")
        problems.append("Orca did not answer in time")
        return False
    except OrcaError:
        facts["installed"] = True
        problems.append("Orca answered with an error")
        return False
    except FactoryError:
        facts["installed"] = False
        problems.append("Orca is not installed")
        return False
    shown = system.parse_version(installed) or "unknown"
    facts.update(installed=True, version=shown, meets_min=_version_tuple(installed) >= _version_tuple(min_version))
    if not facts["meets_min"]:
        problems.append("Orca is older than the required version")
    return True


def _probe_status(facts: dict[str, Any], problems: list[str], timeout: float) -> None:
    try:
        status = run(["status"], timeout=timeout)
        facts["running"] = True
        facts["reachable"] = bool(status["runtime"]["reachable"])
        facts["local"] = status["target"]["kind"] == "local"
    except OrcaTimeout:
        facts["running"] = "timeout"
        problems.append("Orca did not answer in time")
    except OrcaError:
        facts["running"] = False
        problems.append("Orca is installed but not running")
    except (KeyError, TypeError, AttributeError):
        problems.append("Orca answered `status` in an unexpected format")
    if not facts["reachable"] and facts["running"] is True:
        problems.append("the Orca runtime is not reachable")
    if facts["local"] is False:
        problems.append("Orca is remote")


def _probe_context(facts: dict[str, Any], problems: list[str], timeout: float) -> None:
    if not (facts["reachable"] and facts["local"]):
        return
    try:
        context = run(["agent-context"], timeout=timeout)["commands"]
        facts["missing_commands"] = missing_commands({c["command"]: set(c.get("flags", [])) for c in context})
    except OrcaTimeout:
        facts["missing_commands"] = "timeout"
    except (FactoryError, KeyError, TypeError, AttributeError):
        problems.append("Orca's `agent-context` could not be read")
    if facts["missing_commands"] and facts["missing_commands"] != "timeout":
        problems.append("this Orca lacks commands the Factory needs")


def snapshot(min_version: str, probe_timeout: float = 3.0, status_timeout: float = 5.0,
             overall: float = 10.0) -> dict[str, Any]:
    """What `check` looks at, without raising: the same probes (version, status, agent-context),
    each bounded, answered as facts. A value is None when it could not be learned and "timeout"
    when a probe did not answer in time. `problems` has one sentence per failed condition."""
    deadline = time.monotonic() + overall

    def budget(limit: float) -> float:
        return max(0.1, min(limit, deadline - time.monotonic()))

    facts: dict[str, Any] = {"installed": None, "version": None, "min_version": min_version, "meets_min": None,
                             "running": None, "reachable": None, "local": None, "missing_commands": None}
    # Problems are fixed sentences: never Orca's own text (stderr, exception messages, paths).
    problems: list[str] = []
    try:
        require_local()
    except FactoryError:
        facts["local"] = False
        return {**facts, "problems": ["Orca is remote"]}
    facts["local"] = True
    if _probe_version(facts, problems, min_version, budget(probe_timeout)):
        _probe_status(facts, problems, budget(status_timeout))
        _probe_context(facts, problems, budget(status_timeout))
    return {**facts, "problems": problems}


def require_local() -> None:
    """Refuse a remote Orca selected through the environment."""
    for variable in REMOTE_VARIABLES:
        if os.environ.get(variable):
            raise unavailable("orca_not_local", f"{variable} is set: the Factory only works with local Orca")


def show_external_worktrees(main_checkout: Path) -> None:
    """Make Orca list the worktrees Git creates for the repo: register the repo (once) and turn on its
    `--external-worktree-visibility`."""
    selector = f"path:{main_checkout}"
    try:
        shown = run(["repo", "show", "--repo", selector])
        if isinstance(shown, dict) and (shown.get("repo") or shown).get("externalWorktreeVisibility") == "show":
            return
    except OrcaError as exc:
        if exc.orca_code != "repo_not_found":
            raise
        run(["repo", "add", "--path", str(main_checkout)])
    run(["repo", "set", "--repo", selector, "--external-worktree-visibility", "show"])


DISCOVERY_SECONDS = 3.0  # Orca may need a moment to notice a worktree Git has just created


def _set_worktree(path: Path, args: list[str], discover: bool = False) -> Any:
    """`orca worktree set` on the worktree at `path`; with `discover`, a worktree Orca does not know yet
    is tried again for a few seconds."""
    deadline = time.monotonic() + DISCOVERY_SECONDS
    while True:
        try:
            return run(["worktree", "set", "--worktree", f"path:{path}", *args])
        except OrcaError as exc:
            if not discover or exc.orca_code != "selector_not_found" or time.monotonic() >= deadline:
                raise
            time.sleep(0.3)


def link_pull_request(path: Path, number: int) -> list[str]:
    """Show the pull request on the workspace's card; a failure is only a warning."""
    if not ready():
        return []
    try:
        _set_worktree(path, ["--pr", str(number)])
    except FactoryError as exc:
        return [f"the Orca card was not linked to PR #{number}: {exc.message}"]
    return []


def focus_terminal(handle: str) -> None:
    """Bring a terminal to the front in Orca. Not in REQUIRED: an older Orca without the command
    makes this raise orca_failed, which the caller may ignore."""
    run(["terminal", "switch", "--terminal", handle])


def close_terminal(handle: str) -> None:
    """Close a terminal in Orca. Not in REQUIRED: an older Orca without the command makes this
    raise orca_failed, which the caller may ignore."""
    run(["terminal", "close", "--terminal", handle])


def command_line(argv: list[str], windows: bool | None = None) -> str:
    """`argv` as one command for the shell Orca types it into: POSIX `exec 'prog' 'arg' ...` (the shell
    is replaced by the program), Windows PowerShell `& 'prog' 'arg' ...` (quotes doubled)."""
    if system.WINDOWS if windows is None else windows:
        return system.powershell(argv)
    return "exec " + shlex.join(argv)


def open_terminal(selector: str, title: str, argv: list[str]) -> str:
    """Open a terminal tab in the worktree `selector` (`id:<workspace id>` or `path:<folder>`) that runs
    `argv`, and bring it to the front. Returns its handle."""
    result = run(["terminal", "create", "--worktree", selector, "--command", command_line(argv),
                  "--title", title, "--focus"])
    try:
        return str(result["terminal"]["handle"])
    except (KeyError, TypeError) as exc:
        raise OrcaError("orca terminal create answered without a terminal handle") from exc


class OrcaTerminal(terminals.TerminalOpener):
    """Orca as an opener (`terminals.TerminalOpener`): a tab in the Orca workspace at the folder. Its reference is
    the terminal handle; `available` is `ready`."""

    name = "orca"
    label = "Orca"

    def __init__(self, settings: Mapping[str, Any] | None = None) -> None:
        if isinstance(settings, Mapping):
            raw_orca = settings.get("orca")
            orca_cfg: Mapping[str, Any] = raw_orca if isinstance(raw_orca, Mapping) else settings
            raw = orca_cfg.get("min_version")
            self.min_version: str | None = str(raw) if raw is not None else None
            super().__init__(settings)
        else:
            self.min_version = None
            super().__init__(None)

    def available(self) -> bool:
        return ready(self.min_version)

    def require(self) -> None:
        check(self.min_version or "0")

    def open(self, title: str, cwd: Path, argv: list[str], key: str) -> str | None:
        return open_terminal(f"path:{cwd}", title, argv)

    def focus(self, ref: str) -> bool:
        focus_terminal(ref)
        return True

    def close(self, ref: str) -> bool:
        try:
            close_terminal(ref)
        except FactoryError:
            return False
        return True

    def opened_message(self) -> str:
        return "open it from the Orca sidebar"

    def conversation_message(self) -> str:
        return "answer its questions in its Orca terminal"


def accounts() -> dict[str, Any]:
    """Orca's Claude, Codex and Antigravity accounts and the active one's usage, per provider:
    `{"accounts": [{id, home, active}], "session": {used_percent, resets_at}|None, "weekly": ...}`
    (Antigravity has no `accounts` block in Orca, so its `accounts` list is empty).
    Optional: {} when Orca is not installed, has no `account list` or cannot answer. Not in REQUIRED."""
    if not installed():
        return {}
    try:
        result = run(["account", "list"], timeout=ACCOUNTS_TIMEOUT)
        usage = result.get("rateLimits") or {}
        found = {}
        for provider in ("claude", "codex", "antigravity"):
            block = result.get(provider) or {}
            active = block.get("activeAccountId")
            listed = [{"id": str(a["id"]), "home": a.get("home"), "active": a["id"] == active}
                      for a in block.get("accounts") or []]
            windows = usage.get(provider) or {}
            # After a passing error Orca keeps the last figures: only a provider it cannot read is left out.
            known = windows.get("status") != "unavailable"
            entry: dict[str, Any] = {
                "accounts": listed,
                **{name: _window(windows.get(name)) if known else None for name in ("session", "weekly")},
            }
            plan = windows.get("planType") if known else None
            if isinstance(plan, str) and plan.strip():
                entry["plan"] = plan.strip()
            found[provider] = entry
        return found
    except (FactoryError, KeyError, TypeError, AttributeError):
        return {}


def _is_number(value: Any) -> TypeGuard[int | float]:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _window(window: Any) -> dict[str, Any] | None:
    if not isinstance(window, dict) or not _is_number(window.get("usedPercent")):
        return None
    resets = window.get("resetsAt")
    when = iso(resets / 1000) if _is_number(resets) and resets > 0 else None
    return {"used_percent": window["usedPercent"], "resets_at": when}


# Task state -> (card status, fixed comment or None to use the detail, unread notice).
# "No notice" leaves Orca's unread flag as it is.
CARDS: dict[str, tuple[str, str | None, bool]] = {
    "in_progress": ("in-progress", None, False),  # detail: next action
    "in_review": ("in-review", None, False),  # detail: pending reviews
    "to_merge": ("in-review", None, False),  # detail: task_cards.done_comment()
    "done": ("completed", None, False),  # detail: task_cards.done_comment()
    "blocked": ("in-progress", None, True),  # detail: reason for the block
    "interrupted": ("in-progress", "Interrupted: use /factory-status", True),
}


def update_card(path: Path, task_id: str, title: str, state: str, detail: str | None,
                discover: bool = False) -> list[str]:
    """Update the card of the workspace at `path` for the task's state. Never raises: a failure only gives
    a warning, and if Orca refuses some value the comment alone is updated. `discover`: the workspace
    was just created, Orca may not know it yet."""
    if not ready():
        return []  # without Orca there is no card to update
    status, fixed, unread = CARDS[state]
    comment = redact_secrets(fixed or detail or "")
    shown = task_id.removeprefix("CHG-") if "." in task_id else task_id  # `12.1`; ids before 2.0 in full
    full = ["--display-name", f"{shown} · {title}", "--workspace-status", status,
            "--comment", comment, *(["--unread"] if unread else [])]
    try:
        result = _set_worktree(path, full, discover)
        return [str(w.get("message", w)) for w in result.get("warnings", [])]
    except OrcaError as exc:
        first = exc.message
    except FactoryError as exc:
        return [f"the Orca card was not updated: {exc.message}"]
    try:
        _set_worktree(path, ["--comment", comment])
        return [f"the Orca card only got its comment ({first})"]
    except FactoryError as exc:
        return [f"the Orca card was not updated: {exc.message}"]


class OrcaHost(workspace_host.WorkspaceHost):
    """Orca as a workspace host: registers the repo and updates worktree cards, PR links, and tabs."""

    name = "orca"

    def usable(self, min_version: str | None = None) -> bool:
        return ready(min_version)

    def register_repo(self, main: Path) -> list[str]:
        try:
            show_external_worktrees(main)
        except FactoryError as exc:
            return [f"Orca was not set to show the workspaces ({exc.message}); turn on external worktree "
                    "visibility for this repo in Orca"]
        return []

    def update_card(self, path: Path, task_id: str, title: str, state: str, detail: str | None,
                    discover: bool = False) -> list[str]:
        return update_card(path, task_id, title, state, detail, discover=discover)

    def link_pull_request(self, path: Path, number: int) -> list[str]:
        return link_pull_request(path, number)

    def open_url(self, url: str, main: Path) -> bool:
        try:
            run(["tab", "create", "--url", url, "--worktree", f"path:{main}"])
        except FactoryError as exc:
            raise FactoryError(exc.code, f"could not open an Orca tab ({exc.message})", exc.exit_code) from exc
        return True

    def accounts(self) -> dict[str, Any]:
        return accounts()
