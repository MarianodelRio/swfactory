"""Agent run records in `<state>/runs/<run_id>.json`: the only module that writes them.

A run is one supervised agent session (a lead, a reviewer or a designer). The record is what the
launcher (`supervisor/launcher.py`), the hook sink (`swfactory agent-event`) and the rest of swfactory share:
who runs where, the wrapper and child processes, how it ended, what the agent is doing now. It
holds the control token of the launcher, so the file is private to the user (mode 0600, where the
OS has modes). One lock per run makes the writers take turns; every string goes through
`redact_secrets`.

Raises FactoryError with these codes:
- run_not_found (EXIT_PRECONDITION): no record has that id.
- invalid_run_id (EXIT_USAGE): the id is not a plain file name.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import os
import re
import sys
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeGuard, cast

from swfactory.core import clock, system
from swfactory.core.clock import now as now
from swfactory.core.output import EXIT_PRECONDITION, EXIT_USAGE, FactoryError, redact_secrets
from swfactory.domain.records import (
    RunAgentState,
    RunRecord,
    RunReply,
    RunReplyBy,
    RunReplyKind,
    RunReplyOutcome,
    RunRole,
    RunSetup,
    RunSubagent,
    RunSubject,
)

Run = RunRecord

SCHEMA_VERSION = 1
ROLES = ("lead", "reviewer", "designer", "analyst")
CREATED_GRACE_SECONDS = 120  # a run nobody started after this long is a failed launch
MANUAL_GRACE_SECONDS = 24 * 3600  # a manual run waits for the person to run its command
MESSAGE_LIMIT = 300
SUBAGENT_LIMIT = 20  # subagents kept in a run: the newest
SUBAGENT_ABANDONED_SECONDS = 45 * 60  # an unfinished subagent older than this no longer counts
REPLY_LIMIT = 20  # replies from the person kept in a run: the newest
REPLY_EXCERPT = 120  # characters of a reply kept (masked): never the whole text
RATE_LIMIT_ERRORS = ("rate_limit",)
ACCOUNT_ERRORS = ("oauth_org_not_allowed", "authentication_failed", "billing_error",
                  "account_on_hold", "cloud_credential_error")
RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
MCP_SUFFIX = ".mcp.json"
STATE_VARIABLE = "SWFACTORY_STATE"
RUN_VARIABLE = "SWFACTORY_RUN"

_run_cache_lock = threading.Lock()
_run_cache: dict[str, dict[str, tuple[int, int, Run]]] = {}


def root_from_env() -> Path | None:
    """The state folder the launcher passed to an agent (and its hooks), or None outside one."""
    value = os.environ.get(STATE_VARIABLE, "").strip()
    return Path(value) if value else None


def event_rev(run: Run) -> int:
    """Internal event revision (absent on older records means zero)."""
    return int(run.get("event_rev") or 0)


def short(text: object, limit: int = MESSAGE_LIMIT) -> str:
    """`text` masked and cut to `limit` characters (a message shown on the board)."""
    text = redact_secrets(str(text))
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _dir(root: Path) -> Path:
    return root / "runs"


def _path(root: Path, run_id: str) -> Path:
    if not RUN_ID.fullmatch(run_id):
        raise FactoryError("invalid_run_id", f"'{run_id}' is not a run id", EXIT_USAGE)
    return _dir(root) / f"{run_id}.json"


def _mask(value: Any) -> Any:
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, dict):
        return {key: _mask(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_mask(item) for item in value]
    return value


def _masked(run: Run) -> Run:
    """Return a masked copy of `run`, keeping its random control token intact."""
    control = run.get("control")
    token = control.get("token") if control else None
    masked = cast(Run, _mask(run))
    masked_control = masked.get("control")
    if token is not None and masked_control is not None:
        masked_control["token"] = token
    return masked


def _write(root: Path, run: Run) -> None:
    """Mask and write atomically. The control token is ours (random hex), not content: left as is."""
    system.write_atomic(_path(root, run["id"]), json.dumps(_masked(run), indent=2, ensure_ascii=False) + "\n")
    with _run_cache_lock:
        if cached := _run_cache.get(str(root)):
            cached.pop(run["id"], None)


def _lock(root: Path, run_id: str) -> Any:
    _path(root, run_id)  # validates the id
    return system.exclusive_lock(_dir(root) / f".{run_id}.mutex")


@dataclass(frozen=True)
class RunSpec:
    """What a new run is made of: who runs what, where, with which choices."""

    subject: RunSubject
    role: RunRole
    provider: str
    prompt: str
    cwd: str
    title: str
    model: str | None = None
    effort: str | None = None
    review_id: str | None = None
    attempt: int | None = None
    resume_session: str | None = None  # the launcher resumes this session at its first start
    setup: RunSetup | None = None
    mcp: str | list[str] = "all"


def create(root: Path, subject: RunSubject, role: RunRole, provider: str, prompt: str, cwd: str, title: str,
           model: str | None = None, effort: str | None = None, review_id: str | None = None,
           attempt: int | None = None, resume_session: str | None = None,
           setup: RunSetup | None = None, mcp: str | list[str] = "all") -> Run:
    """`create_run` with the fields of its `RunSpec` as arguments."""
    return create_run(root, RunSpec(subject, role, provider, prompt, cwd, title, model, effort, review_id, attempt,
                                    resume_session, setup, mcp))


def create_run(root: Path, spec: RunSpec) -> Run:
    """A new run in state `created`, with the next free id `<subject>-<role>-<n>`. With
    `resume_session` its launcher resumes that session at its first start instead of opening a new one.
    With `setup` (`{"command", "env", "exit_code": None, "at": None}`) its launcher runs that hook in `cwd`
    first, records how it ended there, and only starts the agent if it succeeded."""
    stem = re.sub(r"[^A-Za-z0-9._-]", "-", f"{spec.subject['id']}-{spec.role}")
    from swfactory import __version__  # looked up on first use: it costs about 50 ms

    with system.exclusive_lock(_dir(root) / ".create.mutex"):
        sweep_prompts(root)
        taken = {int(m.group(1)) for p in _dir(root).glob(f"{stem}-*.json")
                 if (m := re.fullmatch(rf"{re.escape(stem)}-(\d+)\.json", p.name))}
        run_id = f"{stem}-{max(taken, default=0) + 1}"
        prompt_digest = "sha256:" + hashlib.sha256(spec.prompt.encode("utf-8")).hexdigest()[:16]
        run: Run = {
            "schema_version": SCHEMA_VERSION, "id": run_id, "subject": cast(RunSubject, dict(spec.subject)),
            "role": spec.role, "review_id": spec.review_id, "attempt": spec.attempt, "provider": spec.provider,
            "model": spec.model, "effort": spec.effort, "mcp": spec.mcp, "prompt": spec.prompt,
            "prompt_digest": prompt_digest, "swfactory_version": __version__, "cwd": spec.cwd,
            "title": spec.title, "created_at": now(), "status": "created",
            "wrapper": None, "child": None, "restarts": 0, "started_at": None, "ended_at": None,
            "exit_code": None, "signal": None, "end_reason": None, "control": None, "session_id": None,
            "transcript_path": None, "agent_state": None, "last_event": None, "last_event_at": None,
            "last_message": None, "question": None, "notification": None, "error": None, "terminal": None,
            "resume_session": spec.resume_session, "setup": spec.setup, "subagents": [], "replies": [],
        }
        _write(root, run)
    return _masked(run)


# Longer prompts break as a command-line argument (about 32 K on Windows).
PROMPT_LIMIT = 24 * 1024


def _prompt_path(root: Path, run_id: str) -> Path:
    return _dir(root) / f"{_path(root, run_id).stem}.prompt"


def _long_prompt_path(root: Path, run_id: str) -> Path:
    return _dir(root) / f"{_path(root, run_id).stem}.prompt.md"


def put_prompt(root: Path, run_id: str, prompt: str) -> None:
    """Hand the launcher the real prompt in a private side file. The record keeps only a masked copy
    (for display), and masking can change a prompt that merely looks like a secret."""
    system.write_atomic(_prompt_path(root, run_id), prompt)


def put_long_prompt(root: Path, run_id: str, text: str) -> Path:
    """Write a prompt over `PROMPT_LIMIT` (masked) to `<run stem>.prompt.md` and return its resolved path."""
    path = _long_prompt_path(root, run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    system.write_atomic(path, redact_secrets(text))
    return path.resolve()


def deliverable_prompt(root: Path, run_id: str, prompt: str) -> str:
    """`prompt` as the launcher can pass it on the command line: one over `PROMPT_LIMIT` goes to a side file
    and a pointer to it is passed instead. Live restarts and replies go over the launcher's socket, capped at
    `REPLY_LIMIT`, so they need no spill."""
    if len(prompt.encode("utf-8")) <= PROMPT_LIMIT:
        return prompt
    path = put_long_prompt(root, run_id, prompt)
    return (f"Your full instructions for this run ({run_id}) are in {path}. "
            "Read that whole file before doing anything else and follow it exactly.")


def deliver_prompt(root: Path, run_id: str, prompt: str, as_file: bool = False) -> tuple[str, str | None]:
    """The command-line prompt, and a file path when `as_file` and the text is over `PROMPT_LIMIT`.

    Otherwise the same as `deliverable_prompt` (a long prompt becomes a pointer sentence) and the path is
    None. The provider decides `as_file`; this module does not know which agent it is."""
    if as_file and len(prompt.encode("utf-8")) > PROMPT_LIMIT:
        return "", str(put_long_prompt(root, run_id, prompt))
    return deliverable_prompt(root, run_id, prompt), None


def take_prompt(root: Path, run_id: str) -> str | None:
    """The prompt left by `put_prompt`, which is deleted by reading it; None if there is none."""
    path = _prompt_path(root, run_id)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    path.unlink(missing_ok=True)
    return text


def drop_prompt(root: Path, run_id: str) -> None:
    _prompt_path(root, run_id).unlink(missing_ok=True)


def _mcp_path(root: Path, run_id: str) -> Path:
    return _dir(root) / f"{_path(root, run_id).stem}{MCP_SUFFIX}"


def alive_path(root: Path, run_id: str) -> Path:
    """The file the run's launcher keeps locked while it lives (its path is in the run's `wrapper`)."""
    return _dir(root) / f"{_path(root, run_id).stem}.alive"


def hold_alive(root: Path, run_id: str) -> AbstractContextManager[bool]:
    """For the launcher: lock the run's alive file while it lives; False if another launcher holds it.
    Windows answers True without a lock (its runs are judged by their PID)."""
    if sys.platform == "win32":
        return contextlib.nullcontext(True)
    return system.try_lock(alive_path(root, run_id))


def put_mcp_config(root: Path, run_id: str, config_json: str) -> Path:
    """Write Claude's `--mcp-config` JSON to a private 0600 side file under the run's state."""
    path = _mcp_path(root, run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    system.write_atomic(path, config_json)
    return path


def drop_mcp_config(root: Path, run_id: str) -> None:
    _mcp_path(root, run_id).unlink(missing_ok=True)


def sweep_prompts(root: Path) -> None:
    """Delete the side files nobody will read: older than the grace and of a run that is finished or gone."""
    cutoff = time.time() - CREATED_GRACE_SECONDS
    for pattern in ("*.prompt", "*.prompt.md", f"*{MCP_SUFFIX}", "*.alive"):
        for path in _dir(root).glob(pattern):
            try:
                if path.stat().st_mtime > cutoff:
                    continue
                run_id = (path.name.removesuffix(".prompt.md").removesuffix(".prompt")
                          .removesuffix(MCP_SUFFIX).removesuffix(".alive"))
                run = read(root, run_id)
                if run is None or liveness(run) == "finished":
                    path.unlink(missing_ok=True)
            except (OSError, FactoryError):
                continue


def abandon(root: Path, run_id: str) -> None:
    """A run that never started will not: end it, so a launcher that comes late is refused."""

    def apply(run: Run) -> None:
        if run["status"] == "created":
            run["status"] = "finished"
            run["ended_at"] = now()
            run["end_reason"] = "launch_failed"
            run["error"] = "abandoned before it started"

    update(root, run_id, apply)
    drop_prompt(root, run_id)
    drop_mcp_config(root, run_id)


def _is_run(value: Any) -> TypeGuard[Run]:
    return (isinstance(value, dict)
            and isinstance(value.get("id"), str)
            and isinstance(value.get("created_at"), str)
            and isinstance(value.get("subject"), dict))


def read(root: Path, run_id: str) -> Run | None:
    """The run's record, or None if there is none (or it is unreadable: a reader never waits)."""
    try:
        data = json.loads(system.read_text(_path(root, run_id)))
    except (OSError, ValueError):
        return None
    return data if _is_run(data) else None


def update(root: Path, run_id: str, fn: Callable[[Run], Run | None]) -> Run:
    """Lock, read, apply `fn` (it edits the copy it gets, or returns a new run) and write. If `fn`
    raises, nothing changes."""
    with _lock(root, run_id):
        current = read(root, run_id)
        if current is None:
            raise FactoryError("run_not_found", f"no run '{run_id}'", EXIT_PRECONDITION,
                               next="swfactory agent status <run>")
        edited = copy.deepcopy(current)
        updated = fn(edited) or edited
        _write(root, updated)
    return _masked(updated)


def list_runs(root: Path, subject: RunSubject | None = None) -> list[Run]:
    """Every readable run, oldest first, optionally those of one subject ({"kind", "id"})."""
    try:
        entries = list(os.scandir(_dir(root)))
    except OSError:
        return []
    root_key = str(root)
    with _run_cache_lock:
        snapshot = dict(_run_cache.get(root_key, {}))
    present: set[str] = set()
    updates: dict[str, tuple[int, int, Run]] = {}
    found: list[Run] = []
    for entry in entries:
        if not entry.name.endswith(".json") or entry.name.endswith(MCP_SUFFIX):
            continue
        stem = entry.name[:-5]
        if not RUN_ID.fullmatch(stem):
            continue
        present.add(stem)
        try:
            st = entry.stat()
        except OSError:
            continue
        stamp = (st.st_mtime_ns, st.st_size)
        hit = snapshot.get(stem)
        if hit is not None and hit[0] == stamp[0] and hit[1] == stamp[1]:
            run: Run | None = hit[2]
        else:
            run = read(root, stem)
            if run is not None:
                updates[stem] = (stamp[0], stamp[1], run)
        if run is not None and (subject is None or run["subject"] == subject):
            found.append(cast(Run, dict(run)))  # callers may change their copy, never the cache
    with _run_cache_lock:
        cached = _run_cache.setdefault(root_key, {})
        for stem, val in updates.items():
            cached[stem] = val
        for stale in [rid for rid in cached if rid not in present]:
            cached.pop(stale, None)
    return sorted(found, key=lambda r: (r["created_at"], r["id"]))


def by_subject(root: Path) -> dict[tuple[str, str], list[Run]]:
    """Every run, read once, grouped by (kind, id) of its subject, each group oldest first."""
    grouped: dict[tuple[str, str], list[Run]] = {}
    for run in list_runs(root):
        grouped.setdefault((run["subject"].get("kind", ""), run["subject"].get("id", "")), []).append(run)
    return grouped


def for_subject(root: Path, kind: str, subject_id: str) -> list[Run]:
    """The runs of one task or idea, oldest first (by creation)."""
    return list_runs(root, cast(RunSubject, {"kind": kind, "id": subject_id}))


def wrapper_alive(run: Run) -> bool:
    """Whether the run's launcher process still runs (it may outlive its agent, waiting to resume it)."""
    wrapper = run.get("wrapper")
    if not wrapper or not wrapper.get("pid"):
        return False
    # The launcher holds a lock on this file for its whole life: it answers even where its PID cannot be
    # seen (an agent's sandbox with its own PID namespace). Older runs and Windows use the PID.
    if sys.platform != "win32" and wrapper.get("alive"):
        held = system.lock_held(Path(wrapper["alive"]))
        if held is not None:
            return held
    return system.process_alive(wrapper["pid"], wrapper.get("start"))


def liveness(run: Run, at: datetime | None = None) -> str:
    """"alive" (its wrapper runs), "finished" (it ended, or its wrapper is gone, or it was never
    started) or "unknown" (too early to tell). Read-only: a crashed wrapper's record stays as it is."""
    if run["status"] == "finished":
        return "finished"
    wrapper = run.get("wrapper")
    if run["status"] in ("starting", "running") and wrapper and wrapper.get("pid"):
        return "alive" if wrapper_alive(run) else "finished"
    if run["status"] == "created" and not wrapper:
        since = run.get("opened_at") or run["created_at"]  # a reopened run counts from its new terminal
        age = (at or datetime.now(UTC)) - clock.parse(since)
        terminal = run.get("terminal")
        manual = terminal is not None and terminal.get("opener") == "manual"
        if age.total_seconds() > (MANUAL_GRACE_SECONDS if manual else CREATED_GRACE_SECONDS):
            return "finished"
    return "unknown"


def liveness_of(root: Path, run_id: str | None) -> str:
    """`liveness` of the run with that id; "unknown" when there is none (a record from before runs)."""
    run = read(root, run_id) if run_id else None
    return liveness(run) if run else "unknown"


def has_open_subagent(run: Run, at: datetime | None = None) -> bool:
    """Whether a subagent of `run` started and has not ended. One that started long ago is taken as
    abandoned: its stop hook was lost."""
    at = at or datetime.now(UTC)
    for sub in run.get("subagents") or []:
        started = None if sub.get("ended") else clock.parse_time(sub.get("started"))
        if started and (at - started).total_seconds() < SUBAGENT_ABANDONED_SECONDS:
            return True
    return False


def is_idle(run: Run, at: datetime | None = None) -> bool:
    """Whether `run` is alive and its agent ended or is idle, with no open subagent."""
    return (liveness(run, at) == "alive" and run.get("agent_state") in ("ended", "idle")
            and not has_open_subagent(run, at))


def terminal_ref(root: Path, run_id: str | None) -> str | None:
    """The handle of the terminal the run was opened in (its opener's own reference), if known."""
    run = read(root, run_id) if run_id else None
    terminal = run.get("terminal") if run else None
    ref = terminal.get("ref") if terminal else None
    return str(ref) if ref else None


# What each hook event says about the agent: the state it puts the agent in.
EVENT_STATES: dict[str, RunAgentState] = {
    "sessionstart": "starting", "userpromptsubmit": "working", "pretooluse": "working",
    "posttooluse": "working", "subagentstart": "working", "subagentstop": "working",
    "permissionrequest": "waiting", "stop": "idle", "interrupt": "idle", "stopfailure": "error",
    "sessionend": "idle",  # the session ended, not the run (/clear, resume): the launcher ends the run
}
NEEDS_PERSON = ("waiting", "asking", "limited", "error")
QUESTION_TOOLS = ("askuserquestion", "request_user_input", "ask_question")  # tools that put a question to the person
# A reviewer's turn that ends with a question is not one for the person.
QUESTION_ROLES = ("lead", "designer", "analyst")
WAITING_NOTIFICATIONS = ("permission_prompt", "elicitation_dialog", "elicitation_url_dialog", "agent_needs_input")
WORKING_NOTIFICATIONS = ("quota_auto_resume_fired",)  # Claude went on by itself after a usage limit


def asks_question(text: object) -> bool:
    """Whether the last message of a turn puts a question to the person. A simple heuristic that errs towards
    warning: its last paragraph (or, when that is a list of options, the one before) has a question mark."""
    paragraphs = [p.strip() for p in str(text or "").split("\n\n") if p.strip()]
    if not paragraphs:
        return False
    last = paragraphs[-1]
    if len(paragraphs) > 1 and all(re.match(r"([-*+]|\d+[.)])\s", line.strip()) for line in last.splitlines()):
        last = paragraphs[-2] + "\n" + last
    return "?" in last or "¿" in last


def question_of(text: object) -> str:
    """The part of a message that asks: its last paragraph, masked and short."""
    paragraphs = [p.strip() for p in str(text or "").split("\n\n") if p.strip()]
    return short(" ".join(paragraphs[-1].split()), 200) if paragraphs else ""


def _asked_by_tool(payload: dict[str, Any]) -> str | None:
    """The question of a question-tool event (its `tool_input.questions[0].question`), "" if it has no
    text, None when the event is not about a question tool."""
    if str(payload.get("tool_name", "")).lower() not in QUESTION_TOOLS:
        return None
    given = payload.get("tool_input")
    listed = given.get("questions") if isinstance(given, dict) else None
    first = listed[0] if isinstance(listed, list) and listed else None
    text = first.get("question") if isinstance(first, dict) else None
    return " ".join(str(text).split()) if text else ""


def _resolve_agent_state(
    run: Run, name: str, kind: str, payload: dict[str, Any]
) -> RunAgentState | None:
    state: RunAgentState | None
    if name == "notification":
        run["notification"] = short(payload.get("message", ""))
        state = ("waiting" if kind in WAITING_NOTIFICATIONS else "idle" if kind == "idle_prompt"
                 else "working" if kind in WORKING_NOTIFICATIONS else None)
    elif name == "stopfailure":
        state = "limited" if str(payload.get("error", "")) in RATE_LIMIT_ERRORS else "error"
    elif name in ("subagentstart", "subagentstop") and not payload.get("agent_type"):
        state = None  # the agent's own helpers (prompt suggestions, side questions) say nothing
    else:
        state = EVENT_STATES.get(name)
    question = _asked_by_tool(payload) if name in ("permissionrequest", "pretooluse") else None
    if question is not None:  # the agent put a question to the person through its question tool
        state = "asking"
        run["question"] = short(question, 200) or None
    elif name == "stop" and run["role"] in QUESTION_ROLES and asks_question(payload.get("last_assistant_message")):
        state = "asking"
        run["question"] = question_of(payload["last_assistant_message"])
    current = run.get("agent_state")
    if current == "asking" and name == "notification" and state == "waiting":
        return None  # the dialog of a question already known says nothing more
    if current in NEEDS_PERSON and (state == "idle" and name == "notification"
                                    or name in ("subagentstart", "subagentstop")):
        return None  # a helper or a idle reminder says nothing about an agent that waits or failed
    if name == "sessionend":  # Claude fires it on /clear and on resume: the launcher says when it ended
        return None if current in ("error", "limited") else "idle"  # a failure stays until it works again
    return state


def record_event(root: Path, run_id: str, event: str, payload: dict[str, Any]) -> None:
    """Put one hook event in the run: its session, transcript, state and, for Stop, the last message."""
    name = event.lower()
    kind = str(payload.get("notification_type", "")) if name == "notification" else ""

    def apply(run: Run) -> None:
        if run["status"] == "finished":  # a hook that arrives after the end must not change the run
            return
        run["event_rev"] = int(run.get("event_rev") or 0) + 1
        run["last_event"], run["last_event_at"] = event, now()
        # The first id stays, except after `/clear`, which starts a new session (Claude's SessionStart `source`).
        cleared = name == "sessionstart" and payload.get("source") == "clear"
        if (not run.get("session_id") or cleared) and isinstance(payload.get("session_id"), str):
            run["session_id"] = payload["session_id"]
        if isinstance(payload.get("transcript_path"), str):
            run["transcript_path"] = payload["transcript_path"]
        state = _resolve_agent_state(run, name, kind, payload)
        if state:
            run["agent_state"] = state
            if state != "asking":
                run["question"] = None
        if name == "stop" and payload.get("last_assistant_message"):
            run["last_message"] = short(payload["last_assistant_message"])
        if name == "stopfailure":
            raw_error = str(payload.get("error") or payload.get("error_type") or "")
            run["error"] = short(raw_error or "unknown", 120)
            if raw_error in ACCOUNT_ERRORS:
                run["error_kind"] = "account"
            else:
                run.pop("error_kind", None)
            if payload.get("last_assistant_message"):
                run["last_message"] = short(payload["last_assistant_message"])
        elif state == "working":
            run["error"] = None
            run.pop("error_kind", None)
        if name in ("subagentstart", "subagentstop"):
            _record_subagent(run, name, payload)

    update(root, run_id, apply)


def _record_subagent(run: Run, name: str, payload: dict[str, Any]) -> None:
    """Keep the run's subagents (`id`, `type`, `started`, `ended`, `last`), the newest `SUBAGENT_LIMIT`.
    The agent's own helpers (prompt suggestions, side questions) have no type and are not kept."""
    agent_id, kind = payload.get("agent_id"), payload.get("agent_type")
    if not isinstance(agent_id, str) or not agent_id or not isinstance(kind, str) or not kind:
        return
    found = run.get("subagents")
    listed: list[RunSubagent] = found if isinstance(found, list) else []
    entry = next((e for e in listed if e.get("id") == agent_id), None)
    if entry is None:
        entry = {"id": short(agent_id, 80), "type": short(kind, 80), "started": None, "ended": None, "last": None}
        listed.append(entry)
    if name == "subagentstart":
        entry["started"] = now()
        entry["ended"] = None
    else:
        entry["ended"] = now()
        if payload.get("last_assistant_message"):
            entry["last"] = short(payload["last_assistant_message"])
    run["subagents"] = listed[-SUBAGENT_LIMIT:]


def note_reply(run: Run, kind: RunReplyKind, by: RunReplyBy, text: str, outcome: RunReplyOutcome) -> None:
    """Keep that the person sent `text` to the run's agent: when, of what `kind`, by whom (`board` or `cli`), its
    length, how it went (`outcome`) and a short masked excerpt, never the text. The newest `REPLY_LIMIT`."""
    found = run.get("replies")
    listed: list[RunReply] = found if isinstance(found, list) else []
    stamp = now()
    listed.append({"at": stamp, "kind": kind, "by": by, "chars": len(text), "excerpt": short(text, REPLY_EXCERPT),
                   "outcome": outcome})
    run["replies"] = listed[-REPLY_LIMIT:]
    run["last_reply_at"] = stamp


def add_reply(root: Path, run_id: str, kind: RunReplyKind, by: RunReplyBy, text: str,
              outcome: RunReplyOutcome) -> Run:
    """`note_reply` on the stored run."""
    return update(root, run_id, lambda run: note_reply(run, kind, by, text, outcome))
