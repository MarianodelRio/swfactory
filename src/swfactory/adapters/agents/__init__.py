"""Registry of coding agent providers."""

from __future__ import annotations

from swfactory.adapters.agents.antigravity import Antigravity
from swfactory.adapters.agents.base import AgentProvider
from swfactory.adapters.agents.claude import Claude
from swfactory.adapters.agents.codex import Codex
from swfactory.adapters.agents.grok import Grok
from swfactory.core.output import EXIT_USAGE, FactoryError

PROVIDERS: tuple[AgentProvider, ...] = (Claude(), Codex(), Antigravity(), Grok())
_BY_NAME: dict[str, AgentProvider] = {provider.name: provider for provider in PROVIDERS}

__all__ = ["AgentProvider", "PROVIDERS", "find", "get", "names"]


def names() -> tuple[str, ...]:
    """Registered provider names in canonical order."""
    return tuple(provider.name for provider in PROVIDERS)


def find(name: str) -> AgentProvider | None:
    """Return the provider registered under `name`, or None if unknown."""
    return _BY_NAME.get(name)


def get(name: str) -> AgentProvider:
    """Return the provider registered under `name`, or raise FactoryError('unknown_provider')."""
    provider = find(name)
    if provider is None:
        raise FactoryError("unknown_provider", f"unknown agent provider '{name}'", EXIT_USAGE)
    return provider
