"""Base class for coding agent provider adapters."""

from __future__ import annotations

from typing import Any

from swfactory import system


class AgentProvider:
    """Identity of one coding agent provider (defaults = 'nothing')."""

    name: str = ""
    label: str = ""
    program: str = ""
    env_var: str = ""

    def command(self) -> list[str]:
        """The command prefix for running this provider, honoring its env override."""
        return system.tool_command(self.program, self.env_var)

    def probe_version(self, timeout: float = 3.0) -> dict[str, Any]:
        """Whether the provider program is installed and its `--version`."""
        return system.probe_version(self.program, self.env_var, timeout)
