"""Terminal openers: the exact command lines, detection and focus, with no real window."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from swfactory.adapters import terminals
from swfactory.core.output import EXIT_UNAVAILABLE, FactoryError

ARGV = ["swfactory", "agent", "run", "--run", "r1"]
CWD = Path("/work/tree")


class Fake:
    """Records what the openers start and run; `present` is the set of programs `which` finds."""

    def __init__(self) -> None:
        self.present: set[str] = set()
        self.spawned: list[tuple[list[str], Path | None, dict[str, Any]]] = []
        self.ran: list[list[str]] = []
        self.answers: dict[str, tuple[int, str]] = {}

    def which(self, name: str) -> str | None:
        return f"/bin/{name}" if name in self.present else None

    def spawn(self, argv: list[str], cwd: Path | None = None, **options: Any) -> int:
        self.spawned.append((argv, cwd, options))
        return 42

    def run(self, argv: list[str], timeout: float) -> tuple[int, str]:
        self.ran.append(argv)
        key = "xprop:" + argv[2] if argv[0] == "xprop" else argv[0]
        return self.answers.get(key, self.answers.get(argv[0], (0, "")))


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Fake:
    fake = Fake()
    monkeypatch.setattr(terminals, "which", fake.which)
    monkeypatch.setattr(terminals, "spawn", fake.spawn)
    monkeypatch.setattr(terminals, "run", fake.run)
    monkeypatch.setenv("DISPLAY", ":0")
    return fake


def platform(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setattr(terminals, "platform", lambda: name)


def test_windows_terminal_names_one_window_and_escapes_semicolons(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    platform(monkeypatch, "win32")
    fake.present = {"wt"}
    opener = terminals.detect()
    assert opener.name == "windows-terminal"
    assert opener.open("12.1; lead", Path("/a;b"), ["agent", "x;y"], "r1") is None
    argv, cwd, options = fake.spawned[0]
    bs = chr(92)
    assert argv == ["wt", "-w", "swfactory", "new-tab", "--title", f"12.1{bs}; lead", "--suppressApplicationTitle",
                    "-d", str(Path("/a;b")).replace(";", f"{bs};"), "agent", f"x{bs};y"]
    assert options["creationflags"] == terminals.DETACHED_PROCESS | terminals.CREATE_NEW_PROCESS_GROUP
    assert cwd is None
    assert not opener.focus("anything")


def test_console_is_the_windows_fallback(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    platform(monkeypatch, "win32")
    opener = terminals.detect()
    assert opener.name == "console"
    assert opener.open("t", CWD, ARGV, "r1") == "42"
    argv, cwd, options = fake.spawned[0]
    assert (argv, cwd) == (ARGV, CWD)
    assert options["creationflags"] == terminals.CREATE_NEW_CONSOLE | terminals.CREATE_NEW_PROCESS_GROUP
    assert not opener.focus("42")


def test_windows_preferred_console_beats_wt(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    platform(monkeypatch, "win32")
    fake.present = {"wt"}
    assert terminals.detect("console").name == "console"


def test_macos_passes_the_command_as_a_script_argument(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    platform(monkeypatch, "darwin")
    fake.present = {"osascript"}
    fake.answers["osascript"] = (0, "317")
    opener = terminals.detect()
    assert opener.name == "macos-terminal"
    cwd = Path("/it's here")
    assert opener.open('say "hi"', cwd, ["agent", "a b"], "r1") == "317"
    command = fake.ran[0]
    assert command[0] == "osascript"
    assert command[-2:] == [f"cd {shlex.quote(str(cwd))} && exec agent 'a b'", 'say "hi"']
    assert "say" not in " ".join(command[:-2])
    assert opener.focus("317") and fake.ran[1][-1] == "317"
    assert not opener.focus("not-an-id")


def test_macos_automation_denied_says_what_to_do(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    platform(monkeypatch, "darwin")
    fake.present = {"osascript"}
    fake.answers["osascript"] = (1, "execution error: Not authorized to send Apple events (-1743)")
    with pytest.raises(FactoryError) as caught:
        terminals.detect().open("t", CWD, ARGV, "r1")
    assert caught.value.code == "terminal_failed" and "Automation" in caught.value.message


def test_macos_other_failure(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    platform(monkeypatch, "darwin")
    fake.present = {"osascript"}
    fake.answers["osascript"] = (1, "boom")
    with pytest.raises(FactoryError, match="boom"):
        terminals.detect().open("t", CWD, ARGV, "r1")


W = str(CWD)  # backslashes on Windows
LINUX = {
    "ptyxis": ["ptyxis", "--tab", "--title=T", f"--working-directory={W}", "--", *ARGV],
    "gnome-terminal": ["gnome-terminal", "--window", "--role=swfactory-r1", "--title=T",
                       f"--working-directory={W}", "--", *ARGV],
    "konsole": ["konsole", "--new-tab", "--workdir", W, "-p", "tabtitle=T", "-e", *ARGV],
    "xfce4-terminal": ["xfce4-terminal", "--tab", "--title=T", f"--working-directory={W}", "-x", *ARGV],
    "x-terminal-emulator": ["x-terminal-emulator", "-e", *ARGV],
    "xterm": ["xterm", "-T", "T", "-e", *ARGV],
}


@pytest.mark.parametrize("name", list(LINUX))
def test_linux_command_lines(fake: Fake, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    platform(monkeypatch, "linux")
    fake.present = {name}
    opener = terminals.detect()
    assert opener.name == name
    opener.open("T", CWD, ARGV, "r1")
    argv, cwd, _ = fake.spawned[0]
    assert argv == LINUX[name] and cwd == CWD


def test_linux_detection_order_and_preference(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    platform(monkeypatch, "linux")
    fake.present = set(LINUX)
    assert terminals.detect().name == "ptyxis"
    assert terminals.detect("konsole").name == "konsole"
    assert terminals.detect("windows-terminal").name == "ptyxis"  # not for this OS: the default order
    fake.present = {"xterm", "konsole"}
    assert terminals.detect("gnome-terminal").name == "konsole"
    fake.present = {"x-terminal-emulator", "xterm"}
    assert terminals.detect().name == "x-terminal-emulator"


def test_linux_needs_a_graphical_session(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    platform(monkeypatch, "linux")
    fake.present = {"xterm"}
    monkeypatch.delenv("DISPLAY")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    with pytest.raises(FactoryError) as caught:
        terminals.detect()
    assert caught.value.code == "no_graphical_session" and caught.value.exit_code == EXIT_UNAVAILABLE
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    assert terminals.detect().name == "xterm"


@pytest.mark.parametrize("name", ["linux", "darwin", "win32"])
def test_unavailable_hint(fake: Fake, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    platform(monkeypatch, name)
    if name == "win32":
        monkeypatch.setattr(terminals, "ORDER", {**terminals.ORDER, "win32": (terminals.WindowsTerminal(),)})
    with pytest.raises(FactoryError) as caught:
        terminals.detect()
    assert caught.value.code == "terminal_unavailable" and caught.value.exit_code == EXIT_UNAVAILABLE
    assert caught.value.next


def test_names_lists_every_opener() -> None:
    assert {"windows-terminal", "console", "macos-terminal", "ptyxis", "gnome-terminal", "konsole",
            "xfce4-terminal", "x-terminal-emulator", "xterm"} <= set(terminals.names())


def test_focus_by_role_checks_the_window_role(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    platform(monkeypatch, "linux")
    fake.present = {"gnome-terminal", "xdotool", "xprop"}
    fake.answers["xdotool"] = (0, "10\n20\n")
    fake.answers["xprop:10"] = (0, 'WM_WINDOW_ROLE(STRING) = "swfactory-r1"')
    fake.answers["xprop:20"] = (0, 'WM_WINDOW_ROLE(STRING) = "other"')
    opener = terminals.detect()
    ref = opener.open("T", CWD, ARGV, "r1")
    assert ref == "role:swfactory-r1"
    assert opener.focus(ref)
    assert fake.ran[0] == ["xdotool", "search", "--onlyvisible", "--class", "gnome-terminal"]
    assert fake.ran[-1] == ["xdotool", "windowactivate", "10"]


def test_focus_by_name_escapes_the_title(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    platform(monkeypatch, "linux")
    fake.present = {"xterm", "xdotool"}
    fake.answers["xdotool"] = (0, "7")
    opener = terminals.detect()
    assert opener.focus(opener.open("1.2 (a)", CWD, ARGV, "r1") or "")
    assert fake.ran[0][-1] == r"^1\.2\ \(a\)$"


def test_focus_is_false_without_x11_or_xdotool(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    platform(monkeypatch, "linux")
    fake.present = {"xterm"}
    opener = terminals.detect()
    assert not opener.focus("name:T")  # no xdotool
    fake.present = {"xterm", "xdotool"}
    monkeypatch.delenv("DISPLAY")
    assert not opener.focus("name:T")  # Wayland
    monkeypatch.setenv("DISPLAY", ":0")
    fake.answers["xdotool"] = (1, "")
    assert not opener.focus("name:T")  # nothing matches
    assert not opener.focus("weird")
    assert terminals.detect().name == "xterm"


def test_ptyxis_and_x_terminal_emulator_return_no_ref(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    platform(monkeypatch, "linux")
    for name in ("ptyxis", "x-terminal-emulator"):
        fake.present = {name}
        assert terminals.detect().open("T", CWD, ARGV, "r1") is None


@pytest.mark.integration
def test_spawn_detaches_and_reports_a_missing_program(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    pid = terminals.spawn([sys.executable, "-c", "pass"], tmp_path, )
    assert pid > 0
    with pytest.raises(FactoryError) as caught:
        terminals.spawn([str(tmp_path / "no-such-terminal")], tmp_path)
    assert caught.value.code == "terminal_failed"


@pytest.mark.integration
@pytest.mark.skipif(sys.platform == "win32", reason="POSIX sessions")
def test_spawn_gives_the_terminal_its_own_session(tmp_path: Path) -> None:
    """#563: `agy` kills the process group of a finished command, so an opener left in ours never opened."""
    pid = terminals.spawn([sys.executable, "-c", "import time; time.sleep(2)"], tmp_path)
    assert os.getsid(pid) == pid != os.getsid(0)


@pytest.mark.integration
def test_run_returns_output_or_the_error() -> None:
    assert terminals.run([sys.executable, "-c", "print('x')"], 10) == (0, "x")
    code, out = terminals.run([sys.executable, "-c", "import sys; sys.stderr.write('bad'); sys.exit(3)"], 10)
    assert (code, out) == (3, "bad")
    assert terminals.run(["no-such-program-xyz"], 10)[0] == 1


@pytest.mark.skipif(not os.environ.get("SWFACTORY_REAL_TERMINAL"), reason="set SWFACTORY_REAL_TERMINAL=1")
def test_real_terminal_smoke() -> None:
    """Opens one real terminal running `input()`, focuses it, then closes only that window."""
    import time

    opener = terminals.detect()
    ref = opener.open("swfactory smoke", Path.cwd(), [sys.executable, "-c", "input()"], "smoke")
    time.sleep(3)
    focused = opener.focus(ref) if ref else None
    print(f"opener={opener.name} ref={ref} focused={focused}")
    if sys.platform == "linux" and shutil.which("xdotool"):
        found = subprocess.run(["xdotool", "search", "--name", "^swfactory smoke$"], capture_output=True, text=True)
        for window in found.stdout.split():
            subprocess.run(["xdotool", "windowclose", window], check=False)
    assert ref is not None


def test_a_missing_chosen_terminal_names_tmux_among_the_choices(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    platform(monkeypatch, "linux")
    with pytest.raises(FactoryError) as caught:
        terminals.Xterm().require()
    assert caught.value.code == "terminal_unavailable"
    assert caught.value.next == ("set [terminal] open to one of: auto, orca, manual, tmux, ptyxis, gnome-terminal, "
                                 "konsole, xfce4-terminal, x-terminal-emulator, xterm")
    platform(monkeypatch, "win32")
    assert "tmux" not in terminals.open_choices_hint()
