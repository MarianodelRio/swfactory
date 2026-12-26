"""Port for a workspace host: what a host adds around a plain Git worktree."""

from __future__ import annotations

from pathlib import Path
from typing import Any


class WorkspaceHost:
    """What a workspace host does beyond plain Git worktrees (default: no-op)."""

    name: str = ""

    def usable(self, min_version: str | None = None) -> bool:
        """Whether this host is available for use."""
        return False

    def register_repo(self, main: Path) -> list[str]:
        """Register `main` so the host shows its Git-created worktrees."""
        return []

    def update_card(
        self,
        path: Path,
        task_id: str,
        title: str,
        state: str,
        detail: str | None,
        discover: bool = False,
    ) -> list[str]:
        """Update the host's card for the workspace at `path`."""
        return []

    def link_pull_request(self, path: Path, number: int) -> list[str]:
        """Link pull request `number` to the workspace at `path`."""
        return []

    def open_url(self, url: str, main: Path) -> bool:
        """Open `url` in the host's own browser/view for `main`, if supported."""
        return False

    def accounts(self) -> dict[str, Any]:
        """Host-managed agent accounts and their usage, or {} when unsupported."""
        return {}
