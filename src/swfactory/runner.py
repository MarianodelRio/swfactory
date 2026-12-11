"""Run one check or acceptance command: no shell, bounded in time, its output saved as it arrives."""

from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path
from typing import NamedTuple, TextIO

from swfactory import system
from swfactory.output import mask_secrets

SECONDS_PER_MINUTE = 60
POLL_SECONDS = 0.1  # short waits keep Ctrl-C working on Windows
DRAIN_SECONDS = 5.0  # for the last output of a killed tree


class Run(NamedTuple):
    status: str  # "passed" | "failed" | "not_run"
    output: str  # stdout and stderr as one, masked; why, when `not_run`
    timed_out: bool = False  # `failed` because it ran past its limit
    exit_code: int | None = None  # of a command that ended by itself


def run(command: str, root: Path, subdir: str, log: Path, timeout_minutes: int) -> Run:
    """Run `command` (an argument list, never a shell) in `root/subdir` and write `log`: each line
    as it arrives, then the whole output again, masked as a whole. After `timeout_minutes` the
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
                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", **system.own_group())
        except (ValueError, OSError) as exc:
            return _not_run(log, header, str(exc))
        try:
            output, timed_out = _follow(process, log, header, timeout_minutes * SECONDS_PER_MINUTE)
        except BaseException:
            system.kill_tree(process)
            raise
    if timed_out:
        if output and not output.endswith("\n"):
            output += "\n"
        output += f"timed out after {timeout_minutes} minute{'s' if timeout_minutes != 1 else ''}\n"
        status, result = "failed", ""
    else:
        status = "passed" if process.returncode == 0 else "failed"
        result = f"exit code: {process.returncode}\n"
    output = mask_secrets(output)
    log.write_text(mask_secrets(f"{header}{result}\n--- output ---\n") + output, encoding="utf-8")
    return Run(status, output, timed_out, None if timed_out else process.returncode)


def _follow(process: subprocess.Popen[str], log: Path, header: str, seconds: float) -> tuple[str, bool]:
    """Copy the output to `log` while the command runs; (the whole output, whether it timed out).
    The command ends when it has exited and nothing it started still holds its output."""
    lines: list[str] = []
    done = threading.Lock()  # held while writing, so nothing is written after we stop listening
    listening = True
    with log.open("w", encoding="utf-8") as handle:
        handle.write(mask_secrets(f"{header}\n--- output ---\n"))
        handle.flush()

        def read(stream: TextIO) -> None:
            for line in stream:
                with done:
                    if not listening:
                        return
                    lines.append(line)
                    handle.write(mask_secrets(line))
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
    return "".join(lines), timed_out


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
    log.write_text(mask_secrets(f"{header}not run: {reason}\n"), encoding="utf-8")
    return Run("not_run", mask_secrets(reason))
