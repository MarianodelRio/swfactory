"""What a "why" is, and the one rule for an agent that needs the person.

Pure: tasks, changes, ideas and the analyst share it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, TypedDict

from swfactory.core.languages import say
from swfactory.core.output import mask_secrets

Who = Literal["person", "agent", "factory", "ci", "nobody"]
RefType = Literal["task", "change", "pr", "run", "provider", "file", "category", "why_code"]

PARAM_MAX_CHARS = 160


class WhyRef(TypedDict):
    type: RefType
    id: str


class Why(TypedDict):
    code: str
    text: str
    msg: dict[str, Any]
    who: Who
    next: str
    next_msg: dict[str, Any]
    command: str | None
    since: str | None
    refs: list[WhyRef]
    partial: bool


@dataclass(frozen=True)
class RunFact:
    id: str
    role: str
    state: str
    liveness: str = "alive"
    provider_name: str = "Agent"
    error_kind: str | None = None
    detail: str | None = None
    question: str | None = None
    end_reason: str | None = None
    created_at: str | None = None
    last_event_at: str | None = None
    ended_at: str | None = None
    has_session: bool = False
    subagent_running: bool = False


def clean_param(value: Any, limit: int = PARAM_MAX_CHARS) -> str:
    masked = mask_secrets(str(value or ""))
    line = " ".join(masked.split())
    if len(line) <= limit:
        return line
    return line[: limit - 1].rstrip() + "…"


def make_why(
    code: str,
    who: Who,
    text_msg: dict[str, Any],
    next_msg: dict[str, Any],
    *,
    command: str | None = None,
    since: str | None = None,
    refs: list[WhyRef] | None = None,
    partial: bool = False,
) -> Why:
    return {
        "code": code,
        "text": str(text_msg["text"]),
        "msg": text_msg["msg"],
        "who": who,
        "next": str(next_msg["text"]),
        "next_msg": next_msg["msg"],
        "command": command,
        "since": since,
        "refs": refs or [],
        "partial": partial,
    }


@dataclass(frozen=True)
class Voice:
    """The sentences of one kind of agent in each state that needs the person."""

    asks: Callable[[str], dict[str, Any]]
    waits: Callable[[], dict[str, Any]]
    unstarted: Callable[[], dict[str, Any]]
    failed: Callable[[str], dict[str, Any]]


def attention_sentence(voice: Voice, state: str, detail: str) -> dict[str, Any] | None:
    """What `voice` says in `state`, or None when the state asks nothing of the person. `detail` is the
    question or the error."""
    if state == "asking":
        return voice.asks(detail)
    if state == "waiting":
        return voice.waits()
    if state == "unstarted":
        return voice.unstarted()
    if state == "error":
        return voice.failed(detail)
    return None


def attention_why(run: RunFact, voice: Voice, prefix: str, *,
                  commands: Mapping[str, str] | None = None) -> Why | None:
    """The `why` of a run that needs the person, coded `<prefix>_asks`, `_permission`, `_unstarted` or
    `_error`; `commands` by state. Whether a run that is not alive counts is the caller's rule."""
    detail = ""
    if run.state == "asking":
        detail = clean_param(run.question or run.detail or "…")
    elif run.state == "error":
        detail = clean_param(run.detail or "unknown error")
    text_msg = attention_sentence(voice, run.state, detail)
    if text_msg is None:
        return None
    if run.state == "unstarted":
        suffix, next_msg = "unstarted", say("Run its command in a terminal.")
    elif run.state == "error":
        suffix, next_msg = "error", say("Open its terminal, or recover.")
    else:
        suffix = "asks" if run.state == "asking" else "permission"
        next_msg = say("Answer in its terminal.")
    return make_why(
        f"{prefix}_{suffix}", "person", text_msg, next_msg,
        command=(commands or {}).get(run.state),
        since=run.created_at if run.state == "unstarted" else run.last_event_at,
        refs=[{"type": "run", "id": run.id}],
    )
