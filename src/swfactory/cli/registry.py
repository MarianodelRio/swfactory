"""Explicit ordered registry of all CLI commands and groups."""

from __future__ import annotations

from collections.abc import Iterator

from swfactory.cli import agent, board, design, env, idea, pilot, quick, repo, setup, task
from swfactory.cli.spec import Command, Group

REGISTRY: tuple[Command | Group, ...] = (
    setup.INSTALL_SKILL,
    setup.DOCTOR,
    setup.REPORT,
    setup.MODELS,
    setup.INIT,
    design.DESIGN,
    idea.IDEA,
    quick.QUICK,
    task.TASK,
    repo.MEMORY,
    repo.IMPROVE,
    env.ENV,
    repo.STATUS,
    repo.SYNC,
    repo.CHECK,
    agent.AGENT,
    agent.AGENT_EVENT,
    board.BOARD,
    pilot.PILOT,
)


def walk(nodes: tuple[Command | Group, ...]) -> Iterator[Command]:
    """Yield every `Command` in `nodes`, rejecting duplicate command names."""
    seen: set[str] = set()

    def _claim(name: str) -> None:
        if name in seen:
            raise ValueError(f"duplicate CLI command {name!r}")
        seen.add(name)

    def _visit(node: Command | Group) -> Iterator[Command]:
        if isinstance(node, Group):
            for child in node.commands:
                yield from _visit(child)
            return
        _claim(node.name)
        yield node

    for entry in nodes:
        yield from _visit(entry)


COMMANDS: dict[str, Command] = {c.name: c for c in walk(REGISTRY)}
