"""Registry of terminal openers (and later workspace hosts).

Kept separate from `terminals` and `orca` so neither depends on the other (`test_structure`
forbids import cycles).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from swfactory import orca, terminals
from swfactory.terminals import TerminalOpener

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
