"""Helpers for the launcher tests: runs wired to the fake agent, and `swfactory` as a child process."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from swfactory import runs

FAKE_AGENT = Path(__file__).parent / "fakes" / "agent"


def fake_environment(state: Path, **extra: str) -> dict[str, str]:
    """An environment where claude and codex are the fake agent and stopping takes one second at most."""
    program = json.dumps([sys.executable, str(FAKE_AGENT)])
    return {**os.environ, "SWFACTORY_CLAUDE": program, "SWFACTORY_CODEX": program, "SWFACTORY_STATE": str(state),
            "SWFACTORY_STOP_GRACE": "1", "PYTHONIOENCODING": "utf-8", **extra}


def make_run(state: Path, cwd: Path, provider: str = "claude", **fields: Any) -> dict[str, Any]:
    run = runs.create(state, {"kind": "task", "id": "CHG-0012-01"}, "lead", provider, "do the work", str(cwd),
                      "12.1 · lead", "opus", "high")
    return runs.update(state, run["id"], lambda r: r.update(fields)) if fields else run


def agent_command(run_id: str) -> list[str]:
    return [sys.executable, "-m", "swfactory", "agent", "run", "--run", run_id]


def run_to_end(state: Path, run_id: str, timeout: float = 60, **env: str) -> subprocess.CompletedProcess[str]:
    """`swfactory agent run` without a terminal, until it ends."""
    return subprocess.run(agent_command(run_id), env=fake_environment(state, **env), capture_output=True, text=True,
                          encoding="utf-8", timeout=timeout, stdin=subprocess.DEVNULL)


def wait_for(condition: Callable[[], Any], timeout: float = 30, what: str = "the condition") -> Any:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if value := condition():
            return value
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


def wait_for_status(state: Path, run_id: str, status: str, timeout: float = 30) -> dict[str, Any]:
    return wait_for(lambda: (r := runs.read(state, run_id)) and r["status"] == status and r, timeout,
                    f"{run_id} to be {status}")
