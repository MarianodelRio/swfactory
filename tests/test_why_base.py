"""The one rule for an agent that needs the person, shared by tasks, designers and the analyst."""

import pytest

from swfactory.core.languages import say
from swfactory.domain.why_base import RunFact, Voice, attention_sentence, attention_why

VOICE = Voice(
    asks=lambda question: say("The agent asks: {question}", question=question),
    waits=lambda: say("The agent waits for your permission."),
    unstarted=lambda: say("The agent waits for you to start it."),
    failed=lambda detail: say("The agent failed: {detail}", detail=detail),
)


def run(state: str, **over: object) -> RunFact:
    base: dict[str, object] = {"id": "r1", "role": "lead", "state": state, "created_at": "c", "last_event_at": "e"}
    return RunFact(**{**base, **over})  # type: ignore[arg-type]


@pytest.mark.parametrize(("state", "code", "next_step", "since", "command"), [
    ("asking", "agent_asks", "Answer in its terminal.", "e", None),
    ("waiting", "agent_permission", "Answer in its terminal.", "e", None),
    ("unstarted", "agent_unstarted", "Run its command in a terminal.", "c", "open"),
    ("error", "agent_error", "Open its terminal, or recover.", "e", "recover"),
])
def test_each_state_that_needs_the_person(state, code, next_step, since, command) -> None:
    why = attention_why(run(state), VOICE, "agent", commands={"unstarted": "open", "error": "recover"})
    assert why is not None
    assert (why["code"], why["who"], why["next"], why["since"], why["command"]) == (
        code, "person", next_step, since, command)
    assert why["refs"] == [{"type": "run", "id": "r1"}]


def test_the_question_and_the_error_have_a_fallback() -> None:
    assert attention_why(run("asking"), VOICE, "agent")["text"] == "The agent asks: …"  # type: ignore[index]
    assert attention_why(run("error"), VOICE, "agent")["text"] == "The agent failed: unknown error"  # type: ignore[index]


@pytest.mark.parametrize("state", ["working", "idle", "starting", "limited", "setup_failed"])
def test_other_states_are_not_the_ladders(state) -> None:
    assert attention_why(run(state), VOICE, "agent") is None
    assert attention_sentence(VOICE, state, "") is None
