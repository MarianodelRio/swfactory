"""Explicit ordered registry of all CLI commands and groups."""

from __future__ import annotations

from collections.abc import Iterator

from swfactory.cli import agent, board, design, env, idea, legacy, quick, repo, setup
from swfactory.cli.spec import Command, Group, Legacy

REGISTRY: tuple[Command | Group | Legacy, ...] = (
    setup.INSTALL_SKILL,
    setup.DOCTOR,
    setup.REPORT,
    setup.MODELS,
    setup.INIT,
    design.DESIGN,
    idea.IDEA,
    quick.QUICK,
    legacy.TASK,
    repo.MEMORY,
    repo.IMPROVE,
    env.ENV,
    repo.STATUS,
    repo.SYNC,
    repo.CHECK,
    agent.AGENT,
    agent.AGENT_EVENT,
    board.BOARD,
)


def walk(nodes: tuple[Command | Group | Legacy, ...]) -> Iterator[Command]:
    """Yield every `Command` in `nodes`, rejecting duplicate command names."""
    seen: set[str] = set()

    def _claim(name: str) -> None:
        if name in seen:
            raise ValueError(f"duplicate CLI command {name!r}")
        seen.add(name)

    def _visit(node: Command | Group | Legacy) -> Iterator[Command]:
        if isinstance(node, Legacy):
            for name in node.handlers:
                _claim(name)
            return
        if isinstance(node, Group):
            for child in node.commands:
                yield from _visit(child)
            return
        _claim(node.name)
        yield node

    for entry in nodes:
        yield from _visit(entry)


COMMANDS: dict[str, Command] = {c.name: c for c in walk(REGISTRY)}
