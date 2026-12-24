"""Codex provider identity."""

from __future__ import annotations

from swfactory.adapters.agents.base import AgentProvider


class Codex(AgentProvider):
    """Codex (`codex`) provider."""

    name = "codex"
    label = "Codex"
    program = "codex"
    env_var = "SWFACTORY_CODEX"
