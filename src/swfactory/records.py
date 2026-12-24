"""Typed record schemas for `.factory/state/` JSON files.

Note: this module intentionally omits `from __future__ import annotations` so that
Python 3.11's `TypedDict.__required_keys__` and `get_type_hints(..., include_extras=True)`
preserve `NotRequired[...]` metadata at runtime for schema drift tests.
"""

from typing import Literal, NotRequired, TypedDict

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
