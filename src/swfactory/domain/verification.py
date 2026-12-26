"""Explicit execution identities and their acceptance/check obligations."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, NotRequired, TypedDict

from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.domain.records import PlanEntry

NAME = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]*$")


class Check(TypedDict):
    """One `[checks]` entry (or `[verify] ready`) as `load_config` returns it, however it was written."""

    command: str
    cwd: str  # relative to the checkout the check runs in; "" is its root
    timeout_minutes: NotRequired[int]  # absent: `verify.timeout_minutes`
    ci: NotRequired[bool]  # only when true: the PR's CI proves this check
    quick: NotRequired[str]  # optional fast command (same cwd and timeout)
    slot: NotRequired[bool]  # only when false: runs outside the shared verify slot


def reference(value: Any) -> tuple[str, str] | None:
    if not isinstance(value, dict) or len(value) != 1:
        return None
    kind, name = next(iter(value.items()))
    if kind not in ("check", "verification") or not isinstance(name, str) or not NAME.fullmatch(name):
        return None
    return kind, name


def describe(value: Any) -> str:
    ref = reference(value)
    return f"{ref[0]}:{ref[1]}" if ref else str(value)


def _check_entry(name: str, check: Check) -> PlanEntry:
    item: PlanEntry = {"id": f"check:{name}", "command": check["command"], "checks": [name], "acceptance": []}
    if check["cwd"]:
        item["cwd"] = check["cwd"]
    if check.get("ci"):
        item["ci"] = True
    if check.get("quick"):
        item["quick"] = check["quick"]
    if check.get("slot") is False:
        item["slot"] = False
    return item


def plan(task: dict[str, Any], checks: dict[str, Check]) -> list[PlanEntry]:
    # `cwd`, `ci`, `quick` and `slot` are in an entry only when set, so the digest of checks without them never changed.
    entries: dict[str, PlanEntry] = {f"check:{name}": _check_entry(name, check) for name, check in checks.items()}
    named = task.get("verification", {})
    if not isinstance(named, dict):
        raise FactoryError("verification_invalid", "verification must map names to commands", EXIT_PRECONDITION)
    for ac, how in task["acceptance"].items():
        if how == "manual":
            continue
        if isinstance(how, str) and how.strip():
            key, cmd = f"ac:{ac}", how
        elif (ref := reference(how)) is not None:
            kind, name = ref
            key = f"{kind}:{name}"
            if name not in (checks if kind == "check" else named):
                raise FactoryError("verification_invalid", f"{ac} references missing {kind} '{name}'",
                                   EXIT_PRECONDITION)
            cmd = checks[name]["command"] if kind == "check" else named[name]
        else:
            raise FactoryError("verification_invalid", f"{ac} needs a command, manual or a named reference",
                               EXIT_PRECONDITION)
        if not isinstance(cmd, str) or not cmd.strip():
            raise FactoryError("verification_invalid", f"{ac} references an empty/non-command verification",
                               EXIT_PRECONDITION)
        entry = entries.setdefault(key, {"id": key, "command": cmd, "checks": [], "acceptance": []})
        entry["acceptance"].append(ac)
    return list(entries.values())


def digest(entries: list[PlanEntry]) -> str:
    text = json.dumps(entries, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
