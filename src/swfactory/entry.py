"""The `swfactory` program's entry point.

Agent hooks call `swfactory agent-event <event>` on every tool use, so that one command must start
fast: it is handled here, with the few modules it needs, before the whole CLI is imported. Every
other command goes to `cli.run`.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
from typing import Any

MAX_PAYLOAD = 1 << 20  # a hook's JSON is never read past 1 MiB


def _read_payload() -> dict[str, Any]:
    if sys.stdin.isatty():
        return {}
    with contextlib.suppress(ValueError):
        payload: object = json.loads(sys.stdin.buffer.read(MAX_PAYLOAD).decode("utf-8", "replace"))
        if isinstance(payload, dict):
            return payload
    return {}


def agent_event(event: str) -> None:
    """Record a hook event in the run named by SWFACTORY_RUN. Silent and never failing: a hook that
    prints reaches the agent's context, and one that fails disturbs the agent.
    `antigravity.PreToolUse` is the one exception: it always answers `{...}` on stdout."""
    try:
        if event == "antigravity.PreToolUse":
            from swfactory import antigravity

            sys.stdout.write(json.dumps(antigravity.pre_tool_use(_read_payload())) + "\n")
            sys.stdout.flush()
            return
        from swfactory import runs

        run_id, root = os.environ.get(runs.RUN_VARIABLE, "").strip(), runs.root_from_env()
        if not run_id or root is None:
            return
        payload = _read_payload()
        if event.startswith("antigravity."):
            from swfactory import antigravity

            antigravity.record_event(root, run_id, event.removeprefix("antigravity."), payload)
            return
        runs.record_event(root, run_id, event, payload)
    except BaseException:  # noqa: BLE001, S110 - nothing may escape, not even a bad pipe
        pass


def run() -> None:
    argv = sys.argv[1:]
    if len(argv) == 2 and argv[0] == "agent-event":
        agent_event(argv[1])
        sys.exit(0)
    from swfactory.cli import run as cli_run

    cli_run()
