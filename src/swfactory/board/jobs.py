"""The board's GitHub and fetch work, in one background thread so that no poll waits for it."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from swfactory.app import sync
from swfactory.app.design import planning
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import merges as task_merges
from swfactory.app.task import remote_checks as task_remote_checks
from swfactory.app.task_context import Context
from swfactory.board import audit as board_audit
from swfactory.board import merges as board_merges
from swfactory.board import watch
from swfactory.core import system
from swfactory.store.state import State, TaskStore

MERGES_SECONDS = 60.0  # how often origin is fetched and merged tasks recorded


class Jobs:
    """Runs what is due, one run at a time. No timer: `poke` asks for a run (each computed board does),
    so nothing is asked while nobody looks. The thread skips the run when no check is due and no task
    file has changed since the last run. `on_change` is called after a run that brought something."""

    def __init__(self, main_checkout: Path, state_dir: Path, on_change: Callable[[], None] = lambda: None) -> None:
        self.main_checkout = main_checkout
        self.state_dir = state_dir
        self._on_change = on_change
        self._lock = threading.Lock()
        self._gate = threading.Lock()
        self._wake, self._stopping = threading.Event(), threading.Event()
        self._thread: threading.Thread | None = None
        self._merges_at = float("-inf")
        self._next_merges = float("-inf")
        self._next_watch = float("-inf")
        self._next_ci = float("-inf")
        self._seen: tuple[Any, ...] | None = None
        self._base: str | None = None  # asked to Orca with the merges, not on every run

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def poke(self) -> None:
        """Ask the jobs thread to look. The thread skips the run when nothing is due and no task file changed,
        so a board refresh only sets this event."""
        self._wake.set()

    def close(self, timeout: float = 5.0) -> None:
        """Stop after the job under way; a stuck one does not hold the exit."""
        self._stopping.set()
        self.poke()
        if self._thread:
            self._thread.join(timeout)

    def _loop(self) -> None:
        while True:
            self._wake.wait()
            self._wake.clear()
            if self._stopping.is_set():
                return
            if self._needs_run():
                self.run_due()

    def _needs_run(self) -> bool:
        """True when a merge fetch, a merge watch or a CI check is due, or a task file changed."""
        now = time.monotonic()
        with self._gate:
            if now > self._next_merges or now >= self._next_watch or now >= self._next_ci:
                return True
            seen = self._seen
        return self._task_stamp() != seen

    def _task_stamp(self) -> tuple[Any, ...]:
        """`(task, json stamp, events stamp)` for every recorded task. Stats only: no JSON parse."""
        root = self.state_dir
        return tuple(
            (task_id, system.file_stamp(root / f"{task_id}.json"), system.file_stamp(root / f"{task_id}.events.jsonl"))
            for task_id in TaskStore(root).task_ids()
        )

    def _remember(self, records: dict[str, State | None], stamp: tuple[Any, ...]) -> None:
        """The earliest time each kind of check is due again, and the task files `stamp` already saw.

        `stamp` is taken before `records` is read. A task written while CI is in flight must stay
        unseen: the due times below were computed from `records`, not from that newer file."""
        now = time.monotonic()
        root = str(self.state_dir)
        nxt_merges = self._merges_at + MERGES_SECONDS
        nxt_watch = board_merges.next_watch_due(root, records, now)
        nxt_ci = watch.next_ci_due(root, records, now)
        with self._gate:
            self._next_merges, self._next_watch, self._next_ci = nxt_merges, nxt_watch, nxt_ci
            self._seen = stamp

    def run_due(self) -> None:
        """Run the due jobs now; waits for a run already under way."""
        with self._lock:
            if self._run_due():
                self._on_change()  # under the lock: whoever waits for this run finds the board out of date

    def _run_due(self) -> bool:
        ctx = Context(self.main_checkout, TaskStore(self.state_dir, {"via": "board_sync"}))
        merges_due = time.monotonic() - self._merges_at > MERGES_SECONDS
        if merges_due:
            self._merges_at = time.monotonic()  # first, so that a failing job does not rerun at once
        elif self._base:
            ctx.use_base(self._base)
        tasks = task_catalog.catalog(ctx, sync=False)
        records = {task_id: ctx.store.read_task(task_id) for task_id in tasks}
        before = self._snapshot(ctx, records)

        # Recording a merge is a fact, not a decision: the one change the board makes on its own.
        if merges_due:
            self._run_job("sync.fetch", lambda: sync.fetch(self.main_checkout, self.state_dir, force=False))
        self._run_job("planning.close_approved_designers", lambda: planning.close_approved_designers(ctx))
        self._run_job("board_merges.watch_merges", lambda: board_merges.watch_merges(ctx, tasks, records)[1])
        if merges_due:
            self._run_job("task_merges.record_merges",
                          lambda: task_merges.record_merges(ctx, watched=board_merges.watched(ctx)))
            self._run_job("task_remote_checks.record_deploys", lambda: task_remote_checks.record_deploys(ctx))
        # Before the read: a task written while `after` is read, or while CI is in flight, must not
        # be stored as seen. The due times use this snapshot, so a newer stamp has to wake the next poke.
        stamp = self._task_stamp()
        after = {task_id: ctx.store.read_task(task_id) for task_id in tasks}  # what the jobs above recorded

        def fetch_ci() -> None:
            watch.fetch_ci(ctx, after)

        self._run_job("watch.fetch_ci", fetch_ci)
        self._base = ctx.known_base() or self._base
        self._remember(after, stamp)
        return self._snapshot(ctx, after) != before

    @staticmethod
    def _snapshot(ctx: Context, records: dict[str, State | None]) -> tuple[Any, ...]:
        root = str(ctx.store.root)
        return watch.results(root), board_merges.results(root), records

    def _run_job(self, name: str, fn: Callable[[], list[str] | None]) -> None:
        if self._stopping.is_set():
            return
        try:
            warnings = fn()
        except Exception as exc:  # noqa: BLE001 - a failing background job must not stop the board
            board_audit.log_failure(self.state_dir, name, f"{type(exc).__name__}: {exc}")
            return
        for warning in warnings or []:
            board_audit.log_failure(self.state_dir, name, warning)
