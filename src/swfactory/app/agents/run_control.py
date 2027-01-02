"""Client half of the launcher: talk to a running supervisor over its control channel, validate/frame
replies, read run status, and stop runs.

Raises FactoryError with these codes:
- run_unreachable (EXIT_UNAVAILABLE): the run has no live launcher to talk to.
- control_refused (EXIT_ERROR): the launcher answered no.
- `reply` (the person's text to a lead or designer that asks or is idle; see `reply`): usage_error,
  role_not_replyable, agent_busy, needs_terminal, reply_stale, session_unknown, reply_unsafe (EXIT_CONFLICT or
  EXIT_PRECONDITION), reply_unsupported (a launcher that started before this existed).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import socket
from pathlib import Path
from typing import Any, cast

from swfactory.core.output import (
    EXIT_CONFLICT,
    EXIT_ERROR,
    EXIT_PRECONDITION,
    EXIT_UNAVAILABLE,
    EXIT_USAGE,
    FactoryError,
)
from swfactory.domain import records
from swfactory.store import runs

GRACE_VARIABLE = "SWFACTORY_STOP_GRACE"  # seconds between asking the agent to stop and killing it
DEFAULT_GRACE = 5.0
CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")
_BOARD_STAMP = re.compile(r"^v\d+:")
REPLY_ROLES = ("lead", "designer")  # whose questions the person answers
REPLY_KINDS = ("answer", "changes", "note")
REPLY_LIMIT = 4000  # characters of one reply
REPLY_BUSY = ("working", "starting", None)  # the agent is on it (or about to be): ask again when it stops
REPLY_TERMINAL = ("waiting", "limited", "error", "ended")  # nothing a text can fix: the terminal, or Resume
REPLY_EXIT = {"agent_busy": EXIT_CONFLICT, "reply_stale": EXIT_CONFLICT, "role_not_replyable": EXIT_PRECONDITION,
              "needs_terminal": EXIT_PRECONDITION, "session_unknown": EXIT_PRECONDITION,
              "reply_unsafe": EXIT_PRECONDITION}


def grace_seconds() -> float:
    try:
        return max(0.0, float(os.environ.get(GRACE_VARIABLE, DEFAULT_GRACE)))
    except ValueError:
        return DEFAULT_GRACE


def public(run: runs.Run) -> runs.Run:
    """The run without the control token, safe to print."""
    shown = cast(runs.Run, dict(run))
    if control := shown.get("control"):
        shown["control"] = cast(records.RunControl, {key: value for key, value in control.items() if key != "token"})
    return shown


def control(run: runs.Run, command: str, prompt: str | None = None, timeout: float = 10.0,
            **extra: Any) -> dict[str, Any]:
    """Send `command` ("status", "stop", "restart", "reply") to the launcher of `run` and return its answer
    ({"ok", "error", "run"}); `extra` are more keys of the request. The record must hold the control token
    (read it with `runs.read`)."""
    info, wrapper = run.get("control"), run.get("wrapper")
    if not info or not info.get("port") or (wrapper and wrapper.get("pid") and not runs.wrapper_alive(run)):
        raise FactoryError("run_unreachable", f"{run['id']} has no live launcher to talk to",
                           EXIT_UNAVAILABLE, next=f"swfactory agent status {run['id']}")
    request = json.dumps({"token": info.get("token", ""), "command": command, "prompt": prompt, **extra}) + "\n"
    try:
        connection = socket.create_connection(("127.0.0.1", int(info["port"])), timeout=timeout)
    except OSError as exc:
        raise FactoryError("run_unreachable", f"{run['id']} is unreachable from here",
                           EXIT_UNAVAILABLE, next=f"swfactory agent status {run['id']}") from exc
    try:
        with connection:
            connection.settimeout(timeout)
            connection.sendall(request.encode())
            line = connection.makefile("rb").readline(1 << 20)
        answer: Any = json.loads(line)
        if not isinstance(answer, dict) or "ok" not in answer:
            raise ValueError("malformed control response")
    except (OSError, ValueError) as exc:
        err = FactoryError("run_unreachable", f"{run['id']} did not confirm delivery",
                           EXIT_UNAVAILABLE, next=f"swfactory agent status {run['id']}")
        err.unconfirmed = True
        raise err from exc
    return answer


def command(root: Path, run_id: str, name: str, prompt: str | None = None) -> dict[str, Any]:
    """`control` for the CLI: the answer's run (without the token), or the refusal as an error."""
    run = runs.read(root, run_id)
    if run is None:
        raise FactoryError("run_not_found", f"no run '{run_id}'", EXIT_PRECONDITION,
                           next="swfactory agent status <run>")
    answer = control(run, name, prompt)
    if not answer.get("ok"):
        raise FactoryError("control_refused", f"{run_id}: {answer.get('error') or 'refused'}", EXIT_ERROR)
    return {"run": answer["run"]}


def check_text(text: str) -> str | None:
    """Why `text` cannot be sent to an agent (never the text itself), or None: it must have something in it, at
    most `REPLY_LIMIT` characters and no control characters but the line break and the tab."""
    if not text.strip():
        return "the text is empty"
    if len(text) > REPLY_LIMIT:
        return f"the text has {len(text)} characters; the limit is {REPLY_LIMIT}"
    if CONTROL_CHARACTERS.search(text.replace("\n", "").replace("\t", "")):
        return "the text has control characters"
    return None


def frame_reply(kind: str, run_id: str, text: str) -> str:
    """What the agent reads: that it is the person's own message, written on the board, and not an approval."""
    if kind == "changes":
        return (f"The person asks for changes from the board (run {run_id}). This is their message, not an "
                f"approval of anything: {text}")
    if kind == "note":
        return f"Note from swfactory (run {run_id}): {text}"
    return (f"The person answers from the board (run {run_id}). This is their own reply to your question or "
            f"message, not an approval of anything: {text}")


def is_board_stamp(expect: str | None) -> bool:
    """Whether `expect` is a versioned board stamp rather than a legacy CLI timestamp."""
    return isinstance(expect, str) and bool(_BOARD_STAMP.match(expect))


def run_stamp(run: runs.Run) -> str:
    """Versioned digest of run ID, event revision/time, status/state, and reply/restart state."""
    replies_list = run.get("replies") or ()
    last_reply = replies_list[-1] if replies_list else None
    payload = json.dumps({
        "id": run["id"],
        "event_rev": runs.event_rev(run),
        "last_event_at": run.get("last_event_at"),
        "status": run.get("status"),
        "agent_state": run.get("agent_state"),
        "restarts": int(run.get("restarts") or 0),
        "last_reply_at": run.get("last_reply_at"),
        "reply_count": len(replies_list),
        "last_reply_outcome": last_reply.get("outcome") if last_reply else None,
    }, sort_keys=True, separators=(",", ":"))
    return "v1:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:8]


def reply_refusal(run: runs.Run, expect: str | None, alive: bool = True) -> str | None:
    """The code of why the person's text cannot go to this run's agent now, or None. Only the lead and the
    designer are answered; only while the agent asks or is idle (`alive`: its launcher runs, else a run that
    ended quietly is fine too), and only if `expect` (the board stamp or `last_event_at`) is still current."""
    state = run.get("agent_state")
    if run.get("role") not in REPLY_ROLES:
        return "role_not_replyable"
    if alive and state in REPLY_BUSY:
        return "agent_busy"
    if state in ("waiting", "limited", "error") or (alive and state in REPLY_TERMINAL):
        return "needs_terminal"
    if expect is not None:
        if is_board_stamp(expect):
            if run_stamp(run) != expect:
                return "reply_stale"
        elif run.get("last_event_at") != expect:
            return "reply_stale"
    return None


def reply(root: Path, run_id: str, text: str, kind: str = "answer", by: str = "cli",
          expect: str | None = None) -> dict[str, Any]:
    """Give the person's `text` to the agent of a run whose launcher is alive: it stops, and resumes the same
    session in the same terminal with the text as the person's answer (`Supervisor.reply`). The run's record
    (without the token). A refusal is a FactoryError whose code says why (see the module docstring), with
    nothing stopped; the text is never in it."""
    problem = check_text(text)
    if problem or kind not in REPLY_KINDS:
        raise FactoryError("usage_error", problem or f"kind must be one of {', '.join(REPLY_KINDS)}", EXIT_USAGE)
    run = runs.read(root, run_id)
    if run is None:
        raise FactoryError("run_not_found", f"no run '{run_id}'", EXIT_PRECONDITION,
                           next="swfactory agent status <run>")
    refusal = reply_refusal(run, expect)
    if refusal is None and not run.get("session_id"):
        refusal = "session_unknown"
    if refusal:
        raise reply_error(run_id, refusal)
    answer = control(run, "reply", text, grace_seconds() + 30, kind=kind, by=by, expect={"event_at": expect})
    if not answer.get("ok"):
        raise reply_error(run_id, str(answer.get("error") or ""))
    return {"run": answer["run"]}


def reply_error(run_id: str, code: str) -> FactoryError:
    """The refusal `code` of a reply, said in words (no text of the person's in it)."""
    said = {
        "agent_busy": "the agent is working: wait until it asks or stops, or leave a note",
        "needs_terminal": "it waits for something only its terminal can answer (a permission, a limit or an error)",
        "role_not_replyable": "only the lead and the designer can be answered",
        "reply_stale": "the agent moved on since that question; look at what it says now",
        "session_unknown": "its session is not known, so it cannot be resumed",
        "reply_unsafe": "this text cannot be passed to the agent's program here; send it from the terminal",
        "usage_error": "the text cannot be sent",
        "launcher_ended": "the agent's launcher is ending",
    }
    if code in said:
        return FactoryError(code, f"{run_id}: {said[code]}", REPLY_EXIT.get(code, EXIT_CONFLICT),
                            next=f"swfactory agent status {run_id}")
    if code.startswith("unknown command"):
        return FactoryError("reply_unsupported", f"{run_id} started before replying existed; send it from its "
                            "terminal", EXIT_PRECONDITION, next=f"swfactory agent status {run_id}")
    return FactoryError("control_refused", f"{run_id}: the launcher refused it", EXIT_ERROR)


def stop(root: Path, run_id: str | None) -> bool:
    """Stop the agent of a run that is alive (not an error if it cannot be reached) and say whether the run
    is not alive afterwards. A run that is not alive, or that never existed, has nothing to stop."""
    run = runs.read(root, run_id) if run_id else None
    if run is not None and run["status"] == "created":  # never started: it must not start later
        runs.abandon(root, run["id"])
        run = runs.read(root, run["id"])  # its launcher may have started it just before
    if run is None or runs.liveness(run) != "alive":
        return True
    with contextlib.suppress(FactoryError):
        control(run, "stop")
    return runs.liveness_of(root, run_id) != "alive"


def status(root: Path, run_id: str) -> dict[str, Any]:
    """The run's record (without the token) and its liveness, read from the file."""
    run = runs.read(root, run_id)
    if run is None:
        raise FactoryError("run_not_found", f"no run '{run_id}'", EXIT_PRECONDITION,
                           next="swfactory agent status <run>")
    return {"run": public(run), "liveness": runs.liveness(run)}
