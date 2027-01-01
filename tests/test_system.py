"""What differs between operating systems; Windows behavior is checked by simulating it here and
for real by the Windows CI job."""

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from swfactory.core import system
from swfactory.core.output import FactoryError


def test_tool_command_from_path_or_override(monkeypatch):
    monkeypatch.delenv("SWFACTORY_ORCA", raising=False)
    monkeypatch.setattr(system, "WINDOWS", False)
    assert system.tool_command("orca", "SWFACTORY_ORCA") == ["orca"]
    monkeypatch.setenv("SWFACTORY_ORCA", "/opt/orca/bin/orca")
    assert system.tool_command("orca", "SWFACTORY_ORCA") == ["/opt/orca/bin/orca"]
    monkeypatch.setenv("SWFACTORY_ORCA", json.dumps(["python", "fake orca"]))
    assert system.tool_command("orca", "SWFACTORY_ORCA") == ["python", "fake orca"]


@pytest.mark.parametrize("value", ["[not json", "[]", "[1, 2]"])
def test_invalid_override_is_a_usage_error(monkeypatch, value):
    monkeypatch.setenv("SWFACTORY_ORCA", value)
    with pytest.raises(FactoryError) as exc:
        system.tool_command("orca", "SWFACTORY_ORCA")
    assert exc.value.code == "invalid_override"


def test_on_windows_the_native_exe_wins_over_a_cmd_shim(monkeypatch):
    monkeypatch.delenv("SWFACTORY_ORCA", raising=False)
    monkeypatch.setattr(system, "WINDOWS", True)
    found = {"orca.exe": r"C:\Orca\bin\orca.exe", "orca": r"C:\npm\orca.cmd"}
    monkeypatch.setattr(system.shutil, "which", found.get)
    assert system.tool_command("orca", "SWFACTORY_ORCA") == [r"C:\Orca\bin\orca.exe"]
    del found["orca.exe"]
    assert system.tool_command("orca", "SWFACTORY_ORCA") == [r"C:\npm\orca.cmd"]


NPM_CMD = r"""@ECHO off
GOTO start
:find_dp0
SET dp0=%~dp0
EXIT /b
:start
SETLOCAL
CALL :find_dp0
IF EXIST "%dp0%\node.exe" (
  SET "_prog=%dp0%\node.exe"
) ELSE (
  SET "_prog=node"
)
endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  "%dp0%\node_modules\tool\bin\tool.js" %*
"""


@pytest.fixture
def npm_tool(tmp_path):
    """`tool`, installed as npm does on Windows; it prints its arguments."""
    script = tmp_path / "node_modules" / "tool" / "bin" / "tool.js"
    script.parent.mkdir(parents=True)
    script.write_text("console.log(JSON.stringify(process.argv.slice(2)))", encoding="utf-8")
    shim = tmp_path / "tool.cmd"
    shim.write_bytes(NPM_CMD.replace("\n", "\r\n").encode())
    return shim, script


def test_an_npm_shim_is_replaced_by_what_it_runs(monkeypatch, npm_tool):
    shim, script = npm_tool
    monkeypatch.setattr(system.shutil, "which", lambda name: "/bin/node" if name == "node" else None)
    assert system.npm_program(str(shim)) == ["/bin/node", str(script)]
    shim.with_name("node.exe").touch()
    assert system.npm_program(str(shim)) == [str(shim.with_name("node.exe")), str(script)]
    shim.write_text(r'"%~dp0\node_modules\tool\bin\tool.exe"   %*', encoding="utf-8")
    assert system.npm_program(str(shim)) == [str(shim)]  # what it names is not there: left as it is
    script.with_suffix(".exe").touch()
    assert system.npm_program(str(shim)) == [str(script.with_suffix(".exe"))]
    shim.write_text("@python tool.py %*", encoding="utf-8")  # not npm's
    assert system.npm_program(str(shim)) == [str(shim)]


@pytest.mark.integration
@pytest.mark.skipif(sys.platform != "win32" or not shutil.which("node"), reason="runs a real .cmd with node")
def test_a_program_installed_with_npm_gets_its_arguments_whole(monkeypatch, npm_tool):
    monkeypatch.setenv("PATH", str(npm_tool[0].parent) + os.pathsep + os.environ["PATH"])
    said = ["--settings", '{"a": "b & c"}', "50% | more\nlines"]
    command = system.tool_command("tool", "SWFACTORY_TOOL")
    system.check_batch_arguments(command, said)
    done = subprocess.run([*command, *said], capture_output=True, text=True, check=True)
    assert json.loads(done.stdout) == said


@pytest.mark.parametrize("arg", ['say "hi"', "a & b", "50%", "line\nbreak", "a | b", "a > b"])
def test_batch_shims_never_get_text_cmd_would_reinterpret(arg):
    with pytest.raises(FactoryError) as exc:
        system.check_batch_arguments([r"C:\npm\orca.cmd"], ["worktree", "set", "--comment", arg])
    assert exc.value.code == "unsafe_batch_arguments"
    system.check_batch_arguments([r"C:\Orca\orca.exe"], ["--comment", arg])  # a real program is fine


def test_check_commands_on_posix_are_split_like_a_shell(monkeypatch):
    monkeypatch.setattr(system, "WINDOWS", False)
    assert system.command_line('python -c "print(1)" tests/x.py') == ["python", "-c", "print(1)", "tests/x.py"]
    for blank in ("", "   "):
        with pytest.raises(ValueError):
            system.command_line(blank)


def test_check_commands_on_windows_keep_their_text(monkeypatch):
    monkeypatch.setattr(system, "WINDOWS", True)
    monkeypatch.setattr(system.shutil, "which", lambda name: r"C:\Program Files\Py\python.exe")
    line = system.command_line(r'python -c "print(1)" tests\x.py')
    assert line == r'"C:\Program Files\Py\python.exe" -c "print(1)" tests\x.py'  # backslashes kept
    with pytest.raises(ValueError):
        system.command_line("   ")


def test_same_path():
    assert system.same_path("/work/a/../repo", "/work/repo")
    assert not system.same_path("/work/repo", "/work/other")
    assert not system.same_path(None, "/work/repo")


def test_exclusive_lock_lets_one_holder_at_a_time(tmp_path):
    lock, inside, overlaps = tmp_path / "x.mutex", [0], []

    def hold():
        with system.exclusive_lock(lock):
            inside[0] += 1
            overlaps.append(inside[0])
            time.sleep(0.02)
            inside[0] -= 1

    threads = [threading.Thread(target=hold) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert overlaps == [1] * 5


def test_locks_follow_host_os_when_windows_flag_is_patched(tmp_path, monkeypatch):
    # Tests patch `system.WINDOWS` to emulate the other platform; the lock primitive must not follow it.
    monkeypatch.setattr(system, "WINDOWS", os.name != "nt")
    lock = tmp_path / "patched.mutex"
    with system.exclusive_lock(lock):
        with system.try_lock(tmp_path / "other.mutex") as acquired:
            assert acquired is True


@pytest.mark.integration
def test_process_calls_follow_host_os_when_windows_flag_is_patched(monkeypatch):
    # The same rule as the locks: signals and process probes use the real system's APIs.
    monkeypatch.setattr(system, "WINDOWS", os.name != "nt")
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], **system.own_group())
    try:
        assert system.process_start(child.pid) is not None
        system.kill_tree(child)
        assert child.wait(timeout=10) is not None
    finally:
        if child.poll() is None:
            child.kill()


def test_replace_retries_while_windows_says_the_file_is_busy(tmp_path, monkeypatch):
    monkeypatch.setattr(system, "WINDOWS", True)
    monkeypatch.setattr(system, "RETRY_SECONDS", 0)
    source, target = tmp_path / "new", tmp_path / "old"
    source.write_text("new")
    target.write_text("old")
    real, calls = os.replace, []

    def busy_twice(a, b):
        calls.append(1)
        if len(calls) <= 2:
            raise PermissionError("in use")
        real(a, b)

    monkeypatch.setattr(system.os, "replace", busy_twice)
    system.replace(source, target)
    assert target.read_text() == "new" and len(calls) == 3


def test_replace_does_not_hide_errors_elsewhere(tmp_path, monkeypatch):
    monkeypatch.setattr(system, "WINDOWS", False)
    monkeypatch.setattr(system.os, "replace", lambda a, b: (_ for _ in ()).throw(PermissionError("no")))
    with pytest.raises(PermissionError):
        system.replace(Path(tmp_path / "a"), Path(tmp_path / "b"))


def test_detached_process_options():
    options = system.detached()
    assert ("creationflags" in options) if system.WINDOWS else options == {"start_new_session": True}


def test_write_atomic_replaces_the_file_and_leaves_no_temp_file(tmp_path):
    target = tmp_path / "dir" / "state.json"
    target.parent.mkdir()
    system.write_atomic(target, "one")
    system.write_atomic(target, "two")
    assert target.read_text(encoding="utf-8") == "two"
    assert [path.name for path in target.parent.iterdir()] == ["state.json"]


def test_write_atomic_cleans_up_when_the_replace_fails(tmp_path, monkeypatch):
    def refuse(source, target):
        raise PermissionError("busy")

    (tmp_path / "dir").mkdir()
    monkeypatch.setattr(system, "replace", refuse)
    with pytest.raises(PermissionError):
        system.write_atomic(tmp_path / "dir" / "state.json", "x")
    assert list((tmp_path / "dir").iterdir()) == []


def test_process_start_is_stable_and_none_for_nothing():
    first = system.process_start(os.getpid())
    assert first and system.process_start(os.getpid()) == first
    assert system.process_alive(os.getpid(), first)
    assert not system.process_alive(os.getpid(), "not-the-start")  # the pid now belongs to someone else
    assert not system.process_alive(os.getpid(), None) and not system.process_alive(None, first)
    assert system.process_start(0) is None and system.process_start(-3) is None
    assert system.process_start(2**22 + 12345) is None


@pytest.mark.integration
def test_a_finished_process_is_not_alive():
    import subprocess
    import sys

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    start = system.process_start(child.pid)
    assert start and system.process_alive(child.pid, start)
    child.kill()
    child.wait()
    assert not system.process_alive(child.pid, start)


@pytest.mark.integration
@pytest.mark.skipif(os.name == "nt", reason="a zombie is a POSIX thing")
def test_a_zombie_is_dead():
    import subprocess
    import sys

    # It reads one line before it exits, so its start time is taken while it surely runs.
    child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.readline()"], stdin=subprocess.PIPE)
    start = system.process_start(child.pid)
    assert child.stdin is not None
    child.stdin.close()
    try:
        for _ in range(200):  # it exits, and stays a zombie until we wait for it
            if system.process_start(child.pid) is None:
                break
            time.sleep(0.05)
        assert system.process_start(child.pid) is None and start is not None
        assert not system.process_alive(child.pid, start)
    finally:
        child.wait()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_the_linux_start_token_survives_a_process_name_with_parentheses(tmp_path, monkeypatch):
    stat = "42 (a) b (c) S 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 98765 24 25"
    monkeypatch.setattr(system.Path, "read_bytes", lambda self: stat.encode())
    assert system._linux_process_start(42) == "98765"
    monkeypatch.setattr(system.Path, "read_bytes", lambda self: stat.replace(") S", ") Z").encode())
    assert system._linux_process_start(42) is None


def test_process_start_survives_a_probe_that_fails_or_times_out(monkeypatch):
    import subprocess

    def slow(pid):
        raise subprocess.TimeoutExpired("ps", 5)

    monkeypatch.setattr(system, "_linux_process_start", slow)
    monkeypatch.setattr(system, "_ps_process_start", slow)
    monkeypatch.setattr(system, "_windows_process_start", slow)
    assert system.process_start(os.getpid()) is None


def test_caching_process_starts_memoizes_within_scope_only(monkeypatch):
    probes = []
    monkeypatch.setattr(system, "_linux_process_start", lambda pid: probes.append(pid) or f"start-{pid}")
    monkeypatch.setattr(system, "_ps_process_start", lambda pid: probes.append(pid) or f"start-{pid}")
    monkeypatch.setattr(system, "_windows_process_start", lambda pid: probes.append(pid) or f"start-{pid}")

    with system.caching_process_starts():
        assert system.process_start(10) == "start-10"
        assert system.process_start(10) == "start-10"
        assert system.process_alive(10, "start-10")
        assert not system.process_alive(10, "other")
        assert probes == [10]

    # Outside the scope or in a new scope, it probes again
    assert system.process_start(10) == "start-10"
    assert probes == [10, 10]

    with pytest.raises(RuntimeError), system.caching_process_starts():
        assert system.process_start(20) == "start-20"
        raise RuntimeError("boom")
    assert system.process_start(20) == "start-20"
    assert probes == [10, 10, 20, 20]


def _busy_for(monkeypatch, times: int) -> list[Path]:
    """Path.read_text raises PermissionError `times` times (Windows: a writer is replacing the file)."""
    calls: list[Path] = []
    real = Path.read_text

    def read_text(self, *args, **kwargs):
        calls.append(self)
        if len(calls) <= times:
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(system, "RETRY_SECONDS", 0)
    return calls


def test_read_text_waits_while_windows_reports_the_file_busy(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    path.write_text('{"a": 1}', encoding="utf-8")
    monkeypatch.setattr(system, "WINDOWS", True)
    calls = _busy_for(monkeypatch, 2)
    assert system.read_text(path) == '{"a": 1}'
    assert len(calls) == 3


def test_read_text_gives_up_after_the_retries_and_at_once_elsewhere(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(system, "WINDOWS", True)
    calls = _busy_for(monkeypatch, system.RETRIES)
    with pytest.raises(PermissionError):
        system.read_text(path)
    assert len(calls) == system.RETRIES

    monkeypatch.setattr(system, "WINDOWS", False)
    calls.clear()
    with pytest.raises(PermissionError):
        system.read_text(path)
    assert len(calls) == 1
