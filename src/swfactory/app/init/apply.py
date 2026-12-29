"""The parts of applying a confirmed plan: task workspaces, trust, allow rules and the backup folder."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from swfactory.adapters import git
from swfactory.app.init import files as init_files
from swfactory.app.init import plan as init_plan
from swfactory.app.init import trust
from swfactory.core.output import FactoryError
from swfactory.domain import artifact_text

WORKSPACE_COMMIT = "Update the Factory skills to the current templates (swfactory init)"


def update_workspaces(plan: init_plan.Plan, excluded: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """Write the current skills in each planned task workspace and commit only those paths."""
    results: list[dict[str, Any]] = []
    warnings: list[str] = []
    for item in plan.workspaces:
        if excluded(item["id"]) or excluded(item["task"]):
            continue
        workspace = Path(item["path"])
        try:
            for path, content in plan.workspace_writes[item["task"]].items():
                target = workspace / init_files.safe_path(workspace, path)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8", newline="\n")
            for path in item["delete"]:
                (workspace / init_files.safe_path(workspace, path)).unlink(missing_ok=True)
                init_files.remove_empty_parents(workspace, Path(path).parent)
            commit = git.commit_paths(item["write"] + item["delete"],
                                     artifact_text.text(plan.language, WORKSPACE_COMMIT), workspace)
            results.append({"task": item["task"], "ok": True, "commit": commit})
        except (FactoryError, OSError) as exc:
            message = exc.message if isinstance(exc, FactoryError) else str(exc)
            results.append({"task": item["task"], "ok": False, "error": message})
            warnings.append(f"the skills of the workspace of {item['task']} were not updated: {message}")
    return results, warnings


def apply_trust(plan: init_plan.Plan, excluded: Callable[[str], bool]) -> tuple[list[dict[str, Any]], list[str]]:
    """Trust the main checkout in each file of the confirmed trust items (see `trust.apply`). A file that
    fails is reported and the others go on."""
    results: list[dict[str, Any]] = []
    warnings: list[str] = []
    when = trust.stamp()
    for item in plan.trust:
        if excluded(item["id"]):
            continue
        for file in item["files"]:
            target = trust.Target(item["agent"], Path(file), item["key"])
            try:
                backup = trust.apply(target, when)
                results.append({"id": item["id"], "file": file, "ok": True, "backup": backup})
            except trust.TrustError as exc:
                results.append({"id": item["id"], "file": file, "ok": False, "error": str(exc)})
                warnings.append(f"trust {item['agent']} failed: {exc}")
    return results, warnings


def apply_rules(plan: init_plan.Plan, excluded: Callable[[str], bool]) -> tuple[list[dict[str, Any]], list[str]]:
    """Add the allow rules of the confirmed items (see `trust.apply_rules`), one result per file."""
    results: list[dict[str, Any]] = []
    warnings: list[str] = []
    when = trust.stamp()
    for item in plan.permissions:
        if excluded(item["id"]):
            continue
        done = {"id": item["id"], "file": item["file"]}
        try:
            backup = trust.apply_rules(trust.RuleTarget(item["agent"], Path(item["file"])), when)
            results.append({**done, "ok": True, "backup": backup})
        except trust.TrustError as exc:
            results.append({**done, "ok": False, "error": str(exc)})
            warnings.append(f"allow rules of {item['agent']} failed: {exc}")
    return results, warnings


def backup_dir(state_dir: Path) -> Path:
    base = state_dir / "backups" / datetime.now().strftime("%Y%m%d-%H%M%S")
    candidate, n = base, 1
    while candidate.exists():
        candidate, n = base.with_name(f"{base.name}-{n}"), n + 1
    candidate.mkdir(parents=True)
    return candidate
