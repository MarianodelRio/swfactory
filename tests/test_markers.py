"""The `unit` / `integration` / `platform` marks of the suite (set in conftest)."""

import multiprocessing
import socketserver
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import PLATFORM_MODULES


def test_every_platform_module_exists():
    here = Path(__file__).parent
    assert sorted(name for name in PLATFORM_MODULES if not (here / f"{name}.py").is_file()) == []


@pytest.mark.parametrize("start", [
    lambda: subprocess.run([sys.executable, "-c", ""]),
    lambda: multiprocessing.Process().start(),
    lambda: socketserver.TCPServer(("127.0.0.1", 0), socketserver.BaseRequestHandler),
], ids=["subprocess", "multiprocessing", "server"])
def test_a_unit_test_cannot_start_a_process_or_a_server(request, unit_guard, start):
    assert request.node.get_closest_marker("unit")
    with pytest.raises(AssertionError, match="mark it integration"):
        start()
    unit_guard.clear()  # caught on purpose: the guard must not fail this test at its end
