"""Run timeline builder for `/api/timeline` and board snapshots."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from swfactory.board import audit as board_audit
from swfactory.core import system
from swfactory.core.languages import Said, say
from swfactory.core.output import EXIT_PRECONDITION, EXIT_USAGE, FactoryError, redact_secrets
from swfactory.store.state import TaskStore

_timeline_lock = threading.Lock()
# (state dir, task id) -> (events.jsonl stamp, masked timeline). The directory is part of the key
# so two repos that reuse a task id do not share a result when the stamp happens to match.
_timeline_cache: dict[tuple[str, str], tuple[tuple[int, int] | None, dict[str, Any]]] = {}

TIMELINE_EVENT_LIMIT = 500
_TIMELINE_SKIP = frozenset({
    "claim", "setup", "submit", "review_requested", "review_launch", "review_cancelled",
    "finish_notes", "category_approved", "cleanup", "cleanup_kept", "session_attached",
    "deploy_observed", "refresh_manual", "verify_manual", "resume_failed", "awaiting_merge",
})


def _duration_seconds(start: Any, end: Any) -> float | None:
    if not isinstance(start, str) or not isinstance(end, str) or not start or not end:
        return None
    try:
        delta = (datetime.fromisoformat(end.replace("Z", "+00:00"))
                 - datetime.fromisoformat(start.replace("Z", "+00:00"))).total_seconds()
    except ValueError:
        return None
    return round(delta, 1) if delta >= 0 else None


def _as_dict(val: Any) -> dict[str, Any]:
    return val if isinstance(val, dict) else {}


def _as_list(val: Any) -> list[Any]:
    return val if isinstance(val, list) else []


def _as_str(val: Any, default: str = "") -> str:
    return val if isinstance(val, str) else default


def _last_dict(items: Any) -> dict[str, Any]:
    lst = _as_list(items)
    return _as_dict(lst[-1]) if lst else {}


def _last_attempt_provider(state: dict[str, Any]) -> tuple[str | None, str | None]:
    attempt = _last_dict(state.get("attempts"))
    agent = attempt.get("agent")
    model = attempt.get("model")
    return (agent if isinstance(agent, str) else None, model if isinstance(model, str) else None)


def _step(said: Said, role: str, provider: str | None, when: Any, **extra: Any) -> dict[str, Any]:
    return {"what": said["text"], "msg": said["msg"], "who": {"role": role, "provider": provider}, "when": when,
            **extra}


# Each builder gets `(event_name, at, state, provider, prev_verify_passed)` and returns
# `(step, is_routine, verify_passed)`.
_StepResult = tuple[dict[str, Any], bool, bool]


def _launch_step(event_name: str, at: str, state: dict[str, Any], provider: str | None, prev: bool) -> _StepResult:
    model = _last_attempt_provider(state)[1]
    if provider and model:
        said = say("Launched {provider} ({model})", provider=provider, model=model)
    elif provider:
        said = say("Launched {provider}", provider=provider)
    elif model:
        said = say("Launched ({model})", model=model)
    else:
        said = say("Launched")
    return _step(said, "lead", provider, at), False, prev


def _rework_step(event_name: str, at: str, state: dict[str, Any], provider: str | None, prev: bool) -> _StepResult:
    last = _last_dict(state.get("rework"))
    when = last.get("at") if isinstance(last.get("at"), str) else at
    if last.get("source") == "ci":
        ci_checks = ", ".join(str(c) for c in (last.get("checks") or []) if c) or "CI"
        said = say("CI failed ({checks}); fixed automatically", checks=ci_checks)
        return _step(said, "lead", None, when, stand_out=True, tone="amber"), False, False
    feedback = last.get("feedback") if isinstance(last.get("feedback"), str) else ""
    said = say("Changes asked for: {feedback}", feedback=feedback) if feedback else say("Changes asked for")
    return _step(said, "person", None, when, stand_out=True, tone="amber"), False, False


def _checkpoint_step(event_name: str, at: str, state: dict[str, Any], provider: str | None,
                     prev: bool) -> _StepResult:
    return _step(say("checkpoint"), "lead", None, at), True, prev


def _verify_step(event_name: str, at: str, state: dict[str, Any], provider: str | None, prev: bool) -> _StepResult:
    checks = _as_dict(state.get("checks"))
    status = _as_str(checks.get("status"), "unknown")
    runs_list = _as_list(state.get("verification_runs"))
    secs = [r["seconds"] for r in runs_list if isinstance(r, dict) and isinstance(r.get("seconds"), (int, float))]
    passed = status == "passed"
    if passed:
        said = say("Verify passed")
    elif status == "failed":
        said = say("Verify failed")
    elif status == "unknown":
        said = say("Verify unknown")
    else:
        said = say("Verify {status}", status=status)
    step = _step(said, "lead", None, _as_str(checks.get("at"), at))
    if secs:
        step["seconds"] = round(sum(secs), 1)
    if not passed and status != "unknown":
        step["stand_out"] = True
        step["tone"] = "red"
    return step, (passed and prev), passed


def _review_step(event_name: str, at: str, state: dict[str, Any], provider: str | None, prev: bool) -> _StepResult:
    rev = _last_dict(state.get("reviews"))
    rtype = _as_str(rev.get("type"), "review")
    verdict = rev.get("verdict") if isinstance(rev.get("verdict"), str) else None
    findings = _as_list(rev.get("findings"))
    reviewer = rev.get("reviewer") if isinstance(rev.get("reviewer"), str) else None
    if rtype == "review":
        if verdict == "pass":
            said = say("Review passed")
        elif verdict:
            said = say("Review failed · {count} finding", count=len(findings))
        else:
            said = say("Review")
    else:
        rlabel = rtype.capitalize()
        if verdict == "pass":
            said = say("{type} review passed", type=rlabel)
        elif verdict:
            said = say("{type} review failed · {count} finding", count=len(findings), type=rlabel)
        else:
            said = say("{type} review", type=rlabel)
    when = _as_str(rev.get("at"), at)
    step = _step(said, "reviewer", reviewer, when)
    run_id = rev.get("run_id")
    rev_runs = _as_list(state.get("review_runs"))
    matched = next((r for r in rev_runs if isinstance(r, dict) and r.get("id") == run_id), None) if run_id else None
    if matched:
        seconds = _duration_seconds(matched.get("requested_at"), matched.get("completed_at") or when)
        if seconds is not None:
            step["seconds"] = seconds
    if verdict and verdict != "pass":
        step["stand_out"] = True
        step["tone"] = "red"
    elif verdict == "pass":
        step["tone"] = "green"
    return step, False, prev


def _publish_step(event_name: str, at: str, state: dict[str, Any], provider: str | None, prev: bool) -> _StepResult:
    num = _as_dict(state.get("pull_request")).get("number")
    said = say("Published PR #{number}", number=num) if num is not None else say("Published")
    return _step(said, "lead", provider, at), False, prev


def _merged_step(event_name: str, at: str, state: dict[str, Any], provider: str | None, prev: bool) -> _StepResult:
    num = _as_dict(state.get("pull_request")).get("number")
    said = say("Merged PR #{number}", number=num) if num is not None else say("Merged")
    return _step(said, "person", None, _as_str(state.get("merged_at"), at), tone="green"), False, prev


def _pr_closed_step(event_name: str, at: str, state: dict[str, Any], provider: str | None,
                    prev: bool) -> _StepResult:
    return _step(say("PR closed without merging"), "person", None, at, stand_out=True, tone="red"), False, prev


def _finish_step(event_name: str, at: str, state: dict[str, Any], provider: str | None, prev: bool) -> _StepResult:
    return _step(say("Finished"), "lead", provider, at, tone="green"), False, prev


def _note_step(event_name: str, at: str, state: dict[str, Any], provider: str | None, prev: bool) -> _StepResult:
    last = _last_dict(state.get("notes"))
    text = last.get("text") if isinstance(last.get("text"), str) else ""
    if event_name == "pause_note":
        said = say("Paused with note: {text}", text=text) if text else say("Paused with note")
    else:
        said = say("Note: {text}", text=text) if text else say("Note")
    when = last.get("at") if isinstance(last.get("at"), str) else at
    if event_name == "pause_note":
        return _step(said, "person", None, when, stand_out=True, tone="amber"), False, prev
    return _step(said, "person", None, when), False, prev


def _block_step(event_name: str, at: str, state: dict[str, Any], provider: str | None, prev: bool) -> _StepResult:
    reason = state.get("blocked_reason")
    said = say("Blocked: {reason}", reason=reason) if reason else say("Blocked")
    return _step(said, "person", None, at, stand_out=True, tone="red"), False, prev


# Events that only say one thing: what, who says it (a lead shows its provider), stand out, tone.
_SIMPLE_STEPS: dict[str, tuple[Callable[[], Said], str, bool, str | None]] = {
    "unblock": (lambda: say("Unblocked"), "person", False, None),
    "interrupted": (lambda: say("Interrupted"), "lead", True, "red"),
    "recover": (lambda: say("Recovered"), "person", False, None),
    "design_changed": (lambda: say("Design changed"), "person", True, "amber"),
    "reapproved": (lambda: say("Design reapproved"), "person", False, None),
    "resume": (lambda: say("Resumed"), "lead", False, None),
}


def _simple_step(event_name: str, at: str, state: dict[str, Any], provider: str | None, prev: bool) -> _StepResult:
    said, role, stand_out, tone = _SIMPLE_STEPS[event_name]
    step = _step(said(), role, provider if role == "lead" else None, at)
    if stand_out:
        step["stand_out"] = True
    if tone:
        step["tone"] = tone
    return step, False, prev


_STEP_BUILDERS: dict[str, Callable[[str, str, dict[str, Any], str | None, bool], _StepResult]] = {
    "launch": _launch_step,
    "rework": _rework_step,
    "checkpoint": _checkpoint_step,
    "verify": _verify_step,
    "review": _review_step,
    "publish": _publish_step,
    "merged": _merged_step,
    "pr_closed": _pr_closed_step,
    "finish": _finish_step,
    "note": _note_step,
    "pause_note": _note_step,
    "block": _block_step,
    **dict.fromkeys(_SIMPLE_STEPS, _simple_step),
}


def _timeline_step(event_name: str, at: str, state: dict[str, Any],
                   prev_verify_passed: bool) -> tuple[dict[str, Any] | None, bool, bool]:
    """Return `(step, is_routine, verify_passed)` for one event, or `(None, False, prev)` to skip."""
    builder = _STEP_BUILDERS.get(event_name)
    if event_name in _TIMELINE_SKIP or builder is None:
        return None, False, prev_verify_passed
    return builder(event_name, at, state, _last_attempt_provider(state)[0], prev_verify_passed)


def _build_rounds(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rounds: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    has_launch = False
    routine_count = 0
    routine_when = ""
    prev_verify_passed = False

    def flush_routine() -> None:
        nonlocal routine_count, routine_when
        if routine_count > 0 and current is not None:
            said = say("{count} checkpoint", count=routine_count)
            current["steps"].append({"what": said["text"], "msg": said["msg"],
                                     "who": {"role": "lead", "provider": None},
                                     "when": routine_when, "folded": True})
            routine_count = 0
            routine_when = ""

    def start_round(reason: str | None) -> None:
        nonlocal current, has_launch, prev_verify_passed
        flush_routine()
        number = len(rounds) + 1
        if reason is None:
            said = say("Round {n}", n=number)
        elif reason == "changes asked for":
            said = say("Round {n} · changes asked for", n=number)
        elif reason == "relaunch":
            said = say("Round {n} · relaunch", n=number)
        else:
            said = say("Round {n} · {reason}", n=number, reason=reason)
        current = {"round": number, "label": said["text"], "msg": said["msg"], "reason": reason, "steps": []}
        rounds.append(current)
        has_launch = False
        prev_verify_passed = False

    for entry in entries:
        event_name = entry.get("event")
        if not isinstance(event_name, str):
            continue
        at = _as_str(entry.get("at"))
        state = _as_dict(entry.get("state"))
        step, is_routine, prev_verify_passed = _timeline_step(event_name, at, state, prev_verify_passed)
        if step is None:
            continue
        board_audit.attribute(step, entry.get("by"), _last_attempt_provider(state)[0])
        if event_name == "rework":
            start_round("changes asked for")
        elif event_name == "launch" and has_launch:
            start_round("relaunch")
        elif current is None:
            start_round(None)
        assert current is not None
        if event_name == "launch":
            has_launch = True
        if is_routine:
            routine_count += 1
            routine_when = step["when"]
        else:
            flush_routine()
            current["steps"].append(step)

    flush_routine()
    return rounds


def _redact(value: Any) -> Any:
    """Mask secrets in strings, walking the value. Avoids a JSON dump/parse of the whole timeline."""
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, dict):
        return {key: _redact(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def _tail_event_lines(path: Path) -> tuple[list[str], bool]:
    """The last `TIMELINE_EVENT_LIMIT` non-blank lines, oldest first, and whether older lines exist.

    Stops once one extra line proves the file is longer, so a multi-MB prefix is not read. A line
    that is not valid UTF-8 is skipped, the same as a line that is not JSON."""
    kept: list[str] = []
    truncated = False
    try:
        for raw in system.iter_tail_lines(path):
            try:
                text = raw.decode("utf-8")
            except UnicodeError:
                continue
            if not text.strip():
                continue
            if len(kept) == TIMELINE_EVENT_LIMIT:
                truncated = True
                break
            kept.append(text)
    except OSError:
        return [], False
    kept.reverse()
    return kept, truncated


def _timeline_from(path: Path) -> dict[str, Any]:
    truncated = False
    entries: list[dict[str, Any]] = []
    if path.is_file():
        lines, truncated = _tail_event_lines(path)
        for line in lines:
            try:
                parsed = json.loads(line)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                entries.append(parsed)
    result: dict[str, Any] = {"rounds": _build_rounds(entries), "truncated": truncated}
    if truncated:
        notice = say("Older events not shown")
        result["notice"] = notice["text"]
        result["notice_msg"] = notice["msg"]
    masked: dict[str, Any] = _redact(result)
    return masked


def task_timeline(state_dir: Path, task_id: str) -> dict[str, Any]:
    """A task's history as rounds of masked one-line steps, for `GET /api/timeline`.

    Cached by `(state dir, task id, events.jsonl stamp)`. The events file is tail-read."""
    task_id = task_id.strip()
    if not task_id:
        raise FactoryError("invalid_task_id", "'task' is required", EXIT_USAGE)
    if TaskStore(state_dir).read_task(task_id) is None:
        raise FactoryError("task_not_found", f"no task '{task_id}'", EXIT_PRECONDITION)
    path = state_dir / f"{task_id}.events.jsonl"
    stamp = system.file_stamp(path)
    key = (str(state_dir), task_id)
    with _timeline_lock:
        hit = _timeline_cache.get(key)
        if hit is not None and hit[0] == stamp:
            return hit[1]
    result = _timeline_from(path)
    with _timeline_lock:
        _timeline_cache[key] = (stamp, result)
    return result
