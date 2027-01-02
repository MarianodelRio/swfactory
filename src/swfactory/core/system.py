"""What differs between Linux, macOS and Windows: file locks, atomic replace, finding and running
external programs, comparing paths, starting a detached process and stopping a process tree.
Everything else is platform-neutral."""

from __future__ import annotations

import contextlib
import contextvars
import functools
import importlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from swfactory.core.output import EXIT_USAGE, FactoryError

# Behaviour tests may emulate on the other platform (command parsing, retries). A call to an API that
# exists only on one system (locks, signals, process probes) checks `sys.platform` instead: mypy narrows
# on it, and a test that patches `WINDOWS` cannot send the call to an API that is not there.
WINDOWS = sys.platform == "win32"
# Characters that cmd.exe interprets inside the arguments of a .cmd/.bat file.
BATCH_UNSAFE = set('\r\n"%^&|<>!')
RETRY_SECONDS = 0.02
RETRIES = 250  # about 5 s: Windows refuses to replace a file another process has open
_process_starts: contextvars.ContextVar[dict[int, str | None] | None] = contextvars.ContextVar(
    "process_starts", default=None,
)


@contextlib.contextmanager
def caching_process_starts() -> Iterator[None]:
    """Memoise `process_start` and `process_alive` by pid for the duration of one refresh."""
    token = _process_starts.set({})
    try:
        yield
    finally:
        _process_starts.reset(token)


def powershell(argv: list[str]) -> str:
    """One PowerShell command: `& 'program' 'arg' ...` (single quotes, doubled inside)."""
    quotes = {ord(c): c * 2 for c in "'\u2018\u2019\u201a\u201b"}  # PowerShell treats the curly ones as quotes
    return "& " + " ".join("'" + part.translate(quotes) + "'" for part in argv)


def _win_lock(handle: Any, *, unlock: bool = False) -> None:
    msvcrt: Any = importlib.import_module("msvcrt")
    handle.seek(0)
    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK if unlock else msvcrt.LK_NBLCK, 1)


def _posix_lock(handle: Any, *, blocking: bool = True, unlock: bool = False, shared: bool = False) -> None:
    fcntl: Any = importlib.import_module("fcntl")
    if unlock:
        flag = fcntl.LOCK_UN
    else:
        mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        flag = mode if blocking else mode | fcntl.LOCK_NB
    fcntl.flock(handle, flag)


@contextlib.contextmanager
def exclusive_lock(path: Path) -> Iterator[None]:
    """Hold an exclusive lock on `path` (created if needed), blocking until it is free. The file
    is only a lock: nothing reads it, so Windows' mandatory byte locks get in nobody's way."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        if sys.platform == "win32":
            while True:
                try:
                    _win_lock(handle)
                    break
                except OSError:
                    time.sleep(RETRY_SECONDS)
            try:
                yield
            finally:
                _win_lock(handle, unlock=True)
        else:
            _posix_lock(handle)
            try:
                yield
            finally:
                _posix_lock(handle, unlock=True)


@contextlib.contextmanager
def try_lock(path: Path) -> Iterator[bool]:
    """`exclusive_lock` without waiting: yields whether the lock on `path` was free, and holds it
    for the block if it was. The OS releases it when the process dies."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        held = True
        if sys.platform == "win32":
            try:
                _win_lock(handle)
            except OSError:
                held = False
            try:
                yield held
            finally:
                if held:
                    _win_lock(handle, unlock=True)
        else:
            try:
                _posix_lock(handle, blocking=False)
            except BlockingIOError:
                held = False
            try:
                yield held
            finally:
                if held:
                    _posix_lock(handle, unlock=True)


def lock_held(path: Path) -> bool | None:
    """POSIX: whether an exclusive `flock` is held on `path` (non-blocking shared lock on a read-only
    open), or None if `path` does not exist or cannot be probed (and always None on Windows)."""
    if sys.platform == "win32":
        return None
    try:
        with path.open("rb") as handle:
            try:
                _posix_lock(handle, blocking=False, shared=True)
            except BlockingIOError:
                return True
            _posix_lock(handle, unlock=True)
            return False
    except OSError:
        return None


def replace(source: Path, target: Path) -> None:
    """`os.replace`, retried while Windows reports the target busy (a reader has it open)."""
    for attempt in range(RETRIES):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if not WINDOWS or attempt == RETRIES - 1:
                raise
            time.sleep(RETRY_SECONDS)


def read_text(path: Path) -> str:
    """`path`'s UTF-8 text, retried while Windows reports it busy (a writer is replacing it right now)."""
    attempt = 0
    while True:
        try:
            return path.read_text(encoding="utf-8")
        except PermissionError:
            attempt += 1
            if not WINDOWS or attempt == RETRIES:
                raise
            time.sleep(RETRY_SECONDS)


def temp_file(directory: Path, text: str, newline: str | None = None) -> Path:
    """A new hidden file in `directory` holding `text`, flushed to disk; `newline` as in `open`."""
    fd, name = tempfile.mkstemp(dir=directory, prefix=".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline=newline) as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
    return Path(name)


def write_atomic(path: Path, text: str, *, newline: str | None = None, keep_mode: bool = False) -> None:
    """Write `text` to `path` so a reader sees the old file or the new one, never half of it. With
    `keep_mode`, the new file keeps the permissions of the one it replaces."""
    tmp = temp_file(path.parent, text, newline)
    try:
        if keep_mode and path.exists():
            os.chmod(tmp, path.stat().st_mode & 0o7777)
        replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def tool_command(name: str, override_variable: str) -> list[str]:
    """How to run the CLI `name` (orca, gh): the environment variable `override_variable` (a path,
    or a JSON list of a program and its arguments), else `name` from PATH. On Windows a native
    `.exe` wins over a `.cmd` shim, and an npm shim is replaced by what it runs."""
    override = os.environ.get(override_variable, "").strip()
    if override:
        if override.startswith("["):
            try:
                command = json.loads(override)
            except ValueError as exc:
                raise FactoryError("invalid_override", f"{override_variable} is not a JSON list: {exc}",
                                   EXIT_USAGE) from exc
            if not (isinstance(command, list) and command and all(isinstance(p, str) for p in command)):
                raise FactoryError("invalid_override", f"{override_variable} must list a program and its "
                                   "arguments", EXIT_USAGE)
            return list(command)
        return [override]
    if WINDOWS:
        return npm_program(shutil.which(f"{name}.exe") or shutil.which(name) or name)
    return [name]


# The last line of the `.cmd` npm and pnpm write for a program: what it runs, beside the `.cmd` itself.
NPM_SHIM = re.compile(r'"%(?:dp0%|~dp0)\\?([^"%]+\.(js|mjs|cjs|exe))"\s+%\*', re.IGNORECASE)


def npm_program(program: str) -> list[str]:
    """What an npm `.cmd` shim runs (`node <script>` or an `.exe`), so its arguments never go through cmd.exe,
    which would misread the quotes of the agents' hooks and prompts; anything else, as it is."""
    if not program.lower().endswith(".cmd"):
        return [program]
    try:
        found = NPM_SHIM.search(Path(program).read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return [program]
    folder = Path(program).parent
    target = folder.joinpath(*found[1].split("\\")) if found else None
    if found is None or target is None or not target.is_file():
        return [program]
    if found[2].lower() == "exe":
        return [str(target)]
    node = folder / "node.exe"
    runner = str(node) if node.is_file() else shutil.which("node")
    return [runner, str(target)] if runner else [program]


# A dotted number with, at most, a well-known pre-release tag: never free text after it.
VERSION_NUMBER = re.compile(r"\d+(?:\.\d+)+(?:-(?:alpha|beta|rc|dev|pre|preview)(?:\.?\d+)?)?")


def parse_version(text: str) -> str:
    """The first version-like number in a tool's `--version` output ("git version 2.43.0" ->
    "2.43.0"), else "unknown": raw output is never returned (it may hold paths or secrets)."""
    found = VERSION_NUMBER.search(text)
    return found.group(0) if found else "unknown"


def probe_version(name: str, override_variable: str | None = None, timeout: float = 3.0) -> dict[str, Any]:
    """Whether the program `name` (claude, codex, uv, ...) is installed and its version, from
    `<name> --version` only: it never starts a session. `override_variable` defaults to
    SWFACTORY_<NAME>. Answers {"found": bool, "version": str | None}; the version is "timeout"
    when the program did not answer in `timeout` seconds."""
    command = tool_command(name, override_variable or f"SWFACTORY_{name.upper()}")
    if not shutil.which(command[0]):
        return {"found": False, "version": None}
    try:
        check_batch_arguments(command, ["--version"])
        done = subprocess.run([*command, "--version"], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return {"found": True, "version": "timeout"}
    except (OSError, FactoryError):
        return {"found": False, "version": None}
    return {"found": True, "version": parse_version(done.stdout or done.stderr) if done.returncode == 0 else None}


def check_batch_arguments(command: list[str], args: list[str]) -> None:
    """Refuse to pass text that cmd.exe would reinterpret to a `.cmd`/`.bat` program."""
    if not command[0].lower().endswith((".cmd", ".bat")):
        return
    if any(BATCH_UNSAFE & set(arg) for arg in args):
        message = (f"{command[0]} is a batch file, and cmd.exe would misread these arguments; "
                   "point the override variable at the program's .exe instead")
        raise FactoryError("unsafe_batch_arguments", message, EXIT_USAGE)


def tool_output(command: list[str], args: list[str], timeout: float = 3.0) -> str | None:
    """stdout of `command` plus `args`, or None when the program is missing, fails, or times out.

    The same rules as `probe_version`: it does not start an agent session. Callers pass a read-only
    subcommand such as `models`."""
    if not command or not shutil.which(command[0]):
        return None
    try:
        check_batch_arguments(command, args)
        done = subprocess.run([*command, *args], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, stdin=subprocess.DEVNULL)
    except (subprocess.TimeoutExpired, OSError, FactoryError):
        return None
    if done.returncode != 0:
        return None
    return done.stdout


def command_line(command: str) -> list[str] | str:
    """A configured check or acceptance command, ready for `subprocess.run` without a shell. On
    POSIX it is split like a shell would; on Windows the program is resolved on PATH (so `.exe`
    and `.cmd` work) and the rest is left for the program to parse, as Windows does."""
    if not WINDOWS:
        tokens = shlex.split(command)
        if not tokens:
            raise ValueError("empty command")
        return tokens
    text = command.strip()
    tokens = shlex.split(text, posix=False)
    if not tokens:
        raise ValueError("empty command")
    program = tokens[0].strip('"')
    found = shutil.which(program) or program
    return subprocess.list2cmdline([found]) + text[len(tokens[0]):]


# Words a shell would act on. Without one they reach the program as plain arguments.
SHELL_ONLY_OPERATORS = ("&&", "||", ";", "|", ">", ">>", "<", "&")
# One word of a command as written, quotes and escapes included, so a quoted operator keeps them.
RAW_WORD = r"""(?:\\.|"(?:\\.|[^"\\])*"|'[^']*'|[^\s"'\\])+"""
RAW_WORD_WINDOWS = r"""(?:"[^"]*"|'[^']*'|[^\s"'])+"""  # `\` is a path separator there


def shell_only(command: str) -> str | None:
    """Why a check command can never run without a shell (it starts with `cd`, or has an unquoted
    shell operator as a word of its own), or None. An unparseable command is None: running it
    reports the problem."""
    try:
        shlex.split(command, posix=not WINDOWS)
    except ValueError:
        return None
    words = re.findall(RAW_WORD_WINDOWS if WINDOWS else RAW_WORD, command)
    found = "cd" if words[:1] == ["cd"] else next((w for w in words if w in SHELL_ONLY_OPERATORS), None)
    if found is None:
        return None
    return f"uses `{found}`: checks run without a shell; move it to a Makefile target or script, or set `cwd`"


def is_terminal(fd: int) -> bool:
    """Whether `fd` is a terminal a person types in. On Windows `isatty` is also true for the NUL
    device, so a console must answer GetConsoleMode too."""
    if not os.isatty(fd):
        return False
    if sys.platform != "win32":
        return True
    import ctypes
    import msvcrt
    from ctypes import wintypes

    mode = wintypes.DWORD()
    try:
        return bool(kernel32().GetConsoleMode(msvcrt.get_osfhandle(fd), ctypes.byref(mode)))
    except OSError:
        return False


def process_start(pid: int) -> str | None:
    """A token that stays the same for one process's life and differs for a process that reuses its
    pid (its start time), or None if no such process runs. A zombie counts as gone. Never raises."""
    if not isinstance(pid, int) or pid <= 0:
        return None
    memo = _process_starts.get()
    if memo is not None and pid in memo:
        return memo[pid]
    try:
        if sys.platform == "win32":
            start = _windows_process_start(pid)
        elif sys.platform.startswith("linux"):
            start = _linux_process_start(pid)
        else:
            start = _ps_process_start(pid)
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):  # ps may time out
        start = None
    if memo is not None:
        memo[pid] = start
    return start


def _linux_process_start(pid: int) -> str | None:
    data = Path(f"/proc/{pid}/stat").read_bytes().decode("utf-8", "replace")
    fields = data[data.rindex(")") + 2:].split()  # the name before it may hold spaces and parentheses
    if fields[0] in ("Z", "X"):
        return None
    return fields[19]  # field 22: start time in clock ticks since boot


def _ps_process_start(pid: int) -> str | None:
    """macOS and the other Unixes: `ps` gives the state and the start time (to the second)."""
    done = subprocess.run(["ps", "-o", "stat=,lstart=", "-p", str(pid)], capture_output=True, text=True,
                          env={**os.environ, "LC_ALL": "C"}, timeout=5)
    state, _, started = done.stdout.strip().partition(" ")
    if done.returncode != 0 or not started.strip() or state.startswith("Z"):
        return None
    return " ".join(started.split())


@functools.cache
def kernel32() -> Any:
    """The Windows kernel library with the signature of every call swfactory makes, so handles are
    never cut to 32 bits. One shared instance (it keeps the last error per thread)."""
    if sys.platform != "win32":
        raise OSError("the Windows kernel library exists only on Windows")
    import ctypes
    from ctypes import wintypes

    library = ctypes.WinDLL("kernel32", use_last_error=True)
    handle, dword, boolean = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL
    filetime = ctypes.POINTER(wintypes.FILETIME)
    signatures: dict[str, tuple[Any, list[Any]]] = {
        "OpenProcess": (handle, [dword, boolean, dword]),
        "CloseHandle": (boolean, [handle]),
        "GetProcessTimes": (boolean, [handle, filetime, filetime, filetime, filetime]),
        "GetExitCodeProcess": (boolean, [handle, ctypes.POINTER(dword)]),
        "CreateJobObjectW": (handle, [ctypes.c_void_p, wintypes.LPCWSTR]),
        "SetInformationJobObject": (boolean, [handle, ctypes.c_int, ctypes.c_void_p, dword]),
        "AssignProcessToJobObject": (boolean, [handle, handle]),
        "TerminateJobObject": (boolean, [handle, ctypes.c_uint]),
        "GenerateConsoleCtrlEvent": (boolean, [dword, dword]),
        "SetConsoleCtrlHandler": (boolean, [ctypes.c_void_p, boolean]),
        "GetConsoleMode": (boolean, [handle, ctypes.POINTER(dword)]),
    }
    for name, (result, arguments) in signatures.items():
        function = getattr(library, name)
        function.restype, function.argtypes = result, arguments
    return library


def _windows_process_start(pid: int) -> str | None:
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    kernel = kernel32()
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        created, ended, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
        if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(ended),
                                      ctypes.byref(kernel_time), ctypes.byref(user_time)):
            return None
        code = wintypes.DWORD()
        if kernel.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value != 259:  # STILL_ACTIVE
            return None  # it ended, but a handle somewhere keeps its pid listed
        return str((created.dwHighDateTime << 32) | created.dwLowDateTime)
    finally:
        kernel.CloseHandle(handle)


def process_alive(pid: int | None, start: str | None) -> bool:
    """Whether the process `pid` that started at `start` (from `process_start`) still runs: a
    different start token means the pid now belongs to someone else."""
    if not pid or start is None:
        return False
    return process_start(pid) == start


def same_path(first: Any, second: Any) -> bool:
    """Whether two paths given as text name the same place (Windows: any case, either slash)."""
    if not first or not second:
        return False
    return path_key(first) == path_key(second)


def path_key(path: Any) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def resolved_key(path: Path) -> str:
    """`path_key` after resolving symlinks. A missing path resolves as far as it can; a symlink loop or
    another resolution error falls back to `path_key(path)` (strict first: Windows does not raise on a
    loop when it is not strict)."""
    try:
        return path_key(path.resolve(strict=True))
    except FileNotFoundError:
        pass
    except (OSError, RuntimeError):
        return path_key(path)
    try:
        return path_key(path.resolve())
    except (OSError, RuntimeError):
        return path_key(path)


def detached() -> dict[str, Any]:
    """`subprocess.Popen` options for a background process that outlives the command starting it."""
    if sys.platform == "win32":
        return {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def own_group() -> dict[str, Any]:
    """`subprocess.Popen` options for a child whose whole tree `kill_tree` can stop."""
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def kill_tree(process: subprocess.Popen[Any]) -> None:
    """Kill a child started with `own_group` and every process it started."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True)
        process.kill()
    else:
        # macOS answers EPERM, not "no such process", for a group left with only dead members.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)


@contextlib.contextmanager
def exit_on_termination() -> Iterator[None]:
    """Turn SIGTERM and SIGHUP into SystemExit, so cleanup runs: a child in its own group does
    not get the signals sent to ours. An ignored signal (`nohup`) stays ignored."""
    def stop(number: int, frame: object) -> None:
        raise SystemExit(128 + number)

    previous: dict[int, Any] = {}
    if threading.current_thread() is threading.main_thread():
        for name in ("SIGTERM", "SIGHUP"):
            number = getattr(signal, name, None)
            if number is not None and signal.getsignal(number) == signal.SIG_DFL:
                previous[number] = signal.signal(number, stop)
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


LIST_SECONDS = 5.0  # how long a folder's listing is reused while its mtime does not change
CACHED_PATHS = 4096  # a cache of folders or files that grows past this starts over
_listings: dict[Path, tuple[int, float, list[Path], list[Path]]] = {}


def listing(folder: Path) -> tuple[list[Path], list[Path]]:
    """(folders, files) in `folder`; empty when it cannot be read."""
    try:
        changed = folder.stat().st_mtime_ns
        cached = _listings.get(folder)
        if cached and cached[0] == changed and time.monotonic() - cached[1] < LIST_SECONDS:
            return cached[2], cached[3]
        folders: list[Path] = []
        files: list[Path] = []
        with os.scandir(folder) as entries:
            for entry in entries:
                (folders if entry.is_dir() else files).append(folder / entry.name)
    except OSError:
        _listings.pop(folder, None)
        return [], []
    if len(_listings) > CACHED_PATHS:
        _listings.clear()
    _listings[folder] = (changed, time.monotonic(), folders, files)
    return folders, files


def file_stamp(path: Path) -> tuple[int, int] | None:
    """`(mtime_ns, size)` of `path`, or None when it cannot be stat'd."""
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def iter_tail_lines(path: Path, chunk_size: int = 65536) -> Iterator[bytes]:
    """Yield non-empty lines of `path` from end to start without reading the whole file."""
    with path.open("rb") as handle:
        end = handle.seek(0, os.SEEK_END)
        tail = b""
        while end > 0:
            step = min(chunk_size, end)
            start = end - step
            handle.seek(start)
            buf = handle.read(step) + tail
            end = start
            parts = buf.split(b"\n")
            tail, lines = (parts[0], parts[1:]) if start > 0 else (b"", parts)
            for raw in reversed(lines):
                if raw:
                    yield raw
