"""Claude Code provider identity."""

from __future__ import annotations

from swfactory.adapters.agents.base import AgentProvider


class Claude(AgentProvider):
    """Claude Code (`claude`) provider."""

    name = "claude"
    label = "Claude"
    program = "claude"
    env_var = "SWFACTORY_CLAUDE"
