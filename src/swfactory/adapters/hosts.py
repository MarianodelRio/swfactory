"""Registry of terminal openers and workspace hosts.

Kept separate from `terminals`, `workspace_host`, and `orca` so none depends on another
(`test_structure` forbids import cycles).
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from swfactory.adapters import orca, terminals
from swfactory.adapters.terminals import TerminalOpener
from swfactory.adapters.workspace_host import WorkspaceHost
from swfactory.core.output import FactoryError

LEGACY_OPENER = "orca"

# Tried before the operating system's own terminals when `[terminal] open = "auto"`.
AUTO_FIRST: tuple[type[TerminalOpener], ...] = (orca.OrcaTerminal,)

# Every known opener in choice order (matches `[terminal] open` validation).
NAMED: tuple[type[TerminalOpener], ...] = (
    orca.OrcaTerminal,
    terminals.Manual,
    *(type(o) for group in terminals.ORDER.values() for o in group),
    terminals.Tmux,
)

_BY_NAME: dict[str, type[TerminalOpener]] = {cls.name: cls for cls in NAMED}
_OS_OPENER_NAMES: frozenset[str] = frozenset(terminals.names())


def opener_names() -> list[str]:
    """Every registered opener name, in choice order."""
    return [cls.name for cls in NAMED]


def opener(name: str, settings: Mapping[str, Any] | None = None) -> TerminalOpener | None:
    """Instantiate the registered opener `name`, or None when `name` is unknown."""
    cls = _BY_NAME.get(name)
    return cls(settings) if cls is not None else None


def is_os_opener(name: str) -> bool:
    """Whether `name` is one of the operating system openers in `terminals`."""
    return name in _OS_OPENER_NAMES


HOSTS: tuple[WorkspaceHost, ...] = (orca.OrcaHost(),)


def host(name: str) -> WorkspaceHost | None:
    """Return the registered workspace host named `name`, or None when unknown."""
    for candidate in HOSTS:
        if candidate.name == name:
            return candidate
    return None


def usable_hosts(min_version: str | None = None) -> list[WorkspaceHost]:
    """Every registered workspace host that is currently usable."""
    return [candidate for candidate in HOSTS if candidate.usable(min_version)]


def register_repo(main: Path, min_version: str | None = None) -> list[str]:
    """Register `main` with every usable workspace host; failures are warnings."""
    warnings: list[str] = []
    for candidate in usable_hosts(min_version):
        warnings += candidate.register_repo(main)
    return warnings


def update_card(
    path: Path,
    task_id: str,
    title: str,
    state: str,
    detail: str | None,
    discover: bool = False,
) -> list[str]:
    """Update the task card on every usable workspace host; failures are warnings."""
    warnings: list[str] = []
    for candidate in usable_hosts():
        warnings += candidate.update_card(path, task_id, title, state, detail, discover=discover)
    return warnings


def link_pull_request(path: Path, number: int) -> list[str]:
    """Link pull request `number` on every usable workspace host; failures are warnings."""
    warnings: list[str] = []
    for candidate in usable_hosts():
        warnings += candidate.link_pull_request(path, number)
    return warnings


def open_url(url: str, main: Path) -> tuple[str | None, list[str]]:
    """Open `url` in the first usable workspace host that succeeds; returns `(host_name, warnings)`."""
    warnings: list[str] = []
    for candidate in usable_hosts():
        try:
            if candidate.open_url(url, main):
                return candidate.name, warnings
        except FactoryError as exc:
            warnings.append(f"{exc.message}; opening the system browser")
    return None, warnings


def accounts() -> dict[str, Any]:
    """The first non-empty accounts map a workspace host gives, or {}. Every host is asked, not only the usable
    ones: `accounts()` answers {} by itself when its host cannot say (Orca only needs to be installed)."""
    for candidate in HOSTS:
        found = candidate.accounts()
        if found:
            return found
    return {}
