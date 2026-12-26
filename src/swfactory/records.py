"""Typed record schemas for `.factory/state/` JSON files.

Note: this module intentionally omits `from __future__ import annotations` so that
Python 3.11's `TypedDict.__required_keys__` and `get_type_hints(..., include_extras=True)`
preserve `NotRequired[...]` metadata at runtime for schema drift tests.
"""

from typing import Any, Literal, NotRequired, TypedDict

# ---------------------------------------------------------------------------
# Critique (`<state>/critiques/CHG-N.json`)
# ---------------------------------------------------------------------------

CritiqueVerdict = Literal["pass", "blockers"]


class CritiqueResult(TypedDict):
    at: str
    verdict: CritiqueVerdict
    blockers: list[str]
    notes: str | None


class CritiqueRound(TypedDict):
    id: str
    design_digest: str
    started_at: str
    agent: str | None
    result: CritiqueResult | None


class CritiqueRecord(TypedDict):
    schema_version: int
    change: str
    rounds: list[CritiqueRound]


# ---------------------------------------------------------------------------
# Quick changes (`<state>/quick.json`)
# ---------------------------------------------------------------------------

QuickState = Literal["open", "published", "merged", "dropped"]
QuickReview = Literal["none", "passed"]
QuickCheckStatus = Literal["passed", "failed", "not_run"]


class QuickChecks(TypedDict):
    status: QuickCheckStatus
    names: list[str]
    commit: str | None
    content: str
    at: str


class QuickProofRun(TypedDict):
    status: Literal["failed", "passed"]
    commit: str | None
    at: str


class QuickProof(TypedDict):
    command: str
    before: QuickProofRun
    after: QuickProofRun | None
    files: NotRequired[dict[str, str]]


class QuickPullRequest(TypedDict):
    number: int
    url: str | None


class QuickIdea(TypedDict):
    id: str
    text: str


# Functional syntax is required because `from` is a Python keyword.
QuickEntry = TypedDict(
    "QuickEntry",
    {
        "id": str,
        "what": str,
        "why": str | None,
        "branch": str,
        "from": str | None,
        "state": QuickState,
        "started_at": str,
        "finished_at": str | None,
        "checks": QuickChecks | None,
        "proof": QuickProof | None,
        "review": QuickReview,
        "pull_request": QuickPullRequest | None,
        "commit": str | None,
        "idea": NotRequired[QuickIdea],
    },
)


class QuickDocument(TypedDict):
    schema_version: int
    next_id: int
    entries: list[QuickEntry]


# ---------------------------------------------------------------------------
# Planning / ideas / designers (`<state>/planning.json`)
# ---------------------------------------------------------------------------

IdeaState = Literal["open", "designing"]


class IdeaDesigning(TypedDict):
    agent: str
    model: str | None
    run: str
    started_at: str
    terminal: NotRequired[str | None]


class IdeaOrigin(TypedDict):
    task: NotRequired[str]
    file: NotRequired[str]


class IdeaRecord(TypedDict):
    id: str
    title: NotRequired[str | None]
    text: str
    created_at: str
    state: IdeaState
    designing: IdeaDesigning | None
    origin: NotRequired[IdeaOrigin]


class DesignerRevising(TypedDict):
    run: str
    at: str


class DesignerRecord(TypedDict, total=False):
    agent: str
    model: str | None
    run: str
    started_at: str
    idea: str
    text: str
    title: str | None
    revising: DesignerRevising
    terminal: str | None


class PlanningDocument(TypedDict):
    schema_version: int
    next_idea: int
    ideas: list[IdeaRecord]
    groups: dict[str, str]
    todo: list[str]
    designers: NotRequired[dict[str, DesignerRecord]]


# ---------------------------------------------------------------------------
# Agent runs (`<state>/runs/<run_id>.json`)
# ---------------------------------------------------------------------------

RunSubjectKind = Literal["task", "idea", "change", "improve"]
RunRole = Literal["lead", "reviewer", "designer", "analyst"]
RunStatus = Literal["created", "starting", "running", "finished"]
RunEndReason = Literal[
    "exited", "stopped", "wrapper_terminated", "terminal_closed", "launch_failed", "setup_failed"
]
RunAgentState = Literal["starting", "working", "waiting", "asking", "idle", "limited", "error", "ended"]
RunReplyKind = Literal["answer", "changes", "note"]
RunReplyBy = Literal["board", "cli"]
RunReplyOutcome = Literal["resumed", "new_run", "launch_failed"]


class RunSubject(TypedDict):
    kind: RunSubjectKind
    id: str


class RunProcess(TypedDict):
    pid: int
    start: str | None


class RunControl(TypedDict):
    port: int
    token: NotRequired[str]


class RunTerminal(TypedDict):
    opener: str
    ref: str | None


class RunSetup(TypedDict):
    command: str
    env: dict[str, str]
    exit_code: int | None
    at: str | None


class RunSubagent(TypedDict):
    id: str
    type: str
    started: str | None
    ended: str | None
    last: str | None


class RunReply(TypedDict):
    at: str
    kind: RunReplyKind
    by: RunReplyBy
    chars: int
    excerpt: str
    outcome: RunReplyOutcome


class RunRecord(TypedDict):
    schema_version: int
    id: str
    subject: RunSubject
    role: RunRole
    review_id: str | None
    attempt: int | None
    provider: str
    model: str | None
    effort: str | None
    mcp: NotRequired[str | list[str]]
    prompt: str
    cwd: str
    title: str
    created_at: str
    status: RunStatus
    wrapper: RunProcess | None
    child: RunProcess | None
    restarts: int
    started_at: str | None
    ended_at: str | None
    exit_code: int | None
    signal: int | None
    end_reason: RunEndReason | None
    control: RunControl | None
    session_id: str | None
    transcript_path: str | None
    agent_state: RunAgentState | None
    last_event: str | None
    last_event_at: str | None
    last_message: str | None
    question: str | None
    notification: str | None
    error: str | None
    terminal: RunTerminal | None
    resume_session: str | None
    setup: RunSetup | None
    subagents: list[RunSubagent]
    replies: NotRequired[list[RunReply]]
    error_kind: NotRequired[Literal["account"]]
    opened_at: NotRequired[str | None]
    last_reply_at: NotRequired[str]


# ---------------------------------------------------------------------------
# Review findings, reports (`reviews[]`), and runs (`review_runs[]`)
# ---------------------------------------------------------------------------

FindingSeverity = Literal["blocker", "major", "minor"]
FindingKind = Literal["quality", "conformance", "rule"]
FindingAssessmentStatus = Literal["resolved", "unresolved", "partial", "disputed"]
ReviewVerdict = Literal["pass", "fail"]
ReviewCoverageStatus = Literal["satisfied", "violated", "unverified", "not_applicable"]
ReviewDiagnosisCause = Literal[
    "omitted_requirement",
    "incomplete_fix",
    "regression",
    "insufficient_evidence",
    "unclear_contract",
    "review_workflow",
    "undetermined",
]
ReviewRunStatus = Literal["reserved", "running", "launch_unknown", "launch_failed", "completed", "cancelled"]


class _FindingBase(TypedDict):
    severity: FindingSeverity
    kind: FindingKind
    problem: str
    file: NotRequired[str | None]
    line: NotRequired[int | str | None]
    fix: NotRequired[str | None]


class Finding(_FindingBase):
    id: NotRequired[str]


class TrackedFinding(_FindingBase):
    id: str
    type: str
    status: FindingAssessmentStatus
    reason: NotRequired[str]


class FindingAssessment(TypedDict):
    status: FindingAssessmentStatus
    reason: str


class ReviewCoverageEntry(TypedDict):
    status: ReviewCoverageStatus
    evidence: list[str]
    note: str


class ReviewDiagnosis(TypedDict):
    cause: ReviewDiagnosisCause
    explanation: str
    evidence: NotRequired[Any]


class ReviewReport(TypedDict):
    commit: str
    verdict: ReviewVerdict
    findings: list[Finding]
    finding_status: dict[str, FindingAssessment]
    diagnosis: ReviewDiagnosis
    type: str
    reviewer: str
    round: int
    run_id: NotRequired[str]
    design_digest: NotRequired[str]
    historical: NotRequired[bool]
    at: NotRequired[str]
    period: NotRequired[int]
    submitted_report: NotRequired[dict[str, Any]]
    coverage: NotRequired[dict[str, ReviewCoverageEntry]]


class ReviewRunDelta(TypedDict):
    from_run: str
    from_commit: str
    incoming: NotRequired[list[str]]


class ReviewRunDelivery(TypedDict):
    file: int
    error: str
    at: str


class ReviewRun(TypedDict):
    id: str
    type: str
    agent: str
    attempt: int
    commit: str
    base_commit: str
    design_digest: str
    status: ReviewRunStatus
    requested_at: str
    agent_run: NotRequired[str | None]
    design_snapshot: NotRequired[str]
    requirements: dict[str, str]
    task_definition: dict[str, Any]
    verification_digest: str
    policy_digest: str
    evidence: list[str]
    acceptance_evidence: dict[str, str | None]
    acceptance_status: dict[str, str]
    previous_findings: dict[str, TrackedFinding]
    period: int
    model: str | None
    effort: str | None
    agent_source: NotRequired[str | None]
    empty_diff: NotRequired[bool]
    integration: NotRequired[bool]
    delta: NotRequired[ReviewRunDelta]
    error: NotRequired[str]
    completed_at: NotRequired[str]
    cancelled_at: NotRequired[str]
    cancel_reason: NotRequired[str]
    delivery: NotRequired[ReviewRunDelivery]


# ---------------------------------------------------------------------------
# Task state (`<state>/<task_id>.json`)
# ---------------------------------------------------------------------------

TaskState = Literal["pending", "ready", "in_progress", "in_review", "blocked", "interrupted", "to_merge", "done"]
TaskBlockedSuggestion = Literal["continue", "set_aside", "change_design"]
TaskCleanup = Literal["done", "kept"]


class TaskRecord(TypedDict):
    task: str
    state: TaskState | None
    blocked_reason: str | None
    blocked_from: TaskState | None
    blocked_suggestion: NotRequired[TaskBlockedSuggestion]
    blocked_detail: NotRequired[str]
    limit: NotRequired[dict[str, Any] | None]
    limit_ack: NotRequired[str | None]
    workspace: dict[str, Any] | None
    attempts: list[dict[str, Any]]
    last_checkpoint: dict[str, Any] | None
    acceptance: dict[str, Any]
    checks: dict[str, Any] | None
    verification_runs: NotRequired[list[dict[str, Any]]]
    reviews: list[ReviewReport]
    review_runs: NotRequired[list[ReviewRun]]
    review_period: NotRequired[int]
    review_diagnosis: NotRequired[dict[str, Any] | None]
    notes: list[dict[str, Any]]
    sessions: NotRequired[list[dict[str, Any]]]
    memory: str | None
    summary: NotRequired[str]
    commits: list[str]
    scope_warnings: NotRequired[list[str]]
    pull_request: dict[str, Any] | None
    published_at: NotRequired[str | None]
    merged_at: NotRequired[str | None]
    deploy: dict[str, Any]
    category_approvals: NotRequired[list[dict[str, Any]]]
    rework: NotRequired[list[dict[str, Any]]]
    cleanup: NotRequired[TaskCleanup]
    merge_warnings: NotRequired[list[str]]
    approval_wait: NotRequired[dict[str, Any] | None]
    lead_told: NotRequired[dict[str, Any] | None]

