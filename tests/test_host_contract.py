"""Contract tests for TerminalOpener, WorkspaceHost, and minimal fake implementations."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from conftest import TASK, cli

from swfactory.adapters import hosts, orca, terminals, workspace_host
from swfactory.app.agents import spawn
from swfactory.app.task import cards as task_cards
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task_context import Context
from swfactory.core.output import FactoryError
from swfactory.store import config, runs
from swfactory.store.state import State, TaskStore


class _MinimalOpener(terminals.TerminalOpener):
    name = "minimal"
    label = "Minimal"

    def open(self, title: str, cwd: Path, argv: list[str], key: str) -> str | None:
        return None


class FakeOpener(terminals.TerminalOpener):
    """Fake terminal opener recording every lifecycle call."""

    name = "fake-term"
    label = "Fake Terminal"

    def __init__(self, settings: Any = None) -> None:
        super().__init__(settings)
        self.opened: list[tuple[str, Path, list[str], str]] = []
        self.focused: list[str] = []
        self.closed: list[str] = []

    def available(self) -> bool:
        return True

    def open(self, title: str, cwd: Path, argv: list[str], key: str) -> str | None:
        self.opened.append((title, cwd, list(argv), key))
        return f"fake-ref:{key}"

    def focus(self, ref: str) -> bool:
        self.focused.append(ref)
        return True

    def close(self, ref: str) -> bool:
        self.closed.append(ref)
        return True


class FakeHost(workspace_host.WorkspaceHost):
    """Fake workspace host recording every host call."""

    name = "fake-host"

    def __init__(self) -> None:
        self.usable_calls: list[str | None] = []
        self.registered: list[Path] = []
        self.cards: list[tuple[Path, str, str, str, str | None, bool]] = []
        self.pr_links: list[tuple[Path, int]] = []
        self.opened_urls: list[tuple[str, Path]] = []

    def usable(self, min_version: str | None = None) -> bool:
        self.usable_calls.append(min_version)
        return True

    def register_repo(self, main: Path) -> list[str]:
        self.registered.append(main)
        return []

    def update_card(
        self,
        path: Path,
        task_id: str,
        title: str,
        state: str,
        detail: str | None,
        discover: bool = False,
    ) -> list[str]:
        self.cards.append((path, task_id, title, state, detail, discover))
        return []

    def link_pull_request(self, path: Path, number: int) -> list[str]:
        self.pr_links.append((path, number))
        return []

    def open_url(self, url: str, main: Path) -> bool:
        self.opened_urls.append((url, main))
        return True


# --- 1. Registry and base-class contracts -------------------------------------------------------


@pytest.mark.parametrize("opener_cls", hosts.NAMED, ids=lambda cls: cls.name)
def test_registered_openers_contract(opener_cls: type[terminals.TerminalOpener]) -> None:
    assert isinstance(opener_cls.name, str) and opener_cls.name.strip()
    assert isinstance(opener_cls.label, str) and opener_cls.label.strip()
    instance = hosts.opener(opener_cls.name)
    assert isinstance(instance, terminals.TerminalOpener)
    assert instance.name == opener_cls.name
    assert instance.label == opener_cls.label
    assert isinstance(instance.opened_message(), str) and instance.opened_message().strip()
    assert isinstance(instance.conversation_message(), str) and instance.conversation_message().strip()


def test_terminal_opener_base_defaults(tmp_path: Path) -> None:
    opener = _MinimalOpener()
    assert opener.available() is False
    assert opener.focus("ref-1") is False
    assert opener.close("ref-1") is False
    assert opener.opened_message() == "it opened in Minimal"
    assert opener.conversation_message() == "answer its questions in the Minimal it opened in"
    with pytest.raises(FactoryError) as exc_info:
        opener.require()
    assert exc_info.value.code == "terminal_unavailable"
    assert opener.open("title", tmp_path, ["echo"], "k1") is None


@pytest.mark.parametrize("host", hosts.HOSTS, ids=lambda h: h.name)
def test_registered_workspace_hosts_contract(host: workspace_host.WorkspaceHost) -> None:
    assert isinstance(host, workspace_host.WorkspaceHost)
    assert isinstance(host.name, str) and host.name.strip()
    assert hosts.host(host.name) is host


def test_workspace_host_base_defaults(tmp_path: Path) -> None:
    plain = workspace_host.WorkspaceHost()
    assert plain.name == ""
    assert plain.usable() is False
    assert plain.usable("1.4.0") is False
    assert plain.register_repo(tmp_path) == []
    assert plain.update_card(tmp_path, TASK, "Title", "in_progress", "next", discover=True) == []
    assert plain.link_pull_request(tmp_path, 42) == []
    assert plain.open_url("http://127.0.0.1:8765/", tmp_path) is False


# --- 2. End-to-end flow with fake opener and fake workspace host --------------------------------


@pytest.fixture()
def fake_hosts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[list[FakeOpener], FakeHost]:
    created_openers: list[FakeOpener] = []

    class RecordedFakeOpener(FakeOpener):
        def __init__(self, settings: Any = None) -> None:
            super().__init__(settings)
            created_openers.append(self)

    fake_host = FakeHost()
    named = (*hosts.NAMED, RecordedFakeOpener)
    monkeypatch.setattr(hosts, "NAMED", named)
    monkeypatch.setattr(hosts, "_BY_NAME", {cls.name: cls for cls in named})
    monkeypatch.setattr(hosts, "HOSTS", (workspace_host.WorkspaceHost(), fake_host))
    monkeypatch.setenv("SWFACTORY_ORCA", json.dumps([str(tmp_path / "no-such-orca")]))
    orca.reset_ready()
    return created_openers, fake_host


def test_fake_opener_and_host_through_claim_launch_focus_publish_and_close(
    fake_hosts: tuple[list[FakeOpener], FakeHost],
    project: Any,
    store: TaskStore,
    fake_gh: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    created_openers, fake_host = fake_hosts
    (project.root / ".factory" / "config.toml").write_text(
        '[terminal]\nopen = "fake-term"\n',
        encoding="utf-8",
    )
    loaded = config.load_config(project.root / ".factory" / "config.toml")
    assert loaded["terminal"]["open"] == "fake-term"

    # 1. Claim: registers repo and creates the workspace card via FakeHost.
    code, claimed = cli(capsys, "task", "claim", TASK)
    assert code == 0, claimed
    ws_path = Path(claimed["data"]["path"])
    assert fake_host.registered == [project.root]
    assert len(fake_host.cards) == 1
    card_path, card_task, card_title, card_state, card_detail, card_discover = fake_host.cards[0]
    assert card_path.resolve() == ws_path.resolve()
    assert card_task == TASK
    assert card_title
    assert card_state == "in_progress"
    assert card_detail == f"launch the lead agent (swfactory task launch {TASK})"
    assert card_discover is True

    # 2. Launch: opens terminal via FakeOpener and updates card via FakeHost.
    code, launched = cli(capsys, "task", "launch", TASK, "--agent", "claude", "--reviewer", "codex")
    assert code == 0, launched
    run_id = launched["data"]["run"]
    assert launched["data"]["opener"] == "fake-term"
    assert launched["data"]["terminal"] == f"fake-ref:{run_id}"

    assert len(created_openers) >= 1
    opened_calls = [call for opener in created_openers for call in opener.opened]
    assert len(opened_calls) == 1
    title, cwd, argv, key = opened_calls[0]
    assert "lead" in title
    assert cwd.resolve() == ws_path.resolve()
    assert argv[-4:] == ["agent", "run", "--run", run_id]
    assert key == run_id

    run = runs.read(store.root, run_id)
    assert run is not None
    assert run["terminal"] == {"opener": "fake-term", "ref": f"fake-ref:{run_id}"}
    assert spawn.message(run) == "it opened in Fake Terminal"
    assert spawn.message(run, conversation=True) == "answer its questions in the Fake Terminal it opened in"

    assert len(fake_host.cards) == 2
    assert fake_host.cards[1][3] == "in_progress"
    assert fake_host.cards[1][4] == "lead agent claude working"
    assert fake_host.cards[1][5] is False

    # 3. Focus: delegates to FakeOpener.focus with the stored ref.
    focused, focus_msg = spawn.focus(run)
    assert focused is True
    assert focus_msg == "brought to the front in Fake Terminal"
    assert [ref for opener in created_openers for ref in opener.focused] == [f"fake-ref:{run_id}"]

    # 4. Card update + PR link during publish: delegates to FakeHost.
    ctx = Context(project.root, store)
    ctx.use_base("main")
    task = task_catalog.find_task(TASK, ctx)
    project.commit("src/work.py", "x = 1\n", "implement task", cwd=ws_path)
    head_sha = project.commit("src/work2.py", "y = 2\n", "more work", cwd=ws_path)

    def mark_to_merge(state: State) -> State:
        state["state"] = "to_merge"
        state["commits"] = [head_sha]
        state["acceptance"] = {"AC1": {"status": "verified", "evidence": "test", "commit": head_sha}}
        return state

    record = store.update_task(TASK, mark_to_merge, "test_to_merge")
    task_cards.card(task, record, ctx)
    assert fake_host.cards[-1][3] == "to_merge"
    assert fake_host.cards[-1][4] == "1/1 AC verified · to merge"

    code, published = cli(capsys, "task", "publish", TASK)
    assert code == 0, published
    pr_number = published["data"]["pull_request"]["number"]
    assert fake_host.pr_links == [(ws_path.resolve(), pr_number)]
    assert fake_host.cards[-1][3] == "to_merge"
    assert fake_host.cards[-1][4] == f"1/1 AC verified · PR #{pr_number} · to merge"

    # 5. Open URL + Close: delegates to FakeHost.open_url and FakeOpener.close.
    host_name, url_warnings = hosts.open_url("http://127.0.0.1:8765/", project.root)
    assert host_name == "fake-host"
    assert url_warnings == []
    assert fake_host.opened_urls == [("http://127.0.0.1:8765/", project.root)]

    assert spawn.close(run) is True
    assert [ref for opener in created_openers for ref in opener.closed] == [f"fake-ref:{run_id}"]
