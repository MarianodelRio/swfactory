"""The runner keeps only the tail of the output in memory and masks the whole log."""

import sys
import time

import pytest

from swfactory.adapters import runner
from swfactory.core import system

# printed in two pieces, so that the command line itself does not hold a whole key
PRINT_KEY = "print('-----BEGIN '+'OPENSSH PRIVATE KEY-----\\nb3BlbnNzaC1rZXk\\n-----END OPENSSH PRIVATE KEY-----')"


def command(code: str) -> str:
    return f'"{sys.executable}" -c "{code}"'


@pytest.mark.integration
def test_output_in_memory_is_the_tail_and_the_log_has_all_of_it(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "TAIL_CHARS", 100)
    log = tmp_path / "out.log"
    done = runner.run(command("[print(i) for i in range(500)]"), tmp_path, "", log, 1)
    assert done.status == "passed" and len(done.output) <= 100 and done.output.endswith("499\n")
    assert "\n250\n" in log.read_text() and log.read_text().startswith("command: ")
    assert "exit code: 0" in log.read_text()


@pytest.mark.integration
def test_a_key_spanning_lines_is_masked_in_the_log(tmp_path):
    log = tmp_path / "out.log"
    runner.run(command(PRINT_KEY), tmp_path, "", log, 1)
    assert "b3BlbnNzaC1rZXk" not in log.read_text().split("--- output ---")[1]


@pytest.mark.integration
def test_an_interrupted_run_leaves_a_masked_log(tmp_path, monkeypatch):
    log = tmp_path / "out.log"

    def interrupted(*args, **kwargs):
        for _ in range(100):  # until the command's output has reached the log
            if "END OPENSSH" in log.read_text().partition("--- output ---")[2]:
                break
            time.sleep(0.05)
        raise KeyboardInterrupt

    monkeypatch.setattr(runner, "_wait", interrupted)
    with pytest.raises(KeyboardInterrupt):
        runner.run(command(PRINT_KEY + "; import sys, time; sys.stdout.flush(); time.sleep(30)"), tmp_path, "", log, 1)
    assert "b3BlbnNzaC1rZXk" not in log.read_text().split("--- output ---")[1]


@pytest.mark.parametrize("blank", ["", "   "])
def test_empty_or_blank_command_is_not_run(tmp_path, blank):
    done = runner.run(blank, tmp_path, "", tmp_path / "out.log", 1)
    assert done.status == "not_run" and "empty" in done.output


@pytest.mark.integration
def test_multiline_secret_spanning_the_tail_cut_is_masked_in_output(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "TAIL_CHARS", 55)
    log = tmp_path / "out.log"
    done = runner.run(command(PRINT_KEY), tmp_path, "", log, 1)
    assert done.status == "passed"
    assert "b3BlbnNzaC1rZXk" not in done.output


def test_child_env_replaces_and_unsets_case_insensitively_on_windows(monkeypatch):
    monkeypatch.setattr(system, "WINDOWS", True)
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setenv("KEEP_ME", "yes")
    env = runner._child_env({"path": "/custom", "Path": None})
    assert env is not None
    assert env["KEEP_ME"] == "yes"
    assert "PATH" not in env and "path" not in env and "Path" not in env

    env_set = runner._child_env({"path": "/custom"})
    assert env_set is not None
    assert env_set["path"] == "/custom"
    assert "PATH" not in env_set
