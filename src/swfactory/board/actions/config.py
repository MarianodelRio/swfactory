"""Board actions of ⚙ Config: the repository's `git.cleanup` and this computer's agents."""

from __future__ import annotations

from swfactory.app.task_context import Context
from swfactory.board.actions.spec import AGENT, REVIEWER, Action, Params, Result, agent, required_flag
from swfactory.store import config as store_config
from swfactory.store import pilot as store_pilot


def _set_config(p: Params, ctx: Context) -> Result:
    return store_config.set_git_cleanup(ctx.main_checkout, ctx.store.root, p["git_cleanup"])


CONFIG_SET = Action(
    route="/api/config",
    fields=(required_flag("git_cleanup"),),
    handler=_set_config,
    examples=({"git_cleanup": True}, {"git_cleanup": False}),
)


def _set_agents(p: Params, ctx: Context) -> Result:
    state = store_pilot.set_agents(ctx.store.root, p["lead"], p["reviewer"])
    return {"lead": state["lead"], "reviewer": state["reviewer"]}, []


AGENTS_SET = Action(
    route="/api/config/agents",
    fields=(agent("lead"), agent("reviewer")),
    handler=_set_agents,
    examples=({"lead": AGENT, "reviewer": REVIEWER}, {"lead": None, "reviewer": None}),
)
