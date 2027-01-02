"""Shared fixtures: temporary Git repositories and the fake `orca` and `gh`.

Speed: each test copies one repository built once per run, and the fakes answer inside the test
process. Tests marked `real_fakes` (and any child `swfactory` process) run them as real executables."""

from __future__ import annotations

import argparse
import json
import multiprocessing.process
import os
import shutil
import socketserver
import stat
import subprocess
import sys
import tempfile
import threading
import traceback
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from records_check import check as check_record
from test_design_parse import VALID

from swfactory.adapters import github as swgithub
from swfactory.adapters import orca as sworca
from swfactory.adapters import terminals
from swfactory.adapters.agents import codex as swcodex
from swfactory.adapters.agents import grok as swgrok
from swfactory.app.agents import models
from swfactory.app.agents import spawn as swspawn
from swfactory.app.init import trust
from swfactory.board import daemon as swdaemon
from swfactory.cli.dispatch import main
from swfactory.core import system
from swfactory.domain import records as swrecords
from swfactory.store import critiques as swcritiques
from swfactory.store import planning as swplanning
from swfactory.store import quick as swquick_records
from swfactory.store import runs as swruns
from swfactory.store.state import TaskStore, now

CHANGE = "CHG-0012"
TASK = "CHG-0012-01"
FOLDER = f".factory/changes/{CHANGE}"
BRIEF_1 = "  complexity: normal\n  brief: |\n    Add the rule. Read src/bookings/model.py first.\n"
BRIEF_2 = "  complexity: complex\n  brief: Sync them. Copy the sync of src/bookings.\n"
DESIGN = (VALID.replace("depends_on: [CHG-0012-01, CHG-0007-03]", "depends_on: [CHG-0012-01]")
          .replace("  complexity: normal\n", BRIEF_1, 1).replace("  complexity: complex\n", BRIEF_2, 1))
FAKES = Path(__file__).parent / "fakes"
# The fakes are Python scripts: run them with this Python, which also works on Windows.
OVERRIDES = {f"SWFACTORY_{name.upper()}": json.dumps([sys.executable, str(FAKES / name)]) for name in ("orca", "gh")}

# Modules whose behaviour depends on the operating system (processes, signals, locks, paths,
# encodings, the Git and Orca/gh boundaries): `uv run pytest -m platform` runs them locally.
PLATFORM_MODULES = {
    "test_agent_event", "test_agent_models", "test_agents", "test_antigravity", "test_approve", "test_board",
    "test_board_port", "test_checks",
    "test_claim_launch", "test_config", "test_design_cli", "test_design_parse", "test_doctor",
    "test_e2e", "test_evidence_status", "test_harness", "test_improve_extract", "test_init", "test_init_trust",
    "test_landing", "test_launcher", "test_launcher_pty", "test_locks", "test_merged_at", "test_models",
    "test_orca", "test_orca_workspace", "test_output", "test_paths", "test_publish", "test_quick", "test_report",
    "test_review", "test_runs", "test_secrets", "test_shared_verification", "test_snapshot", "test_state",
    "test_sync", "test_system", "test_telemetry", "test_terminal_choice", "test_terminals", "test_trial",
    "test_trust", "test_verify", "test_verify_locks", "test_verify_places", "test_verify_runs", "test_workspaces",
}

# A test that uses one of these, directly or through another fixture, is `integration`; the rest are
# `unit`. Add here any new heavy fixture (Git repository, worktree, live HTTP server, real process or
# harness). A test that starts one in its own body says `@pytest.mark.integration` itself.
HEAVY_FIXTURES = frozenset({"repo", "terminal"})


def git(*args: str, cwd: Path) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return result.stdout.strip()


@dataclass
class Repo:
    """A main checkout cloned from a bare "remote", with helpers to add worktrees and commits."""

    root: Path
    remote: Path

    def add_worktree(self, name: str, base: str = "main") -> Path:
        path = self.root.parent / "worktrees" / name
        git("worktree", "add", "-b", name, str(path), base, cwd=self.root)
        return path

    def commit(self, path: str, content: str, message: str, cwd: Path | None = None) -> str:
        where = cwd or self.root
        file = where / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content)
        git("add", path, cwd=where)
        git("commit", "-q", "-m", message, cwd=where)
        return git("rev-parse", "HEAD", cwd=where)


@pytest.fixture(autouse=True, scope="session")
def cheap_io() -> Iterator[None]:
    """Two costs no test is about: `fsync` (durability the tests do not need) and argparse looking for a
    translation file on disk for every message it builds (the C locale has none, so the text is the same)."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "fsync", lambda fd: None)
        patch.setattr(argparse, "_", lambda message: message)
        yield


@pytest.fixture(autouse=True)
def unit_guard(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Fails a `unit` test that uses a heavy fixture or starts a process or a server (so also `git`),
    even when the code under test swallows the error. Yields what it refused."""
    refused: list[str] = []
    if not request.node.get_closest_marker("unit"):
        yield refused
        return

    def refuse(what: str) -> None:
        refused.append(what)
        raise AssertionError(f"a unit test {what}: mark it integration (see HEAVY_FIXTURES in conftest)")

    real_popen = subprocess.Popen.__init__

    def popen(self: Any, args: Any, *rest: Any, **kwargs: Any) -> None:
        if not (isinstance(args, list) and args[0] == "ps"):  # how macOS asks whether a process is alive
            refuse(f"started a process: {args}")
        real_popen(self, args, *rest, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "__init__", popen)
    monkeypatch.setattr(multiprocessing.process.BaseProcess, "start", lambda self: refuse("started a process"))
    monkeypatch.setattr(socketserver.BaseServer, "__init__", lambda self, *args: refuse("opened a server"))
    if hasattr(os, "fork"):
        monkeypatch.setattr(os, "fork", lambda: refuse("forked a process"))
    try:
        import pty
    except ImportError:
        pty = None  # type: ignore[assignment]
    if pty is not None:
        monkeypatch.setattr(pty, "fork", lambda: refuse("opened a pty"))
        monkeypatch.setattr(pty, "openpty", lambda: refuse("opened a pty"))
    heavy = HEAVY_FIXTURES.intersection(request.fixturenames)
    assert not heavy, f"a unit test uses {sorted(heavy)}: remove its `unit` mark"
    yield refused
    assert not refused, f"a unit test {refused[0]}: mark it integration"


@pytest.fixture(autouse=True)
def no_leftover_board(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A board runs until it is stopped: one a test started in the background and left is killed."""
    started: list[subprocess.Popen[bytes]] = []

    def popen(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        started.append(subprocess.Popen(*args, **kwargs))
        return started[-1]

    monkeypatch.setattr(swdaemon, "subprocess",
                        SimpleNamespace(Popen=popen, DEVNULL=subprocess.DEVNULL, STDOUT=subprocess.STDOUT))
    yield
    for process in started:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """No real Orca session variables, a Git identity that does not depend on the machine, and the
    fake `orca` and `gh` first on PATH, so no test can reach the real tools (the fakes refuse to
    run unless their fixture is used)."""
    # No test opens a real terminal: the choice is manual and the programs of the openers refuse to start,
    # unless a test replaces them (the fakes of test_terminals.py) or SWFACTORY_REAL_TERMINAL is set.
    if not os.environ.get("SWFACTORY_REAL_TERMINAL"):
        real_spawn, real_run = terminals.spawn, terminals.run

        def guarded_spawn(argv: list[str], cwd: Path | None = None, **options: object) -> int:
            if argv[0] != sys.executable and shutil.which(argv[0]):
                raise AssertionError(f"a test tried to open a real terminal: {argv[0]}")
            return real_spawn(argv, cwd, **options)

        def guarded_run(argv: list[str], timeout: float) -> tuple[int, str]:
            if argv[0] in ("osascript", "xdotool", "xprop", "tmux"):
                raise AssertionError(f"a test tried to drive a real terminal: {argv[0]}")
            return real_run(argv, timeout)

        monkeypatch.setattr(terminals, "spawn", guarded_spawn)
        monkeypatch.setattr(terminals, "run", guarded_run)
        monkeypatch.setattr(swspawn, "detect", lambda preferred=None: terminals.Manual())
    models._orca_asked.clear()  # what Orca said about the models, once per process
    swgrok.reset_models_cache()  # `grok models`, once per process
    sworca.reset_ready()  # one answer of "is Orca running" per test
    monkeypatch.setattr(swcodex, "_account_cache", None)  # the host's Codex accounts, read again per test
    for name in list(os.environ):
        if name.startswith("ORCA_"):
            monkeypatch.delenv(name)
    monkeypatch.delenv("TMUX", raising=False)  # tests that want an inside-tmux session set it explicitly
    real_which = shutil.which  # an installed swfactory is never the one a test's hooks or launcher run
    monkeypatch.setattr("swfactory.adapters.agents.commands.shutil.which",
                        lambda name, *args, **kw: None if name == "swfactory" else real_which(name, *args, **kw))
    # No test reads or writes an agent's real settings (~/.claude.json, $CLAUDE_CONFIG_DIR, ~/.codex): swfactory's
    # first-time trust step edits them. HOME and CODEX_HOME point into a temporary folder of the test
    # (CLAUDE_CONFIG_DIR is unset just below), and a test that needs another home sets it itself.
    home = tmp_path_factory.mktemp("agent-home")  # beside tmp_path: a test may list that folder
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("CODEX_HOME", str(home / ".codex"))
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)  # a `-m` filter is not for the pytest a test runs
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)  # the agent running the tests may set it
    monkeypatch.setattr(trust, "which", lambda name: None)  # no agent installed, unless a test says so
    monkeypatch.delenv("APPDATA", raising=False)  # on Windows Orca's real files are there, whatever the home is
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text(
        "[user]\n\temail = person@example.com\n\tname = Person\n[init]\n\tdefaultBranch = main\n"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("PATH", f"{FAKES}{os.pathsep}{os.environ['PATH']}")
    for variable, command in OVERRIDES.items():
        monkeypatch.setenv(variable, command)
    monkeypatch.setenv("SWFACTORY_ANTIGRAVITY", str(tmp_path / "nonexistent-agy"))
    monkeypatch.delenv("GROK_HOME", raising=False)  # no test reads the real ~/.grok
    monkeypatch.setenv("SWFACTORY_GROK", str(tmp_path / "nonexistent-grok"))


@pytest.fixture(autouse=True)
def check_written_records(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify every record written by existing tests matches its `swfactory.domain.records` TypedDict."""
    if request.node.get_closest_marker("allow_unknown_record_keys"):
        return
    real_critique_write = swcritiques._write
    real_quick_write = swquick_records._write
    real_planning_write = swplanning._write
    real_runs_write = swruns._write
    real_task_write = TaskStore._write_json

    def checked_critique_write(root: Path, record: swrecords.CritiqueRecord) -> None:
        check_record(record, swrecords.CritiqueRecord, require_all=False)
        real_critique_write(root, record)

    def checked_quick_write(state_dir: Path, data: swrecords.QuickDocument) -> None:
        check_record(data, swrecords.QuickDocument, require_all=False)
        real_quick_write(state_dir, data)

    def checked_planning_write(state_dir: Path, data: swrecords.PlanningDocument) -> None:
        check_record(data, swrecords.PlanningDocument, require_all=False)
        real_planning_write(state_dir, data)

    def checked_runs_write(root: Path, run: swrecords.RunRecord) -> None:
        check_record(run, swrecords.RunRecord, require_all=False)
        real_runs_write(root, run)

    def checked_task_write(self: TaskStore, task_id: str, state: swrecords.TaskRecord) -> None:
        check_record(state, swrecords.TaskRecord, require_all=False)
        real_task_write(self, task_id, state)

    monkeypatch.setattr(swcritiques, "_write", checked_critique_write)
    monkeypatch.setattr(swquick_records, "_write", checked_quick_write)
    monkeypatch.setattr(swplanning, "_write", checked_planning_write)
    monkeypatch.setattr(swruns, "_write", checked_runs_write)
    monkeypatch.setattr(TaskStore, "_write_json", checked_task_write)


def load_fake(name: str) -> ModuleType:
    loader = SourceFileLoader(f"fake_{name}_tool", str(FAKES / name))
    module = module_from_spec(spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


FAKE_MODULES = {"SWFACTORY_ORCA": load_fake("orca"), "SWFACTORY_GH": load_fake("gh")}
FAKE_LOCK = threading.Lock()  # one call at a time: the fakes keep state in files and module globals


def run_fake(variable: str, args: list[str], cwd: Path | None) -> subprocess.CompletedProcess[str]:
    """What `subprocess.run` of the fake would have returned, without starting an interpreter."""
    argv = [os.fspath(a) for a in args]
    if cwd is not None and not Path(cwd).is_dir():
        raise FileNotFoundError(cwd)
    where = os.path.realpath(cwd or os.getcwd())
    with FAKE_LOCK:
        try:
            code, out, err = FAKE_MODULES[variable].main(argv, where)
        except Exception:  # a crash in the script is a failed command, not an error in the caller
            code, out, err = 1, "", traceback.format_exc()
    return subprocess.CompletedProcess(argv, code, out, err)


@pytest.fixture(autouse=True)
def in_process_fakes(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, isolated_env: None) -> None:
    """Answer `orca` and `gh` calls in this process. Only while the override still points at the
    fake: a test that points it elsewhere (or removes it) gets the product's real subprocess."""
    if request.node.get_closest_marker("real_fakes"):
        return
    real_orca, real_gh = sworca._exec, swgithub._gh_done

    def orca_exec(args: list[str], cwd: Path | None, timeout: float | None = None) -> Any:
        if os.environ.get("SWFACTORY_ORCA") != OVERRIDES["SWFACTORY_ORCA"]:
            return real_orca(args, cwd, timeout)
        return run_fake("SWFACTORY_ORCA", args, cwd)

    def gh_done(args: list[str], cwd: Path, timeout: float | None) -> Any:
        if os.environ.get("SWFACTORY_GH") != OVERRIDES["SWFACTORY_GH"]:
            return real_gh(args, cwd, timeout)
        return run_fake("SWFACTORY_GH", args, cwd)

    monkeypatch.setattr(sworca, "_exec", orca_exec)
    monkeypatch.setattr(swgithub, "_gh_done", gh_done)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        real_fakes = item.get_closest_marker("real_fakes")
        if item.path.stem in PLATFORM_MODULES or real_fakes:
            item.add_marker(pytest.mark.platform)
        heavy = HEAVY_FIXTURES.intersection(getattr(item, "fixturenames", ()))
        integration = heavy or real_fakes or item.get_closest_marker("integration")
        item.add_marker(pytest.mark.integration if integration else pytest.mark.unit)


def worktree_paths(root: Path) -> set[Path]:
    """Every worktree of the clone as a resolved path (git prints C:/... on Windows)."""
    listing = git("worktree", "list", "--porcelain", cwd=root)
    return {Path(line.removeprefix("worktree ")).resolve() for line in listing.splitlines()
            if line.startswith("worktree ")}


def set_home(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    """Make `path` the home folder for this process and its children (HOME, or USERPROFILE on Windows)."""
    monkeypatch.setenv("HOME", str(path))
    monkeypatch.setenv("USERPROFILE", str(path))


def build_repo(folder: Path) -> None:
    """A bare "remote" and a checkout of it with one pushed commit, in `folder`."""
    remote = folder / "remote.git"
    git("init", "-q", "--bare", "-b", "main", str(remote), cwd=folder)
    root = folder / "project"
    root.mkdir()
    git("init", "-q", "-b", "main", cwd=root)
    git("remote", "add", "origin", str(remote), cwd=root)
    created = Repo(root=root, remote=remote)
    created.commit("README.md", "# project\n", "initial commit")
    git("push", "-q", "-u", "origin", "main", cwd=root)
    git("remote", "set-head", "origin", "main", cwd=root)
    # A copy has new inodes and change times: compare only what the copy keeps, or Git would see
    # every file as touched.
    git("config", "core.checkStat", "minimal", cwd=root)
    git("config", "core.trustctime", "false", cwd=root)
    for sample in [*remote.glob("hooks/*.sample"), *root.glob(".git/hooks/*.sample")]:
        sample.unlink()


def shared_folder(tmp_path_factory: pytest.TempPathFactory, worker_id: str, name: str) -> Path:
    """A folder every xdist worker of this run sees: each has its own base folder inside the run's."""
    if worker_id == "master":  # no xdist: the parent of the base folder outlives the run
        return tmp_path_factory.mktemp(name)
    folder = tmp_path_factory.getbasetemp().parent / f"shared-{name}"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


@pytest.fixture(scope="session")
def repo_template(tmp_path_factory: pytest.TempPathFactory, worker_id: str) -> Path:
    """Where the run keeps the repository every test copies; the first `repo` builds it."""
    return shared_folder(tmp_path_factory, worker_id, "repo-template")


def config_value(path: Path) -> str:
    return str(path).replace("\\", "\\\\")


@pytest.fixture
def repo(tmp_path: Path, repo_template: Path) -> Repo:
    if not (repo_template / "built").exists():
        with system.exclusive_lock(repo_template / "lock"):
            if not (repo_template / "built").exists():  # another worker may have built it meanwhile
                build_repo(repo_template)
                (repo_template / "built").touch()
    remote, root = tmp_path / "remote.git", tmp_path / "project"
    shutil.copytree(repo_template / "remote.git", remote)
    shutil.copytree(repo_template / "project", root)
    config = root / ".git" / "config"
    lines = config.read_text(encoding="utf-8").splitlines()
    url = f"\turl = {config_value(remote)}"
    config.write_text("\n".join(url if line.strip().startswith("url = ") else line for line in lines) + "\n",
                      encoding="utf-8")
    return Repo(root=root, remote=remote)


@pytest.fixture(scope="session")
def snapshots(tmp_path_factory: pytest.TempPathFactory, worker_id: str) -> Path:
    """Where the run keeps the expensive states (a task ready to finish, a finished one) that
    the first test needing one builds and the rest copy."""
    return shared_folder(tmp_path_factory, worker_id, "snapshots")


def _spellings(path: Path) -> list[str]:
    """How `path` can appear in a text file: as printed, resolved, with slashes, JSON-escaped."""
    return [text for item in (path, path.resolve())
            for text in (str(item), item.as_posix(), str(item).replace("\\", "\\\\"))]


def save_snapshot(snapshots: Path, name: str, tmp_path: Path) -> None:
    """Keep everything the test built under `tmp_path`, to restore it in another test. The folder
    appears under `name` only once it and its `.base` are whole."""
    staging = Path(tempfile.mkdtemp(prefix=f"{name}.tmp.", dir=snapshots))
    shutil.copytree(tmp_path, staging, ignore=shutil.ignore_patterns("gitconfig"), dirs_exist_ok=True)
    (snapshots / f"{name}.base").write_text(str(tmp_path), encoding="utf-8")
    system.replace(staging, snapshots / name)


def _writable_then_retry(function, path, _exc) -> None:  # type: ignore[no-untyped-def]
    """Git makes its objects read-only, which Windows refuses to delete: clear the flag and retry."""
    os.chmod(path, stat.S_IWRITE)
    function(path)


def restore_snapshot(snapshots: Path, name: str, tmp_path: Path) -> bool:
    """Put the snapshot in `tmp_path` (False if nobody saved it yet). Copies keep what the first
    test wrote, with its folder name swapped for this test's in every text file but Git objects."""
    source = snapshots / name
    if not source.exists():
        return False
    old = Path((snapshots / f"{name}.base").read_text(encoding="utf-8"))
    for entry in source.iterdir():
        target = tmp_path / entry.name
        if target.is_dir():
            shutil.rmtree(target, **{"onexc" if sys.version_info >= (3, 12) else "onerror": _writable_then_retry})
        shutil.copytree(entry, target) if entry.is_dir() else shutil.copy2(entry, target)
    swaps = list(zip(_spellings(old), _spellings(tmp_path), strict=True))
    for folder, dirs, files in os.walk(tmp_path):
        dirs[:] = [d for d in dirs if d != "objects"]
        for file in files:
            path = Path(folder, file)
            data = path.read_bytes()
            changed = data
            for before, after in swaps:
                changed = changed.replace(before.encode(), after.encode())
            if changed != data:  # Git leaves some files read-only, and a worktree's `.git` hidden on
                os.chmod(path, stat.S_IREAD | stat.S_IWRITE)  # Windows, which refuses to recreate it
                with path.open("r+b") as handle:
                    handle.write(changed)
                    handle.truncate()
    _restamp_runs(tmp_path)
    return True


def _restamp_runs(tmp_path: Path) -> None:
    """Agents of a snapshot were opened just now: one nobody started counts as dead after a few minutes,
    which a slow run of the suite reaches."""
    for path in tmp_path.glob("*/.factory/state/runs/*.json"):
        run = json.loads(path.read_text(encoding="utf-8"))
        run.update({key: now() for key in ("created_at", "opened_at") if run.get(key)})
        path.write_text(json.dumps(run), encoding="utf-8")


def build_once(snapshots: Path, name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, root: Path,
               build: Callable[[], None]) -> None:
    """Run `build` (in `root`) only for the first test of the run that asks for `name`; the others
    wait for it and get a copy of what it left under `tmp_path`. The copy replaces the repository
    folder, so the working directory moves out of it meanwhile."""
    monkeypatch.chdir(tmp_path)
    if not restore_snapshot(snapshots, name, tmp_path):
        with system.exclusive_lock(snapshots / f"{name}.lock"):
            if not restore_snapshot(snapshots, name, tmp_path):  # another worker may have built it
                monkeypatch.chdir(root)
                build()
                save_snapshot(snapshots, name, tmp_path)
    monkeypatch.chdir(root)


class FakeTool:
    def __init__(self, state: Path) -> None:
        self.state = state

    def calls(self) -> list[list[str]]:
        log = self.state / "calls.jsonl"
        if not log.exists():
            return []
        return [json.loads(line)["argv"] for line in log.read_text().splitlines()]


class FakeOrca(FakeTool):
    def respond(self, command: str, stdout: Any, exit: int = 0, target: str | None = None) -> None:
        """Replace the answer to `command` (e.g. "terminal show") with `stdout` and `exit`;
        `target` limits it to one --terminal/--worktree value."""
        self._write(command, {"exit": exit, "stdout": stdout}, target)

    def respond_sequence(
        self, command: str, answers: list[dict[str, Any]], target: str | None = None
    ) -> None:
        """Answer `command` with each {"exit", "stdout"} in turn, then with the default answer."""
        self._write(command, answers, target)

    def _write(self, command: str, spec: Any, target: str | None) -> None:
        responses = self.state / "responses"
        responses.mkdir(parents=True, exist_ok=True)
        name = command.replace(" ", "-") + (f"@{target}" if target else "")
        (responses / f"{name}.json").write_text(json.dumps(spec))

    def respond_fixture(self, command: str, fixture: str, exit: int = 0, target: str | None = None) -> None:
        self.respond(command, load_fixture(fixture), exit, target)

    def fail(self, command: str, code: str = "runtime_error", message: str = "fake failure") -> None:
        self.respond(command, orca_error(code, message), exit=1)


def orca_error(code: str, message: str) -> dict[str, Any]:
    return {"id": "fake", "ok": False, "error": {"code": code, "message": message}, "_meta": {}}


class FakeGh(FakeTool):
    def prs(self) -> list[dict[str, Any]]:
        file = self.state / "prs.json"
        return json.loads(file.read_text()) if file.exists() else []

    def set_pr(self, number: int, **fields: Any) -> None:
        """Change a pull request as GitHub would (e.g. state="MERGED")."""
        prs = self.prs()
        next(p for p in prs if p["number"] == number).update(fields)
        (self.state / "prs.json").write_text(json.dumps(prs, indent=2))

    def set_scanning(self, alerts: dict[str, list[dict[str, Any]]] | None = None, **fields: Any) -> None:
        """Code scanning as GitHub answers it: alerts per ref (`refs/pull/1/merge`), or `error=` to fail."""
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "scanning.json").write_text(json.dumps({"alerts": alerts or {}, **fields}))

    def scanning_calls(self) -> list[str]:
        file = self.state / "calls.jsonl"
        calls = [json.loads(line)["argv"] for line in file.read_text().splitlines()] if file.exists() else []
        return [c[1] for c in calls if c[:1] == ["api"] and "/code-scanning/" in c[1]]

    def set_job_log(self, job_id: str, stdout: str = "", *, exit_code: int = 0, stderr: str = "") -> None:
        """Set the `--log-failed` output (or failure) for a GitHub Actions job id."""
        self.state.mkdir(parents=True, exist_ok=True)
        file = self.state / "job_logs.json"
        logs = json.loads(file.read_text()) if file.exists() else {}
        logs[str(job_id)] = {"stdout": stdout, "exit_code": exit_code, "stderr": stderr}
        file.write_text(json.dumps(logs, indent=2))

    def fail(self, message: str = "gh: authentication required") -> None:
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "fail").write_text(message)


def load_fixture(name: str) -> Any:
    return json.loads((Path(__file__).parent / "fixtures" / "orca" / f"{name}.json").read_text())


@pytest.fixture
def fake_orca(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, repo: Repo) -> FakeOrca:
    """Fake orca bound to the `repo` fixture: workspaces are worktrees of that repo."""
    state = tmp_path / "fake-orca"
    monkeypatch.setenv("FAKE_ORCA_DIR", str(state))
    monkeypatch.setenv("FAKE_ORCA_REPO", str(repo.root))
    return FakeOrca(state)


@pytest.fixture
def fake_gh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeGh:
    state = tmp_path / "fake-gh"
    monkeypatch.setenv("FAKE_GH_DIR", str(state))
    return FakeGh(state)


def cli(capsys, *argv):
    """Run `swfactory <argv> --json` (`--full` too, except for `task review`): (exit code, parsed output)."""
    code = main([*argv, "--json", *([] if argv[:2] == ("task", "review") else ["--full"])])
    return code, json.loads(capsys.readouterr().out)


def show(capsys):
    code, out = cli(capsys, "task", "show", TASK)
    assert code == 0, out
    return out["data"]


@pytest.fixture
def project(repo, fake_orca, monkeypatch, capsys, snapshots, tmp_path):
    """The main checkout with CHANGE's design approved (its tasks are ready)."""

    def build() -> None:
        folder = repo.root / FOLDER
        folder.mkdir(parents=True)
        (folder / "design.md").write_text(DESIGN)
        assert main(["design", "approve", CHANGE, "--message", "apruebo CHG-0012"]) == 0

    build_once(snapshots, "project", tmp_path, monkeypatch, repo.root, build)
    capsys.readouterr()
    return repo


@pytest.fixture
def store(project):
    return TaskStore(project.root / ".factory" / "state")
