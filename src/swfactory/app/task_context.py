"""What every task operation needs: the context (main checkout, store, base branch), the config, where
agents open, the task's workspace and its attempts."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, cast

from swfactory.adapters import hosts, terminals
from swfactory.app import workspaces
from swfactory.app.agents import spawn
from swfactory.app.task import freshness
from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.domain.records import Attempt, RunSetup, RunSubject
from swfactory.store import config, runs
from swfactory.store.state import State, TaskStore, now


class Context:
    """What computing task states needs: the main checkout (owner of the approved changes and the
    shared state) and the base branch, worked out once and only when a dependency needs it."""

    def __init__(self, main_checkout: Path, store: TaskStore) -> None:
        self.main_checkout = main_checkout
        self.changes_dir = main_checkout / ".factory" / "changes"
        self.store = store
        self._base: str | None = None
        self._base_error: str | None = None
        self._accounts: dict[str, Any] | None = None
        self._config: dict[str, Any] | None = None

    def config(self) -> dict[str, Any]:
        """The repository's `.factory/config.toml`, read once per Context."""
        if self._config is None:
            self._config = config.load_config(self.main_checkout / ".factory" / "config.toml")
        return self._config

    def accounts(self) -> dict[str, Any]:
        """Host-managed accounts and their usage, read once; {} when no usable host can say."""
        if self._accounts is None:
            self._accounts = hosts.accounts()
        return self._accounts

    def use_accounts(self, accounts: dict[str, Any]) -> None:
        self._accounts = accounts

    def use_base(self, base: str) -> None:
        self._base = base

    def base(self) -> str | None:
        if self._base is None and self._base_error is None:
            try:
                cfg = self.config()
                self._base = workspaces.base_branch(self.main_checkout, cfg["git"].get("base"))
            except FactoryError as exc:
                self._base_error = exc.message
        return self._base

    def base_or_raise(self) -> str:
        """The base branch, or the error that says why it is not known."""
        if (base := self.base()) is None:
            raise FactoryError("base_branch_unknown", self.base_error(), EXIT_PRECONDITION)
        return base

    def known_base(self) -> str | None:
        """The base branch if it was already read; never asks Orca."""
        return self._base

    def known_accounts(self) -> dict[str, Any] | None:
        """Host-managed accounts if they were already read; never asks a host."""
        return self._accounts

    def base_error(self) -> str:
        return self._base_error or ""


def task_config(ctx: Context) -> dict[str, Any]:
    return ctx.config()


def min_version(ctx: Context) -> str:
    """The Orca version the config requires."""
    return str(task_config(ctx)["orca"]["min_version"])


def opener(ctx: Context, prefer: str | None = None) -> terminals.TerminalOpener:
    """Where agents open (`[terminal] open`); `prefer` is the opener of an earlier run, kept while usable."""
    return spawn.resolve(str(task_config(ctx)["terminal"]["open"]), min_version(ctx), prefer)


def orca_in_use(ctx: Context) -> bool:
    """Whether agents open in Orca (so its model catalog is the one to read, and its accounts apply)."""
    try:
        return opener(ctx).name == "orca"
    except FactoryError:
        return False


def workspace_path(record: State) -> Path:
    ws = record["workspace"]
    assert ws is not None
    return workspaces.path_of(ws)


def freshness_judge(record: State, cfg: dict[str, Any],
                    ctx: Context) -> Callable[..., freshness.Decision] | None:
    """`freshness.decide` for this task's branch as it is now; None without a workspace or base to ask."""
    base = ctx.base()
    if base is None or not record.get("workspace"):
        return None
    cwd = workspace_path(record)
    return freshness.judge(base, cwd, cfg) if cwd.is_dir() else None


def short_id(task_id: str) -> str:
    """How a task is named in a terminal tab: `12.1`; ids before 2.0 in full."""
    return task_id.removeprefix("CHG-") if "." in task_id else task_id


def set_attempt(ctx: Context, task_id: str, fields: Mapping[str, Any], event: str,
                 drop: tuple[str, ...] = ()) -> None:
    def apply(state: State) -> State:
        attempt = cast(dict[str, Any], state["attempts"][-1])
        attempt.update(fields)
        for key in drop:
            attempt.pop(key, None)
        return state

    ctx.store.update_task(task_id, apply, event)


def new_attempt(number: int) -> Attempt:
    return {
        "id": number,
        "agent": None,
        "reviewer": None,
        "model": None,
        "effort": None,
        "reviewer_model": None,
        "reviewer_effort": None,
        "run": None,
        "started_at": now(),
        "ended_at": None,
        "result": None,
    }


def setup_for(task_id: str, record: State, ctx: Context) -> RunSetup | None:
    """The setup hook the next agent run of this workspace must run before it starts, or None when there is
    no hook or it already succeeded (by a run, or by `task setup`)."""
    command = workspaces.hook(ctx.main_checkout, task_config(ctx), "setup")
    workspace = record.get("workspace")
    setup_info = workspace.get("setup") if workspace else None
    if not command or not workspace or (setup_info.get("exit_code") if setup_info else None) == 0:
        return None
    subject: RunSubject = {"kind": "task", "id": task_id}
    here = workspace_path(record)
    if any((setup := r.get("setup")) is not None and setup.get("exit_code") == 0
           and workspaces.same_folder(Path(r["cwd"]), here)
           for r in runs.list_runs(ctx.store.root, subject)):
        return None
    env = workspaces.hook_env(ctx.main_checkout, workspace_path(record), str(workspace["branch"]),
                              task_config(ctx), task_id)
    return {"command": command, "env": env, "exit_code": None, "at": None}
