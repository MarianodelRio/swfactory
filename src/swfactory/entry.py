"""The `swfactory` program's entry point.

Agent hooks call `swfactory agent-event <event>` on every tool use, so that one command must start
fast: it is handled here, with the few modules it needs, before the whole CLI is imported. Every
other command goes to `cli.dispatch.run`.
"""

from __future__ import annotations

import sys


def run() -> None:
    argv = sys.argv[1:]
    if len(argv) == 2 and argv[0] == "agent-event":
        from swfactory.app.agents.events import agent_event

        agent_event(argv[1])
        sys.exit(0)
    from swfactory.cli.dispatch import run as cli_run

    cli_run()
