"""One accounting and diagnosis policy for review results."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from swfactory.domain import task_states
from swfactory.domain.proof import invalid, nonempty
from swfactory.domain.records import ReviewDiagnosis, ReviewReport, TrackedFinding
from swfactory.domain.task_states import State

CAUSES = ("omitted_requirement", "incomplete_fix", "regression", "insufficient_evidence",
          "unclear_contract", "review_workflow", "undetermined")
# The one review, as runs and reports record it (3.x recorded `quality` and `conformance`).
REVIEW = "review"
WAIT_MAX_SECONDS = 3600  # the longest `task wait` waits


def limit(cfg: dict[str, Any]) -> int:
    return int(cfg["review"].get("max_failed_rounds", cfg["review"].get("max_rounds", 2)))


def findings(record: State, kind: str | None = None) -> dict[str, TrackedFinding]:
    result: dict[str, TrackedFinding] = {}
    reports: list[ReviewReport] = record.get("reviews", [])
    for report_index, report in enumerate(reports, start=1):
        if report.get("historical") or (kind and report["type"] != kind):
            continue
        for key, assessment in report.get("finding_status", {}).items():
            if key in result:
                result[key] = cast(
                    TrackedFinding, {**result[key], "status": assessment["status"], "reason": assessment["reason"]}
                )
        for number, finding in enumerate(report["findings"], start=1):
            key = finding.get("id", f"history-{report['type']}-{report_index}.F{number}")
            result[key] = cast(TrackedFinding, {**finding, "id": key, "type": report["type"], "status": "unresolved"})
    return result


def open_findings(record: State) -> list[dict[str, Any]]:
    """Every finding that no later review assessed as resolved, whatever its severity."""
    return [{key: finding.get(key) for key in ("id", "severity", "file", "line", "problem")}
            for finding in findings(record).values() if finding["status"] != "resolved"]


def where(finding: Mapping[str, Any]) -> str:
    """`file:line` of a finding, as much of it as it has."""
    return f"{finding.get('file') or ''}:{finding.get('line') or ''}".strip(":")


def prepare(report: dict[str, Any], run_id: str, state: State,
            known_findings: dict[str, TrackedFinding] | None = None) -> dict[str, Any]:
    """Assign finding ids without guessing that similar prose describes the same defect."""
    known = findings(state, REVIEW) if known_findings is None else known_findings
    assessments = report.get("finding_status", {})
    if not isinstance(assessments, dict):
        raise invalid("finding_status must map existing finding ids to assessments")
    for key, row in assessments.items():
        if key not in known or not isinstance(row, dict) or row.get("status") not in (
                "resolved", "unresolved", "partial", "disputed") or not nonempty(row.get("reason")) \
                or set(row) != {"status", "reason"}:
            raise invalid(f"{key}: invalid finding assessment; include status and reason")
    outstanding = {key for key, f in known.items() if f["severity"] in ("blocker", "major")
                   and f["status"] != "resolved"}
    if not outstanding <= assessments.keys():
        raise invalid("assess every previous unresolved major/blocker finding")
    if report["verdict"] == "pass" and any(
            assessments.get(key, {}).get("status") != "resolved" for key in outstanding):
        raise invalid("a pass cannot leave previous major/blocker findings unresolved")
    all_findings = findings(state)
    ids: set[str] = set()
    for number, finding in enumerate(report["findings"], start=1):
        key = finding.get("id", f"{run_id}.F{number}")
        if not nonempty(key) or key in ids or key in known or key in all_findings:
            raise invalid("new findings need unique ids; assess existing findings through finding_status")
        finding["id"] = key
        ids.add(key)
    report["finding_status"] = assessments
    report["diagnosis"] = _diagnosis(report.get("diagnosis"))
    return report


def _diagnosis(value: Any) -> ReviewDiagnosis:
    """Free text; a table may add the `cause`."""
    value = value or "No diagnosis supplied"
    result = {"cause": "undetermined", **(value if isinstance(value, dict) else {"explanation": value})}
    if result["cause"] not in CAUSES or not nonempty(result.get("explanation")):
        raise invalid("diagnosis must be a text; cause, when given, must be a recognized one")
    return cast(ReviewDiagnosis, result)


def append(state: State, saved: ReviewReport, cfg: dict[str, Any]) -> State:
    reviews: list[ReviewReport] = state["reviews"]
    reviews.append(saved)
    if not saved.get("historical") and saved["verdict"] == "pass":
        state["review_diagnosis"] = None
    if not saved.get("historical") and saved["verdict"] == "fail":
        period = state.get("review_period", 0)
        count = sum(r["type"] == REVIEW and r["verdict"] == "fail" and not r.get("historical")
                    and r.get("period", 0) == period for r in reviews)
        max_rounds = limit(cfg)
        state["review_diagnosis"] = {"failed_rounds": count, "limit": max_rounds, "period": period,
                                     **saved["diagnosis"]}
        if count >= max_rounds:
            if state["state"] == "blocked":  # paused by a usage limit while the report arrived
                state = task_states.transition(state, "unblock")
            state = task_states.transition(state, "block", reason=task_states.REVIEW_NOT_CONVERGING)
    return state
