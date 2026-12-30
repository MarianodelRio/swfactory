import copy
import os
import sys

import pytest
from conftest import load_fixture, orca_error

from swfactory.adapters import orca
from swfactory.core.output import EXIT_UNAVAILABLE, FactoryError

# The `orca` process boundary itself: arguments, exit codes and JSON parsing, with a real process.
pytestmark = pytest.mark.real_fakes


def failure(fn, *args):
    with pytest.raises(FactoryError) as exc:
        fn(*args)
    assert exc.value.exit_code == EXIT_UNAVAILABLE
    return exc.value


def test_run_adds_json_and_returns_result(repo, fake_orca):
    result = orca.run(["status"])
    assert result["target"]["kind"] == "local"
    assert fake_orca.calls() == [["status", "--json"]]


def test_run_maps_orca_errors(repo, fake_orca):
    fake_orca.fail("worktree show", code="selector_not_found", message="no such worktree")
    error = failure(orca.run, ["worktree", "show", "--worktree", "id:x"])
    assert error.code == "orca_failed"
    assert error.orca_code == "selector_not_found"
    assert "no such worktree" in error.message


def test_run_non_json_output(repo, fake_orca):
    fake_orca.respond("status", "garbage", exit=0)
    assert failure(orca.run, ["status"]).code == "orca_failed"


def test_orca_not_installed(repo, monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.delenv("SWFACTORY_ORCA")
    assert failure(orca.run, ["status"]).code == "orca_unavailable"
    assert failure(orca.check, "1.4.229").code == "orca_unavailable"


def test_installed_only_looks_and_accounts_are_silent_without_orca(repo, fake_orca, monkeypatch, tmp_path):
    assert orca.installed() is True
    assert orca.accounts() != {} or fake_orca.calls() != []  # the fake answers: it was asked
    monkeypatch.setenv("SWFACTORY_ORCA", str(tmp_path / "nope"))
    before = len(fake_orca.calls())
    assert orca.installed() is False
    assert orca.accounts() == {}
    assert len(fake_orca.calls()) == before
    monkeypatch.setenv("SWFACTORY_ORCA", "[")
    assert orca.installed() is False  # an invalid override is "not installed", not a crash


@pytest.mark.parametrize("windows", [True, False])
def test_orca_not_installed_says_where_windows_keeps_it(repo, monkeypatch, windows):
    monkeypatch.setattr(orca.system, "WINDOWS", windows)
    monkeypatch.setenv("SWFACTORY_ORCA", "/nonexistent/orca")
    message = failure(orca.run, ["status"]).message
    assert "set SWFACTORY_ORCA" in message
    assert (orca.WINDOWS_CLI in message) is windows


def test_check_ok(repo, fake_orca):
    info = orca.check("1.4.229")
    assert info == {"version": "1.4.244", "local": True}


def test_check_old_version(repo, fake_orca):
    error = failure(orca.check, "1.5.0")
    assert error.code == "orca_outdated"
    assert "1.5.0" in error.message


def test_check_version_compares_numbers_not_text(repo, fake_orca):
    fake_orca.respond("version", "1.10.0")
    assert orca.check("1.9.9")["version"] == "1.10.0"


def test_check_runtime_unreachable(repo, fake_orca):
    status = load_fixture("status")
    status["result"]["runtime"]["reachable"] = False
    fake_orca.respond("status", status)
    assert failure(orca.check, "1.4.229").code == "orca_not_running"


def test_check_orca_closed(repo, fake_orca):
    fake_orca.respond("status", orca_error("runtime_unavailable", "Orca is not running"), exit=1)
    error = failure(orca.check, "1.4.229")
    assert error.code == "orca_not_running"
    assert "Orca is not running" in error.message


@pytest.mark.parametrize("variable", ["ORCA_PAIRING_CODE", "ORCA_ENVIRONMENT"])
def test_check_rejects_remote_variables(repo, fake_orca, monkeypatch, variable):
    monkeypatch.setenv(variable, "something")
    assert failure(orca.check, "1.4.229").code == "orca_not_local"


def test_check_rejects_non_local_host(repo, fake_orca):
    status = load_fixture("status")
    status["result"]["target"] = {"kind": "environment", "id": "build-server"}
    fake_orca.respond("status", status)
    assert failure(orca.check, "1.4.229").code == "orca_not_local"


def test_check_missing_command(repo, fake_orca):
    context = load_fixture("agent-context")
    context["commands"] = [c for c in context["commands"] if c["command"] != "worktree set"]
    fake_orca.respond("agent-context", context)
    error = failure(orca.check, "1.4.229")
    assert error.code == "orca_missing_command"
    assert "worktree set" in error.message


def test_check_missing_flag(repo, fake_orca):
    context = copy.deepcopy(load_fixture("agent-context"))
    for c in context["commands"]:
        if c["command"] == "terminal create":
            c["flags"].remove("command")
    fake_orca.respond("agent-context", context)
    assert "--command" in failure(orca.check, "1.4.229").message


def test_check_short_version_is_padded(repo, fake_orca):
    fake_orca.respond("version", "1.5")
    assert orca.check("1.5.0")["version"] == "1.5"


def test_check_unexpected_status_shape(repo, fake_orca):
    fake_orca.respond("status", {"ok": True, "result": {"something": "else"}})
    assert failure(orca.check, "1.4.229").code == "orca_failed"


@pytest.mark.skipif(sys.platform == "win32", reason="the screen reader is a Linux program")
def test_the_screen_reader_called_orca_is_never_run(repo, monkeypatch, tmp_path):
    """GNOME's `/usr/bin/orca` starts talking whatever its arguments are (#149)."""
    def program(folder, text):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "orca").write_text(text, encoding="utf-8")
        (tmp_path / folder / "orca").chmod(0o755)
        return str(tmp_path / folder)

    talked = tmp_path / "talked"
    reader = program("gnome", f"#!/usr/bin/python3\n#\n# Orca\n#\n# Copyright 2010-2012 The Orca Team\n"
                              f"open({str(talked)!r}, 'w').close()\n")
    real = program("app", "#!/bin/sh\necho '{\"ok\": true, \"result\": {\"mine\": true}}'\n")
    monkeypatch.delenv("SWFACTORY_ORCA", raising=False)
    monkeypatch.setenv("PATH", reader)
    orca.reset_ready()
    assert orca.installed() is False and orca.ready() is False
    with pytest.raises(FactoryError) as error:
        orca.run(["status"])
    assert error.value.code == "orca_unavailable"
    monkeypatch.setenv("PATH", os.pathsep.join([reader, real]))  # the real one after it is found
    assert orca.installed() is True and orca.run(["status"]) == {"mine": True}
    assert not talked.exists()


def test_accounts_returns_plan_when_present(repo, fake_orca):
    fake_orca.respond("account list", {"id": "x", "ok": True, "result": {
        "claude": {"accounts": [{"id": "a1", "home": "/home/a1", "email": "u@example.com"}], "activeAccountId": "a1"},
        "codex": {"accounts": [], "activeAccountId": None},
        "rateLimits": {
            "claude": {"status": "ok", "planType": "pro",
                       "session": {"usedPercent": 42, "resetsAt": 1800000000000},
                       "weekly": {"usedPercent": 15, "resetsAt": 1800100000000}},
            "codex": {"status": "unavailable", "planType": "plus", "session": None, "weekly": None},
            "antigravity": {"status": "ok", "session": {"usedPercent": 10}, "weekly": None},
        },
    }})
    found = orca.accounts()
    assert found["claude"]["plan"] == "pro"
    assert "plan" not in found["codex"]
    assert "plan" not in found["antigravity"]
    assert "email" not in str(found["claude"])


def test_window_rejects_booleans() -> None:
    assert orca._window({"usedPercent": True}) is None
    assert orca._window({"usedPercent": 10, "resetsAt": True}) == {"used_percent": 10, "resets_at": None}

