"""The only module that runs terminal programs (wt, gnome-terminal, osascript, xdotool, ...).

An opener puts an agent's command in a terminal window or tab the person can see and type in,
without Orca. Always argument lists, never a shell string, with one exception: AppleScript's
`do script` takes a command string, so the macOS opener builds it with `shlex.join`/`shlex.quote`
and passes it to `osascript` as a script argument, never spliced into the script text.

Rules every opener follows:
- `available()` only looks (`shutil.which`, the platform): a terminal is never run to probe it
  (`x-terminal-emulator --version` opens a window).
- `open()` starts the terminal detached, with the caller's environment, and never waits for it, so
  it works from a background process (the board server) and the window outlives the caller.
- `focus()` is best effort and returns False when the platform cannot.

Raises FactoryError with these codes (all EXIT_UNAVAILABLE):
- terminal_unavailable: no terminal program was found (the message says what to install).
- no_graphical_session (Linux): neither DISPLAY nor WAYLAND_DISPLAY is set.
- terminal_failed: the terminal program could not be started or refused the request.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol

from swfactory.core import system
from swfactory.core.output import EXIT_UNAVAILABLE, FactoryError, mask_secrets

WINDOWS_TERMINAL_WINDOW = "swfactory"
OSASCRIPT_TIMEOUT = 20.0
XDOTOOL_TIMEOUT = 5.0
# Windows only; getattr keeps this importable (and typed) elsewhere.
DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0x8)
CREATE_NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x10)
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
AUTOMATION_DENIED = "-1743"

# Seams for tests: nothing in the suite opens a real window.
which: Callable[[str], str | None] = shutil.which


def platform() -> str:
    """`linux`, `darwin` or `win32` (sys.platform, so a test can pretend)."""
    return sys.platform


def spawn(argv: list[str], cwd: Path | None = None, **options: object) -> int:
    """Start `argv` in the background and return its pid. On POSIX its stdio is detached and it gets its
    own session, so the terminal outlives us even when our caller kills our process group as we exit (an
    agent's tool runner does); a thread reaps the child so a long-lived caller leaves no zombie."""
    extra: dict[str, object] = dict(options)
    if sys.platform != "win32":
        extra.update(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        extra.setdefault("start_new_session", True)
    try:
        process = subprocess.Popen(argv, cwd=cwd, **extra)  # type: ignore[call-overload]
    except OSError as exc:
        raise FactoryError("terminal_failed", f"could not start {argv[0]}: {exc}", EXIT_UNAVAILABLE) from exc
    threading.Thread(target=process.wait, daemon=True).start()
    return int(process.pid)


def run(argv: list[str], timeout: float) -> tuple[int, str]:
    """Run a short helper (osascript, xdotool) and return (exit code, stdout, or stderr when it failed)."""
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)
    return done.returncode, (done.stdout if done.returncode == 0 else done.stderr or done.stdout).strip()


class TerminalOpener:
    """Base class for terminal openers (OS terminals, Orca, manual)."""

    name: str = ""
    label: str = ""

    def __init__(self, settings: Mapping[str, Any] | None = None) -> None:
        self.settings = settings

    def available(self) -> bool:
        return False


    def open(self, title: str, cwd: Path, argv: list[str], key: str) -> str | None:
        """Open `argv` in `cwd` in a new terminal window or tab titled `title`. `key` is a stable id
        (the run id). Returns a reference for `focus`, or None when this opener cannot focus."""
        raise NotImplementedError

    def require(self) -> None:
        """Raise the specific `FactoryError` when this opener cannot be used."""
        if not self.available():
            raise FactoryError(
                "terminal_unavailable",
                f"the terminal '{self.name}' is not available here",
                EXIT_UNAVAILABLE,
                next=open_choices_hint(),
            )

    def focus(self, ref: str) -> bool:
        return False

    def close(self, ref: str) -> bool:
        return False

    def opened_message(self) -> str:
        return f"it opened in {self.label}"

    def conversation_message(self) -> str:
        return f"answer its questions in the {self.label} it opened in"


class Opener(Protocol):
    name: str

    def available(self) -> bool: ...

    def open(self, title: str, cwd: Path, argv: list[str], key: str) -> str | None: ...

    def focus(self, ref: str) -> bool: ...


class Manual(TerminalOpener):
    """No terminal is opened: the person runs the command (`command_line`) wherever they like (SSH, tmux,
    an IDE's terminal). Nothing to focus."""

    name = "manual"
    label = "your own terminal"

    def available(self) -> bool:
        return True

    def open(self, title: str, cwd: Path, argv: list[str], key: str) -> str | None:
        return None


def command_line(argv: list[str]) -> str:
    """`argv` as one line to paste in the person's shell: quoted for POSIX shells, and on Windows the PowerShell
    form `& 'program' 'arg' ...` (PowerShell is the default shell; `cmd` does not run it)."""
    if platform() == "win32":
        return system.powershell(argv)  # PowerShell is the default shell: the call operator `&`
    return shlex.join(argv)


def failed(message: str) -> FactoryError:
    return FactoryError("terminal_failed", mask_secrets(message), EXIT_UNAVAILABLE)


# --- Windows ---------------------------------------------------------------------------------


def escape_wt(text: str) -> str:
    """`;` separates wt's commands; `\\;` is a literal one (Windows Terminal command line docs)."""
    return text.replace(";", "\\;")


class WindowsTerminal(TerminalOpener):
    """One named Windows Terminal window (`wt -w swfactory`), one tab per agent. wt can focus a tab
    only by its index, which we cannot know once tabs are closed or moved, so `focus` is False."""

    name = "windows-terminal"
    label = "Windows Terminal"

    def available(self) -> bool:
        return platform() == "win32" and which("wt") is not None

    def command(self, title: str, cwd: Path, argv: list[str]) -> list[str]:
        return ["wt", "-w", WINDOWS_TERMINAL_WINDOW, "new-tab", "--title", escape_wt(title),
                "--suppressApplicationTitle", "-d", escape_wt(str(cwd)), *(escape_wt(a) for a in argv)]

    def open(self, title: str, cwd: Path, argv: list[str], key: str) -> str | None:
        spawn(self.command(title, cwd, argv), None, creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP)
        return None


class Console(TerminalOpener):
    """A plain console window per agent (always there on Windows), for a PC without Windows Terminal."""

    name = "console"
    label = "a console window"

    def available(self) -> bool:
        return platform() == "win32"

    def open(self, title: str, cwd: Path, argv: list[str], key: str) -> str | None:
        return str(spawn(argv, cwd, creationflags=CREATE_NEW_CONSOLE | CREATE_NEW_PROCESS_GROUP))


# --- macOS -----------------------------------------------------------------------------------

# Terminal.app cannot add a tab from a script without GUI scripting (it needs the Accessibility
# permission), so each agent gets its own window. Arguments arrive through `argv`, never in the text.
OPEN_SCRIPT = (
    "on run argv",
    'tell application "Terminal"',
    "do script (item 1 of argv)",
    "set custom title of selected tab of front window to (item 2 of argv)",
    "return id of front window",
    "end tell",
    "end run",
)
FOCUS_SCRIPT = (
    "on run argv",
    'tell application "Terminal"',
    "set index of window id (item 1 of argv as integer) to 1",
    "activate",
    "end tell",
    "end run",
)


def osascript(lines: tuple[str, ...], *args: str) -> list[str]:
    command = ["osascript"]
    for line in lines:
        command += ["-e", line]
    return [*command, *args]


class MacTerminal(TerminalOpener):
    """Terminal.app through `osascript`. The first use asks the person to let the calling program
    control Terminal (Automation permission); until they accept, osascript fails with -1743."""

    name = "macos-terminal"
    label = "Terminal.app"

    def available(self) -> bool:
        return platform() == "darwin" and which("osascript") is not None

    def open(self, title: str, cwd: Path, argv: list[str], key: str) -> str | None:
        command = f"cd {shlex.quote(str(cwd))} && exec {shlex.join(argv)}"
        code, out = run(osascript(OPEN_SCRIPT, command, title), OSASCRIPT_TIMEOUT)
        if code != 0:
            if AUTOMATION_DENIED in out:
                raise failed("macOS blocked the terminal: allow this program to control Terminal in System "
                             "Settings > Privacy & Security > Automation, then try again")
            raise failed(f"osascript could not open Terminal: {out}")
        return out if out.isdigit() else None

    def focus(self, ref: str) -> bool:
        return ref.isdigit() and run(osascript(FOCUS_SCRIPT, ref), OSASCRIPT_TIMEOUT)[0] == 0


# --- Linux -----------------------------------------------------------------------------------


def x11_focus(match: list[str], role: str | None = None) -> bool:
    """Activate the visible X11 window found by the `xdotool search` arguments `match`; with
    `role`, only one whose WM_WINDOW_ROLE (read with xprop) is `role`. False on Wayland or when
    nothing matches."""
    if not os.environ.get("DISPLAY") or which("xdotool") is None:
        return False
    code, out = run(["xdotool", "search", "--onlyvisible", *match], XDOTOOL_TIMEOUT)
    ids = [line for line in out.splitlines() if line.isdigit()] if code == 0 else []
    if role is not None:
        if which("xprop") is None:
            return False
        ids = [i for i in ids if role in run(["xprop", "-id", i, "WM_WINDOW_ROLE"], XDOTOOL_TIMEOUT)[1]]
    return bool(ids) and run(["xdotool", "windowactivate", ids[-1]], XDOTOOL_TIMEOUT)[0] == 0


def _require_graphical_session() -> None:
    if platform() == "linux" and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        raise FactoryError("no_graphical_session", "there is no graphical session (DISPLAY and WAYLAND_DISPLAY "
                           "are not set), so no terminal window can be opened", EXIT_UNAVAILABLE,
                           next="run swfactory from a desktop session, not over plain SSH")


class LinuxTerminal(TerminalOpener):
    """A terminal found by its program name. Subclasses say how to ask it for a window."""

    name = ""
    label = ""
    program = ""
    # The window class `xdotool` can search by; the title is the fallback key.
    window_class = ""

    def available(self) -> bool:
        return platform() == "linux" and which(self.program) is not None

    def require(self) -> None:
        _require_graphical_session()
        super().require()

    def command(self, title: str, cwd: Path, argv: list[str], key: str) -> list[str]:
        raise NotImplementedError

    def ref(self, title: str, key: str) -> str | None:
        return f"name:{title}"

    def open(self, title: str, cwd: Path, argv: list[str], key: str) -> str | None:
        spawn(self.command(title, cwd, argv, key), cwd)
        return self.ref(title, key)

    def focus(self, ref: str) -> bool:
        kind, _, value = ref.partition(":")
        if kind == "role":
            return x11_focus(["--class", self.window_class], role=value)
        if kind == "name":
            return x11_focus(["--name", "^" + re.escape(value) + "$"])
        return False


class Ptyxis(LinuxTerminal):
    """`--tab` joins the most recent window of the running instance; no way to focus it from outside."""

    name = "ptyxis"
    label = "Ptyxis"
    program = "ptyxis"

    def command(self, title: str, cwd: Path, argv: list[str], key: str) -> list[str]:
        return ["ptyxis", "--tab", f"--title={title}", f"--working-directory={cwd}", "--", *argv]

    def ref(self, title: str, key: str) -> str | None:
        return None


class GnomeTerminal(LinuxTerminal):
    """One window per agent: a separate invocation cannot add a tab to an existing window. The window
    role (`swfactory-<key>`) survives title changes the agent makes, so it is the key to focus it."""

    name = "gnome-terminal"
    label = "GNOME Terminal"
    program = "gnome-terminal"
    window_class = "gnome-terminal"

    def command(self, title: str, cwd: Path, argv: list[str], key: str) -> list[str]:
        return ["gnome-terminal", "--window", f"--role=swfactory-{key}", f"--title={title}",
                f"--working-directory={cwd}", "--", *argv]

    def ref(self, title: str, key: str) -> str | None:
        return f"role:swfactory-{key}"


class Konsole(LinuxTerminal):
    """`-p tabtitle=` sets the tab's title; `-e` takes the rest of the line as the command."""

    name = "konsole"
    label = "Konsole"
    program = "konsole"

    def command(self, title: str, cwd: Path, argv: list[str], key: str) -> list[str]:
        return ["konsole", "--new-tab", "--workdir", str(cwd), "-p", f"tabtitle={title}", "-e", *argv]


class Xfce4Terminal(LinuxTerminal):
    name = "xfce4-terminal"
    label = "Xfce Terminal"
    program = "xfce4-terminal"

    def command(self, title: str, cwd: Path, argv: list[str], key: str) -> list[str]:
        return ["xfce4-terminal", "--tab", f"--title={title}", f"--working-directory={cwd}", "-x", *argv]


class XTerminalEmulator(LinuxTerminal):
    """Debian's alternatives link: whatever terminal the system chose. Only `-e` is common to them."""

    name = "x-terminal-emulator"
    label = "the system terminal"
    program = "x-terminal-emulator"

    def command(self, title: str, cwd: Path, argv: list[str], key: str) -> list[str]:
        return ["x-terminal-emulator", "-e", *argv]

    def ref(self, title: str, key: str) -> str | None:
        return None


class Xterm(LinuxTerminal):
    name = "xterm"
    label = "xterm"
    program = "xterm"

    def command(self, title: str, cwd: Path, argv: list[str], key: str) -> list[str]:
        return ["xterm", "-T", title, "-e", *argv]


# --- tmux ------------------------------------------------------------------------------------

TMUX_SESSION = "swfactory"
TMUX_TIMEOUT = 10.0
TMUX_ENV_VARS = ("CLAUDE_CONFIG_DIR", "CODEX_HOME")  # paths only: never secrets on a command line


def _tmux_env_args() -> list[str]:
    names = sorted({k for k in os.environ if k.startswith("SWFACTORY_") or k in TMUX_ENV_VARS})
    args: list[str] = []
    for name in names:
        args.extend(["-e", f"{name}={os.environ[name]}"])
    return args


def _parse_tmux_ref(ref: str) -> tuple[str, str] | None:
    pid, sep, window_id = ref.strip().partition(":")
    if sep and pid.isdigit() and window_id.startswith("@") and window_id[1:].isdigit():
        return pid, window_id
    return None


def _tmux_same_server(pid: str) -> bool:
    code, out = run(["tmux", "display-message", "-p", "#{pid}"], TMUX_TIMEOUT)
    return code == 0 and out.strip() == pid


class Tmux(TerminalOpener):
    """A tmux window in the current session (when `$TMUX` is set) or in a detached `swfactory`
    session. The ref is `<server_pid>:<window_id>` so a restarted server never matches."""

    name = "tmux"
    label = "tmux"

    def available(self) -> bool:
        return which("tmux") is not None


    def open(self, title: str, cwd: Path, argv: list[str], key: str) -> str | None:
        env_args = _tmux_env_args()
        tail = ["-P", "-F", "#{pid}:#{window_id}", "-n", title, "-c", str(cwd), *env_args, "--", *argv]
        if os.environ.get("TMUX"):
            command = ["tmux", "new-window", "-d", *tail]
        elif run(["tmux", "has-session", "-t", TMUX_SESSION], TMUX_TIMEOUT)[0] == 0:
            command = ["tmux", "new-window", "-d", "-t", TMUX_SESSION, *tail]
        else:
            command = ["tmux", "new-session", "-d", "-s", TMUX_SESSION, *tail]
        code, out = run(command, TMUX_TIMEOUT)
        if code != 0:
            raise failed(f"tmux could not open a window: {out}")
        parsed = _parse_tmux_ref(out)
        return f"{parsed[0]}:{parsed[1]}" if parsed else None

    def focus(self, ref: str) -> bool:
        parsed = _parse_tmux_ref(ref)
        if parsed is None:
            return False
        pid, window_id = parsed
        if not _tmux_same_server(pid):
            return False
        if run(["tmux", "select-window", "-t", window_id], TMUX_TIMEOUT)[0] != 0:
            return False
        return run(["tmux", "switch-client", "-t", window_id], TMUX_TIMEOUT)[0] == 0

    def close(self, ref: str) -> bool:
        parsed = _parse_tmux_ref(ref)
        if parsed is None:
            return False
        pid, window_id = parsed
        if not _tmux_same_server(pid):
            return False
        return run(["tmux", "kill-window", "-t", window_id], TMUX_TIMEOUT)[0] == 0

    def opened_message(self) -> str:
        if os.environ.get("TMUX"):
            return "it opened in the current tmux session"
        return f"it opened in tmux (tmux attach -t {TMUX_SESSION})"


# --- Choosing --------------------------------------------------------------------------------

ORDER: dict[str, tuple[TerminalOpener, ...]] = {
    "win32": (WindowsTerminal(), Console()),
    "darwin": (MacTerminal(),),
    "linux": (Ptyxis(), GnomeTerminal(), Konsole(), Xfce4Terminal(), XTerminalEmulator(), Xterm()),
}
HINTS = {
    "win32": "install Windows Terminal (winget install Microsoft.WindowsTerminal)",
    "darwin": "Terminal.app and osascript are part of macOS; check that osascript is on PATH",
    "linux": "install a terminal (for example `sudo apt install gnome-terminal` or xterm)",
}


def openers() -> tuple[TerminalOpener, ...]:
    """The openers of this operating system, in the order `detect` prefers them."""
    return ORDER.get(platform(), ())


def open_choices_hint() -> str:
    """The `next` hint of `terminal_unavailable`: every `[terminal] open` value usable on this OS."""
    tmux = [Tmux.name] if platform() != "win32" else []
    names = ["auto", "orca", "manual", *tmux, *(o.name for o in openers())]
    return f"set [terminal] open to one of: {', '.join(names)}"


def names() -> list[str]:
    """Every opener name on any operating system (to validate the configuration)."""
    return [opener.name for group in ORDER.values() for opener in group]


def detect(preferred: str | None = None) -> TerminalOpener:
    """The opener named `preferred` if it is available here, else the first available for this OS."""
    _require_graphical_session()
    found = [opener for opener in openers() if opener.available()]
    for opener in found:
        if opener.name == preferred:
            return opener
    if found:
        return found[0]
    raise FactoryError("terminal_unavailable", "no terminal program was found to open the agent in",
                       EXIT_UNAVAILABLE, next=HINTS.get(platform(), "run on Linux, macOS or Windows"))
