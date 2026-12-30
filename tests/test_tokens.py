"""What a task has cost in tokens, from its runs' sessions: by role and kind, unknown when unreadable."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from swfactory.adapters import agents as agent_providers
from swfactory.app.agents import tokens
from swfactory.store import runs

SUBJECT = {"kind": "task", "id": "CHG-1.1"}


def write(path: Path, rows: list[Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in rows), encoding="utf-8")
    return path


def claude_message(message_id: str, **usage: int) -> dict[str, Any]:
    return {"type": "assistant", "message": {"id": message_id, "content": [], "usage": usage}}


def claude_session(path: Path, new: int, cached: int, written: int, output: int) -> Path:
    # a streamed message is written twice, with growing totals: it counts once
    return write(path, [
        claude_message("m1", input_tokens=new, cache_read_input_tokens=cached,
                       cache_creation_input_tokens=written, output_tokens=1),
        claude_message("m1", input_tokens=new, cache_read_input_tokens=cached,
                       cache_creation_input_tokens=written, output_tokens=output),
    ])


def codex_session(path: Path, input_tokens: int, cached: int, output: int) -> Path:
    def event(total: int) -> dict[str, Any]:
        return {"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {
            "input_tokens": total, "cached_input_tokens": cached, "output_tokens": output}}}}
    return write(path, [event(1), event(input_tokens)])  # cumulative: the last one counts


def antigravity_session(path: Path, new: int, cached: int, output: int) -> Path:
    return write(path, [{"type": "USER_INPUT", "content": "hi"},
                        {"type": "PLANNER_RESPONSE", "input_tokens": new, "cache_read_tokens": cached,
                         "output_tokens": output}])


def run_of(state: Path, role: str, provider: str, transcript: Path | None, subagents: list[str] | None = None) -> str:
    run = runs.create(state, SUBJECT, role, provider, "p", str(state), "t")
    runs.update(state, run["id"], lambda r: r.update(
        transcript_path=str(transcript) if transcript else None,
        subagents=[{"id": i, "type": "x"} for i in subagents or []]))
    return run["id"]


def test_tokens_by_role_for_the_three_providers(tmp_path: Path) -> None:
    state = tmp_path / "state"
    lead = claude_session(tmp_path / "p" / "lead.jsonl", 10, 200, 30, 40)
    claude_session(tmp_path / "p" / "lead" / "subagents" / "agent-a1.jsonl", 1, 2, 3, 4)
    run_of(state, "lead", "claude", lead, ["a1"])
    run_of(state, "reviewer", "codex", codex_session(tmp_path / "codex.jsonl", 110, 100, 7))
    run_of(state, "reviewer", "antigravity", antigravity_session(tmp_path / "agy.jsonl", 5, 6, 8))

    found = tokens.for_task(state, "CHG-1.1")

    assert found["roles"]["lead"] == {"tokens": {"new": 10, "cached": 200, "written": 30, "output": 40},
                                      "sessions": 1, "unknown": []}
    assert found["roles"]["helpers"]["tokens"] == {"new": 1, "cached": 2, "written": 3, "output": 4}
    reviewers = found["roles"]["reviewers"]  # Codex input includes its cached tokens
    assert reviewers["tokens"] == {"new": 15, "cached": 106, "written": 0, "output": 15}
    assert reviewers["sessions"] == 2
    assert found["total"]["tokens"] == {"new": 26, "cached": 308, "written": 33, "output": 59}
    assert found["total"]["unknown"] == []


def test_a_missing_session_is_unknown_not_zero(tmp_path: Path) -> None:
    state = tmp_path / "state"
    run_of(state, "lead", "claude", tmp_path / "gone.jsonl", ["a1"])
    run_of(state, "reviewer", "codex", None)
    empty = write(tmp_path / "empty.jsonl", ["not json", {"type": "assistant", "message": {"content": []}}])
    run_of(state, "reviewer", "claude", empty)

    found = tokens.for_task(state, "CHG-1.1")

    assert found["roles"]["lead"]["tokens"] is None and len(found["roles"]["lead"]["unknown"]) == 1
    assert found["roles"]["helpers"]["tokens"] is None and len(found["roles"]["helpers"]["unknown"]) == 1
    assert found["roles"]["reviewers"]["tokens"] is None and len(found["roles"]["reviewers"]["unknown"]) == 2
    assert found["total"]["tokens"] is None and len(found["total"]["unknown"]) == 4


def test_part_unknown_keeps_what_was_read(tmp_path: Path) -> None:
    state = tmp_path / "state"
    run_of(state, "reviewer", "claude", claude_session(tmp_path / "a.jsonl", 1, 2, 3, 4))
    run_of(state, "reviewer", "claude", tmp_path / "missing.jsonl")

    reviewers = tokens.for_task(state, "CHG-1.1")["roles"]["reviewers"]

    assert reviewers["tokens"] == {"new": 1, "cached": 2, "written": 3, "output": 4}
    assert reviewers["sessions"] == 1 and len(reviewers["unknown"]) == 1


def test_a_resumed_lead_counts_its_session_once(tmp_path: Path) -> None:
    state = tmp_path / "state"
    session = claude_session(tmp_path / "lead.jsonl", 1, 2, 3, 4)
    run_of(state, "lead", "claude", session)
    run_of(state, "lead", "claude", session)

    assert tokens.for_task(state, "CHG-1.1")["roles"]["lead"]["tokens"]["new"] == 1


def test_a_task_without_runs_has_no_tokens(tmp_path: Path) -> None:
    found = tokens.for_task(tmp_path / "state", "CHG-1.1")
    assert found["total"] == {"tokens": None, "sessions": 0, "unknown": []}


def test_an_unchanged_file_is_not_read_again(tmp_path: Path, monkeypatch) -> None:
    path = claude_session(tmp_path / "s.jsonl", 1, 2, 3, 4)
    reads = []
    claude = agent_providers.get("claude")
    real = claude.tokens
    monkeypatch.setattr(claude, "tokens", lambda p: reads.append(p) or real(p))

    assert tokens.file_tokens("claude", path) == tokens.file_tokens("claude", path)
    assert len(reads) == 1

    claude_session(path, 55555, 6, 7, 8)  # a different size: read again
    assert tokens.file_tokens("claude", path)["new"] == 55555
    assert len(reads) == 2


def test_for_task_uses_stored_tokens_when_session_is_deleted(tmp_path: Path) -> None:
    state = tmp_path / "state"
    gone = tmp_path / "gone.jsonl"
    r1 = run_of(state, "lead", "claude", gone)
    r2 = run_of(state, "lead", "claude", gone)  # resumed lead pointing to the same deleted path
    stored = {"new": 12, "cached": 340, "written": 56, "output": 78}
    runs.update(state, r1, lambda r: r.update(tokens=stored))
    runs.update(state, r2, lambda r: r.update(tokens=stored))

    found = tokens.for_task(state, "CHG-1.1")
    assert found["roles"]["lead"] == {"tokens": stored, "sessions": 1, "unknown": []}
    assert found["total"] == {"tokens": stored, "sessions": 1, "unknown": []}


def test_codex_helpers_are_unknown_and_not_counted(tmp_path: Path) -> None:
    state = tmp_path / "state"
    lead = codex_session(tmp_path / "codex.jsonl", 110, 100, 7)
    run_of(state, "lead", "codex", lead, ["a1", "a2"])

    found = tokens.for_task(state, "CHG-1.1")
    expected_lead = {"new": 10, "cached": 100, "written": 0, "output": 7}
    assert found["roles"]["lead"] == {"tokens": expected_lead, "sessions": 1, "unknown": []}
    assert found["roles"]["helpers"] == {
        "tokens": None,
        "sessions": 0,
        "unknown": ["a Codex helper's tokens are not counted"] * 2,
    }
    assert found["total"] == {
        "tokens": expected_lead,
        "sessions": 1,
        "unknown": ["a Codex helper's tokens are not counted"] * 2,
    }

    state_none = tmp_path / "state_none"
    run_of(state_none, "lead", "codex", lead)
    found_none = tokens.for_task(state_none, "CHG-1.1")
    assert found_none["roles"]["helpers"] == {"tokens": None, "sessions": 0, "unknown": []}
    assert found_none["total"] == {"tokens": expected_lead, "sessions": 1, "unknown": []}
