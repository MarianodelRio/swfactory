"""Board action for updating repository config (`git.cleanup`)."""

from __future__ import annotations

from swfactory.app.task_context import Context
from swfactory.board.actions.spec import Action, Params, Result, required_flag
from swfactory.store import config as store_config


def _set_config(p: Params, ctx: Context) -> Result:
    return store_config.set_git_cleanup(ctx.main_checkout, ctx.store.root, p["git_cleanup"])


CONFIG_SET = Action(
    route="/api/config",
    fields=(required_flag("git_cleanup"),),
    handler=_set_config,
    examples=({"git_cleanup": True}, {"git_cleanup": False}),
)
