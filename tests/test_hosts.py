"""Host opener registry: every registered opener has a name, label, and expected choice order."""

from __future__ import annotations

from swfactory import hosts, orca, terminals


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
