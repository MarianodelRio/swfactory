"""Pure deterministic Pilot decision rules (ordered rule table; backoff/hold; next line).

Copilot only serves the merges the person asked for; Autopilot also starts, resumes, fixes CI and merges.

No files, no clock, no git: `at` is passed as a parameter so equal facts yield identical output.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, TypedDict

from swfactory.core.clock import parse_time
from swfactory.core.languages import BoardMsg, Said, say
from swfactory.domain import limit_text, why_base
from swfactory.domain.why_steps import same_step

ACTIONS: tuple[str, ...] = ("start", "resume", "ci_fix", "merge")
MODES: tuple[str, ...] = ("copilot", "autopilot")
BACKOFF_SECONDS: tuple[int, ...] = (60, 300, 900)  # 1, 5, 15 minutes before holding on the next failure
MIN_PILOT_RUNNING = 1
MAX_PILOT_RUNNING = 10
MIN_QUOTA_THRESHOLD = 50
MAX_QUOTA_THRESHOLD = 100
DEFAULT_QUOTA_THRESHOLD = 90
_WAITING_MERGE_CODES = frozenset({
    "ci_running",
    "ci_unreadable",
    "scanning_pending",
    "ready_to_merge",
    "merging",
    "finished",
    "not_published",
    "incoming_review_running",
    "incoming_review_needed",
})
_MERGE_CODES = frozenset({"ready_to_merge", "not_published", "pushed_no_pr", "incoming_review_needed",
                          "finished", "ci_unreadable"})
# A requested merge stops here: only the person can go on, so the request is dropped.
REQUEST_BLOCKERS = frozenset({"ci_failed", "pr_closed", "incoming_findings", "scanning_blocked", "reviewer_ended",
                              "design_changed", "merge_failed"})


def automatic(state: Mapping[str, Any]) -> bool:
    """Whether the engine starts, resumes, fixes CI and merges on its own: Autopilot, not paused."""
    return state.get("mode") == "autopilot" and not state.get("paused")


class NextInfo(TypedDict):
    task: str | None
    code: str
    text: str
    msg: BoardMsg


class Decision(TypedDict):
    action: str
    task: str | None
    rule: str
    why_code: str | None
    next: NextInfo
    stale_held: list[str]
    stale_tries: list[str]
    stale_requests: list[str]


@dataclass(frozen=True)
class TaskPilotFact:
    id: str
    state: str
    why_code: str
    why_text: str = ""
    why_msg: Mapping[str, Any] | None = None
    in_todo: bool = False
    todo_index: int | None = None
    merge_requested: bool = False  # the person asked to merge the finished work it has now
    lead_provider: str | None = None
    lead_busy: bool = False
    can_resume: bool = False
    starting: bool = False
    published_at: str | None = None
    ci_fix_used: bool = False
    limit_provider: str | None = None
    limit_resets_at: str | None = None


@dataclass(frozen=True)
class ProviderUsageFact:
    provider: str
    display_name: str = ""
    used_percent: float | None = None
    resets_at: str | None = None
    blocked_by_limit: bool = False


@dataclass(frozen=True)
class PilotFacts:
    tasks: tuple[TaskPilotFact, ...] = ()
    running_count: int = 0
    effective_max_running: int = 2
    quota_threshold: int = DEFAULT_QUOTA_THRESHOLD
    ci_fix_mode: str = "once"
    default_lead: str | None = None
    usage: dict[str, ProviderUsageFact] = field(default_factory=dict)
    snapshot_error: str | None = None
    active_action: tuple[str, str] | None = None
    landing_task: str | None = None


@dataclass(frozen=True)
class _RuleHit:
    action: str
    task: str | None
    rule: str
    why_code: str | None = None
    next: NextInfo | None = None


PilotRule = Callable[[PilotFacts, Mapping[str, Any], str], _RuleHit | None]


def _next_info(task: str | None, code: str, said: Said) -> NextInfo:
    return {
        "task": task,
        "code": code,
        "text": str(said["text"]),
        "msg": said["msg"],
    }


def _stale_entries(
    tasks_by_id: Mapping[str, TaskPilotFact],
    state: Mapping[str, Any],
) -> tuple[list[str], list[str]]:
    stale_held: list[str] = []
    for tid, entry in (state.get("held") or {}).items():
        if not isinstance(entry, Mapping):
            stale_held.append(str(tid))
            continue
        task = tasks_by_id.get(tid)
        if task is None or (task.why_code != "pilot_held"
                            and not same_step(entry.get("action"), entry.get("code"), task.why_code)):
            stale_held.append(str(tid))

    stale_tries: list[str] = []
    for key, entry in (state.get("tries") or {}).items():
        if not isinstance(entry, Mapping):
            stale_tries.append(str(key))
            continue
        tid, _, action = str(key).partition(" ")
        task = tasks_by_id.get(tid)
        if task is None or not same_step(action, entry.get("code"), task.why_code):
            stale_tries.append(str(key))
    return stale_held, stale_tries


def _is_held(task: TaskPilotFact, state: Mapping[str, Any]) -> bool:
    if task.why_code == "pilot_held":
        return True
    entry = (state.get("held") or {}).get(task.id)
    return isinstance(entry, Mapping) and same_step(entry.get("action"), entry.get("code"), task.why_code)


def _in_backoff(task_id: str, action: str, why_code: str, state: Mapping[str, Any], at: str) -> bool:
    entry = (state.get("tries") or {}).get(f"{task_id} {action}")
    if not isinstance(entry, Mapping) or not same_step(action, entry.get("code"), why_code):
        return False
    count = entry.get("count")
    if type(count) is not int or count < 1:
        return False
    if count > len(BACKOFF_SECONDS):
        return True
    last_at = parse_time(entry.get("at"))
    now_at = parse_time(at)
    if last_at is None or now_at is None:
        return False
    delay = BACKOFF_SECONDS[count - 1]
    return 0 <= (now_at - last_at).total_seconds() < delay  # a clock set back must not stretch the wait


def _can_attempt(task: TaskPilotFact, action: str, state: Mapping[str, Any], at: str) -> bool:
    if _is_held(task, state):
        return False
    return not _in_backoff(task.id, action, task.why_code, state, at)


def _quota_blocker(
    task: TaskPilotFact,
    facts: PilotFacts,
) -> tuple[str, float | None, str | None] | None:
    provider = task.lead_provider or facts.default_lead
    if not provider:
        return None
    usage = facts.usage.get(provider)
    if usage is None:
        return None
    label = usage.display_name or provider.capitalize()
    if usage.blocked_by_limit:
        return label, usage.used_percent, usage.resets_at
    if usage.used_percent is not None and usage.used_percent >= facts.quota_threshold:
        return label, usage.used_percent, usage.resets_at
    return None


def _todo_tasks(tasks: tuple[TaskPilotFact, ...]) -> list[TaskPilotFact]:
    todo = [t for t in tasks if t.in_todo]
    todo.sort(key=lambda t: (t.todo_index if t.todo_index is not None else 999999, t.id))
    return todo


def _merge_sort_key(task: TaskPilotFact) -> tuple[int, float, str]:
    dt = parse_time(task.published_at)
    if dt is not None:
        return (0, dt.timestamp(), task.id)
    return (1, 0.0, task.id)


def _reason(task: TaskPilotFact) -> Any:
    """The task's explanation as a `say` param: still translatable when the board knows its message."""
    text = why_base.clean_param(task.why_text)
    return {"text": text, "msg": dict(task.why_msg)} if task.why_msg else text


def _todo_info(first: TaskPilotFact, facts: PilotFacts, state: Mapping[str, Any], at: str) -> NextInfo:
    """What a To do task not yet started waits for; `ready_to_start` when nothing stops it."""
    if _is_held(first, state):
        return _next_info(first.id, "pilot_held", say("{task} — needs you", task=first.id))
    if first.why_code != "ready_to_start":
        return _next_info(
            first.id,
            first.why_code,
            say("{task} — {reason}", task=first.id, reason=_reason(first)),
        )
    if facts.running_count >= facts.effective_max_running:
        return _next_info(first.id, "slots", say("{task} — waits for a free place", task=first.id))
    if blocker := _quota_blocker(first, facts):
        label, pct, resets_at = blocker
        time_str = limit_text.format_reset_time(resets_at) if resets_at else None
        if pct is not None and time_str:
            return _next_info(
                first.id,
                "quota",
                say(
                    "{task} — {provider} at {pct} %, until {time}",
                    task=first.id,
                    provider=label,
                    pct=int(round(pct)),
                    time=time_str,
                ),
            )
        if pct is not None:
            return _next_info(
                first.id,
                "quota",
                say("{task} — {provider} at {pct} %", task=first.id, provider=label, pct=int(round(pct))),
            )
        if time_str:
            return _next_info(
                first.id,
                "quota",
                say("{task} — {provider} usage limit until {time}", task=first.id, provider=label, time=time_str),
            )
        return _next_info(
            first.id,
            "quota",
            say("{task} — {provider} usage limit", task=first.id, provider=label),
        )
    if _in_backoff(first.id, "start", first.why_code, state, at):
        return _next_info(first.id, "backoff", say("{task} — retrying soon", task=first.id))
    return _next_info(first.id, "ready_to_start", say("{task} — ready to start", task=first.id))


def _compute_next(facts: PilotFacts, state: Mapping[str, Any], at: str) -> NextInfo:
    if facts.active_action is not None:
        act, tid = facts.active_action
        if act == "resume":
            return _next_info(tid, "resuming", say("Resuming {task}", task=tid))
        if act == "start":
            return _next_info(tid, "starting", say("Starting {task}", task=tid))
        if act == "merge":
            return _next_info(tid, "merging", say("Merging {task}", task=tid))
        if act == "ci_fix":
            return _next_info(tid, "ci_fix", say("Fixing CI of {task}", task=tid))
    if facts.landing_task:
        return _next_info(facts.landing_task, "merging", say("Merging {task}", task=facts.landing_task))
    for t in facts.tasks:
        if t.starting:
            return _next_info(t.id, "starting", say("Starting {task}", task=t.id))
    if not automatic(state):
        for t in facts.tasks:
            if t.merge_requested:
                return _next_info(t.id, t.why_code, say("{task} — {reason}", task=t.id, reason=_reason(t)))
        if state.get("mode") == "autopilot":
            return _next_info(None, "paused", say("Paused"))
        return _next_info(None, "copilot", say("Copilot: you start tasks and ask to merge"))

    todo = _todo_tasks(facts.tasks)
    unstarted = [t for t in todo if t.state in ("pending", "ready") or t.why_code == "pilot_held"]
    if unstarted:
        infos = [_todo_info(t, facts, state, at) for t in unstarted]
        return next((i for i in infos if i["code"] == "ready_to_start"), infos[0])

    for code in ("usage_limit", "ci_failed"):
        for t in facts.tasks:
            if t.why_code == code:
                return _next_info(t.id, code, say("{task} — {reason}", task=t.id, reason=_reason(t)))
    for t in facts.tasks:
        if t.state == "to_merge" and t.why_code in _WAITING_MERGE_CODES:
            return _next_info(
                t.id,
                t.why_code,
                say("{task} — {reason}", task=t.id, reason=_reason(t)),
            )
    return _next_info(None, "empty", say("Nothing in To do"))


def _rule_guard_snapshot_error(facts: PilotFacts, state: Mapping[str, Any], at: str) -> _RuleHit | None:
    if facts.snapshot_error is not None:
        return _RuleHit(
            "none", None, "guard_snapshot_error",
            next=_next_info(None, "snapshot_error",
                            say("Cannot read the board: {error}", error=why_base.clean_param(facts.snapshot_error))),
        )
    return None


def _rule_resume(facts: PilotFacts, state: Mapping[str, Any], at: str) -> _RuleHit | None:
    if not automatic(state):
        return None
    for t in facts.tasks:
        if t.why_code == "usage_limit" and t.can_resume and _can_attempt(t, "resume", state, at):
            return _RuleHit("resume", t.id, "resume", t.why_code)
    return None


def _rule_merge(facts: PilotFacts, state: Mapping[str, Any], at: str) -> _RuleHit | None:
    if facts.landing_task is not None or any(t.why_code == "merging" for t in facts.tasks):
        return None
    every = automatic(state)
    candidates = [t for t in facts.tasks if (every or t.merge_requested) and t.why_code in _MERGE_CODES
                  and _can_attempt(t, "merge", state, at)]
    if not candidates:
        return None
    candidates.sort(key=_merge_sort_key)
    first = candidates[0]
    return _RuleHit("merge", first.id, "merge", first.why_code)


def _rule_ci_fix(facts: PilotFacts, state: Mapping[str, Any], at: str) -> _RuleHit | None:
    if not automatic(state) or facts.ci_fix_mode == "off" or facts.running_count >= facts.effective_max_running:
        return None
    for t in facts.tasks:
        if t.why_code != "ci_failed" or t.lead_busy or t.ci_fix_used:
            continue
        if _quota_blocker(t, facts) is not None:
            continue
        if _can_attempt(t, "ci_fix", state, at):
            return _RuleHit("ci_fix", t.id, "ci_fix", t.why_code)
    return None


def _rule_start(facts: PilotFacts, state: Mapping[str, Any], at: str) -> _RuleHit | None:
    if not automatic(state) or facts.running_count >= facts.effective_max_running:
        return None
    for t in _todo_tasks(facts.tasks):
        if t.starting or t.why_code != "ready_to_start":
            continue
        if _quota_blocker(t, facts) is not None:
            continue
        if _can_attempt(t, "start", state, at):
            return _RuleHit("start", t.id, "start", t.why_code)
    return None


RULES: tuple[PilotRule, ...] = (
    _rule_guard_snapshot_error,
    _rule_resume,
    _rule_merge,
    _rule_ci_fix,
    _rule_start,
)


def _stale_requests(facts: PilotFacts, state: Mapping[str, Any]) -> list[str]:
    """Merge requests that can no longer be served: the work changed or left To merge, or only the person can
    go on. Nothing is judged on a board that could not be read."""
    if facts.snapshot_error is not None:
        return []
    waiting = {t.id for t in facts.tasks
               if t.merge_requested and t.state == "to_merge" and t.why_code not in REQUEST_BLOCKERS}
    return [str(tid) for tid in (state.get("merge_requests") or {}) if tid not in waiting]


def decide(facts: PilotFacts, state: Mapping[str, Any], at: str) -> Decision:
    """First matching Pilot rule wins; deterministic for `(facts, state, at)`."""
    tasks_by_id = {t.id: t for t in facts.tasks}
    stale_held, stale_tries = _stale_entries(tasks_by_id, state)
    stale_requests = _stale_requests(facts, state)

    def result(action: str, task: str | None, rule: str, why_code: str | None, nxt: NextInfo) -> Decision:
        return {
            "action": action,
            "task": task,
            "rule": rule,
            "why_code": why_code,
            "next": nxt,
            "stale_held": stale_held,
            "stale_tries": stale_tries,
            "stale_requests": stale_requests,
        }

    for rule in RULES:
        if hit := rule(facts, state, at):
            nxt = hit.next if hit.next is not None else _compute_next(facts, state, at)
            return result(hit.action, hit.task, hit.rule, hit.why_code, nxt)

    return result("none", None, "none", None, _compute_next(facts, state, at))
