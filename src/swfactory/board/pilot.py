"""Background Pilot engine thread running inside the board server."""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from swfactory.app import pilot as app_pilot
from swfactory.app import pilot_facts, task_context
from swfactory.app.task_context import Context
from swfactory.board import cache as board_cache
from swfactory.board import starts as board_starts
from swfactory.core import clock
from swfactory.core.languages import say
from swfactory.core.output import FactoryError
from swfactory.domain import pilot as domain_pilot
from swfactory.domain.why_steps import same_step
from swfactory.store import pilot as store_pilot
from swfactory.store.state import TaskStore

TICK_SECONDS = 30.0
POLL_SECONDS = 2.0
HEARTBEAT_SECONDS = 20.0  # a long action keeps `last_tick_at` younger than ENGINE_STALE_SECONDS

# Refusals that mean there is nothing to do any more: logged as skipped, never retried or held.
_SKIP_CODES = frozenset({
    "task_claimed",
    "already_launched",
    "task_not_ready",
    "invalid_transition",
    "ci_fix_used",
    "ci_not_failed",
})
_WAIT_CODES = frozenset({"publish_running", "verify_running", "agent_limited", "start_running", "ci_pending"})
# Trying again cannot help: the person is asked at once.
_HOLD_CODES = frozenset({"ci_cancelled", "ci_log_unavailable", "lead_not_started"})
_MERGE_WAITS = {
    "turn_busy": say("another merge is running"),
    "base_moved": say("base branch moved; retrying"),
    "scanning_pending": say("code scanning is pending"),
    "incoming_review": say("incoming review is running"),
}


def _epoch_now() -> float:
    return time.time()


def _skip_msg(code: str, task: str) -> dict[str, Any]:
    if code == "task_claimed":
        return say("{task} was already claimed.", task=task)
    if code == "already_launched":
        return say("{task} already has an agent.", task=task)
    if code == "task_not_ready":
        return say("{task} is not ready any more.", task=task)
    if code == "ci_fix_used":
        return say("The CI of {task} was already fixed once.", task=task)
    if code == "ci_not_failed":
        return say("The CI of {task} is not failing any more.", task=task)
    return say("{task} changed meanwhile.", task=task)


def _said(entry: dict[str, Any], said: dict[str, Any]) -> dict[str, Any]:
    """A log entry with the English `text` and the `msg` the board translates."""
    return {**entry, "text": said["text"], "msg": said["msg"]}


def _done_msg(action: str, task: str) -> dict[str, Any]:
    if action == "resume":
        return say("Resumed {task}.", task=task)
    if action == "merge":
        return say("Merged {task}.", task=task)
    if action == "ci_fix":
        return say("Fixing CI of {task}.", task=task)
    return say("Started {task}.", task=task)


def _failed_msg(action: str, task: str, error: str) -> dict[str, Any]:
    if action == "resume":
        return say("Could not resume {task}: {error}", task=task, error=error)
    if action == "merge":
        return say("Could not merge {task}: {error}", task=task, error=error)
    if action == "ci_fix":
        return say("Could not fix CI of {task}: {error}", task=task, error=error)
    return say("Could not start {task}: {error}", task=task, error=error)


def _merge_wait_reason(data: Mapping[str, Any]) -> dict[str, Any] | None:
    """Why a merge that did not happen only has to be tried again later, from `publish`'s reason code."""
    code = data.get("reason")
    if code == "ci_pending":
        ci = data.get("ci")
        pending = ", ".join(str(x) for x in (ci.get("pending") or ()) if x) if isinstance(ci, Mapping) else ""
        return say("CI is still running ({checks})", checks=pending) if pending else say("CI is still running")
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
        self._shown_error: str | None = None
        self._seen_mtime = self._pilot_mtime()

    def wake(self) -> None:
        """Wake the engine early after a board action or shutdown."""
        self._wake.set()

    def active_action(self) -> tuple[str, str] | None:
        with self._active_lock:
            return self._active_action

    def keeps_board_alive(self) -> bool:
        """True while Autopilot runs (not paused) or a requested merge waits."""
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
        deadline = time.monotonic() + tick_wait  # a clock change must not stall or rush the engine
        while not self.stopping.is_set():
            if self._wake.is_set():
                self._wake.clear()
                return self._pilot_mtime()
            cur_mtime = self._pilot_mtime()
            if cur_mtime != last_mtime:
                return cur_mtime
            remaining = deadline - time.monotonic()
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
                self.tick()
                last_mtime = self._wait_until_next(last_mtime)
        finally:
            with contextlib.suppress(Exception):
                self._log_engine(say("The pilot stopped."))
            store_pilot.clear_holder(self.state_dir)

    def _record_tick(self, *, error: str | None) -> None:
        at = clock.iso(_epoch_now())
        self._shown_error = error
        store_pilot.write_holder(self.state_dir, started_at=self._started_at or at, last_tick_at=at, error=error)

    @contextlib.contextmanager
    def _heartbeat(self) -> Iterator[None]:
        """Keep the holder fresh while the board is read and an action runs, however long it takes."""
        self._record_tick(error=self._shown_error)
        done = threading.Event()

        def beat() -> None:
            while not done.wait(HEARTBEAT_SECONDS):
                with contextlib.suppress(Exception):
                    self._record_tick(error=self._shown_error)

        thread = threading.Thread(target=beat, name="pilot-heartbeat", daemon=True)
        thread.start()
        try:
            yield
        finally:
            done.set()
            thread.join()

    def _log_engine(self, said: dict[str, Any], *, error: str | None = None) -> None:
        state = store_pilot.read(self.state_dir)
        mode = state["mode"]
        if mode == "copilot" and not state["merge_requests"] and error is None:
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
        stale_requests = decision["stale_requests"]
        if not stale_held and not stale_tries and not stale_requests:
            return

        def clean(state: dict[str, Any]) -> dict[str, Any]:
            for tid in stale_held:
                state["held"].pop(tid, None)
            for key in stale_tries:
                state["tries"].pop(key, None)
            for tid in stale_requests:
                state["merge_requests"].pop(tid, None)
            return state

        store_pilot.update(self.state_dir, clean)

    def _maybe_log_waiting(self, pilot_state: dict[str, Any], decision: domain_pilot.Decision) -> None:
        if not store_pilot.has_work(pilot_state):
            self._last_wait_key = None
            return
        nxt = decision["next"]
        wait_key = (nxt["task"], nxt["code"], nxt["text"])
        if wait_key == self._last_wait_key:
            return
        self._last_wait_key = wait_key
        self._log_wait({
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

    def _log_wait(self, entry: dict[str, Any]) -> None:
        """A wait line, unless the last line already says the same."""
        last = store_pilot.read_log(self.state_dir, limit=1)
        if last and last[0].get("outcome") == "waiting" and (
            (last[0].get("task"), last[0].get("text")) == (entry["task"], store_pilot.clean_line(entry["text"]))
        ):
            return
        store_pilot.append_log(self.state_dir, entry)

    def _settle(self, action: str, task_id: str) -> None:
        """Forget what is left of an action that ended well: its failed tries and, of a merge, the request."""
        key = f"{task_id} {action}"
        state = store_pilot.read(self.state_dir)
        if key not in state["tries"] and not (action == "merge" and task_id in state["merge_requests"]):
            return

        def apply(current: dict[str, Any]) -> dict[str, Any]:
            current["tries"].pop(key, None)
            if action == "merge":
                current["merge_requests"].pop(task_id, None)
            return current

        store_pilot.update(self.state_dir, apply)

    def _hold_task(self, task_id: str, action: str, error: str, why_code: str | None, at: str,
                   revision: int) -> bool:
        clean_err = store_pilot.clean_line(error) or "unknown error"
        held = False

        def apply(state: dict[str, Any]) -> dict[str, Any]:
            nonlocal held
            if state["revision"] != revision:  # the person changed mode or continued meanwhile
                return state
            state["tries"].pop(f"{task_id} {action}", None)
            state["held"][task_id] = {"action": action, "error": clean_err, "at": at, "code": why_code}
            if action == "merge":
                state["merge_requests"].pop(task_id, None)  # the person asks again once it is fixed
            held = True
            return state

        store_pilot.update(self.state_dir, apply)
        return held

    def _record_failure(
        self, task_id: str, action: str, error: str, why_code: str | None, revision: int,
    ) -> str:
        clean_err = store_pilot.clean_line(error) or "unknown error"
        key = f"{task_id} {action}"
        at = clock.iso(_epoch_now())  # the wait counts from the failure, not from the tick
        outcome = "failed"

        def apply(state: dict[str, Any]) -> dict[str, Any]:
            nonlocal outcome
            if state["revision"] != revision:
                return state
            prev = state["tries"].get(key)
            same = isinstance(prev, dict) and same_step(action, prev.get("code"), why_code)
            count = int(prev["count"]) + 1 if same else 1
            if count > len(domain_pilot.BACKOFF_SECONDS):
                state["tries"].pop(key, None)
                state["held"][task_id] = {"action": action, "error": clean_err, "at": at, "code": why_code}
                if action == "merge":
                    state["merge_requests"].pop(task_id, None)
                outcome = "held"
            else:
                state["tries"][key] = {"count": count, "at": at, "error": clean_err, "code": why_code}
            return state

        store_pilot.update(self.state_dir, apply)
        return outcome

    def _why_code_now(self, task_id: str) -> str | None:
        rows = self.snapshot_cache.data(fresh=True).get("tasks") or []
        return next((row["why"]["code"] for row in rows if row.get("id") == task_id and row.get("why")), None)

    def _still_allowed(self, started: Mapping[str, Any], action: str, task_id: str, ctx: Context) -> bool:
        """Read `pilot.json` and count the places again: the decision may be minutes old."""
        state, warning = store_pilot.load(self.state_dir)
        if warning or state["mode"] != started["mode"] or state["revision"] != started["revision"]:
            return False
        if not (domain_pilot.automatic(state) or (action == "merge" and task_id in state["merge_requests"])):
            return False
        if action not in ("start", "ci_fix"):
            return True
        running = pilot_facts.running_task_ids(ctx) | board_starts.starting_ids(self.state_dir)
        most, _ = pilot_facts.effective_max(state, task_context.task_config(ctx))
        return len(running - {task_id}) < most

    def _perform(
        self, action: str, task_id: str, ctx: Context, pilot_state: dict[str, Any],
    ) -> tuple[dict[str, Any], list[str]] | None:
        """Run the action, or None when it is no longer allowed. A merge or publish holds no click lock."""
        starting: str | None = None
        try:
            if action == "start":
                lead = pilot_state.get("lead") or None
                starting = board_starts.begin_start(self.state_dir, task_id, lead, ctx)
                self.snapshot_cache.invalidate()
            clicks = action in ("start", "resume", "ci_fix")
            with self.acting_lock if clicks else contextlib.nullcontext():
                if not self._still_allowed(pilot_state, action, task_id, ctx):
                    return None
                return app_pilot.execute_action(action, task_id, ctx, pilot_state)
        finally:
            if starting is not None:
                # Keep `why` as `ready_to_start` / `pilot_held` for Pilot retries & holds;
                # `start_failed` remains for a person's failed Start click on the board.
                board_starts.end_start(self.state_dir, starting, None)

    def _run_action(
        self,
        decision: domain_pilot.Decision,
        pilot_state: dict[str, Any],
        ctx: Context,
        at: str,
    ) -> None:
        revision = pilot_state["revision"]
        action = decision["action"]
        task_id = decision["task"]
        why_code = decision["why_code"]
        mode = str(pilot_state["mode"])
        assert task_id is not None

        with self._active_lock:
            self._active_action = (action, task_id)
        try:
            try:
                self.snapshot_cache.invalidate()  # the board shows the action while it runs
                done = self._perform(action, task_id, ctx, pilot_state)
                if done is None:
                    self.snapshot_cache.invalidate()
                    return
                data, warnings = done
            except FactoryError as exc:
                self.snapshot_cache.invalidate()
                if action == "merge" and (record := ctx.store.read_task(task_id)) and record["state"] == "done":
                    # What failed came after the merge (tidying up): the task was merged.
                    self._settle(action, task_id)
                    store_pilot.append_log(self.state_dir, _said({
                        "at": at, "mode": mode, "action": action, "task": task_id,
                        "outcome": "done", "code": why_code, "error": exc.message,
                    }, _done_msg(action, task_id)))
                    return
                if exc.code in _HOLD_CODES:
                    # A failed launch leaves the task somewhere else: the hold is on where it is now.
                    held_code = self._why_code_now(task_id) if exc.code == "lead_not_started" else why_code
                    self._hold_task(task_id, action, exc.message, held_code, at, revision)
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
                    }, _skip_msg(exc.code, task_id)))
                    return
                if exc.code in _WAIT_CODES:
                    self._last_wait_key = None
                    self._log_wait(_said({
                        "at": at, "mode": mode, "action": action, "task": task_id,
                        "outcome": "waiting", "code": exc.code, "error": exc.message,
                    }, say("{task} waits: {reason}", task=task_id,
                           reason=store_pilot.clean_line(exc.message) or "?")))
                    return
                outcome = self._record_failure(task_id, action, exc.message, why_code, revision)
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
                held = self._hold_task(task_id, action, reason, why_code, at, revision)
                err = store_pilot.clean_line(reason) or "?"
                store_pilot.append_log(self.state_dir, _said({
                    "at": at, "mode": mode, "action": action, "task": task_id,
                    "outcome": "held" if held else "failed", "code": why_code, "error": reason,
                }, say("{task} set aside: it needs you ({error})", task=task_id, error=err)
                   if held else _failed_msg(action, task_id, err)))
                return

            if action == "merge" and not data.get("merged"):
                if wait_reason := _merge_wait_reason(data):
                    self._log_wait(_said({
                        "at": at, "mode": mode, "action": action, "task": task_id,
                        "outcome": "waiting", "code": why_code, "error": wait_reason["text"],
                    }, say("{task} waits: {reason}", task=task_id, reason=wait_reason)))
                    return
                reason = str(data.get("next_step") or (warnings[-1] if warnings else "") or "not merged")
                outcome = self._record_failure(task_id, action, reason, why_code, revision)
                err = store_pilot.clean_line(reason) or "?"
                said = (say("{task} set aside: it needs you ({error})", task=task_id, error=err)
                        if outcome == "held" else _failed_msg(action, task_id, err))
                store_pilot.append_log(self.state_dir, _said({
                    "at": at, "mode": mode, "action": action, "task": task_id,
                    "outcome": outcome, "code": why_code, "error": reason,
                }, said))
                return

            if action == "merge" and data.get("already_merged"):
                self._settle(action, task_id)
                store_pilot.append_log(self.state_dir, _said({
                    "at": at, "mode": mode, "action": action, "task": task_id,
                    "outcome": "skipped", "code": why_code, "error": None,
                }, say("{task} was already merged.", task=task_id)))
                return

            self._settle(action, task_id)
            store_pilot.append_log(self.state_dir, _said({
                "at": at, "mode": mode, "action": action, "task": task_id,
                "outcome": "done", "code": why_code, "error": None,
            }, _done_msg(action, task_id)))
        finally:
            with self._active_lock:
                self._active_action = None
            self.snapshot_cache.invalidate()  # not running any more

    def tick(self) -> None:
        """Run one deterministic tick; catches all errors so the thread never dies silently."""
        at = clock.iso(_epoch_now())
        try:
            pilot_state, warning = store_pilot.load(self.state_dir)
            if warning:
                if warning != self._last_error_logged:
                    self._last_error_logged = warning
                    shown = store_pilot.clean_line(warning) or "?"
                    self._log_engine(say("The pilot cannot read its settings: {error}", error=shown), error=warning)
                self._record_tick(error=warning)
                return

            if not store_pilot.has_work(pilot_state):
                if pilot_state["mode"] == "copilot":
                    self._last_wait_key = None
                self._last_error_logged = None
                self._record_tick(error=None)
                return

            with self._heartbeat():
                self._decide_and_act(pilot_state, at)
            self._last_error_logged = None
            self._record_tick(error=None)
        except Exception as exc:  # noqa: BLE001 - engine thread must never die silently
            err = store_pilot.clean_line(f"{type(exc).__name__}: {exc}") or "unknown error"
            if err != self._last_error_logged:
                self._last_error_logged = err
                with contextlib.suppress(Exception):
                    self._log_engine(say("The pilot hit an error: {error}", error=err), error=err)
            with contextlib.suppress(Exception):
                self._record_tick(error=err)

    def _decide_and_act(self, pilot_state: dict[str, Any], at: str) -> None:
        mtime = self._pilot_mtime()
        if mtime != self._seen_mtime:  # a new mode or a continue: the board kept is older than it
            self._seen_mtime = mtime
            self.snapshot_cache.invalidate()
        snapshot = self.snapshot_cache.data(fresh=True, with_jobs=True)  # never decide on an old board
        ctx = Context(self.main_checkout, TaskStore(self.state_dir, {"via": "pilot"}))
        facts = app_pilot.facts_from_snapshot(
            snapshot, ctx, pilot_state, active_action=self.active_action(), at=at,
        )
        decision = domain_pilot.decide(facts, pilot_state, at)
        self._apply_stale_cleanup(decision)

        if decision["action"] == "none":
            self._maybe_log_waiting(pilot_state, decision)
            return
        self._run_action(decision, pilot_state, ctx, at)
