"""Where agents open (`[terminal] open`): the resolution of each value, the run's terminal record, manual runs,
and the task flow without Orca. No test opens a real terminal: openers are fakes."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import TASK, cli

from swfactory import orca, planning, runs, spawn, tasks, terminals
from swfactory.cli import main
from swfactory.output import EXIT_UNAVAILABLE, FactoryError
from swfactory.state import TaskStore

Q = "'"  # commands are compared without quotes: Windows prints `& 'prog' 'arg'` for PowerShell


class FakeOpener:
    """An OS terminal that records what it was asked to open."""

    def __init__(self, name: str = "fake-term", fail: bool = False) -> None:
        self.name, self.fail = name, fail
        self.opened: list[tuple[str, Path, list[str], str]] = []
        self.focused: list[str] = []
        self.can_focus = True

    def available(self) -> bool:
        return True

    def open(self, title: str, cwd: Path, argv: list[str], key: str) -> str | None:
        if self.fail:
            raise FactoryError("terminal_failed", "the terminal refused", EXIT_UNAVAILABLE)
        self.opened.append((title, cwd, argv, key))
        return f"ref:{key}"

    def focus(self, ref: str) -> bool:
        self.focused.append(ref)
        return self.can_focus


@pytest.fixture
def no_orca(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SWFACTORY_ORCA", json.dumps([str(tmp_path / "no-such-orca")]))
    orca.reset_ready()


@pytest.fixture
def os_terminal(monkeypatch: pytest.MonkeyPatch) -> FakeOpener:
    fake = FakeOpener()
    monkeypatch.setattr(spawn, "detect", lambda preferred=None: fake)
    return fake


def set_terminal(project: Any, value: str) -> None:
    (project.root / ".factory/config.toml").write_text(f'[terminal]\nopen = "{value}"\n')


# --- resolving ---------------------------------------------------------------------------------


def test_auto_prefers_a_running_orca(fake_orca: Any, os_terminal: FakeOpener) -> None:
    assert spawn.resolve("auto").name == "orca"


def test_auto_uses_the_os_terminal_when_orca_is_not_running(no_orca: None, os_terminal: FakeOpener) -> None:
    assert spawn.resolve("auto") is os_terminal


def test_auto_with_orca_installed_but_closed(fake_orca: Any, os_terminal: FakeOpener) -> None:
    fake_orca.fail("status", code="runtime_unavailable", message="Orca is closed")
    assert spawn.resolve("auto") is os_terminal


@pytest.mark.parametrize("code", ["no_graphical_session", "terminal_unavailable"])
def test_auto_falls_back_to_manual(no_orca: None, monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    def refuse(preferred: str | None = None) -> terminals.Opener:
        raise FactoryError(code, "none", EXIT_UNAVAILABLE)

    monkeypatch.setattr(spawn, "detect", refuse)
    assert spawn.resolve("auto").name == "manual"


def test_orca_requires_orca(no_orca: None, os_terminal: FakeOpener) -> None:
    with pytest.raises(FactoryError) as error:
        spawn.resolve("orca")
    assert error.value.code == "orca_unavailable"


def test_orca_when_it_is_running(fake_orca: Any) -> None:
    assert spawn.resolve("orca", "1.4.244").name == "orca"


def test_manual_is_always_manual(fake_orca: Any, os_terminal: FakeOpener) -> None:
    assert spawn.resolve("manual").name == "manual"


def test_a_named_terminal_must_be_available(no_orca: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(spawn, "detect", terminals.detect)  # the real choice, with fake programs
    monkeypatch.setattr(terminals, "platform", lambda: "linux")
    monkeypatch.setattr(terminals, "which", lambda name: "/bin/xterm" if name == "xterm" else None)
    monkeypatch.setenv("DISPLAY", ":0")
    assert spawn.resolve("xterm").name == "xterm"
    with pytest.raises(FactoryError) as error:
        spawn.resolve("konsole")
    assert error.value.code == "terminal_unavailable"
    monkeypatch.delenv("DISPLAY")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    with pytest.raises(FactoryError) as error:
        spawn.resolve("xterm")
    assert error.value.code == "no_graphical_session"


def test_a_terminal_of_another_system_is_unavailable(no_orca: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(spawn, "detect", terminals.detect)
    monkeypatch.setattr(terminals, "platform", lambda: "linux")
    monkeypatch.setattr(terminals, "which", lambda name: "/bin/xterm" if name == "xterm" else None)
    monkeypatch.setenv("DISPLAY", ":0")
    with pytest.raises(FactoryError) as error:
        spawn.resolve("windows-terminal")
    assert error.value.code == "terminal_unavailable"


def test_the_opener_of_an_earlier_run_is_kept_while_usable(fake_orca: Any, os_terminal: FakeOpener) -> None:
    assert spawn.resolve("manual", None, prefer="orca").name == "orca"
    assert spawn.resolve("auto", None, prefer="manual").name == "manual"
    orca.reset_ready()
    fake_orca.fail("status", code="runtime_unavailable", message="closed")
    assert spawn.resolve("auto", None, prefer="orca") is os_terminal  # Orca is gone: the setting decides


def test_config_validates_the_value(project: Any) -> None:
    from swfactory import config

    path = project.root / ".factory/config.toml"
    path.write_text('[terminal]\nopen = "xterm"\n')
    assert config.load_config(path)["terminal"]["open"] == "xterm"
    path.write_text('[terminal]\nopen = "bash"\n')
    with pytest.raises(FactoryError) as error:
        config.load_config(path)
    assert error.value.code == "config_invalid" and "terminal.open" in error.value.message


# --- the run's record ----------------------------------------------------------------------------


def start(root: Path, opener: terminals.Opener, cwd: Path) -> runs.Run:
    return spawn.start(root, {"kind": "task", "id": "T-1"}, "lead", "claude", "prompt", str(cwd), "T-1 · lead",
                       None, None, opener)


def test_an_os_terminal_run_stores_its_opener_and_ref(tmp_path: Path) -> None:
    opener = FakeOpener()
    run = start(tmp_path, opener, tmp_path)
    assert run["terminal"] == {"opener": "fake-term", "ref": f"ref:{run['id']}"}
    title, cwd, argv, key = opener.opened[0]
    assert (title, cwd, key) == ("T-1 · lead", tmp_path, run["id"]) and argv[-3:] == ["run", "--run", run["id"]]
    assert "opened in" in spawn.message(run) or "it opened in" in spawn.message(run)


def test_an_os_failure_finishes_the_run_as_launch_failed(tmp_path: Path) -> None:
    with pytest.raises(FactoryError):
        start(tmp_path, FakeOpener(fail=True), tmp_path)
    [run] = runs.list_runs(tmp_path)
    assert (run["status"], run["end_reason"]) == ("finished", "launch_failed")


def test_an_orca_failure_without_a_code_leaves_the_run_created(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def silent(*args: Any) -> str:
        raise orca.OrcaError("no answer")

    monkeypatch.setattr(orca, "open_terminal", silent)
    with pytest.raises(orca.OrcaError):
        start(tmp_path, orca.OrcaTerminal(), tmp_path)
    [run] = runs.list_runs(tmp_path)
    assert run["status"] == "created"


def test_a_manual_run_shows_its_command_and_does_not_expire(tmp_path: Path) -> None:
    run = start(tmp_path, terminals.Manual(), tmp_path)
    assert run["terminal"] == {"opener": "manual", "ref": None}
    shown = spawn.receipt(run)
    assert f"agent run --run {run['id']} --repo " in shown["command"].replace(Q, "") and shown["opener"] == "manual"
    assert spawn.message(run).startswith("run this in any terminal: ")
    soon = datetime.now(UTC) + timedelta(seconds=runs.CREATED_GRACE_SECONDS + 60)
    assert runs.liveness(run, soon) == "unknown"  # still waiting for the person
    late = datetime.now(UTC) + timedelta(seconds=runs.MANUAL_GRACE_SECONDS + 60)
    assert runs.liveness(run, late) == "finished"
    other = start(tmp_path, FakeOpener(), tmp_path)
    assert runs.liveness(other, soon) == "finished"  # a terminal that never started its launcher


def test_the_manual_command_is_quoted_for_the_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(terminals, "platform", lambda: "linux")
    assert terminals.command_line(["a b", "c"]) == "'a b' c"
    monkeypatch.setattr(terminals, "platform", lambda: "win32")
    assert terminals.command_line(["C:\\Program Files\\x.exe", "run", "it's"]) == \
        "& 'C:\\Program Files\\x.exe' 'run' 'it''s'"


def test_reopen_a_created_run(tmp_path: Path) -> None:
    run = start(tmp_path, terminals.Manual(), tmp_path)
    again = FakeOpener()
    reopened = spawn.reopen(tmp_path, run["id"], again)
    assert reopened["terminal"]["opener"] == "fake-term" and again.opened
    runs.update(tmp_path, run["id"], lambda r: r.update(status="running"))
    with pytest.raises(FactoryError) as error:
        spawn.reopen(tmp_path, run["id"], again)
    assert error.value.code == "run_started"


def test_reopen_counts_its_grace_from_the_new_terminal(tmp_path: Path) -> None:
    run = start(tmp_path, terminals.Manual(), tmp_path)
    runs.update(tmp_path, run["id"], lambda r: r.update(created_at="2020-01-01T00:00:00Z"))
    reopened = spawn.reopen(tmp_path, run["id"], FakeOpener())
    assert reopened["opened_at"] and runs.liveness(reopened) == "unknown"  # not finished at once


def test_reopen_never_takes_a_run_a_launcher_claimed(tmp_path: Path) -> None:
    run = start(tmp_path, terminals.Manual(), tmp_path)
    again = FakeOpener()
    real_update = runs.update

    def late_launcher(root: Path, run_id: str, fn: Any) -> runs.Run:
        # A launcher claims the run just before the reopen takes the record.
        real_update(root, run_id, lambda r: r.update(status="running", wrapper={"pid": 1, "start": None}))
        return real_update(root, run_id, fn)

    import swfactory.spawn as spawn_module
    original = spawn_module.runs.update
    spawn_module.runs.update = late_launcher  # type: ignore[assignment]
    try:
        with pytest.raises(FactoryError) as error:
            spawn.reopen(tmp_path, run["id"], again)
    finally:
        spawn_module.runs.update = original  # type: ignore[assignment]
    assert error.value.code == "run_started" and not again.opened
    assert runs.read(tmp_path, run["id"])["terminal"]["opener"] == "manual"


def test_reopen_restores_the_record_when_the_terminal_fails(tmp_path: Path) -> None:
    run = start(tmp_path, terminals.Manual(), tmp_path)
    with pytest.raises(FactoryError):
        spawn.reopen(tmp_path, run["id"], FakeOpener(fail=True))
    assert runs.read(tmp_path, run["id"])["terminal"] == {"opener": "manual", "ref": None}


def test_a_relaunch_survives_a_previous_run_without_a_terminal(project: Any, fake_orca: Any, capsys: Any) -> None:
    store = TaskStore(project.root / ".factory/state")
    assert cli(capsys, "task", "claim", TASK)[0] == 0
    run_id = cli(capsys, "task", "launch", TASK, "--agent", "claude")[1]["data"]["run"]
    runs.update(store.root, run_id, lambda r: r.update(terminal=None, status="finished"))
    from swfactory import task_resume

    run = runs.read(store.root, run_id)
    assert ((run or {}).get("terminal") or {}).get("opener") is None
    assert task_resume._manual_command(tasks.Context(project.root, store), run_id) == []


def test_resume_of_a_manual_run_returns_the_command(project: Any, no_orca: None, capsys: Any) -> None:
    from swfactory import task_resume

    set_terminal(project, "manual")
    assert cli(capsys, "task", "claim", TASK)[0] == 0
    run_id = cli(capsys, "task", "launch", TASK, "--agent", "claude")[1]["data"]["run"]
    store = TaskStore(project.root / ".factory/state")
    runs.update(store.root, run_id, lambda r: r.update(status="finished", session_id="s-1"))
    context = tasks.Context(project.root, store)
    new_id = task_resume._continue(context, run_id, "go on")
    [warning] = task_resume._manual_command(context, new_id)
    assert new_id in warning and "run this in any terminal: " in warning and "agent run --run" in warning.replace(Q, "")


def test_a_failed_os_terminal_fails_the_review_launch(project: Any, no_orca: None, monkeypatch: pytest.MonkeyPatch,
                                                      capsys: Any) -> None:
    from review_support import commit_work, prove

    from swfactory import reviews

    assert cli(capsys, "task", "claim", TASK)[0] == 0
    commit_work(project)
    prove()
    store = TaskStore(project.root / ".factory/state")
    context = tasks.Context(project.root, store)
    broken = FakeOpener(fail=True)
    monkeypatch.setattr(spawn, "detect", lambda preferred=None: broken)
    with pytest.raises(FactoryError):
        reviews.start(TASK, "claude", context)
    assert store.read_task(TASK)["review_runs"][-1]["status"] == "launch_failed"
    broken.fail = False
    assert reviews.start(TASK, "claude", context)[0]["launched"]


def test_review_without_orca_through_manual(project: Any, no_orca: None, capsys: Any) -> None:
    from review_support import commit_work, prove

    from swfactory import reviews

    set_terminal(project, "manual")
    assert cli(capsys, "task", "claim", TASK)[0] == 0
    commit_work(project)
    prove()
    context = tasks.Context(project.root, TaskStore(project.root / ".factory/state"))
    started = reviews.start(TASK, "claude", context)[0]
    assert started["launched"] and started["opener"] == "manual"
    assert "agent run --run" in started["command"].replace(Q, "")


def test_the_orca_probe_is_cached_per_minimum_version(fake_orca: Any) -> None:
    assert orca.ready("1.4.244") is True
    fake_orca.fail("status", code="runtime_unavailable", message="closed")
    assert orca.ready("1.4.244") is True  # cached
    assert orca.ready("9.9.9") is False  # another minimum is asked again
    orca.reset_ready()
    assert orca.ready() is False


def test_focus_uses_the_opener_of_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opener = FakeOpener()
    run = start(tmp_path, opener, tmp_path)
    monkeypatch.setattr(spawn, "named", lambda name, version=None: opener)
    assert spawn.focus(run)[0] is True and opener.focused == [f"ref:{run['id']}"]
    opener.can_focus = False
    focused, message = spawn.focus(run)
    assert not focused and "switch to it yourself" in message
    manual = start(tmp_path, terminals.Manual(), tmp_path)
    focused, message = spawn.focus(manual)
    assert not focused and "agent run --run" in message.replace(Q, "")


# --- the task flow without Orca ----------------------------------------------------------------


def test_launch_through_an_os_terminal_without_orca(project: Any, no_orca: None, os_terminal: FakeOpener,
                                                    capsys: Any) -> None:
    assert cli(capsys, "task", "claim", TASK)[0] == 0
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "claude")
    assert code == 0, out
    assert out["data"]["opener"] == "fake-term" and "open it from the Orca sidebar" not in out["data"]["message"]
    assert "it opened in" in out["data"]["message"]
    assert out["data"]["terminal"] == f"ref:{out['data']['run']}"
    assert [w for w in out["warnings"] if "Orca" in w] == []
    assert os_terminal.opened


def test_launch_manual_without_orca(project: Any, no_orca: None, capsys: Any) -> None:
    set_terminal(project, "manual")
    assert cli(capsys, "task", "claim", TASK)[0] == 0
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "claude")
    assert code == 0, out
    data = out["data"]
    assert data["opener"] == "manual" and data["terminal"] is None
    assert f"agent run --run {data['run']} --repo " in data["command"].replace(Q, "")
    assert data["message"].startswith(f"{TASK} launched; run this in any terminal: ")
    store = TaskStore(project.root / ".factory/state")
    assert runs.read(store.root, data["run"])["terminal"] == {"opener": "manual", "ref": None}


def test_launch_with_orca_required_but_absent_still_fails(project: Any, no_orca: None, capsys: Any) -> None:
    set_terminal(project, "orca")
    assert cli(capsys, "task", "claim", TASK)[0] == 0
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "claude")
    assert code != 0 and out["error"]["code"] == "orca_unavailable"


def test_a_failed_os_opener_lets_the_launch_be_retried(project: Any, no_orca: None, monkeypatch: pytest.MonkeyPatch,
                                                      capsys: Any) -> None:
    broken = FakeOpener(fail=True)
    monkeypatch.setattr(spawn, "detect", lambda preferred=None: broken)
    assert cli(capsys, "task", "claim", TASK)[0] == 0
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "claude")
    assert code != 0 and out["error"]["code"] == "terminal_failed"
    broken.fail = False
    assert cli(capsys, "task", "launch", TASK, "--agent", "claude")[0] == 0


def test_design_an_idea_without_orca(project: Any, no_orca: None, capsys: Any) -> None:
    set_terminal(project, "manual")
    assert cli(capsys, "idea", "add", "An idea")[0] == 0
    code, out = cli(capsys, "idea", "design", "1", "--agent", "claude")
    assert code == 0, out
    assert out["data"]["opener"] == "manual" and "run this in any terminal to continue: " in out["data"]["message"]
    assert planning.read(project.root / ".factory/state")["ideas"][0]["state"] == "designing"


def test_orca_extras_are_silent_without_orca(project: Any, no_orca: None, capsys: Any) -> None:
    code, out = cli(capsys, "task", "claim", TASK)
    assert code == 0 and [w for w in out["warnings"] if "Orca" in w] == []


def test_agent_open_reopens_a_manual_run(project: Any, no_orca: None, os_terminal: FakeOpener, capsys: Any) -> None:
    set_terminal(project, "manual")
    assert cli(capsys, "task", "claim", TASK)[0] == 0
    run_id = cli(capsys, "task", "launch", TASK, "--agent", "claude")[1]["data"]["run"]
    set_terminal(project, "auto")
    code, out = cli(capsys, "agent", "open", run_id)
    assert code == 0, out
    assert out["data"]["opener"] == "fake-term" and os_terminal.opened


def test_resuming_a_session_uses_the_runs_own_opener(project: Any, fake_orca: Any, os_terminal: FakeOpener,
                                                    capsys: Any) -> None:
    from swfactory import task_resume

    set_terminal(project, "manual")
    assert cli(capsys, "task", "claim", TASK)[0] == 0
    run_id = cli(capsys, "task", "launch", TASK, "--agent", "claude")[1]["data"]["run"]
    store = TaskStore(project.root / ".factory/state")
    runs.update(store.root, run_id, lambda r: r.update(status="finished", session_id="s-1"))
    set_terminal(project, "auto")  # the setting changed: the run's own opener is still the one used
    context = tasks.Context(project.root, store)
    new_id = task_resume._continue(context, run_id, "go on")
    assert runs.read(store.root, new_id)["terminal"]["opener"] == "manual"


def test_the_command_of_a_manual_run_works_from_any_folder(project: Any, tmp_path_factory: pytest.TempPathFactory,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []
    monkeypatch.setattr("swfactory.launcher.run_agent", lambda root, run_id, _: seen.append((root, run_id)) or 0)
    monkeypatch.chdir(tmp_path_factory.mktemp("elsewhere"))  # not a repository
    assert main(["agent", "run", "--run", "r-1", "--repo", str(project.root)]) == 0
    [(root, run_id)] = seen
    assert root.resolve() == (project.root / ".factory/state").resolve() and run_id == "r-1"
