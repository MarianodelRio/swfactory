"""tmux terminal opener: argv, env forwarding, ref format, focus/close pid checks, and auto-detection."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from swfactory.adapters import hosts, orca, terminals
from swfactory.app.agents import spawn
from swfactory.core.output import EXIT_UNAVAILABLE, FactoryError
from swfactory.store import config

ARGV = ["swfactory", "agent", "run", "--run", "r1"]
CWD = Path("/work/tree")


class FakeTmux:
    """Records `terminals.run` calls and answers by tmux subcommand."""

    def __init__(self) -> None:
        self.present = True
        self.ran: list[list[str]] = []
        self.answers: dict[str, tuple[int, str]] = {
            "has-session": (0, ""),
            "new-window": (0, "1234:@5"),
            "new-session": (0, "1234:@1"),
            "display-message": (0, "1234"),
            "select-window": (0, ""),
            "switch-client": (0, ""),
            "kill-window": (0, ""),
        }

    def which(self, name: str) -> str | None:
        return "/usr/bin/tmux" if (self.present and name == "tmux") else None

    def run(self, argv: list[str], timeout: float) -> tuple[int, str]:
        self.ran.append(argv)
        sub = argv[1] if len(argv) > 1 else ""
        return self.answers.get(sub, (0, ""))


@pytest.fixture
def fake_tmux(monkeypatch: pytest.MonkeyPatch) -> FakeTmux:
    fake = FakeTmux()
    monkeypatch.setattr(terminals, "which", fake.which)
    monkeypatch.setattr(terminals, "run", fake.run)
    return fake


def test_tmux_is_registered_and_valid_in_config(project: Any) -> None:
    assert "tmux" in hosts.opener_names()
    assert not hosts.is_os_opener("tmux")
    opener = hosts.opener("tmux")
    assert isinstance(opener, terminals.Tmux)
    assert opener.name == "tmux" and opener.label == "tmux"

    path = project.root / ".factory/config.toml"
    path.write_text('[terminal]\nopen = "tmux"\n')
    assert config.load_config(path)["terminal"]["open"] == "tmux"


def test_tmux_open_inside_tmux_creates_window_in_current_session(
    fake_tmux: FakeTmux, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/default,1234,0")
    opener = terminals.Tmux()
    ref = opener.open("T-1 · lead", CWD, ARGV, "r1")
    assert ref == "1234:@5"
    assert len(fake_tmux.ran) == 1
    cmd = fake_tmux.ran[0]
    assert cmd[:8] == ["tmux", "new-window", "-d", "-P", "-F", "#{pid}:#{window_id}", "-n", "T-1 · lead"]
    assert "-t" not in cmd[:8]
    idx = cmd.index("-c")
    assert cmd[idx + 1] == str(CWD)
    sep = cmd.index("--")
    assert cmd[sep + 1:] == ARGV
    assert opener.opened_message() == "it opened in the current tmux session"


def test_tmux_open_outside_tmux_reuses_existing_session(fake_tmux: FakeTmux) -> None:
    opener = terminals.Tmux()
    ref = opener.open("T-1 · lead", CWD, ARGV, "r1")
    assert ref == "1234:@5"
    assert fake_tmux.ran[0] == ["tmux", "has-session", "-t", "swfactory"]
    cmd = fake_tmux.ran[1]
    assert cmd[:10] == [
        "tmux", "new-window", "-d", "-t", "swfactory", "-P", "-F", "#{pid}:#{window_id}", "-n", "T-1 · lead",
    ]
    assert cmd[cmd.index("--") + 1:] == ARGV
    assert opener.opened_message() == "it opened in tmux (tmux attach -t swfactory)"


def test_tmux_open_outside_tmux_creates_session_when_missing(fake_tmux: FakeTmux) -> None:
    fake_tmux.answers["has-session"] = (1, "can't find session: swfactory")
    opener = terminals.Tmux()
    ref = opener.open("T-1 · lead", CWD, ARGV, "r1")
    assert ref == "1234:@1"
    assert fake_tmux.ran[0] == ["tmux", "has-session", "-t", "swfactory"]
    cmd = fake_tmux.ran[1]
    assert cmd[:10] == [
        "tmux", "new-session", "-d", "-s", "swfactory", "-P", "-F", "#{pid}:#{window_id}", "-n", "T-1 · lead",
    ]
    assert cmd[cmd.index("--") + 1:] == ARGV


def test_tmux_open_forwards_caller_env_vars(fake_tmux: FakeTmux, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/default,1234,0")
    monkeypatch.setenv("SWFACTORY_RUN", "r1")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/tmp/claude-cfg")
    monkeypatch.setenv("CODEX_HOME", "/tmp/codex-home")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret")
    terminals.Tmux().open("T", CWD, ARGV, "r1")
    cmd = fake_tmux.ran[0]
    before_dash = cmd[:cmd.index("--")]
    env_pairs = [before_dash[i + 1] for i, tok in enumerate(before_dash) if tok == "-e"]
    assert "SWFACTORY_RUN=r1" in env_pairs
    assert "CLAUDE_CONFIG_DIR=/tmp/claude-cfg" in env_pairs
    assert "CODEX_HOME=/tmp/codex-home" in env_pairs
    assert not any("sk-ant-secret" in token for token in cmd)  # never a secret on a command line


def test_tmux_open_failure_raises_terminal_failed(fake_tmux: FakeTmux, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/default,1234,0")
    fake_tmux.answers["new-window"] = (1, "no space for new window")
    with pytest.raises(FactoryError) as exc:
        terminals.Tmux().open("T", CWD, ARGV, "r1")
    assert exc.value.code == "terminal_failed"
    assert "no space for new window" in exc.value.message


def test_tmux_focus_checks_pid_and_switches_client(fake_tmux: FakeTmux) -> None:
    opener = terminals.Tmux()
    assert opener.focus("1234:@5") is True
    assert fake_tmux.ran == [
        ["tmux", "display-message", "-p", "#{pid}"],
        ["tmux", "select-window", "-t", "@5"],
        ["tmux", "switch-client", "-t", "@5"],
    ]


def test_tmux_focus_returns_false_on_mismatched_pid_or_no_client(fake_tmux: FakeTmux) -> None:
    opener = terminals.Tmux()
    fake_tmux.answers["display-message"] = (0, "9999")
    assert opener.focus("1234:@5") is False
    assert len(fake_tmux.ran) == 1  # never touched select-window or switch-client

    fake_tmux.ran.clear()
    fake_tmux.answers["display-message"] = (0, "1234")
    fake_tmux.answers["switch-client"] = (1, "no current client")
    assert opener.focus("1234:@5") is False
    assert not opener.focus("bad-ref")


def test_tmux_close_checks_pid_and_kills_window(fake_tmux: FakeTmux) -> None:
    opener = terminals.Tmux()
    assert opener.close("1234:@5") is True
    assert fake_tmux.ran == [
        ["tmux", "display-message", "-p", "#{pid}"],
        ["tmux", "kill-window", "-t", "@5"],
    ]

    fake_tmux.ran.clear()
    fake_tmux.answers["display-message"] = (0, "9999")
    assert opener.close("1234:@5") is False
    assert len(fake_tmux.ran) == 1  # never killed a window on a restarted server


def test_tmux_auto_and_explicit_resolution(
    fake_tmux: FakeTmux, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SWFACTORY_ORCA", f'["{tmp_path / "no-such-orca"}"]')
    orca.reset_ready()
    os_fake = terminals.Manual()
    monkeypatch.setattr(spawn, "detect", lambda preferred=None: os_fake)

    # Outside tmux: `auto` does not pick tmux; explicit `tmux` works without DISPLAY/WAYLAND_DISPLAY
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert spawn.resolve("auto") is os_fake
    assert spawn.resolve("tmux").name == "tmux"

    # Inside tmux ($TMUX set): `auto` still does not pick tmux (only an explicit choice does)
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/default,1234,0")
    assert spawn.resolve("auto") is os_fake

    # Unavailable tmux raises terminal_unavailable
    fake_tmux.present = False
    with pytest.raises(FactoryError) as exc:
        spawn.resolve("tmux")
    assert exc.value.code == "terminal_unavailable" and exc.value.exit_code == EXIT_UNAVAILABLE
