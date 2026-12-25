"""Hook event sink for `swfactory agent-event <event>`."""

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
    A provider's `handle_event` may return a dict to write as JSON on stdout."""
    try:
        from swfactory import runs
        from swfactory.adapters import agents as agent_providers
        from swfactory.adapters.agents.base import AgentProvider

        prefix, sep, rest = event.partition(".")
        provider = agent_providers.find(prefix) if sep else None
        if provider is not None:
            event_name = rest
        else:
            provider = AgentProvider()
            event_name = event

        run_id, root = os.environ.get(runs.RUN_VARIABLE, "").strip(), runs.root_from_env()
        if (not run_id or root is None) and event_name not in provider.answers_without_run:
            return  # nothing to record: the payload is not even read
        response = provider.handle_event(event_name, _read_payload(), root, run_id)
        if response is not None:
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()
    except BaseException:  # noqa: BLE001, S110 - nothing may escape, not even a bad pipe
        pass
