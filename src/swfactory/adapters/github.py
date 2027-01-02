"""The only module that runs gh (GitHub CLI): argument lists, never a shell.

Raises FactoryError with these codes:
- gh_unavailable / gh_failed (EXIT_UNAVAILABLE): `gh` is not installed, or it failed.
- gh_timeout (EXIT_UNAVAILABLE): a `timeout` ran out (network commands have NETWORK_TIMEOUT).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

from swfactory.adapters.git import NETWORK_TIMEOUT as NETWORK_TIMEOUT
from swfactory.core import system
from swfactory.core.output import EXIT_UNAVAILABLE, FactoryError, redact_secrets


def _gh_done(args: list[str], cwd: Path, timeout: float | None) -> subprocess.CompletedProcess[str]:
    command = system.tool_command("gh", "SWFACTORY_GH")
    system.check_batch_arguments(command, args)
    try:
        done = subprocess.run([*command, *args], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout,
                              env={**os.environ, "GH_PROMPT_DISABLED": "1"})
    except subprocess.TimeoutExpired as exc:
        raise FactoryError("gh_timeout", f"gh {' '.join(args[:2])} did not answer in {timeout}s",
                           EXIT_UNAVAILABLE, next="check the network and `gh auth status`, then retry") from exc
    except FileNotFoundError as exc:
        raise FactoryError("gh_unavailable", "gh is not installed", EXIT_UNAVAILABLE) from exc
    return done


def _gh_failure(args: list[str], done: subprocess.CompletedProcess[str]) -> FactoryError:
    return FactoryError("gh_failed", f"gh {' '.join(args[:2])} failed: {done.stderr.strip()}", EXIT_UNAVAILABLE)


def _gh(args: list[str], cwd: Path, timeout: float | None = None) -> str:
    done = _gh_done(args, cwd, timeout)
    if done.returncode != 0:
        raise _gh_failure(args, done)
    return done.stdout.strip()


def gh_version(cwd: Path, timeout: float | None = 10.0) -> str:
    return _gh(["--version"], cwd, timeout)


def repo_settings(cwd: Path, timeout: float | None = None) -> dict[str, Any]:
    """Visibility, default branch and merge settings of the checkout's GitHub repository."""
    fields = ("nameWithOwner,visibility,defaultBranchRef,mergeCommitAllowed,squashMergeAllowed,"
              "rebaseMergeAllowed,deleteBranchOnMerge")
    found: dict[str, Any] = json.loads(_gh(["repo", "view", "--json", fields], cwd, timeout))
    return found


def branch_rules(repo: str, branch: str, cwd: Path, timeout: float | None = None) -> list[dict[str, Any]]:
    """The rules active on `branch` (URL-encoded) of `repo` (`owner/name`); readable without admin."""
    path = f"repos/{repo}/rules/branches/{branch}?per_page=100"
    found: list[dict[str, Any]] = json.loads(_gh(["api", path], cwd, timeout))
    return found


def pr_for_branch(branch: str, cwd: Path) -> dict[str, Any] | None:
    """The open pull request whose head is `branch`, if any."""
    found = json.loads(_gh(["pr", "list", "--head", branch, "--json", "number,url"], cwd,
                         NETWORK_TIMEOUT) or "[]")
    return {"number": int(found[0]["number"]), "url": found[0]["url"]} if found else None


def pr_state(number: int, cwd: Path) -> dict[str, Any]:
    """`state` (OPEN, CLOSED or MERGED) and `mergedAt` of a pull request."""
    found: dict[str, Any] = json.loads(_gh(["pr", "view", str(number), "--json", "state,mergedAt"], cwd,
                                  NETWORK_TIMEOUT))
    return found


EVIDENCE_STATUS = "swfactory/evidence"  # the commit status swfactory sets on what it published


def set_evidence_status(commit: str, description: str, cwd: Path) -> None:
    """Mark `commit` (already pushed) on GitHub as proven, with what was proven. Only that commit: one
    pushed later does not have the mark."""
    _gh(["api", f"repos/{{owner}}/{{repo}}/statuses/{commit}", "-f", "state=success",
         "-f", f"context={EVIDENCE_STATUS}", "-f", f"description={description[:140]}"], cwd, NETWORK_TIMEOUT)


_GHA_JOB_RE = re.compile(r"/actions/runs/\d+/job/(\d+)(?:[/?#]|$)")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_TS_PREFIX_RE = re.compile(r"^(?:[^\t\n]*\t[^\t\n]*\t)?\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z\s?", re.MULTILINE)
CI_LOG_MAX_JOBS, CI_LOG_MAX_LINES, CI_LOG_MAX_CHARS = 2, 60, 4000


def _gha_job_id(url: str) -> str | None:
    match = _GHA_JOB_RE.search(url or "")
    return match.group(1) if match and match.group(1).isdigit() else None


def _trim_ci_log(raw: str) -> str:
    cleaned = _TS_PREFIX_RE.sub("", _ANSI_RE.sub("", raw))
    masked = redact_secrets(cleaned)
    tail = "\n".join(masked.splitlines()[-CI_LOG_MAX_LINES:])
    return tail[-CI_LOG_MAX_CHARS:] if len(tail) > CI_LOG_MAX_CHARS else tail


def _pr_checks_raw(number: int, cwd: Path, timeout: float | None = None,
                   fields: str = "name,bucket") -> list[dict[str, Any]]:
    args = ["pr", "checks", str(number), "--json", fields]
    done = _gh_done(args, cwd, timeout)
    # gh also exits non-zero to report the outcome (8: pending), with the answer still on stdout.
    if done.returncode != 0 and not done.stdout.strip():
        if "no checks reported" in done.stderr:
            return []
        raise _gh_failure(args, done)
    return [c for c in json.loads(done.stdout.strip() or "[]") if c["name"] != EVIDENCE_STATUS]


def _classify_checks(checks: list[dict[str, Any]]) -> tuple[str, list[str], list[str], list[str]]:
    failed = [str(c["name"]) for c in checks if c.get("bucket") == "fail"]
    cancelled = [str(c["name"]) for c in checks if c.get("bucket") == "cancel"]
    # A bucket this code does not know is not proof of success.
    pending = [str(c["name"]) for c in checks if c.get("bucket") not in ("pass", "skipping", "fail", "cancel")]
    status = "failed" if (failed or cancelled) else "pending" if pending else "passed" if checks else "none"
    return status, failed, cancelled, pending


def pr_checks(number: int, cwd: Path, timeout: float | None = None) -> dict[str, Any]:
    """The pull request's CI as {"status": passed|failed|pending|none, "failed": [names],
    "pending": [names]}. A failed check wins over a pending one. swfactory's own mark is not CI."""
    checks = _pr_checks_raw(number, cwd, timeout, "name,bucket")
    status, failed, cancelled, pending = _classify_checks(checks)
    return {"status": status, "failed": [*failed, *cancelled], "pending": pending}


def pr_checks_detail(number: int, cwd: Path, timeout: float | None = None) -> dict[str, Any]:
    """Detailed PR checks including links and `cancelled` separated from `failed`."""
    checks = _pr_checks_raw(number, cwd, timeout, "name,bucket,link,workflow")
    status, failed, cancelled, pending = _classify_checks(checks)
    return {"status": status, "failed": failed, "cancelled": cancelled, "pending": pending, "checks": checks}


def failed_job_logs(number: int, cwd: Path, timeout: float | None = None, *,
                    checks: list[dict[str, Any]] | None = None) -> list[dict[str, str]]:
    """Trimmed, secret-masked `--log-failed` tails for up to 2 failing GitHub Actions jobs."""
    items = checks if checks is not None else _pr_checks_raw(number, cwd, timeout, "name,bucket,link,workflow")
    results: list[dict[str, str]] = []
    for check in items:
        if check.get("bucket") != "fail":
            continue
        url = str(check.get("link") or "")
        job_id = _gha_job_id(url)
        if not job_id:
            continue
        done = _gh_done(["run", "view", "--job", job_id, "--log-failed"], cwd, timeout)
        if done.returncode != 0 or not done.stdout.strip():
            continue
        results.append({"name": str(check.get("name") or ""), "url": url, "tail": _trim_ci_log(done.stdout)})
        if len(results) >= CI_LOG_MAX_JOBS:
            break
    return results


CODE_SCANNING_MAX = 20  # alerts kept of a pull request (the count is still the real one)
CODE_SCANNING_ALERTS = "repos/{owner}/{repo}/code-scanning/alerts"
CODE_SCANNING_ANALYSES = "repos/{owner}/{repo}/code-scanning/analyses"


def _scanning_failure(exc: FactoryError) -> str:
    """Why code scanning could not be read, from a failed `gh api`: no_permission, not_enabled or error."""
    text = exc.message.lower()
    if exc.code == "gh_failed":
        if any(w in text for w in ("advanced security", "not enabled", "no analysis found", "404")):
            return "not_enabled"
        if any(w in text for w in ("403", "401", "not authorized", "forbidden", "resource not accessible")):
            return "no_permission"
    return "error"


def _open_alerts(ref: str, cwd: Path, timeout: float | None) -> list[dict[str, Any]]:
    text = _gh(["api", f"{CODE_SCANNING_ALERTS}?ref={ref}&state=open&per_page=100", "--paginate"],
               cwd, timeout).lstrip()
    if not text:
        raise ValueError("empty response")
    decoder = json.JSONDecoder()
    alerts: list[dict[str, Any]] = []
    while text:
        page, pos = decoder.raw_decode(text)
        if not isinstance(page, list):
            raise ValueError("not a list")
        alerts.extend(alert for alert in page if isinstance(alert, dict))
        text = text[pos:].lstrip()
    return alerts


def _alert(raw: dict[str, Any]) -> dict[str, Any]:
    """One alert reduced to what swfactory shows, masked."""
    rule = raw.get("rule") or {}
    instance = raw.get("most_recent_instance") or {}
    where = instance.get("location") or {}
    text = (instance.get("message") or {}).get("text") or rule.get("description") or ""
    return {"number": raw.get("number"), "rule": redact_secrets(str(rule.get("id") or "")),
            "severity": str(rule.get("security_severity_level") or rule.get("severity") or "").lower(),
            "path": redact_secrets(str(where.get("path") or "")), "line": where.get("start_line"),
            "url": str(raw.get("html_url") or ""), "message": redact_secrets(str(text))[:200]}


def _place(alert: dict[str, Any]) -> tuple[Any, ...]:
    return (alert["rule"], alert["path"], alert["line"])


def _scanning_pending(head: str, cwd: Path, timeout: float | None) -> bool:
    """Whether `head` has a CodeQL/Analyze check run whose status is not `completed`."""
    found = json.loads(_gh(["api", f"repos/{{owner}}/{{repo}}/commits/{head}/check-runs?per_page=100"], cwd, timeout))
    runs = found.get("check_runs") if isinstance(found, dict) else None
    if not isinstance(runs, list):
        raise ValueError("not a check_runs list")
    return any(isinstance(r, dict) and r.get("status") != "completed"
               and (str(r.get("name") or "") == "CodeQL" or str(r.get("name") or "").startswith("Analyze"))
               for r in runs)


def _pr_alerts_ref(number: int, cwd: Path, timeout: float | None) -> str:
    """`refs/pull/<N>/head` when it has any code scanning analysis, else `refs/pull/<N>/merge`."""
    head_ref = f"refs/pull/{number}/head"
    found = json.loads(_gh(["api", f"{CODE_SCANNING_ANALYSES}?ref={head_ref}&per_page=1"], cwd, timeout))
    if not isinstance(found, list):
        raise ValueError("not a list")
    return head_ref if found else f"refs/pull/{number}/merge"


def code_scanning_alerts(number: int, base: str, cwd: Path, timeout: float | None = NETWORK_TIMEOUT,
                         head: str | None = None) -> dict[str, Any]:
    """The code scanning alerts a pull request adds: those open on `refs/pull/<number>/head` (when
    that ref has any analysis, else `refs/pull/<number>/merge`) and not open on `base` (the same
    alert number, or the same rule at the same place). When `head` is given, returns `pending` while
    `head` has an incomplete `CodeQL` or `Analyze*` check run. Never raises:
    `{"status": "ok", "new": [alerts, at most CODE_SCANNING_MAX], "count": n}`,
    `{"status": "pending"}`, or
    `{"status": "unavailable", "why": "no_permission" | "not_enabled" | "error"}`."""
    try:
        if head is not None and _scanning_pending(head, cwd, timeout):
            return {"status": "pending"}
        on_pr = _open_alerts(_pr_alerts_ref(number, cwd, timeout), cwd, timeout)
        try:
            on_base = _open_alerts(f"refs/heads/{quote(base, safe='/')}", cwd, timeout)
        except FactoryError as exc:
            if _scanning_failure(exc) != "not_enabled":
                raise
            on_base = []  # the base was never analysed: it has no alerts
    except FactoryError as exc:
        return {"status": "unavailable", "why": _scanning_failure(exc)}
    except ValueError:  # malformed JSON
        return {"status": "unavailable", "why": "error"}
    numbers = {a.get("number") for a in on_base}
    places = {_place(_alert(a)) for a in on_base}
    found = [(a.get("number"), _alert(a)) for a in on_pr]
    new = [alert for n, alert in found if n not in numbers and _place(alert) not in places]
    return {"status": "ok", "new": new[:CODE_SCANNING_MAX], "count": len(new)}


def code_scanning_enabled(cwd: Path, timeout: float | None = NETWORK_TIMEOUT) -> bool | None:
    """Whether the repository uses code scanning (default setup configured, or any analysis uploaded);
    None when it cannot be known (no permission, no gh)."""
    try:
        setup = json.loads(_gh(["api", "repos/{owner}/{repo}/code-scanning/default-setup"], cwd, timeout))
        if isinstance(setup, dict) and setup.get("state") == "configured":
            return True
        analyses = json.loads(_gh(["api", f"{CODE_SCANNING_ANALYSES}?per_page=1"], cwd, timeout))
    except FactoryError as exc:
        return False if _scanning_failure(exc) == "not_enabled" else None
    except ValueError:
        return None
    return bool(analyses) if isinstance(analyses, list) else None


def pr_head(number: int, cwd: Path, timeout: float | None = None) -> str:
    """The commit GitHub has as the head of the pull request."""
    found = json.loads(_gh(["pr", "view", str(number), "--json", "headRefOid"], cwd, timeout))
    return str(found["headRefOid"])


def pr_merge(number: int, cwd: Path, head: str) -> None:
    """Merge a pull request with a merge commit (its commits stay in the base branch's history),
    only if its head is still `head`: what was tested is what is merged."""
    _gh(["pr", "merge", str(number), "--merge", "--match-head-commit", head], cwd, NETWORK_TIMEOUT)


def pr_create(base: str, head: str, title: str, body: str, cwd: Path) -> dict[str, Any]:
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as file:
        file.write(body)
    try:
        output = _gh(["pr", "create", "--base", base, "--head", head, "--title", title, "--body-file", file.name],
                     cwd, NETWORK_TIMEOUT)
    finally:
        os.unlink(file.name)
    try:
        url = output.splitlines()[-1]
        return {"number": int(url.rstrip("/").rsplit("/", 1)[1]), "url": url}
    except (IndexError, ValueError) as exc:
        raise FactoryError("gh_failed", f"gh pr create answered no pull request URL: {output[:200]!r}",
                           EXIT_UNAVAILABLE) from exc


def gh_state(cwd: Path) -> dict[str, bool]:
    """Whether gh is installed and logged in, from one `gh auth status`."""
    try:
        _gh(["auth", "status"], cwd)
    except FactoryError as exc:
        return {"installed": exc.code != "gh_unavailable", "authenticated": False}
    return {"installed": True, "authenticated": True}


def gh_authenticated(cwd: Path, timeout: float | None = None) -> bool:
    """Whether `gh auth status` succeeds. With `timeout`, a gh that does not answer raises gh_timeout."""
    try:
        _gh(["auth", "status"], cwd, timeout)
    except FactoryError as exc:
        if exc.code == "gh_timeout":
            raise
        return False
    return True


MERGED_PR_SEARCH_LIMIT = 1000


def merged_prs_since(since_date: str, cwd: Path, timeout: float | None = NETWORK_TIMEOUT, *,
                     limit: int = MERGED_PR_SEARCH_LIMIT) -> list[dict[str, Any]]:
    """Merged pull requests in the checkout repository with `merged:>=YYYY-MM-DD`."""
    raw = _gh(
        ["pr", "list", "--state", "merged", "--search", f"merged:>={since_date}",
         "--limit", str(limit), "--json", "number,mergedAt"],
        cwd,
        timeout,
    )
    found = json.loads(raw or "[]")
    if not isinstance(found, list):
        raise ValueError("gh pr list returned non-list JSON")
    return found
