"""Grok Build (`grok`): launch, resume, sessions, tokens, limits, and local models."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import pytest
from launcher_support import make_run, run_to_end

from swfactory.adapters.agents import grok as grok_adapter
from swfactory.adapters.agents.commands import launch_argv, resume_argv
from swfactory.app.agents import models
from swfactory.store import runs

FIXTURES = Path(__file__).parent / "fixtures" / "grok"
SPENDING_LIMIT = (
    "API error (status 403 Forbidden): personal-team-blocked:spending-limit: "
    "You have run out of credits or need a Grok subscription."
)
MODELS_TEXT = """You are logged in with grok.com.

Default model: grok-4.7

Available models:
  * grok-4.7 (default)
  - grok-4.7-build-fast
  - grok-4.6
  - grok-4.5
"""
HEADLESS = ("-p", "--single")


def test_parse_models_marks_the_default() -> None:
    parsed = grok_adapter.parse_models(MODELS_TEXT)
    assert [m["id"] for m in parsed] == ["grok-4.7", "grok-4.7-build-fast", "grok-4.6", "grok-4.5"]
    assert [m["default"] for m in parsed] == [True, False, False, False]
    assert all(m["efforts"] == [] and m["label"] == m["id"] for m in parsed)


def test_launch_and_resume_are_interactive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SWFACTORY_GROK", raising=False)
    launched = launch_argv("grok", "go", "grok-4.7", "high", "sid-1", cwd=tmp_path)
    assert launched == [
        "grok", "-s", "sid-1", "--model", "grok-4.7", "--reasoning-effort", "high",
        "--cwd", str(tmp_path), "--trust", "--", "go",
    ]
    resumed = resume_argv("grok", "sid-1", "continue", "grok-4.7", "low", str(tmp_path))
    assert resumed == [
        "grok", "--resume", "sid-1", "--model", "grok-4.7", "--reasoning-effort", "low",
        "--cwd", str(tmp_path), "--trust", "--", "continue",
    ]
    filed = grok_adapter.Grok().launch_args("ignored", None, None, "sid-1", prompt_file=str(tmp_path / "p.md"))
    assert filed[-2:] == ["--prompt-file", str(tmp_path / "p.md")]
    for args in (launched, resumed, ["grok", *filed]):
        assert not set(args) & set(HEADLESS)


@pytest.mark.integration
def test_a_long_prompt_is_passed_as_a_file(tmp_path: Path) -> None:
    state = tmp_path / "state"
    work = tmp_path / "work"
    work.mkdir()
    run = make_run(state, work, "grok")
    long_prompt = "do the work " * 2500
    assert len(long_prompt.encode("utf-8")) > runs.PROMPT_LIMIT
    runs.put_prompt(state, run["id"], long_prompt)
    seen = tmp_path / "seen.json"
    done = run_to_end(state, run["id"], FAKE_AGENT_EXIT="0", FAKE_AGENT_OUT=str(seen))
    assert done.returncode == 0, done.stderr
    argv = json.loads(seen.read_text(encoding="utf-8"))["argv"]
    side = (state / "runs" / f"{run['id']}.prompt.md").resolve()
    assert "--prompt-file" in argv and argv[argv.index("--prompt-file") + 1] == str(side)
    assert "--trust" in argv and "--cwd" in argv
    assert "--" not in argv and not set(argv) & set(HEADLESS)
    assert "do the work" not in " ".join(argv)
    assert "do the work" in side.read_text(encoding="utf-8")


def test_home_sessions_and_tokens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    provider = grok_adapter.Grok()
    assert provider.home_dir(home) == home / ".grok"
    custom = tmp_path / "grok-home"
    monkeypatch.setenv("GROK_HOME", str(custom))
    assert provider.home_dir(home) == custom
    assert provider.has_sessions(home) is False

    workspace = tmp_path / "my work"
    workspace.mkdir()
    session = custom / "sessions" / quote(str(workspace), safe="") / "sid-1"
    session.mkdir(parents=True)
    (session / "updates.jsonl").write_text(FIXTURES.joinpath("updates.jsonl").read_text(encoding="utf-8"),
                                           encoding="utf-8")
    (session / "usage.json").write_text(FIXTURES.joinpath("usage.json").read_text(encoding="utf-8"),
                                        encoding="utf-8")
    assert provider.has_sessions(home) is True
    assert provider.session_roots(home) == [custom / "sessions"]

    gaps: list[str] = []
    roots, children = provider.session_files(home, workspace, [], gaps)
    assert children == [] and gaps == []
    assert roots == [session / "updates.jsonl"]
    assert provider.tokens(roots[0]) == {"new": 750, "cached": 250, "written": 15, "output": 40}

    missing: list[str] = []
    provider.session_files(home, workspace, [{"provider": "grok", "id": "gone", "role": "lead",
                                              "parent": None, "attached_at": "2027-01-02T00:00:00Z"}], missing)
    assert missing == ["registered Grok session gone is missing"]
    assert provider.tokens(tmp_path / "no-such.jsonl") == {}


def test_limit_window_recognises_spending_and_rate_limits() -> None:
    seen = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)
    provider = grok_adapter.Grok()
    assert provider.limit_window(SPENDING_LIMIT, seen, None) == "session"
    assert provider.limit_window("API error (status 429): rate-limit: slow down", seen, None) == "session"
    assert provider.limit_window("weekly rate limit reached", seen, None) == "weekly"
    assert provider.limit_window("something else went wrong", seen, None) is None

    task_runs = [
        {"id": "r1", "provider": "grok", "attempt": 1, "last_event_at": "2027-01-02T12:05:00Z",
         "agent_state": "limited", "last_message": SPENDING_LIMIT, "session_id": "sid-1"},
        {"id": "r2", "provider": "claude", "attempt": 1, "last_event_at": "2027-01-02T12:06:00Z",
         "agent_state": "limited", "last_message": "ignored"},
    ]
    found = provider.limit_sessions(Path("/unused"), Path("/unused"), {}, 0.0, task_runs=task_runs, attempt=1)
    assert len(found) == 1
    assert found[0]["id"] == "sid-1" and found[0]["limit"] == SPENDING_LIMIT
    assert found[0]["at"] > seen - timedelta(hours=1)


@pytest.mark.integration
def test_local_models_come_from_grok_models_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / "fake_grok.py"
    script.write_text(
        "import os, pathlib, sys\n"
        "path = pathlib.Path(os.environ['GROK_MODELS_COUNT'])\n"
        "path.write_text(str(int(path.read_text() or '0') + 1))\n"
        "if sys.argv[1:] == ['--version']:\n"
        "    print('grok 1.0.122 (6601fc1d2a9d) [stable]')\n"
        "elif sys.argv[1:] == ['models']:\n"
        "    print('''" + MODELS_TEXT + "''')\n"
        "else:\n"
        "    sys.exit(2)\n",
        encoding="utf-8",
    )
    count = tmp_path / "count"
    count.write_text("0", encoding="utf-8")
    monkeypatch.setenv("GROK_MODELS_COUNT", str(count))
    monkeypatch.setenv("SWFACTORY_GROK", json.dumps([sys.executable, str(script)]))
    grok_adapter.reset_models_cache()
    provider = grok_adapter.Grok()
    assert provider.probe_version(timeout=5.0) == {"found": True, "version": "1.0.122"}
    first = provider.local_models(timeout=5.0)
    second = provider.local_models(timeout=5.0)
    assert first == second
    assert first is not None and [m["id"] for m in first] == [
        "grok-4.7", "grok-4.7-build-fast", "grok-4.6", "grok-4.5",
    ]
    assert count.read_text(encoding="utf-8") == "2"  # --version once, models once

    resolved, warnings = models.resolve("grok", "grok-4.6", "high", tmp_path, orca_used=False)
    assert (resolved, warnings) == ("grok-4.6", [])
    listed, list_warnings = models.list_models(tmp_path, "grok")
    assert list_warnings == [] and listed["available"] is True
    assert [m["id"] for m in listed["agents"]["grok"]] == [
        "grok-4.7", "grok-4.7-build-fast", "grok-4.6", "grok-4.5",
    ]


def _billing(used: object, end: str) -> str:
    return json.dumps({"ts": "2027-01-02T13:37:26Z", "msg": "billing: fetched credits config",
                       "ctx": {"config": {"creditUsagePercent": used,
                                          "currentPeriod": {"type": "USAGE_PERIOD_TYPE_WEEKLY", "end": end}},
                               "subscriptionTier": "SuperGrok"}})


def test_quota_is_the_newest_billing_entry_of_grok_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROK_HOME", str(tmp_path / "grok"))
    log = tmp_path / "grok" / "logs" / "unified.jsonl"
    log.parent.mkdir(parents=True)
    future = (datetime.now(UTC) + timedelta(days=3)).isoformat()
    log.write_text("\n".join([_billing(2.0, future), '{"msg": "other"}', "not json",
                              _billing(9.5, future), '{"msg": "after"}']) + "\n", encoding="utf-8")
    provider = grok_adapter.Grok()

    usage = provider.local_usage(tmp_path)

    assert provider.usage_source == "log"
    assert usage is not None and usage["session"] is None
    assert usage["weekly"]["used_percent"] == 9.5 and usage["weekly"]["resets_at"]


def test_quota_is_unknown_without_a_current_billing_entry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROK_HOME", str(tmp_path / "grok"))
    provider = grok_adapter.Grok()
    assert provider.local_usage(tmp_path) is None  # no log at all
    log = tmp_path / "grok" / "logs" / "unified.jsonl"
    log.parent.mkdir(parents=True)
    past = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    log.write_text(_billing(40, past) + "\n", encoding="utf-8")
    assert provider.local_usage(tmp_path) is None  # the period already ended
    log.write_text(_billing("9", (datetime.now(UTC) + timedelta(days=1)).isoformat()) + "\n", encoding="utf-8")
    assert provider.local_usage(tmp_path) is None  # not a number


HOOK_EVENTS = (
    "SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
    "Notification", "Stop", "StopFailure", "SessionEnd",
)
DESIGN = "swfactory design approve 12"


def _grok_home(monkeypatch: pytest.MonkeyPatch, home: Path) -> grok_adapter.Grok:
    monkeypatch.setenv("GROK_HOME", str(home))
    return grok_adapter.Grok()


def test_launch_trusts_the_workspace_it_is_given(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SWFACTORY_GROK", raising=False)
    launched = launch_argv("grok", "go", None, None, "sid-1", cwd=tmp_path)
    assert launched[launched.index("--cwd") + 1] == str(tmp_path)
    assert "--trust" in launched
    assert launch_argv("grok", "go", None, None, "sid-1").count("--trust") == 0
    resumed = resume_argv("grok", "sid-1", "continue", None, None, str(tmp_path))
    assert "--trust" in resumed and "--cwd" in resumed


def test_hook_file_guards_the_run_and_is_rewritten_only_when_it_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from swfactory.adapters.agents.base import HOOK_TIMEOUT
    from swfactory.core import system

    provider = _grok_home(monkeypatch, tmp_path)
    program = ["/opt/my tools/swfactory"]
    writes: list[Path] = []
    real = system.write_atomic

    def spy(path: Path, text: str, **kwargs: object) -> None:
        writes.append(path)
        real(path, text, **kwargs)

    monkeypatch.setattr(system, "write_atomic", spy)
    provider.prepare_launch(tmp_path / "state", program, False)
    path = tmp_path / "hooks" / "swfactory.json"
    body = json.loads(path.read_text(encoding="utf-8"))
    assert tuple(body["hooks"]) == HOOK_EVENTS
    start = body["hooks"]["SessionStart"][0]["hooks"][0]
    assert start == {
        "type": "command",
        "command": 'if [ -n "$SWFACTORY_RUN" ]; then \'/opt/my tools/swfactory\' agent-event grok.SessionStart; fi',
        "timeout": HOOK_TIMEOUT,
    }
    assert body["hooks"]["PreToolUse"][0]["matcher"] == "Bash"
    assert "grok.PreToolUse" in body["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    provider.prepare_launch(tmp_path / "state", program, False)
    assert writes == [path]
    provider.prepare_launch(tmp_path / "state", ["C:\\Program Files\\swfactory.exe"], True)
    windows = json.loads(path.read_text(encoding="utf-8"))
    command = windows["hooks"]["Stop"][0]["hooks"][0]["command"]
    assert command.startswith("if ($env:SWFACTORY_RUN) { ")
    assert "grok.Stop" in command and command.endswith(" }")
    assert len(writes) == 2
    status = provider.hook_status(program, False)
    assert status == {"path": str(path), "present": True, "current": False}
    assert provider.hook_status(["C:\\Program Files\\swfactory.exe"], True)["current"] is True


def test_handle_event_maps_each_event_and_the_states_that_need_a_person(tmp_path: Path) -> None:
    provider = grok_adapter.Grok()
    run = make_run(tmp_path, tmp_path, "grok")

    def apply(event: str, payload: dict[str, object]) -> dict[str, object]:
        outcome = provider.handle_event(event, payload)
        assert outcome.record is not None
        runs.record_event(tmp_path, run["id"], outcome.record[0], outcome.record[1])
        return outcome.record[1]

    session = apply("SessionStart", {"sessionId": "sid-9", "transcriptPath": "/t/updates.jsonl", "source": "load"})
    assert session == {"session_id": "sid-9", "transcript_path": "/t/updates.jsonl", "source": "load"}
    assert runs.read(tmp_path, run["id"])["agent_state"] == "starting"
    apply("UserPromptSubmit", {"session_id": "sid-9"})
    assert runs.read(tmp_path, run["id"])["agent_state"] == "working"
    tool = apply("PostToolUse", {"toolName": "run_terminal_command", "session_id": "sid-9"})
    assert tool["tool_name"] == "run_terminal_command"
    asked = provider.handle_event("PreToolUse", {
        "tool_name": "run_terminal_command", "tool_input": {"command": DESIGN}, "session_id": "sid-9",
    })
    assert asked.response == {
        "decision": "ask",
        "reason": "Approving or rejecting a design needs the person's explicit permission.",
    }
    assert asked.record is not None and asked.record[0] == "PermissionRequest"
    runs.record_event(tmp_path, run["id"], *asked.record)
    assert runs.read(tmp_path, run["id"])["agent_state"] == "waiting"
    ordinary = provider.handle_event("PreToolUse", {"tool_name": "read_file", "tool_input": {"path": "a"}})
    assert ordinary.response is None and ordinary.record is not None and ordinary.record[0] == "PreToolUse"
    note = apply("Notification", {"notificationType": "permission_prompt", "message": "Allow this command?"})
    assert note["notification_type"] == "permission_prompt" and note["message"] == "Allow this command?"
    assert runs.read(tmp_path, run["id"])["agent_state"] == "waiting"
    stopped = apply("Stop", {"lastAssistantMessage": "The change is ready."})
    assert stopped["last_assistant_message"] == "The change is ready."
    assert runs.read(tmp_path, run["id"])["agent_state"] == "idle"
    failed = apply("StopFailure", {
        "error": "rate_limit", "errorDetails": SPENDING_LIMIT, "session_id": "sid-9",
    })
    assert failed["error"] == "rate_limit" and failed["last_assistant_message"] == SPENDING_LIMIT
    limited = runs.read(tmp_path, run["id"])
    assert limited["agent_state"] == "limited" and limited["error"] == "rate_limit"
    assert provider.limit_window(str(limited["last_message"]), datetime(2027, 1, 2, tzinfo=UTC), None) == "session"
    apply("SessionEnd", {"session_id": "sid-9"})
    assert runs.read(tmp_path, run["id"])["agent_state"] == "limited"  # a limit outlives the session end
    apply("UserPromptSubmit", {"session_id": "sid-9"})
    idle = apply("Notification", {"notification_type": "idle_prompt", "message": "idle"})
    assert idle["notification_type"] == "idle_prompt"
    assert runs.read(tmp_path, run["id"])["agent_state"] == "idle"
    assert "PreToolUse" in provider.answers_without_run


def test_trust_edit_is_idempotent_and_keeps_the_rest(tmp_path: Path) -> None:
    import tomllib

    provider = grok_adapter.Grok()
    repo = tmp_path / "repo"
    repo.mkdir()
    key = provider.trust_key(repo)
    other = tmp_path / "other"
    original = (
        f"[folders.{json.dumps(str(other))}]\n"  # a TOML basic string: Windows backslashes escaped
        "trusted = true\n"
        "decided_at = 5\n"
    )
    file = tmp_path / "trusted_folders.toml"
    edited = provider.edit_trust(original, key, file)
    assert edited is not None
    parsed = tomllib.loads(edited)
    assert parsed["folders"][str(other)] == {"trusted": True, "decided_at": 5}
    assert parsed["folders"][key] == {"trusted": True}
    assert provider.edit_trust(edited, key, file) is None
    assert "trusted_folders.toml" in provider.trust_fix_hint(repo)
    assert provider.trust_files([]) == [Path.home() / ".grok" / "trusted_folders.toml"]


def test_doctor_reports_the_hook_file(repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from swfactory.adapters.agents.commands import swfactory_program
    from swfactory.app.init import init, trust
    from swfactory.core import system

    monkeypatch.chdir(repo.root)
    home = tmp_path / "grok-home"
    provider = _grok_home(monkeypatch, home)
    monkeypatch.setattr(trust, "which", lambda name: "/bin/grok" if name == "grok" else None)
    missing = init.doctor(repo.root, repo.root)
    assert missing["hooks"]["grok"]["present"] is False
    assert missing["hooks"]["grok"]["current"] is False
    assert any("hook file" in warning for warning in missing["warnings"])
    provider.install_hooks(swfactory_program(), system.WINDOWS, home=home)
    found = init.doctor(repo.root, repo.root)
    assert found["hooks"]["grok"]["present"] is True
    assert found["hooks"]["grok"]["current"] is True
    assert not any("hook file" in warning for warning in found["warnings"])
