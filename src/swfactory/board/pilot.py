"""Background Pilot engine thread running inside the board server."""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from swfactory.app import pilot as app_pilot
from swfactory.app.task_context import Context
from swfactory.board import cache as board_cache
from swfactory.board import starts as board_starts
from swfactory.core import clock
from swfactory.core.languages import say
from swfactory.core.output import FactoryError
from swfactory.domain import pilot as domain_pilot
from swfactory.store import pilot as store_pilot
from swfactory.store.state import TaskStore

TICK_SECONDS = 30.0
POLL_SECONDS = 2.0

_SKIP_CODES = frozenset({
    "task_claimed",
    "already_launched",
    "task_not_ready",
    "invalid_transition",
    "ci_fix_used",
    "ci_not_failed",
})
_WAIT_CODES = frozenset({"publish_running", "agent_limited", "start_running", "ci_pending"})
# Trying again cannot help: the person is asked at once.
_HOLD_CODES = frozenset({"ci_cancelled", "ci_log_unavailable", "lead_not_started"})
_MERGE_WAITS = {
    "turn_busy": "another merge is running",
    "base_moved": "base branch moved; retrying",
    "scanning_pending": "code scanning is pending",
    "incoming_review": "incoming review is running",
}


def _epoch_now() -> float:
    import time

    return time.time()


def _said(entry: dict[str, Any], said: dict[str, Any]) -> dict[str, Any]:
    """A log entry with the English `text` and the `msg` the board translates."""
    return {**entry, "text": said["text"], "msg": said["msg"]}


def _done_msg(action: str, task: str) -> dict[str, Any]:
    if action == "resume":
        return say("Resumed {task}.", task=task)
    if action == "publish":
        return say("Published {task}.", task=task)
    if action == "merge":
        return say("Merged {task}.", task=task)
    if action == "ci_fix":
        return say("Fixing CI of {task}.", task=task)
    return say("Started {task}.", task=task)


def _failed_msg(action: str, task: str, error: str) -> dict[str, Any]:
    if action == "resume":
        return say("Could not resume {task}: {error}", task=task, error=error)
    if action == "publish":
        return say("Could not publish {task}: {error}", task=task, error=error)
    if action == "merge":
        return say("Could not merge {task}: {error}", task=task, error=error)
    if action == "ci_fix":
        return say("Could not fix CI of {task}: {error}", task=task, error=error)
    return say("Could not start {task}: {error}", task=task, error=error)


def _merge_wait_reason(data: Mapping[str, Any]) -> str | None:
    """Why a merge that did not happen only has to be tried again later, from `publish`'s reason code."""
    code = data.get("reason")
    if code == "ci_pending":
        ci = data.get("ci")
        pending = ", ".join(str(x) for x in (ci.get("pending") or ()) if x) if isinstance(ci, Mapping) else ""
        return f"CI is still running ({pending})" if pending else "CI is still running"
    return _MERGE_WAITS.get(str(code))


class PilotEngine:
    """Single-threaded Pilot loop attached to the board server process."""

    def __init__(
        self,
        main_checkout: Path,
        state_dir: Path,
        snapshot_cache: board_cache.Snapshot,
        acting_lock: threading.Lock,
        stopping: threading.Event,
        *,
        tick_seconds: float | None = None,
        poll_seconds: float | None = None,
    ) -> None:
        self.main_checkout = main_checkout
        self.state_dir = state_dir
        self.snapshot_cache = snapshot_cache
        self.acting_lock = acting_lock
        self.stopping = stopping
        self._tick_seconds = tick_seconds
        self._poll_seconds = poll_seconds
        self._wake = threading.Event()
        self._active_lock = threading.Lock()
        self._active_action: tuple[str, str] | None = None
        self._last_wait_key: tuple[str | None, str, str] | None = None
        self._last_error_logged: str | None = None
        self._started_at: str | None = None

    def wake(self) -> None:
        """Wake the engine early after a board action or shutdown."""
        self._wake.set()

    def active_action(self) -> tuple[str, str] | None:
        with self._active_lock:
            return self._active_action

    def keeps_board_alive(self) -> bool:
        """True while Pilot/Autopilot is active and not paused."""
        return store_pilot.is_active(self.state_dir)

    def start(self) -> threading.Thread:
        thread = threading.Thread(target=self._run, name="pilot-engine", daemon=True)
        thread.start()
        return thread

    def _pilot_mtime(self) -> int | None:
        try:
            return store_pilot.state_path(self.state_dir).stat().st_mtime_ns
        except OSError:
            return None

    def _wait_slice(self, seconds: float) -> None:
        self._wake.wait(seconds)

    def _wait_until_next(self, last_mtime: int | None) -> int | None:
        tick_wait = TICK_SECONDS if self._tick_seconds is None else self._tick_seconds
        poll_wait = POLL_SECONDS if self._poll_seconds is None else self._poll_seconds
        deadline = _epoch_now() + tick_wait
        while not self.stopping.is_set():
            if self._wake.is_set():
                self._wake.clear()
                return self._pilot_mtime()
            cur_mtime = self._pilot_mtime()
            if cur_mtime != last_mtime:
                return cur_mtime
            remaining = deadline - _epoch_now()
            if remaining <= 0:
                return cur_mtime
            self._wait_slice(min(poll_wait, remaining))
        return last_mtime

    def _run(self) -> None:
        last_mtime = self._pilot_mtime()
        while not self.stopping.is_set():
            with store_pilot.engine_lock(self.state_dir) as held:
                if held:
                    self._run_locked(last_mtime)
                    return
            last_mtime = self._wait_until_next(last_mtime)

    def _run_locked(self, last_mtime: int | None) -> None:
        self._started_at = clock.now()
        store_pilot.write_holder(self.state_dir, started_at=self._started_at, last_tick_at=self._started_at)
        self._log_engine(say("The pilot started."))
        try:
            while not self.stopping.is_set():
                self.tick(lock_held=True)
                last_mtime = self._wait_until_next(last_mtime)
        finally:
            with contextlib.suppress(Exception):
                self._log_engine(say("The pilot stopped."))
            store_pilot.clear_holder(self.state_dir)

    def _record_tick(self, at: str, *, error: str | None) -> None:
        started = self._started_at or at
        store_pilot.write_holder(self.state_dir, started_at=started, last_tick_at=at, error=error)

    def _log_engine(self, said: dict[str, Any], *, error: str | None = None) -> None:
        mode = store_pilot.read(self.state_dir)["mode"]
        if mode == "copilot" and error is None:
            return  # the pilot is off: its thread starting with the board is not news
        store_pilot.append_log(self.state_dir, _said({
            "at": clock.iso(_epoch_now()),
            "mode": mode,
            "action": None,
            "task": None,
            "outcome": "engine",
            "code": None,
            "error": error,
        }, said))

    def _apply_stale_cleanup(self, decision: domain_pilot.Decision) -> None:
        stale_held = decision["stale_held"]
        stale_tries = decision["stale_tries"]
        if not stale_held and not stale_tries:
            return

        def clean(state: dict[str, Any]) -> dict[str, Any]:
            for tid in stale_held:
                state["held"].pop(tid, None)
            for key in stale_tries:
                state["tries"].pop(key, None)
            return state

        store_pilot.update(self.state_dir, clean)

    def _maybe_log_waiting(self, pilot_state: dict[str, Any], decision: domain_pilot.Decision) -> None:
        if pilot_state["mode"] == "copilot":
            self._last_wait_key = None
            return
        nxt = decision["next"]
        wait_key = (nxt["task"], nxt["code"], nxt["text"])
        if wait_key == self._last_wait_key:
            return
        self._last_wait_key = wait_key
        store_pilot.append_log(self.state_dir, {
            "at": clock.iso(_epoch_now()),
            "mode": pilot_state["mode"],
            "action": None,
            "task": nxt["task"],
            "outcome": "waiting",
            "code": nxt["code"],
            "text": nxt["text"],
            "msg": nxt["msg"],
            "error": None,
        })

    def _clear_tries(self, key: str) -> None:
        def apply(state: dict[str, Any]) -> dict[str, Any]:
            state["tries"].pop(key, None)
            return state

        if key in store_pilot.read(self.state_dir).get("tries", {}):
            store_pilot.update(self.state_dir, apply)

    def _hold_task(self, task_id: str, action: str, error: str, why_code: str | None, at: str) -> None:
        clean_err = store_pilot.clean_line(error) or "unknown error"

        def apply(state: dict[str, Any]) -> dict[str, Any]:
            state["tries"].pop(f"{task_id} {action}", None)
            state["held"][task_id] = {"action": action, "error": clean_err, "at": at, "code": why_code}
            return state

        store_pilot.update(self.state_dir, apply)

    def _record_failure(
        self, task_id: str, action: str, error: str, why_code: str | None, at: str,
    ) -> str:
        clean_err = store_pilot.clean_line(error) or "unknown error"
        key = f"{task_id} {action}"
        outcome = "failed"

        def apply(state: dict[str, Any]) -> dict[str, Any]:
            nonlocal outcome
            prev = state["tries"].get(key)
            count = (int(prev["count"]) + 1) if (isinstance(prev, dict) and prev.get("code") == why_code) else 1
            if count > len(domain_pilot.BACKOFF_SECONDS):
                state["tries"].pop(key, None)
                state["held"][task_id] = {"action": action, "error": clean_err, "at": at, "code": why_code}
                outcome = "held"
            else:
                state["tries"][key] = {"count": count, "at": at, "error": clean_err, "code": why_code}
                outcome = "failed"
            return state

        store_pilot.update(self.state_dir, apply)
        return outcome

    def _why_code_now(self, task_id: str) -> str | None:
        rows = self.snapshot_cache.data(fresh=True).get("tasks") or []
        return next((row["why"]["code"] for row in rows if row.get("id") == task_id and row.get("why")), None)

    def _execute_start(
        self, task_id: str, ctx: Context, pilot_state: dict[str, Any],
    ) -> tuple[dict[str, Any], list[str]]:
        starting: str | None = None
        try:
            lead = pilot_state.get("lead") or None
            starting = board_starts.begin_start(self.state_dir, task_id, lead, ctx)
            self.snapshot_cache.invalidate()
            with self.acting_lock:
                return app_pilot.execute_action("start", task_id, ctx, pilot_state)
        finally:
            if starting is not None:
                # Keep `why` as `ready_to_start` / `pilot_held` for Pilot retries & holds;
                # `start_failed` remains for a person's failed Start click on the board.
                board_starts.end_start(self.state_dir, starting, None)
            self.snapshot_cache.invalidate()

    def _run_action(
        self,
        decision: domain_pilot.Decision,
        pilot_state: dict[str, Any],
        ctx: Context,
        at: str,
    ) -> None:
        action = decision["action"]
        task_id = decision["task"]
        why_code = decision["why_code"]
        mode = str(pilot_state["mode"])
        assert task_id is not None

        with self._active_lock:
            self._active_action = (action, task_id)
        try:
            try:
                if action == "start":
                    data, warnings = self._execute_start(task_id, ctx, pilot_state)
                elif action in ("resume", "ci_fix"):
                    with self.acting_lock:
                        data, warnings = app_pilot.execute_action(action, task_id, ctx, pilot_state)
                else:
                    data, warnings = app_pilot.execute_action(action, task_id, ctx, pilot_state)
            except FactoryError as exc:
                self.snapshot_cache.invalidate()
                if exc.code in _HOLD_CODES:
                    # A failed launch leaves the task somewhere else: the hold is on where it is now.
                    held_code = self._why_code_now(task_id) if exc.code == "lead_not_started" else why_code
                    self._hold_task(task_id, action, exc.message, held_code, at)
                    store_pilot.append_log(self.state_dir, _said({
                        "at": at, "mode": mode, "action": action, "task": task_id,
                        "outcome": "held", "code": why_code, "error": exc.message,
                    }, say("{task} set aside: it needs you ({error})", task=task_id,
                           error=store_pilot.clean_line(exc.message) or "?")))
                    return
                if exc.code in _SKIP_CODES:
                    store_pilot.append_log(self.state_dir, _said({
                        "at": at, "mode": mode, "action": action, "task": task_id,
                        "outcome": "skipped", "code": why_code, "error": exc.message,
                    }, say("{task} was already done.", task=task_id)))
                    return
                if exc.code in _WAIT_CODES:
                    self._last_wait_key = None
                    store_pilot.append_log(self.state_dir, _said({
                        "at": at, "mode": mode, "action": action, "task": task_id,
                        "outcome": "waiting", "code": exc.code, "error": exc.message,
                    }, say("{task} waits: {reason}", task=task_id,
                           reason=store_pilot.clean_line(exc.message) or "?")))
                    return
                outcome = self._record_failure(task_id, action, exc.message, why_code, at)
                err = store_pilot.clean_line(exc.message) or "?"
                said = (say("{task} set aside: it needs you ({error})", task=task_id, error=err)
                        if outcome == "held" else _failed_msg(action, task_id, err))
                store_pilot.append_log(self.state_dir, _said({
                    "at": at, "mode": mode, "action": action, "task": task_id,
                    "outcome": outcome, "code": why_code, "error": exc.message,
                }, said))
                return

            self.snapshot_cache.invalidate()
            self._last_wait_key = None
            if action == "resume" and data.get("state") == "blocked" and not data.get("sent"):
                reason = warnings[0] if warnings else "lead left no session to resume"
                self._hold_task(task_id, action, reason, why_code, at)
                store_pilot.append_log(self.state_dir, _said({
                    "at": at, "mode": mode, "action": action, "task": task_id,
                    "outcome": "held", "code": why_code, "error": reason,
                }, say("{task} set aside: it needs you ({error})", task=task_id,
                       error=store_pilot.clean_line(reason) or "?")))
                return

            if action == "merge" and not data.get("merged"):
                if wait_reason := _merge_wait_reason(data):
                    store_pilot.append_log(self.state_dir, _said({
                        "at": at, "mode": mode, "action": action, "task": task_id,
                        "outcome": "waiting", "code": why_code, "error": wait_reason,
                    }, say("{task} waits: {reason}", task=task_id,
                           reason=store_pilot.clean_line(wait_reason) or "?")))
                    return
                reason = str(data.get("next_step") or (warnings[-1] if warnings else "") or "not merged")
                outcome = self._record_failure(task_id, action, reason, why_code, at)
                err = store_pilot.clean_line(reason) or "?"
                said = (say("{task} set aside: it needs you ({error})", task=task_id, error=err)
                        if outcome == "held" else _failed_msg(action, task_id, err))
                store_pilot.append_log(self.state_dir, _said({
                    "at": at, "mode": mode, "action": action, "task": task_id,
                    "outcome": outcome, "code": why_code, "error": reason,
                }, said))
                return

            if action == "merge" and data.get("already_merged"):
                self._clear_tries(f"{task_id} {action}")
                store_pilot.append_log(self.state_dir, _said({
                    "at": at, "mode": mode, "action": action, "task": task_id,
                    "outcome": "skipped", "code": why_code, "error": None,
                }, say("{task} was already done.", task=task_id)))
                return

            self._clear_tries(f"{task_id} {action}")
            store_pilot.append_log(self.state_dir, _said({
                "at": at, "mode": mode, "action": action, "task": task_id,
                "outcome": "done", "code": why_code, "error": None,
            }, _done_msg(action, task_id)))
        finally:
            with self._active_lock:
                self._active_action = None

    def tick(self, *, lock_held: bool = True) -> None:
        """Run one deterministic tick; catches all errors so the thread never dies silently."""
        at = clock.iso(_epoch_now())
        try:
            pilot_state, warning = store_pilot.load(self.state_dir)
            if warning:
                if warning != self._last_error_logged:
                    self._last_error_logged = warning
                    shown = store_pilot.clean_line(warning) or "?"
                    self._log_engine(say("The pilot cannot read its settings: {error}", error=shown), error=warning)
                self._record_tick(at, error=warning)
                return

            if pilot_state["mode"] == "copilot" or pilot_state["paused"]:
                if pilot_state["mode"] == "copilot":
                    self._last_wait_key = None
                self._last_error_logged = None
                self._record_tick(at, error=None)
                return

            snapshot = self.snapshot_cache.data(fresh=True)  # never decide on an old board
            ctx = Context(self.main_checkout, TaskStore(self.state_dir, {"via": "pilot"}))
            facts = app_pilot.facts_from_snapshot(
                snapshot, ctx, pilot_state, lock_held=lock_held, active_action=self.active_action(), at=at,
            )
            decision = domain_pilot.decide(facts, pilot_state, at)
            self._apply_stale_cleanup(decision)

            if decision["action"] == "none":
                self._maybe_log_waiting(pilot_state, decision)
                self._last_error_logged = None
                self._record_tick(at, error=None)
                return

            self._run_action(decision, pilot_state, ctx, at)
            self._last_error_logged = None
            self._record_tick(at, error=None)
        except Exception as exc:  # noqa: BLE001 - engine thread must never die silently
            err = store_pilot.clean_line(f"{type(exc).__name__}: {exc}") or "unknown error"
            if err != self._last_error_logged:
                self._last_error_logged = err
                with contextlib.suppress(Exception):
                    self._log_engine(say("The pilot hit an error: {error}", error=err), error=err)
            with contextlib.suppress(Exception):
                self._record_tick(at, error=err)
