"""The one engine of a card's state word, cause, button and notice (`domain/card.py`)."""

from __future__ import annotations

from typing import Any

import pytest

from swfactory.core.languages import say
from swfactory.domain import card as domain_card
from swfactory.domain import why as domain_why
from swfactory.domain.why import CODES, Who, make_why
from swfactory.domain.why_planning import CHANGE_CODES, IDEA_CODES

MODES = ("copilot", "autopilot")
STATES = {"Idea", "Designing", "Design ready", "To do", "Working", "Verifying", "Reviewing", "Waiting for CI",
          "Merging", "Category approval", "Ready to merge", "Stopped", "Done"}
BUTTONS = {None, "design", "approve", "start", "approve_category", "merge"}
MERGE_CODES = ("ready_to_merge", "not_published", "pushed_no_pr", "finished", "incoming_review_needed")


def why(code: str, who: Who = "person", text: str = "Because.", **params: Any) -> domain_why.Why:
    refs: list[domain_why.WhyRef] = [{"type": "task", "id": "CHG-1.1"}]
    return make_why(code, who, say(text, **params), say("Next."), refs=refs)


def card(code: str, mode: str = "copilot", kind: str = "task", who: Who = "person", **kw: Any) -> domain_card.Card:
    return domain_card.card(why(code, who), mode, kind, **kw)  # type: ignore[arg-type]


def test_every_why_code_has_one_row_and_no_other() -> None:
    assert set(domain_card.TABLE) == CODES | CHANGE_CODES | IDEA_CODES


@pytest.mark.parametrize("kind, codes", [("task", CODES), ("change", CHANGE_CODES), ("idea", IDEA_CODES)])
def test_every_card_is_one_of_the_words_and_buttons(kind: str, codes: frozenset[str]) -> None:
    for code in codes:
        for mode in MODES:
            for who in ("person", "agent", "nobody"):
                found = card(code, mode, kind, who)  # type: ignore[arg-type]
                assert found["state"] in STATES or found["state"].startswith("Waits for "), (code, found)
                assert found["button"] in BUTTONS
                if found["state"] == "Stopped":
                    assert found["button"] is None and found["cause"], (code, mode, kind)
                if mode == "autopilot":
                    assert found["button"] not in ("start", "merge"), (code, kind)


@pytest.mark.parametrize("code", MERGE_CODES)
def test_the_merge_button_is_copilots(code: str) -> None:
    mine, engines = card(code), card(code, "autopilot")
    assert (mine["state"], mine["button"], mine["notify"]) == ("Ready to merge", "merge", True)
    assert (engines["state"], engines["button"], engines["notify"]) == ("Merging", None, False)
    assert engines["cause"]


def test_a_requested_merge_is_merging_without_a_button() -> None:
    found = card("ready_to_merge", merge_requested=True)
    assert (found["state"], found["button"], found["notify"]) == ("Merging", None, False)
    assert card("ci_running", merge_requested=True)["state"] == "Waiting for CI"


def test_the_start_button_is_copilots_and_never_notifies() -> None:
    mine, engines = card("ready_to_start"), card("ready_to_start", "autopilot")
    assert (mine["state"], mine["button"], mine["notify"]) == ("To do", "start", False)
    assert (engines["state"], engines["button"], engines["notify"]) == ("To do", None, False)


@pytest.mark.parametrize("code, kind", [("agent_asks", "task"), ("blocked", "task"), ("agent_idle", "task"),
                                        ("designer_asks", "change"), ("designer_idle", "idea")])
def test_what_the_terminal_shows_notifies_only_in_autopilot(code: str, kind: str) -> None:
    assert card(code, "copilot", kind)["notify"] is False
    assert card(code, "autopilot", kind)["notify"] is True


@pytest.mark.parametrize("code", [
    "start_failed", "pilot_held", "workspace_missing", "setup_failed", "account_error", "pr_closed",
    "agent_closed", "incoming_findings", "ci_failed", "scanning_blocked", "merge_unchecked", "merge_failed",
    "findings_unattended", "usage_limit", "reviewer_ended", "checks_failed", "review_stuck"])
def test_what_the_terminal_does_not_show_notifies_in_both_modes(code: str) -> None:
    for mode in MODES:
        found = card(code, mode)
        assert (found["state"], found["notify"], found["cause"]) == ("Stopped", True, "Because.")


def test_a_pause_the_person_asked_for_never_notifies() -> None:
    assert card("paused", "autopilot")["notify"] is False


def test_autopilot_that_will_fix_the_ci_is_working_not_stopped() -> None:
    found = card("ci_failed", "autopilot", engine_fixes_ci=True)
    assert (found["state"], found["notify"]) == ("Working", False)
    assert found["cause"] == "Autopilot fixes the CI."
    assert card("ci_failed", "copilot", engine_fixes_ci=True)["state"] == "Stopped"


def test_lead_fixing_ci_is_working_with_lead_cause_in_both_modes() -> None:
    for mode in MODES:
        found = card("ci_failed", mode, lead_fixes_ci=True, engine_fixes_ci=True)
        assert (found["state"], found["notify"]) == ("Working", False)
        assert found["cause"] == "The lead fixes the CI."
        reworking = card("changes_requested", mode, lead_fixes_ci=True)
        assert (reworking["state"], reworking["notify"]) == ("Working", False)
        assert reworking["cause"] == "The lead fixes the CI."


@pytest.mark.parametrize("code, state", [
    ("usage_limit", "Waits for Claude 14:00"), ("design_change_requested", "Designing"),
    ("reviewer_ended", "Reviewing"), ("checks_failed", "Working")])
def test_what_needs_nobody_is_not_stopped(code: str, state: str) -> None:
    found = domain_card.card(
        make_why(code, "nobody", say("{name} usage limit until {until}.", name="Claude", until="14:00"), say("Next.")),
        "autopilot", "task")
    assert (found["state"], found["notify"]) == (state, False)


def test_waiting_names_what_it_waits_for() -> None:
    assert card("waiting_dependency")["state"] == "Waits for CHG-1.1"
    assert card("design_not_approved")["state"] == "Waits for CHG-1.1"
    assert card("waiting_dependency")["state_msg"]["params"] == {"name": "CHG-1.1"}


def test_design_ready_and_categories_notify_in_both_modes() -> None:
    for mode in MODES:
        for code in ("awaiting_approval", "design_changed"):
            found = card(code, mode, "change")
            assert (found["state"], found["button"], found["notify"]) == ("Design ready", "approve", True)
        for code in ("category_approval", "approval_expired"):
            found = card(code, mode)
            assert (found["state"], found["button"], found["notify"]) == ("Category approval", "approve_category", True)
        task = card("design_changed", mode)  # the change's card carries the button and the notice
        assert (task["state"], task["button"], task["notify"]) == ("Design ready", None, False)


def test_ideas_offer_design_and_a_lost_designer_notifies() -> None:
    new = card("idea_new", "copilot", "idea")
    assert (new["state"], new["button"], new["notify"]) == ("Idea", "design", False)
    lost = card("designer_closed", "copilot", "idea")
    assert (lost["state"], lost["button"], lost["notify"]) == ("Idea", "design", True)
    change = card("designer_closed", "copilot", "change")
    assert (change["state"], change["button"], change["notify"]) == ("Stopped", None, True)
