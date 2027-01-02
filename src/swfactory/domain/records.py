"""Typed record schemas for `.factory/state/` JSON files.

Note: this module intentionally omits `from __future__ import annotations` so that
Python 3.11's `TypedDict.__required_keys__` and `get_type_hints(..., include_extras=True)`
preserve `NotRequired[...]` metadata at runtime for schema drift tests.
"""

from typing import Any, Literal, NotRequired, TypedDict

from swfactory.core.languages import BoardMsg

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
    run: NotRequired[str]  # the agent run that opened the round, if one did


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
        "path": str,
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
    agent: NotRequired[str]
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


class DesignerRecord(TypedDict, total=False):
    agent: str
    model: str | None
    run: str
    started_at: str
    idea: str
    text: str
    title: str | None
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
RunReplyBy = Literal["board", "cli", "swfactory"]
RunReplyOutcome = Literal["resumed", "new_run", "launch_failed"]


class RunSubject(TypedDict):
    kind: RunSubjectKind
    id: str


class RunProcess(TypedDict):
    pid: int
    start: str | None
    alive: NotRequired[str]  # the file the launcher keeps locked while it lives (read on POSIX only)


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
    prompt_digest: NotRequired[str | None]
    swfactory_version: NotRequired[str | None]
    tokens: NotRequired[dict[str, int]]
    event_rev: NotRequired[int]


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
LimitWindow = Literal["session", "weekly"]
AttemptResult = Literal["interrupted", "replaced", "rework"]
AcceptanceStatus = Literal["pending", "verified", "deferred", "failed", "not_run", "stale"]
ChecksStatus = Literal["passed", "failed", "not_run", "stale"]
VerificationQuickStatus = Literal["passed", "failed", "not_run"]
VerificationResultStatus = Literal["passed", "failed", "not_run", "ci"]
TaskSessionRole = Literal["lead", "review", "validation", "subagent"]
DeployStatus = Literal["succeeded", "pending", "failed", "rolled_back"]


class Limit(TypedDict):
    provider: str
    window: LimitWindow
    resets_at: str | None
    seen_at: str
    account: str | None


class WorkspaceSetup(TypedDict):
    exit_code: int | None
    at: str


class Workspace(TypedDict):
    path: NotRequired[str]
    branch: str
    setup: NotRequired[WorkspaceSetup]
    orca_id: NotRequired[str]


class Attempt(TypedDict):
    id: int
    agent: str | None
    reviewer: str | None
    model: str | None
    effort: str | None
    reviewer_model: str | None
    reviewer_effort: str | None
    run: str | None
    started_at: str
    ended_at: str | None
    result: AttemptResult | None
    reviewer_source: NotRequired[str | None]
    inherited: NotRequired[bool]
    relaunched_after: NotRequired[str]
    limit: NotRequired[Limit | None]
    terminal: NotRequired[str | None]
    operation_id: NotRequired[str | None]  # written before runs existed (3.x); kept on old records, never read


class LastCheckpoint(TypedDict):
    at: str
    done: list[str]
    next: str


class AcceptanceEntry(TypedDict):
    status: AcceptanceStatus
    evidence: str | None
    commit: NotRequired[str | None]
    execution: NotRequired[str]
    by: NotRequired[str]
    dirty: NotRequired[bool]
    previous_commit: NotRequired[str]
    reason: NotRequired[str]
    refreshed_at: NotRequired[str]


class Checks(TypedDict):
    status: ChecksStatus
    at: str
    commit: str
    results: dict[str, str]
    evidence: dict[str, str]
    dirty: NotRequired[bool]
    plan_digest: NotRequired[str]
    policy_digest: NotRequired[str]
    changed_during_run: NotRequired[bool]


class PlanEntry(TypedDict):
    id: str
    command: str
    checks: list[str]
    acceptance: list[str]
    cwd: NotRequired[str]
    ci: NotRequired[bool]
    quick: NotRequired[str]
    slot: NotRequired[bool]


class VerificationQuick(TypedDict):
    status: VerificationQuickStatus
    seconds: float | int
    evidence: str


class VerificationResult(TypedDict):
    id: str
    command: str
    checks: list[str]
    acceptance: list[str]
    status: VerificationResultStatus
    commit: str
    evidence: str
    cwd: NotRequired[str]
    ci: NotRequired[bool]
    slot: NotRequired[bool]
    dirty: NotRequired[bool]
    seconds: NotRequired[float | int]
    exit_code: NotRequired[int | None]
    timed_out: NotRequired[bool]
    quick: NotRequired[VerificationQuick]


class TaskReviewDiagnosis(TypedDict):
    failed_rounds: int
    limit: int
    period: int
    cause: ReviewDiagnosisCause
    explanation: str
    evidence: NotRequired[Any]


class TaskNote(TypedDict):
    at: str
    text: str
    pause: bool
    read: bool


class TaskSession(TypedDict):
    provider: str
    id: str
    role: TaskSessionRole
    parent: str | None
    attached_at: str


class PullRequest(TypedDict):
    number: int
    url: str | None
    closed: NotRequired[bool]


class DeployEntry(TypedDict):
    status: DeployStatus
    sha: str | None
    checked_at: str
    checked_sha: NotRequired[str]
    source: str


class CategoryApproval(TypedDict):
    category: str
    approved_at: str
    note: str
    commit: NotRequired[str | None]
    files: NotRequired[list[str]]
    digest: NotRequired[str]


class ReworkEntry(TypedDict):
    round: int
    at: str
    feedback: str
    attempt: int
    commit: str | None
    source: NotRequired[Literal["ci"]]
    checks: NotRequired[list[str]]
    log: NotRequired[str]


class CiFixRecord(TypedDict):
    head: str
    at: str
    checks: list[str]
    round: int
    log: NotRequired[str]
    urls: NotRequired[list[str]]


class ApprovalWait(TypedDict):
    until: str


class LeadTold(TypedDict):
    run: str
    mode: Literal["restarted", "new_run"]
    at: str
    new_run: NotRequired[str]
    terminal: NotRequired[str | None]
    command: NotRequired[str]


class CiSince(TypedDict):
    head: str
    pr: int
    at: str


class MergeFailed(TypedDict):
    text: str
    msg: BoardMsg
    at: str
    commit: NotRequired[str | None]


class TaskRecord(TypedDict):
    task: str
    state: TaskState | None
    blocked_reason: str | None
    blocked_from: TaskState | None
    blocked_suggestion: NotRequired[TaskBlockedSuggestion]
    blocked_detail: NotRequired[str]
    redesign_from: NotRequired[str | None]  # the approved design a change was asked of
    limit: NotRequired[Limit | None]
    limit_ack: NotRequired[str | None]
    workspace: Workspace | None
    attempts: list[Attempt]
    last_checkpoint: LastCheckpoint | None
    acceptance: dict[str, AcceptanceEntry]
    checks: Checks | None
    verification_runs: NotRequired[list[VerificationResult]]
    reviews: list[ReviewReport]
    review_runs: NotRequired[list[ReviewRun]]
    review_period: NotRequired[int]
    review_diagnosis: NotRequired[TaskReviewDiagnosis | None]
    notes: list[TaskNote]
    sessions: NotRequired[list[TaskSession]]
    memory: str | None
    summary: NotRequired[str]
    commits: list[str]
    scope_warnings: NotRequired[list[str]]
    pull_request: PullRequest | None
    published_at: NotRequired[str | None]
    evidence_commit: NotRequired[str]
    merged_at: NotRequired[str | None]
    deploy: dict[str, DeployEntry]
    category_approvals: NotRequired[list[CategoryApproval]]
    rework: NotRequired[list[ReworkEntry]]
    ci_fix: NotRequired[CiFixRecord]
    ci_since: NotRequired[CiSince]  # `head`, `pr` and when they were first published (`at`)
    base_merges: NotRequired[list[str]]  # commits `task publish` made by merging the base into the branch
    cleanup: NotRequired[TaskCleanup]
    merge_warnings: NotRequired[list[str]]
    merge_failed: NotRequired[MergeFailed]  # the failed merge of the finished work: `text`, `msg`, `at`, `commit`
    approval_wait: NotRequired[ApprovalWait | None]
    lead_told: NotRequired[LeadTold | None]

