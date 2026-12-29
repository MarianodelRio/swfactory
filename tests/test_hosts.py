"""Host opener and workspace host registries."""

from __future__ import annotations

from pathlib import Path

from swfactory.adapters import hosts, orca, terminals, workspace_host
from swfactory.core.output import EXIT_UNAVAILABLE, FactoryError


def test_registered_openers_have_non_empty_unique_names_and_labels() -> None:
    names = hosts.opener_names()
    assert names
    assert len(names) == len(set(names))
    for name in names:
        opener = hosts.opener(name)
        assert isinstance(opener, terminals.TerminalOpener)
        assert opener.name == name and opener.name.strip()
        assert isinstance(opener.label, str) and opener.label.strip()


def test_registry_order_matches_choice_order() -> None:
    assert hosts.opener_names() == ["orca", "manual", *terminals.names(), "tmux"]
    assert hosts.AUTO_FIRST == (orca.OrcaTerminal,)


def test_unknown_opener_returns_none() -> None:
    assert hosts.opener("no-such-opener") is None


def test_factory_error_unconfirmed_flag() -> None:
    assert FactoryError("launch_failed", "boom", EXIT_UNAVAILABLE).unconfirmed is False
    assert orca.OrcaTimeout("timed out").unconfirmed is False
    assert orca.OrcaError("no answer").unconfirmed is True
    assert orca.OrcaError("refused", orca_code="ERR").unconfirmed is False


def test_workspace_host_base_defaults() -> None:
    plain = workspace_host.WorkspaceHost()
    assert plain.usable() is False
    assert plain.register_repo(Path("/repo")) == []
    assert plain.update_card(Path("/wt"), "CHG-1", "Title", "in_progress", "next", discover=True) == []
    assert plain.link_pull_request(Path("/wt"), 7) == []
    assert plain.open_url("http://127.0.0.1:8765/", Path("/repo")) is False
    assert plain.accounts() == {}


def test_registered_workspace_hosts_have_unique_names() -> None:
    assert hosts.HOSTS
    names = [h.name for h in hosts.HOSTS]
    assert len(names) == len(set(names))
    assert all(isinstance(h, workspace_host.WorkspaceHost) and h.name.strip() for h in hosts.HOSTS)
    assert isinstance(hosts.host("orca"), orca.OrcaHost)
    assert hosts.host("no-such-host") is None


def test_hosts_helpers_delegate_to_usable_hosts(monkeypatch) -> None:
    events: list[tuple[str, tuple[object, ...]]] = []

    class FakeHost(workspace_host.WorkspaceHost):
        name = "fake"

        def usable(self, min_version: str | None = None) -> bool:
            events.append(("usable", (min_version,)))
            return True

        def register_repo(self, main: Path) -> list[str]:
            events.append(("register_repo", (main,)))
            return ["reg-warn"]

        def update_card(self, path: Path, task_id: str, title: str, state: str, detail: str | None,
                        discover: bool = False) -> list[str]:
            events.append(("update_card", (path, task_id, title, state, detail, discover)))
            return ["card-warn"]

        def link_pull_request(self, path: Path, number: int) -> list[str]:
            events.append(("link_pull_request", (path, number)))
            return ["pr-warn"]

        def open_url(self, url: str, main: Path) -> bool:
            events.append(("open_url", (url, main)))
            return True

    monkeypatch.setattr(hosts, "HOSTS", (workspace_host.WorkspaceHost(), FakeHost()))
    assert hosts.register_repo(Path("/repo"), min_version="1.4") == ["reg-warn"]
    assert hosts.update_card(Path("/wt"), "CHG-1", "T", "in_progress", "next", discover=True) == ["card-warn"]
    assert hosts.link_pull_request(Path("/wt"), 12) == ["pr-warn"]
    assert hosts.open_url("http://127.0.0.1:8765/", Path("/repo")) == ("fake", [])
    assert events == [
        ("usable", ("1.4",)),
        ("register_repo", (Path("/repo"),)),
        ("usable", (None,)),
        ("update_card", (Path("/wt"), "CHG-1", "T", "in_progress", "next", True)),
        ("usable", (None,)),
        ("link_pull_request", (Path("/wt"), 12)),
        ("usable", (None,)),
        ("open_url", ("http://127.0.0.1:8765/", Path("/repo"))),
    ]


def test_orca_host_accounts_delegates_to_orca_accounts(monkeypatch) -> None:
    sample = {"claude": {"accounts": [{"id": "a1", "home": "/h", "active": True}]}}
    monkeypatch.setattr(orca, "accounts", lambda: sample)
    assert orca.OrcaHost().accounts() == sample


def test_hosts_accounts_returns_the_first_non_empty_answer_without_asking_usable(monkeypatch) -> None:
    called: list[str] = []

    def make(name: str, found: dict) -> workspace_host.WorkspaceHost:
        class Host(workspace_host.WorkspaceHost):
            def usable(self, min_version: str | None = None) -> bool:
                raise AssertionError("accounts() must not probe usable(): each host answers {} by itself")

            def accounts(self):
                called.append(name)
                return found

        host = Host()
        host.name = name
        return host

    first = {"claude": {"accounts": [{"id": "a1"}]}}
    monkeypatch.setattr(hosts, "HOSTS", (make("empty", {}), make("active", first),
                                         make("trailing", {"claude": {"accounts": [{"id": "a2"}]}})))
    assert hosts.accounts() == first
    assert called == ["empty", "active"]

    monkeypatch.setattr(hosts, "HOSTS", (make("empty", {}),))
    assert hosts.accounts() == {}


def test_context_and_claude_roots_use_hosts_accounts(monkeypatch, tmp_path) -> None:
    from swfactory.adapters.agents import claude as claude_adapter
    from swfactory.app import task_context
    from swfactory.store import state

    account_home = tmp_path / "acct"
    sample = {"claude": {"accounts": [{"id": "a1", "home": str(account_home), "active": True}]}}
    monkeypatch.setattr(hosts, "accounts", lambda: sample)
    monkeypatch.setattr(orca, "accounts", lambda: (_ for _ in ()).throw(AssertionError("direct orca.accounts call")))

    ctx = task_context.Context(tmp_path, state.TaskStore(tmp_path / "state"))
    assert ctx.accounts() == sample
    assert account_home / "projects" in claude_adapter.session_roots(tmp_path)
