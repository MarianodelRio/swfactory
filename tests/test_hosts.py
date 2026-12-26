"""Host opener registry: every registered opener has a name, label, and expected choice order."""

from __future__ import annotations

from swfactory import hosts, orca, terminals
from swfactory.output import EXIT_UNAVAILABLE, FactoryError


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
