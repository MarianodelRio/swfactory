"""Critical-review records in `<state>/critiques/CHG-N.json`: the only module that writes them.

A critique is the design critic's pass over a design. The designer records when it starts and what
it found, tied to the digest of the exact `design.md` it read, so approving can warn when the
review is still running, left open blockers, or saw another version. The record is local state
(not in the change folder: it must not change the design nor its digest); every string goes
through `mask_secrets`. The warning wording lives in `design.critique_warnings`.

Raises FactoryError with these codes:
- critique_not_started (EXIT_PRECONDITION): `result` for a change with no round, or an unknown round.
- critique_already_recorded (EXIT_PRECONDITION): `result` for a round that already has a result.
- usage_error (EXIT_USAGE): a verdict that is not pass/blockers, or blockers that do not match it.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from swfactory.core import system
from swfactory.core.output import EXIT_PRECONDITION, EXIT_USAGE, FactoryError, mask_secrets
from swfactory.domain.records import CritiqueRecord, CritiqueRound, CritiqueVerdict

SCHEMA_VERSION = 1
VERDICTS = ("pass", "blockers")
TEXT_LIMIT = 600


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _path(root: Path, change: str) -> Path:
    return root / "critiques" / f"{change}.json"


def read(root: Path, change: str) -> CritiqueRecord | None:
    """The record of `change`, or None if it has none (or it is unreadable)."""
    try:
        data = json.loads(_path(root, change).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return cast(CritiqueRecord, data) if isinstance(data, dict) and isinstance(data.get("rounds"), list) else None


def _write(root: Path, record: CritiqueRecord) -> None:
    masked = json.loads(mask_secrets(json.dumps(record, ensure_ascii=False)))
    system.write_atomic(_path(root, record["change"]), json.dumps(masked, indent=2, ensure_ascii=False) + "\n")


def start(root: Path, change: str, design_digest: str, agent: str | None = None) -> CritiqueRound:
    """Open a round for the exact design version `design_digest`; returns the round."""
    with system.exclusive_lock(root / "critiques" / f".{change}.mutex"):
        record: CritiqueRecord = read(root, change) or {
            "schema_version": SCHEMA_VERSION, "change": change, "rounds": [],
        }
        round_: CritiqueRound = {
            "id": f"C{len(record['rounds']) + 1}",
            "design_digest": design_digest,
            "started_at": now(),
            "agent": agent,
            "result": None,
        }
        record["rounds"].append(round_)
        _write(root, record)
    return round_


def result(root: Path, change: str, round_id: str | None, verdict: str, blockers: list[str],
           notes: str | None = None) -> CritiqueRound:
    """Record what the critic found in a round (the latest one by default); returns the round."""
    if verdict not in VERDICTS:
        raise FactoryError("usage_error", f"the verdict is one of {', '.join(VERDICTS)}", EXIT_USAGE)
    checked_verdict: CritiqueVerdict = "pass" if verdict == "pass" else "blockers"
    blockers = [b.strip() for b in blockers if b.strip()]
    if checked_verdict == "blockers" and not blockers:
        raise FactoryError("usage_error", "a 'blockers' verdict needs at least one --blocker", EXIT_USAGE)
    if checked_verdict == "pass" and blockers:
        raise FactoryError("usage_error", "a 'pass' verdict has no blockers", EXIT_USAGE)
    with system.exclusive_lock(root / "critiques" / f".{change}.mutex"):
        record = read(root, change)
        if record is None or not record["rounds"]:
            raise FactoryError("critique_not_started", f"no critique of {change} was started", EXIT_PRECONDITION,
                               next=f"swfactory design critique start {change}")
        found = [r for r in record["rounds"] if round_id is None or r.get("id") == round_id]
        if not found:
            raise FactoryError("critique_not_started", f"{change} has no round {round_id}", EXIT_PRECONDITION)
        round_ = found[-1]
        if round_.get("result") is not None:
            raise FactoryError(
                "critique_already_recorded",
                f"{change} round {round_.get('id')} already has a result",
                EXIT_PRECONDITION,
                next=f"swfactory design critique start {change}",
            )
        round_["result"] = {
            "at": now(),
            "verdict": checked_verdict,
            "blockers": [b[:TEXT_LIMIT] for b in blockers],
            "notes": (notes or "").strip()[:TEXT_LIMIT * 3] or None,
        }
        _write(root, record)
    masked: CritiqueRound = json.loads(mask_secrets(json.dumps(round_)))
    return masked
