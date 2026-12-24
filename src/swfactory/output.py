"""JSON envelope, exit codes and human formatting shared by every command."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from pathlib import PurePath
from typing import Any, NamedTuple

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_PRECONDITION = 3
EXIT_CONFLICT = 4
EXIT_UNAVAILABLE = 5


class FactoryError(Exception):
    """An expected failure: short snake_case code, message for the person, exit code and, when
    there are several problems, one line per problem in `details`. `next` is one line: the exact
    command or action that fixes it."""

    def __init__(
        self, code: str, message: str, exit_code: int = EXIT_ERROR, details: list[str] | None = None,
        next: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code
        self.details = details or []
        self.next = next


def ok_envelope(data: Mapping[str, Any], warnings: list[str] | None = None) -> dict[str, Any]:
    return {"ok": True, "data": data, "warnings": list(warnings or [])}


MAX_DETAILS = 5


def _cap(details: list[str]) -> list[str]:
    """The first five details, each cut to its last five lines (a command's output ends with why)."""
    kept = ["\n".join(str(d).rstrip().splitlines()[-MAX_DETAILS:]) for d in details[:MAX_DETAILS]]
    if len(details) > MAX_DETAILS:
        kept.append(f"… and {len(details) - MAX_DETAILS} more (use --full)")
    return kept


def error_envelope(error: FactoryError, full: bool = False) -> dict[str, Any]:
    body: dict[str, Any] = {"code": error.code, "message": error.message}
    if error.next:
        body["next"] = error.next
    if error.details:
        body["details"] = error.details if full else _cap(error.details)
    return {"ok": False, "error": body, "warnings": []}


def render(envelope: dict[str, Any], as_json: bool) -> str:
    if as_json:
        return json.dumps(envelope, ensure_ascii=False)
    if envelope["ok"]:
        lines = _human(envelope["data"], 0)
    else:
        error = envelope["error"]
        lines = [f"error ({error['code']}): {error['message']}"]
        lines += [f"  - {d}" for d in error.get("details", [])]
        lines += [f"next: {error['next']}"] if "next" in error else []
    lines += [f"warning: {w}" for w in envelope["warnings"]]
    return "\n".join(lines)


def _human(value: Any, indent: int) -> list[str]:
    pad = "  " * indent
    if isinstance(value, dict):
        lines = []
        for key, item in value.items():
            if isinstance(item, dict | list) and item:
                lines.append(f"{pad}{key}:")
                lines += _human(item, indent + 1)
            else:
                lines.append(f"{pad}{key}: {_scalar(item)}")
        return lines
    if isinstance(value, list):
        lines = []
        for item in value:
            if isinstance(item, dict | list) and item:
                lines.append(f"{pad}-")
                lines += _human(item, indent + 1)
            else:
                lines.append(f"{pad}- {_scalar(item)}")
        return lines
    return [f"{pad}{_scalar(value)}"]


def _scalar(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, dict | list):
        return "none"
    return str(value)


# --- Compact output -------------------------------------------------------------------------------
# Handlers return everything; without `--full` this is what is printed.

LONG_STRING = 2000
LINE_KEPT = 200
FAILURE_LINES = 20


def _status(data: dict[str, Any]) -> dict[str, Any]:
    rows = []
    for row in data["tasks"]:
        kept = {key: row[key] for key in ("id", "state", "next_step")}
        notes = [n for n in data["attention"] if n.startswith((f"{row['id']} ", f"{row['id']}:"))]
        if "verify_lock" in row:
            kept["verify_lock"] = row["verify_lock"]
        if row.get("unpublished"):
            kept["unpublished"] = True
        rows.append({**kept, "attention": notes} if notes else kept)
    return {"summary": data["summary"], "tasks": rows}


def _task_list(data: dict[str, Any]) -> dict[str, Any]:
    return {"tasks": [{key: task[key] for key in ("id", "title", "state")} for task in data["tasks"]]}


def _design(data: dict[str, Any]) -> dict[str, Any]:
    """`design show` and `design register`; reserving an id (no tasks yet) is left as it is."""
    if "tasks" not in data:
        return data
    kept: dict[str, Any] = {key: data[key] for key in ("change", "digest", "state", "problems") if key in data}
    kept["tasks"] = [{key: task[key] for key in ("id", "title", "state") if key in task} for task in data["tasks"]]
    return kept


def _without_diffs(data: dict[str, Any]) -> dict[str, Any]:
    """`init`: the plan without the diffs. The plan id was computed from the full plan."""
    return {key: [{k: v for k, v in item.items() if k != "diff"} if isinstance(item, dict) else item
                  for item in value] if isinstance(value, list) else value
            for key, value in data.items()}


def _wait(data: dict[str, Any]) -> dict[str, Any]:
    """`task wait` without `--full`."""
    if "sensitive" in data:  # `--approval`
        return {key: data[key] for key in ("pending", "sensitive", "next_step") if key in data}
    if data["pending"]:
        return {"pending": True, **{key: data[key] for key in ("waiting_for_person", "next_step") if key in data}}
    if "limited" in data:
        return {key: data[key] for key in ("pending", "limited", "next_step")}
    if "stalled" in data:
        return {key: data[key] for key in ("pending", "stalled", "next_step")}
    review = data["review"]
    if not review:
        return {"pending": False, "status": data["run"]["status"]}
    counts = {severity: sum(f["severity"] == severity for f in review["findings"])
              for severity in ("blocker", "major", "minor")}
    summary = {"verdict": review["verdict"], "round": review["round"], "findings": counts, "open": data["open"]}
    return {**summary, "historical": True} if review.get("historical") else summary


def wait_line(data: dict[str, Any]) -> str:
    """`task wait` for a person: one line."""
    summary = _wait(data)
    if "sensitive" in summary:
        waiting = ", ".join(f"{c['category']} ({', '.join(c['files'])})" for c in summary["sensitive"]
                            if c["state"] != "approved")
        return f"approval pending: {waiting}" if waiting else "sensitive categories approved"
    if summary.get("pending"):
        return "review pending" + (f": {summary['waiting_for_person']}" if "waiting_for_person" in summary else "")
    if "stalled" in summary:
        return f"review stalled: {summary['stalled']}; {summary['next_step']}"
    if "limited" in summary:
        stopped = summary["limited"]
        return (f"reviewer limited ({stopped['provider']}, resets {stopped['resets_at'] or 'unknown'}): "
                f"{summary['next_step']}")
    if "status" in summary:
        return f"review {summary['status']}"
    counts = ", ".join(f"{count} {severity}" for severity, count in summary["findings"].items())
    line = f"review {summary['verdict']}, round {summary['round']}: {counts}"
    if summary.get("historical"):
        line += " (historical: it does not cover the current work)"
    for finding in summary["open"]:
        where = ":".join(str(finding[key]) for key in ("file", "line") if finding[key])
        line += f"; open {finding['id']} {where}: {' '.join(finding['problem'].split())}"
    return line


def _checks(data: dict[str, Any]) -> dict[str, Any]:
    checks = {}
    for name, result in data["checks"].items():
        kept = {"status": result["status"], "seconds": result.get("seconds")}
        if result["status"] != "passed":
            kept["output"] = "\n".join(result.get("output", "").splitlines()[-FAILURE_LINES:])
            if result.get("log"):
                kept["log"] = result["log"]
        checks[name] = kept
    return {**data, "checks": checks}


def _acceptance(entries: dict[str, Any]) -> dict[str, Any]:
    """Criteria verified here, out of all; those left to the PR's CI are not pending."""
    status = {ac: entry.get("status") for ac, entry in entries.items()}
    return {"verified": sum(s == "verified" for s in status.values()), "total": len(status),
            "pending": [ac for ac, s in status.items() if s not in ("verified", "deferred")]}


def _verify(data: dict[str, Any]) -> dict[str, Any]:
    """`task verify` after a run; `--manual` and `--refresh` are left as they are."""
    if "executions" not in data:
        return data
    out: dict[str, Any] = {
        "status": data["status"], "ran": data["ran"], "reused": data["reused"],
        "failed": [{"id": f["id"], "evidence": f["evidence"]} for f in data["failed"]],
        "seconds": data["seconds"],
    }
    if data.get("quick"):
        out["quick"] = True
    if "acceptance" in data:
        out["acceptance"] = _acceptance(data["acceptance"])
    return out


def verify_line(data: Mapping[str, Any]) -> str | None:
    """The one line a person reads after `task verify`; None for `--manual` and `--refresh`."""
    if "executions" not in data:
        return None
    if data.get("quick"):
        if data["status"] == "pass":
            return (f"{data['task']} verify --quick: PASS — ran {len(data['ran'])} checks "
                    f"(no evidence recorded); {data['seconds']} s")
        failed = ", ".join(f"{f['id'].removeprefix('check:')} ({f['reason']})"
                           + (f" — log: {f['evidence']}" if f["evidence"] else "") for f in data["failed"])
        return f"{data['task']} verify --quick: FAIL {failed}"
    ac = _acceptance(data["acceptance"])
    criteria = f"AC {ac['verified']}/{ac['total']} verified"
    if deferred := ac["total"] - ac["verified"] - len(ac["pending"]):
        criteria += f", {deferred} left to CI"
    if ac["pending"]:
        criteria += f" (pending: {', '.join(ac['pending'])})"
    if data["status"] == "pass":
        return (f"{data['task']} verify: PASS — ran {len(data['ran'])}, reused {len(data['reused'])} checks; "
                f"{criteria}; {data['seconds']} s")
    failed = ", ".join(f"{f['id'].removeprefix('check:')} ({f['reason']})"
                       + (f" — evidence: {f['evidence']}" if f["evidence"] else "") for f in data["failed"])
    return f"{data['task']} verify: FAIL {failed}; {criteria}"


ALL = "*"


_EXTRACT_EVIDENCE = ("sessions", "subagents", "tool_calls", "repeated_failing_commands", "command_outcomes", "tokens")
_EXTRACT_TOKEN_DROP = ("models", "subagent_cost_states", "scope")
_EXTRACT_SOURCE = ("id", "role", "attribution", "continues", "start", "end")


def _improve_extract(data: dict[str, Any]) -> dict[str, Any]:
    """`improve extract` for the skill's summary: per task its lifecycle, verifies, error codes and
    sessions with their roles; no file paths, raw counts or per-model cost states."""
    def provider(entry: dict[str, Any]) -> dict[str, Any]:
        kept = {key: entry[key] for key in _EXTRACT_EVIDENCE if key in entry}
        if isinstance(kept.get("tokens"), dict):
            kept["tokens"] = {k: v for k, v in kept["tokens"].items() if k not in _EXTRACT_TOKEN_DROP}
        return {**kept, "sources": [{k: s[k] for k in _EXTRACT_SOURCE if k in s} for s in entry.get("sources", [])]}

    tasks = [{**{k: v for k, v in task.items() if k != "evidence"},
              **({"evidence": {name: provider(entry) for name, entry in task["evidence"].items()}}
                 if "evidence" in task else {})}
             for task in data.get("tasks", [])]
    return {**data, "tasks": tasks} if "tasks" in data else data


def _review_started(data: dict[str, Any]) -> dict[str, Any]:
    """`task review` without the reviewer's prompt and the reserved run: the lead never relays them."""
    return {k: v for k, v in data.items() if k not in ("prompt", "run")}


def _review_completed(data: dict[str, Any]) -> dict[str, Any]:
    """`task review-complete` without what the report repeats (`submitted_report`), the diagnosis and the digest."""
    drop = ("submitted_report", "diagnosis", "design_digest")
    review = {k: v for k, v in data.get("review", {}).items() if k not in drop}
    return {**data, "review": review} if "review" in data else data


class Compact(NamedTuple):
    keep: tuple[str, ...] | Callable[[dict[str, Any]], dict[str, Any]] | None = None
    payload: tuple[str, ...] = ()  # keys whose lists and strings are what the command is for; ALL: everything


_PLAN_LISTS = ("create", "modify", "delete", "respect", "migrate", "detected_adr_location", "agent_settings",
               "customized", "config", "obsolete", "orca", "workspaces", "warnings")

COMPACT: dict[str, Compact] = {
    "status": Compact(_status, ("tasks",)),
    "task list": Compact(_task_list, ("tasks",)),
    "task show": Compact(payload=("rework",)),  # `tasks.brief_task` already built the compact shape
    "doctor": Compact(("problems", "warnings", "factory", "checks"), ("problems", "warnings")),
    "init": Compact(_without_diffs, _PLAN_LISTS),
    "design register": Compact(_design, ("tasks", "problems")),
    "design show": Compact(_design, ("tasks", "problems")),
    "design approve": Compact(payload=("tasks",)),
    "design reject": Compact(payload=("tasks",)),
    "check": Compact(_checks, ("checks",)),
    "idea list": Compact(payload=("ideas",)),
    "quick list": Compact(payload=("quick",)),
    "quick proof": Compact(payload=("output",)),
    "quick check": Compact(_checks, ("checks", "suggest_review")),
    "task checkpoint": Compact(payload=("notes",)),
    "task finish": Compact(payload=("notes", "open_findings")),
    "task verify": Compact(_verify, ("failed",)),
    "task review": Compact(_review_started, ("findings", "notes")),
    "task review-complete": Compact(_review_completed, ("findings",)),
    "task wait": Compact(_wait, ("findings", "open", "limited", "stalled", "waiting_for_person", "next_step")),
    "task recover": Compact(payload=("reviews", "commits", "git_status")),
    "memory check": Compact(payload=("findings",)),
    "improve extract": Compact(_improve_extract, ("tasks", "repo", "coverage_summary", "window")),
    "improve audit": Compact(payload=("findings", "installed", "rules")),
    "models": Compact(payload=(ALL,)),
    "report": Compact(payload=(ALL,)),
}


def compact(command: str, data: Mapping[str, Any]) -> Mapping[str, Any]:
    """`data` of `command` as an agent needs it: the command's own projection (`COMPACT`), then a
    long list of objects as `{count, latest}` and a long string as its first line."""
    rule = COMPACT.get(command, Compact())
    if ALL in rule.payload:
        return data
    if callable(rule.keep):
        data = rule.keep(dict(data))
    elif rule.keep:
        data = {key: data[key] for key in rule.keep if key in data}
    return {key: value if key in rule.payload else _shrink(value, rule.payload) for key, value in data.items()}


def _shrink(value: Any, payload: tuple[str, ...]) -> Any:
    if isinstance(value, dict):
        return {k: v if k in payload else _shrink(v, payload) for k, v in value.items()}
    if isinstance(value, list):
        if len(value) > 1 and all(isinstance(item, dict) for item in value):
            return {"count": len(value), "latest": _shrink(value[-1], payload)}
        return [_shrink(item, payload) for item in value]
    if isinstance(value, str) and len(value) > LONG_STRING:
        first = value.split("\n", 1)[0][:LINE_KEPT]
        return f"{first}… ({len(value)} chars, use --full)"
    return value


# Common secret shapes. Values stop at quotes, commas and backslashes so that
# masking JSON text keeps it valid.
SECRET_PATTERNS = [  # (literals of which the text holds one, pattern): the guard skips most regexes
    (("PRIVATE KEY",), re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL)),
    (("ghp_", "gho_", "ghu_", "ghs_", "ghr_"), re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}")),
    (("github_pat_",), re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}")),
    (("sk-",), re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    (("AKIA", "ASIA"), re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    (("xox",), re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    (("glpat-",), re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}")),
    (("AIza",), re.compile(r"\bAIza[A-Za-z0-9_-]{35}")),
    (("sk_", "rk_"), re.compile(r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}")),
    (("eyJ",), re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]+")),  # JWT
]
# The password of `scheme://user:password@host`, and the credential of `Bearer x` / `Authorization: Basic x`.
URL_CREDENTIALS = re.compile(r"(://[^/\s:@\"'\\]+:)[^@\s/\"'\\]+(?=@)")
AUTHORIZATION = re.compile(r"(?i)\b(bearer\s+|authorization\s*[:=]\s*(?:basic\s+)?)[A-Za-z0-9._~+/=-]{8,}")
# `--password x` (a space instead of `=`).
SECRET_FLAG = re.compile(
    r"(?i)(--?(?:password|passwd|passphrase|token|secret|api[_-]?key)\s+)[^\s\-\"',\\][^\s\"',\\]*")
SECRET_NAME = (r"(?:password|passwd|passphrase|secret[_-]?access[_-]?key|secret|token|api[_-]?key|access[_-]?key"
               r"|credentials|private[_-]?key)")
# Also a prefixed name such as `DB_PASSWORD=` or `API_TOKEN:` (`_` is a word character, so `\b` alone misses it).
# The value is quoted (possibly with spaces, possibly inside escaped JSON) or runs to a space, quote or comma.
SECRET_ASSIGNMENT = re.compile(
    r"(?i)(" + SECRET_NAME + r"\\?[\"']?\s*[=:]\s*)(?:(\\?[\"'])(?:[^\\\n]|\\.)*?\2|[^\s\"',\\]+)")
SECRET_FILES = (".env", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa", "id_ecdsa", "id_ed25519", ".env.*")
MASK = "[redacted]"
# A name in SECRET_NAME holds one of these, so text without them skips SECRET_ASSIGNMENT.
_ASSIGNMENT_WORDS = ("pass", "secret", "token", "api", "access", "credentials", "private")


def mask_secrets(text: str) -> str:
    for literals, pattern in SECRET_PATTERNS:
        if any(literal in text for literal in literals):
            text = pattern.sub(MASK, text)
    lower = text.lower()  # no mask creates a trigger word, so one lowering serves the guards below
    if "://" in text:
        text = URL_CREDENTIALS.sub(lambda m: f"{m.group(1)}{MASK}", text)
    if "bearer" in lower or "authorization" in lower:
        text = AUTHORIZATION.sub(lambda m: f"{m.group(1)}{MASK}", text)
    if "-" in text:
        text = SECRET_FLAG.sub(lambda m: f"{m.group(1)}{MASK}", text)
    if any(word in lower for word in _ASSIGNMENT_WORDS):
        text = SECRET_ASSIGNMENT.sub(_mask_assignment, text)
    return text


def _mask_assignment(match: re.Match[str]) -> str:
    quote = match.group(2) or ""  # kept, so that masked JSON stays valid
    return f"{match.group(1)}{quote}{MASK}{quote}"


def is_secret_file(path: str) -> bool:
    name = PurePath(path).name
    return any(PurePath(name).match(pattern) for pattern in SECRET_FILES)
