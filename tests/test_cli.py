import json
import subprocess
import sys

import pytest

from swfactory import __version__
from swfactory.cli import dispatch, registry, spec
from swfactory.cli.dispatch import main
from swfactory.core.output import FactoryError

COMMANDS = [name.split() for name in registry.COMMANDS]


def run(capsys, argv):
    code = main(argv)
    out, err = capsys.readouterr()
    return code, out, err


def test_version(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert __version__ in capsys.readouterr().out


@pytest.mark.parametrize("path", COMMANDS)
def test_every_command_has_help(capsys, path):
    with pytest.raises(SystemExit) as exc:
        main([*path, "--help"])
    assert exc.value.code == 0


@pytest.fixture
def outside_git(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))


@pytest.mark.integration
def test_status_json_prints_one_envelope(capsys, outside_git):
    code, out, _ = run(capsys, ["status", "--json"])
    envelope = json.loads(out)
    assert set(envelope) == {"ok", "error", "warnings"}
    assert envelope["ok"] is False
    assert envelope["error"]["code"] == "not_a_git_repo"
    assert envelope["warnings"] == []
    assert code == 3


@pytest.mark.integration
def test_json_flag_before_subcommand(capsys, outside_git):
    _, out, _ = run(capsys, ["--json", "status"])
    assert json.loads(out)["error"]["code"] == "not_a_git_repo"


def test_usage_error_with_json_is_an_envelope(capsys):
    code, out, _ = run(capsys, ["task", "launch", "CHG-0001-01", "--agent", "gemini", "--json"])
    envelope = json.loads(out)
    assert envelope["ok"] is False
    assert envelope["error"]["code"] == "usage_error"
    assert code == 2


@pytest.mark.parametrize("argv, command", [
    (["task", "launch", "CHG-1.1", "--agent", "gemini"], "swfactory task launch"),
    (["task", "review", "CHG-1.1", "--agent", "gemini"], "swfactory task review"),
    (["improve", "extract"], "swfactory improve extract"),
    (["init", "--plan", "--timeout-minutes", "5"], "swfactory init"),
])
def test_usage_errors_point_to_the_commands_help(capsys, argv, command):
    code, out, _ = run(capsys, [*argv, "--json"])
    error = json.loads(out)["error"]
    assert code == 2 and error["code"] == "usage_error"
    assert error["next"] == f"{command} --help"


@pytest.mark.parametrize("option", ["--agent", "--reviewer"])
def test_task_review_takes_reviewer_as_an_alias_of_agent(option):
    args = dispatch.build_parser().parse_args(["task", "review", "CHG-1.1", option, "codex"])
    assert args.agent == "codex"


def test_usage_error_without_json_goes_to_stderr(capsys):
    code, out, err = run(capsys, ["task", "nope"])
    assert code == 2
    assert out == ""
    assert "invalid choice" in err


def test_error_without_json_goes_to_stderr(capsys, monkeypatch):
    def fail(args):
        raise FactoryError("some_error", "it failed")

    monkeypatch.setitem(dispatch.HANDLERS, "doctor", fail)
    code, out, err = run(capsys, ["doctor"])
    assert code == 1
    assert out == ""
    assert "some_error" in err


@pytest.mark.parametrize("argv", [
    ["task", "review", "CHG-0012-01", "--type", "quality"],
    ["task", "submit", "CHG-0012-01"],
    ["task", "proof-plan", "CHG-0012-01", "--template"],
    ["task", "review-wait", "CHG-0012-01", "--review", "r"],
    ["task", "review", "CHG-0012-01", "--record", "r.json"],
    *[["task", "launch", "CHG-0012-01", name, "x"] for name in
      ("--model", "--effort", "--reviewer-model", "--reviewer-effort")],
    ["task", "review", "CHG-0012-01", "--model", "x"],
    ["idea", "design", "1", "--model", "x"],
    ["design", "group", "CHG-1", "g"],
    ["idea", "edit", "I-1", "--title", "t"],
    ["idea", "drop", "I-1"],
    ["improve", "start", "--all"],
    ["task", "session-attach", "CHG-0012-01", "--provider", "claude", "--session", "s", "--role", "lead"],
    ["agent", "stop", "r"],
    ["agent", "restart", "r"],
])
def test_removed_cli_options_and_commands_are_gone(argv):
    # a removed model flag is refused itself, while the command around it still exists
    model_flag = any(a in ("--model", "--effort", "--reviewer-model", "--reviewer-effort") for a in argv)
    with pytest.raises(spec.UsageError, match="unrecognized arguments" if model_flag else None):
        dispatch.build_parser().parse_args(argv)


def test_json_is_read_from_the_parsed_arguments(capsys, monkeypatch):
    # `--json` after `--` is a value (here an idea's text), not the flag
    seen = {}
    def handler(args):
        seen["text"] = args.text
        return {"id": "I-1"}, []

    monkeypatch.setitem(dispatch.HANDLERS, "idea add", handler)
    code, out, _ = run(capsys, ["idea", "add", "--", "--json"])
    assert code == 0 and seen["text"] == "--json"
    assert not out.lstrip().startswith("{")


@pytest.mark.parametrize("argv", [["task", "--json", "--full", "list"], ["memory", "--json", "--full", "check"],
                                  ["design", "critique", "--json", "--full", "start", "CHG-1"]])
def test_json_and_full_also_go_after_a_group(argv):
    args = dispatch.build_parser().parse_args(argv)
    assert args.json is True and args.full is True


def test_a_page_still_shows_the_commands_warnings(capsys, monkeypatch):
    monkeypatch.setitem(dispatch.HANDLERS, "report", lambda a: ({"x": 1}, ["something to know"]))
    monkeypatch.setitem(dispatch.MARKDOWN, "report", lambda d: "PAGE")
    code, out, _ = run(capsys, ["report"])
    assert code == 0
    assert out.splitlines() == ["PAGE", "warning: something to know"]


def test_design_register_refuses_slug_with_a_change(capsys):
    code, _, err = run(capsys, ["design", "register", "CHG-1", "--slug", "some-words"])
    assert code == 2
    assert "--slug only goes with reserving" in err


@pytest.mark.parametrize("argv, expected_next", [
    (["idea", "show"], "swfactory idea list"),
    (["idea", "edit", "I-1", "--title", "t"], "swfactory board open"),
    (["idea", "drop", "I-1"], "swfactory board open"),
    (["task", "notes"], "swfactory task show <id>"),
    (["task", "review", "--show"], "swfactory task show <id>"),
    (["task", "review", "CHG-1.1", "--show"], "swfactory task show <id>"),
    (["task", "evidence"], "swfactory task show <id>"),
    (["task", "status"], "swfactory task show <id>"),
    (["board", "show"], "swfactory status"),
    (["board", "list"], "swfactory task list"),
    (["board", "idea", "show"], "swfactory idea list"),
    (["change", "show"], "swfactory design show"),
    (["change", "approve", "CHG-1"], "swfactory design approve"),
    (["design", "list"], "swfactory status"),
])
def test_unknown_command_redirects(capsys, argv, expected_next):
    code, out, _ = run(capsys, [*argv, "--json"])
    envelope = json.loads(out)
    assert code == 2
    assert set(envelope) == {"ok", "error", "warnings"}
    assert envelope["ok"] is False
    assert envelope["warnings"] == []
    assert envelope["error"]["code"] == "unknown_command"
    assert envelope["error"]["next"] == expected_next


def test_unknown_verb_close_match_lists_real_verbs(capsys):
    code, out, _ = run(capsys, ["task", "shw", "--json"])
    error = json.loads(out)["error"]
    assert code == 2
    assert error["code"] == "unknown_command"
    assert error["next"] == "swfactory task show"
    assert "list" in error["message"] and "show" in error["message"]


def test_close_match_keeps_the_rest_of_the_command(capsys):
    _, out, _ = run(capsys, ["taks", "list", "--json"])
    assert json.loads(out)["error"]["next"] == "swfactory task list"
    _, out, _ = run(capsys, ["task", "shwo", "T-1", "--json"])
    assert json.loads(out)["error"]["next"] == "swfactory task show T-1"


def test_unknown_group_close_match_hides_internal_commands(capsys):
    code, out, _ = run(capsys, ["staus", "--json"])
    error = json.loads(out)["error"]
    assert code == 2
    assert error["code"] == "unknown_command"
    assert error["next"] == "swfactory status"
    assert "status" in error["message"]
    assert "agent-event" not in error["message"]
    assert "'agent'" not in error["message"]


@pytest.mark.parametrize("argv, expected_next", [
    (["task", "xyzzy"], "swfactory task --help"),
    (["xyzzy"], "swfactory --help"),
])
def test_unknown_command_without_close_match_falls_back_to_help(capsys, argv, expected_next):
    code, out, _ = run(capsys, [*argv, "--json"])
    error = json.loads(out)["error"]
    assert code == 2
    assert error["code"] == "unknown_command"
    assert error["next"] == expected_next


def test_internal_agent_groups_hidden_from_help_but_callable():
    help_text = dispatch.build_parser().format_help()
    assert "agent-event" not in help_text
    assert "  agent " not in help_text
    args = dispatch.build_parser().parse_args(["agent-event", "Stop"])
    assert args.command == "agent-event" and args.event == "Stop"
    args_agent = dispatch.build_parser().parse_args(["agent", "status", "r1"])
    assert args_agent.command == "agent status" and args_agent.run_id == "r1"


def test_compact_status_keeps_each_card_and_the_open_agents():
    from swfactory.cli.repo import _status

    card = {"state": "Stopped", "state_msg": {"key": "Stopped"}, "cause": None, "cause_msg": None, "button": None,
            "notify": True}
    data = {"summary": {}, "tasks": [{"id": "CHG-1.1", "state": "ready", "next_step": "launch", "card": card}],
            "lingering_agents": [{"task": "CHG-1.2", "run": "r", "role": "lead"}]}
    out = _status(data)
    assert out["tasks"][0]["card"] == {"state": "Stopped", "notify": True}
    assert out["lingering_agents"] == data["lingering_agents"]
    assert "lingering_agents" not in _status({**data, "lingering_agents": []})


@pytest.mark.integration
def test_importing_dispatch_leaves_the_app_layer_and_yaml_unloaded():
    """Every command pays for what dispatch imports; handlers import what they use when they run."""
    code = ("import sys; import swfactory.cli.dispatch; "
            "print(sorted(m for m in sys.modules if m == 'yaml' or m.startswith('swfactory.app.')))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.strip() == "[]"


def test_pilot_retry_takes_a_short_task_id():
    args = dispatch.build_parser().parse_args(["pilot", "retry", "1.1"])
    assert args.task == "CHG-1.1"


def test_dispatch_skips_compact_when_line_renders(monkeypatch, capsys):
    from dataclasses import replace

    monkeypatch.setitem(dispatch.HANDLERS, "task verify", lambda _a: ({"ok": True}, ["heads up"]))
    monkeypatch.setitem(dispatch.COMMANDS, "task verify",
                        replace(dispatch.COMMANDS["task verify"], line=lambda _d: "one-line summary"))
    called = False

    def fail_compact(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("compact() should not run when spec.line formats the output")

    monkeypatch.setattr(dispatch, "compact", fail_compact)
    code = dispatch.main(["task", "verify", "CHG-1.1"])
    assert code == 0
    assert not called
    assert capsys.readouterr().out == "one-line summary\nwarning: heads up\n"

