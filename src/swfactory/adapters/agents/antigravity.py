"""Antigravity provider identity."""

from __future__ import annotations

from swfactory.adapters.agents.base import AgentProvider


class Antigravity(AgentProvider):
    """Antigravity (`agy`) provider."""

    name = "antigravity"
    label = "Antigravity"
    program = "agy"
    env_var = "SWFACTORY_ANTIGRAVITY"
