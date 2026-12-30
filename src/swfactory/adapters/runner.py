"""Run one check or acceptance command: no shell, bounded in time, its output saved as it arrives."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple, TextIO

from swfactory.core import system
from swfactory.core.output import redact_secrets

SECONDS_PER_MINUTE = 60
POLL_SECONDS = 0.1  # short waits keep Ctrl-C working on Windows
DRAIN_SECONDS = 5.0  # for the last output of a killed tree
TAIL_CHARS = 200_000  # of the output kept in memory; the log has all of it
OUTPUT_MARK = "\n--- output ---\n"


class Run(NamedTuple):
    status: str  # "passed" | "failed" | "not_run"
    output: str  # stdout and stderr as one, masked; why, when `not_run`
    timed_out: bool = False  # `failed` because it ran past its limit
    exit_code: int | None = None  # of a command that ended by itself


def _child_env(env: Mapping[str, str | None] | None) -> dict[str, str] | None:
    if not env:
        return None
    merged = dict(os.environ)
    for key, value in env.items():
        if system.WINDOWS:
            folded = key.casefold()
            for existing in [name for name in merged if name.casefold() == folded]:
                merged.pop(existing, None)
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = value
    return merged


def run(command: str, root: Path, subdir: str, log: Path, timeout_minutes: int,
        env: Mapping[str, str | None] | None = None) -> Run:
    """Run `command` (an argument list, never a shell) in `root/subdir` and write `log`: each line
    as it arrives, then the whole log again, masked as a whole (also when interrupted); `Run.output` is the
    tail of the output. `env` is added to this process's environment. After `timeout_minutes` the
    command and everything it started are killed and it is `failed`."""
    header = f"command: {command}\n" + (f"cwd: {subdir}\n" if subdir else "")
    if reason := system.shell_only(command):
        return _not_run(log, header, reason)
    if subdir and not (root / subdir).is_dir():
        return _not_run(log, header, f"cwd `{subdir}` is not a folder in {root}")
    with system.exit_on_termination():
        try:
            process = subprocess.Popen(
                system.command_line(command), cwd=root / subdir, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                env=_child_env(env), **system.own_group())
        except (ValueError, OSError) as exc:
            return _not_run(log, header, str(exc))
        try:
            timed_out = _follow(process, log, header, timeout_minutes * SECONDS_PER_MINUTE)
        except BaseException:
            system.kill_tree(process)
            raise
        finally:
            _remask(log)
    head, mark, body = log.read_text(encoding="utf-8", errors="replace").partition(OUTPUT_MARK)
    output = body[-TAIL_CHARS:]
    if timed_out:
        note = f"timed out after {timeout_minutes} minute{'s' if timeout_minutes != 1 else ''}\n"
        lead = "" if not body or body.endswith("\n") else "\n"
        output += lead + note
        body += lead + note
        status, result = "failed", ""
    else:
        status = "passed" if process.returncode == 0 else "failed"
        result = f"exit code: {process.returncode}\n"
    log.write_text(f"{head}{result}{mark}{body}", encoding="utf-8")
    return Run(status, output, timed_out, None if timed_out else process.returncode)


def _remask(log: Path) -> None:
    """The log was masked line by line as it arrived; mask it again as a whole (a key spans lines)."""
    try:
        log.write_text(redact_secrets(log.read_text(encoding="utf-8", errors="replace")), encoding="utf-8")
    except OSError:
        pass


def _follow(process: subprocess.Popen[str], log: Path, header: str, seconds: float) -> bool:
    """Copy the output to `log` while the command runs; whether it timed out.
    The command ends when it has exited and nothing it started still holds its output."""
    done = threading.Lock()  # held while writing, so nothing is written after we stop listening
    listening = True
    with log.open("w", encoding="utf-8") as handle:
        handle.write(redact_secrets(f"{header}\n--- output ---\n"))
        handle.flush()

        def read(stream: TextIO) -> None:
            for line in stream:
                with done:
                    if not listening:
                        return
                    handle.write(redact_secrets(line))
                    handle.flush()

        assert process.stdout is not None
        reader = threading.Thread(target=read, args=(process.stdout,), daemon=True)
        reader.start()
        try:
            timed_out = _wait(process, reader, time.monotonic() + seconds)
        finally:
            with done:
                listening = False
    if not reader.is_alive():  # closing under a blocked read would hang
        process.stdout.close()
    return timed_out


def _wait(process: subprocess.Popen[str], reader: threading.Thread, deadline: float) -> bool:
    """Wait for the command and its output, killing its tree at `deadline`; whether it did."""
    while reader.is_alive() or process.poll() is None:
        if time.monotonic() >= deadline:
            system.kill_tree(process)
            reader.join(DRAIN_SECONDS)
            process.wait()
            return True
        if reader.is_alive():
            reader.join(POLL_SECONDS)
        else:
            time.sleep(POLL_SECONDS)
    return False


def _not_run(log: Path, header: str, reason: str) -> Run:
    log.write_text(redact_secrets(f"{header}not run: {reason}\n"), encoding="utf-8")
    return Run("not_run", redact_secrets(reason))


def run_capture(command: list[str] | str, cwd: Path, timeout: float) -> tuple[int, str] | None:
    """Run `command` in `cwd` with `timeout` seconds, capturing stdout; None on error or timeout."""
    try:
        done = subprocess.run(command, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout)
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return None
    return done.returncode, done.stdout


def run_ready(command: str, cwd: Path, timeout: float,
              env: Mapping[str, str | None] | None = None) -> tuple[int | None, str]:
    """Run a readiness `command` in `cwd` with `timeout` seconds; `(returncode, outcome_or_reason)`."""
    try:
        done = subprocess.run(system.command_line(command), cwd=cwd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout, env=_child_env(env))
    except subprocess.TimeoutExpired:
        return None, f"timed out after {timeout:g} s"
    except (ValueError, OSError) as exc:
        return None, str(exc)
    if done.returncode == 0:
        return 0, ""
    return (done.returncode,
            f"exit code: {done.returncode}\n\n--- stdout ---\n{done.stdout}\n--- stderr ---\n{done.stderr}")
