"""Requirement sources and structured review coverage."""

from __future__ import annotations

from typing import Any

from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.domain import design_model
from swfactory.domain.records import ReviewRun


def invalid(message: str, details: list[str] | None = None) -> FactoryError:
    return FactoryError("review_invalid", message, EXIT_PRECONDITION, details)


def requirements(text: str, task: dict[str, Any]) -> dict[str, str]:
    """ACs assigned to this task plus explicit change-wide constraints C-NN."""
    result: dict[str, str] = {}
    for section, prefix in (("Acceptance criteria", "AC"), ("Constraints", "C")):
        body = design_model.section(design_model.normalize(text), section) or ""
        pattern = design_model.requirement_line(prefix)
        for match in filter(None, map(pattern.match, body.splitlines())):
            key, value = match.groups()
            if not value:
                continue  # a requirement without text is a design error, not a requirement
            if key in result:
                raise invalid(f"duplicate requirement {key}")
            if prefix == "C" or key in task["acceptance"]:
                result[key] = value.strip()
    missing = set(task["acceptance"]) - result.keys()
    if missing:
        raise invalid(f"requirements missing from the design: {', '.join(sorted(missing))}")
    return result


def all_acceptance_criteria(text: str) -> dict[str, str]:
    """Every AC-NN in the design's Acceptance criteria section."""
    result: dict[str, str] = {}
    body = design_model.section(design_model.normalize(text), "Acceptance criteria") or ""
    pattern = design_model.requirement_line("AC")
    for match in filter(None, map(pattern.match, body.splitlines())):
        key, value = match.groups()
        if value:
            result[key] = value.strip()
    return result


def nonempty(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


# `not_applicable` is for a change constraint (C-NN) that does not concern the task, never for its own AC.
STATUSES = ("satisfied", "violated", "unverified", "not_applicable")


def validate_coverage(report: dict[str, Any], run: ReviewRun) -> None:
    coverage = report.get("coverage")
    if not isinstance(coverage, dict) or set(coverage) != set(run["requirements"]):
        raise invalid("coverage must include exactly every reserved requirement")
    for key, row in coverage.items():
        if not isinstance(row, dict) or row.get("status") not in STATUSES:
            raise invalid(f"{key}: coverage status must be one of {', '.join(STATUSES)}")
        if not nonempty(row.get("note")):
            raise invalid(f"{key}: coverage needs a note")
        if row["status"] == "not_applicable" and key.startswith("AC-"):
            raise invalid(f"{key}: a criterion of this task cannot be not_applicable")
        evidence = row.get("evidence")
        if not isinstance(evidence, list) or not all(nonempty(p) for p in evidence):
            raise invalid(f"{key}: evidence must be a list of reserved evidence references")
        if any(p not in run["evidence"] for p in evidence):
            raise invalid(f"{key}: evidence was not reserved for this review")
        if row["status"] != "satisfied":
            continue
        if not evidence:
            raise invalid(f"{key}: satisfied coverage requires evidence")
        if key.startswith("AC-"):
            if run.get("acceptance_evidence", {}).get(key) not in evidence:
                raise invalid(f"{key}: include the acceptance evidence bound to this criterion")
            if run.get("acceptance_status", {}).get(key) not in ("verified", "deferred"):
                raise invalid(f"{key}: acceptance verification did not pass")
    accepted = ("satisfied", "not_applicable")
    if report["verdict"] == "pass" and any(row["status"] not in accepted for row in coverage.values()):
        raise invalid("a pass cannot leave requirements unverified")
