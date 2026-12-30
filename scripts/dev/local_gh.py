#!/usr/bin/env python3
"""A local stand-in for `gh`, to try a full swfactory cycle without GitHub.

The repository's `origin` must be a local bare repository. Point swfactory at this script with
`SWFACTORY_GH` (a JSON list: a Python 3.11+ and this file) and set `SWFACTORY_LOCAL_GH_DIR` to a
folder for its state (pull requests, check results, commit statuses). See docs/maintaining.md.

What it answers, in the shapes `gh` uses:

- `--version`, `auth status`.
- `pr create`, `pr list --head`, `pr view`: state, mergedAt and headRefOid come from the bare remote.
- `pr checks`: runs the `[checks]` of the PR head's `.factory/config.toml` in a temporary clone,
  in the background like a CI (pending until done), once per head commit.
- `run view --job <id> --log-failed`: returns the failed check's log from `$SWFACTORY_LOCAL_GH_DIR/checks/`.
- `pr merge --merge|--squash [--match-head-commit <sha>]`: really merges into the base branch.
- `api .../statuses/<sha>`: recorded.
- `repo view`, branch rules and code scanning: not available, as `gh` says it.

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from urllib.request import url2pathname

STATE_VARIABLE = "SWFACTORY_LOCAL_GH_DIR"
CHECK_TIMEOUT = 600  # seconds for one check
IDENTITY = ["-c", "user.name=local gh", "-c", "user.email=local-gh@localhost", "-c", "commit.gpgsign=false"]


class Refused(Exception):
    """The call fails as `gh` would: the message on stderr, exit 1."""


def git(*args: str, cwd: Path | str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace")
    if done.returncode != 0:
        raise Refused(f"git {args[0]} failed: {done.stderr.strip() or done.stdout.strip()}")
    return done.stdout.strip()


def flag(argv: list[str], name: str) -> str | None:
    if name in argv and argv.index(name) + 1 < len(argv):
        return argv[argv.index(name) + 1]
    return None


def state_dir() -> Path:
    if not os.environ.get(STATE_VARIABLE):
        raise Refused(f"local gh: set {STATE_VARIABLE} to a folder for its state")
    state = Path(os.environ[STATE_VARIABLE]).resolve()
    (state / "checks").mkdir(parents=True, exist_ok=True)
    return state


@contextmanager
def pull_requests() -> Iterator[list[dict[str, Any]]]:
    """The recorded pull requests, locked (several processes call gh at once) and saved on exit."""
    state = state_dir()
    lock, file = state / "lock", state / "prs.json"
    deadline = time.monotonic() + 60
    while True:
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL))
            break
        except (FileExistsError, PermissionError):
            if time.monotonic() > deadline:
                raise Refused(f"local gh: {lock} is held; delete it if no gh call is running") from None
            time.sleep(0.05)
    try:
        prs = json.loads(file.read_text(encoding="utf-8")) if file.exists() else []
        yield prs
        file.with_suffix(".tmp").write_text(json.dumps(prs, indent=2), encoding="utf-8")
        os.replace(file.with_suffix(".tmp"), file)
    finally:
        lock.unlink()


def remote_of(cwd: str) -> str:
    url = git("remote", "get-url", "origin", cwd=cwd)
    path = Path(cwd, url)
    if not path.is_dir():
        raise Refused(f"local gh: origin must be a local bare repository, not {url}")
    return str(path.resolve())


def tip(remote: str, branch: str) -> str:
    found = git("ls-remote", remote, f"refs/heads/{branch}", cwd=remote)
    return found.split()[0] if found else ""


def is_ancestor(remote: str, commit: str, branch: str) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", commit, f"refs/heads/{branch}"], cwd=remote,
                          capture_output=True).returncode == 0


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def refresh(pr: dict[str, Any]) -> None:
    """Bring `state` and `head_sha` up to date with the remote: a PR merged by hand is MERGED."""
    if pr["state"] != "OPEN":
        return
    head = tip(pr["remote"], pr["head"])
    pr["head_sha"] = head or pr["head_sha"]
    if is_ancestor(pr["remote"], pr["head_sha"], pr["base"]):
        pr.update(state="MERGED", mergedAt=now())
    elif not head:
        pr["state"] = "CLOSED"


def find(prs: list[dict[str, Any]], number: str) -> dict[str, Any]:
    for pr in prs:
        if str(pr["number"]) == number:
            refresh(pr)
            return pr
    raise Refused(f"no pull requests found for {number}")


def create(argv: list[str], cwd: str) -> str:
    remote, head, base = remote_of(cwd), flag(argv, "--head") or "", flag(argv, "--base") or ""
    sha = tip(remote, head)
    if not sha or not tip(remote, base):
        raise Refused(f"local gh: {head!r} and {base!r} must both be branches of origin")
    if is_ancestor(remote, sha, base):
        raise Refused(f"pull request create failed: No commits between {base} and {head}")
    body_file = flag(argv, "--body-file")
    body = Path(cwd, body_file).read_text(encoding="utf-8") if body_file else flag(argv, "--body") or ""
    with pull_requests() as prs:
        for pr in prs:
            refresh(pr)
            if pr["state"] == "OPEN" and (pr["remote"], pr["head"]) == (remote, head):
                raise Refused(f"a pull request for branch {head!r} already exists: {pr['url']}")
        number = len(prs) + 1
        url = f"https://local.invalid/pull/{number}"
        prs.append({"number": number, "url": url, "remote": remote, "head": head, "base": base,
                    "head_sha": sha, "state": "OPEN", "mergedAt": None, "title": flag(argv, "--title"),
                    "body": body})
    start_checks(remote, sha)
    return url


def configured_checks(clone: Path) -> dict[str, Any]:
    config = clone / ".factory" / "config.toml"
    if not config.is_file():
        return {}
    return tomllib.loads(config.read_text(encoding="utf-8")).get("checks", {})


def run_checks(remote: str, sha: str) -> None:
    """Run the checks of commit `sha` in a temporary clone and write their results. A run that breaks
    (a config that does not parse, say) is a failed check, never pending for ever."""
    results = [{"name": "local checks", "bucket": "fail", "link": "", "workflow": "local"}]
    try:
        results = check_results(remote, sha)
    finally:
        result = state_dir() / "checks" / f"{sha}.json"
        result.with_suffix(".tmp").write_text(json.dumps(results), encoding="utf-8")
        os.replace(result.with_suffix(".tmp"), result)


def check_results(remote: str, sha: str) -> list[dict[str, str]]:
    results = []
    with tempfile.TemporaryDirectory(prefix="local-gh-", ignore_cleanup_errors=True) as folder:
        clone = Path(folder, "clone")
        git("clone", "-q", "--no-checkout", remote, str(clone), cwd=folder)
        git("checkout", "-q", "--detach", sha, cwd=clone)
        env = {key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"}
        for name, check in configured_checks(clone).items():
            check = {"command": check} if isinstance(check, str) else check
            log = state_dir() / "checks" / f"{sha}-{name}.log"
            with log.open("w", encoding="utf-8") as out:
                try:
                    done = subprocess.run(shlex.split(check["command"]), cwd=clone / check.get("cwd", ""), env=env,
                                          stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                          timeout=CHECK_TIMEOUT)
                    passed = done.returncode == 0
                except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                    out.write(f"{exc}\n")
                    passed = False
            results.append({"name": name, "bucket": "pass" if passed else "fail", "link": log.as_uri(),
                            "workflow": "local"})
    return results


def start_checks(remote: str, sha: str) -> None:
    """Start `run_checks` in its own process, once per commit: gh callers only wait seconds."""
    state = state_dir()
    if (state / "checks" / f"{sha}.json").exists():
        return
    try:
        os.close(os.open(state / "checks" / f"{sha}.running", os.O_CREAT | os.O_EXCL))
    except FileExistsError:
        return
    detached: dict[str, Any] = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
                                else {"start_new_session": True})
    with (state / "checks" / f"{sha}.running").open("w", encoding="utf-8") as out:
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--run-checks", remote, sha],
                         stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, **detached)


def _job_id(link: str) -> str:
    return str(int(hashlib.sha256(link.encode()).hexdigest()[:15], 16))


def pr_checks(number: str) -> tuple[int, str]:
    with pull_requests() as prs:
        pr = find(prs, number)
    result = state_dir() / "checks" / f"{pr['head_sha']}.json"
    if not result.exists():
        start_checks(pr["remote"], pr["head_sha"])
        return 8, json.dumps([{"name": "local checks", "bucket": "pending", "link": "", "workflow": "local"}])
    checks = json.loads(result.read_text(encoding="utf-8"))
    if not checks:
        raise Refused(f"no checks reported on the '{pr['head']}' branch")
    for check in checks:
        link = str(check.get("link", ""))
        if check.get("bucket") == "fail" and link.startswith("file:"):
            check["link"] = f"https://local.invalid/actions/runs/1/job/{_job_id(link)}"
    return int(any(check["bucket"] == "fail" for check in checks)), json.dumps(checks)


def run_view(argv: list[str]) -> tuple[int, str]:
    job = flag(argv, "--job")
    if not job or not job.isdigit() or "--log-failed" not in argv:
        raise Refused("local gh: invalid job request")
    checks_dir = (state_dir() / "checks").resolve()
    for path in checks_dir.glob("*.json"):
        for check in json.loads(path.read_text(encoding="utf-8")):
            link = str(check.get("link") or "")
            if check.get("bucket") == "fail" and link.startswith("file:") and _job_id(link) == job:
                log = Path(url2pathname(urlparse(link).path)).resolve()
                if log.parent == checks_dir and log.is_file():
                    return 0, log.read_text(encoding="utf-8", errors="replace")
    raise Refused(f"local gh: job {job} not found")


def merge(argv: list[str], number: str) -> None:
    with pull_requests() as prs:
        pr = find(prs, number)
        match = flag(argv, "--match-head-commit")
        if pr["state"] != "OPEN":
            raise Refused(f"Pull request #{number} is {pr['state'].lower()}, not open")
        if match and match != pr["head_sha"]:
            raise Refused("Head branch was modified. Review and try the merge again.")
        with tempfile.TemporaryDirectory(prefix="local-gh-", ignore_cleanup_errors=True) as folder:
            clone = Path(folder, "clone")
            git("clone", "-q", "--branch", pr["base"], pr["remote"], str(clone), cwd=folder)
            subject = f"{pr['title']} (#{number})"
            try:
                if "--squash" in argv:
                    git(*IDENTITY, "merge", "--squash", pr["head_sha"], cwd=clone)
                    git(*IDENTITY, "commit", "-q", "-m", subject, cwd=clone)
                else:
                    git(*IDENTITY, "merge", "--no-ff", "-m", subject, pr["head_sha"], cwd=clone)
            except Refused as exc:
                raise Refused(f"Pull request is not mergeable: {exc}") from exc
            git("push", "-q", "origin", pr["base"], cwd=clone)
        pr.update(state="MERGED", mergedAt=now())


def answer(argv: list[str], cwd: str) -> tuple[int, str]:
    """One `gh` call as (exit code, stdout); a failure raises Refused."""
    if argv[:1] == ["--version"]:
        return 0, "gh version 2.0.0 (local stand-in)"
    if argv[:2] == ["auth", "status"]:
        return 0, "Logged in to local.invalid (local stand-in)"
    if argv[:2] == ["pr", "create"]:
        return 0, create(argv, cwd)
    if argv[:2] == ["pr", "list"]:
        remote, head = remote_of(cwd), flag(argv, "--head")
        with pull_requests() as prs:
            for pr in prs:
                refresh(pr)
            return 0, json.dumps([{"number": p["number"], "url": p["url"]} for p in prs
                                  if (p["remote"], p["head"], p["state"]) == (remote, head, "OPEN")])
    if argv[:2] == ["pr", "view"]:
        with pull_requests() as prs:
            pr = find(prs, argv[2])
            fields = (flag(argv, "--json") or "").split(",")
            values = {"state": pr["state"], "mergedAt": pr["mergedAt"], "headRefOid": pr["head_sha"]}
            return 0, json.dumps({key: values[key] for key in fields if key in values})
    if argv[:2] == ["pr", "checks"]:
        return pr_checks(argv[2])
    if argv[:2] == ["pr", "merge"]:
        merge(argv, argv[2])
        return 0, ""
    if argv[:2] == ["repo", "view"]:
        raise Refused("none of the git remotes configured for this repository point to a known GitHub host")
    if argv[:1] == ["api"] and "/statuses/" in argv[1]:
        with (state_dir() / "statuses.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps({"path": argv[1], "fields": argv[2:]}) + "\n")
        return 0, "{}"
    if argv[:1] == ["api"] and "/rules/branches/" in argv[1]:
        raise Refused("gh: Forbidden (HTTP 403)")
    if argv[:1] == ["api"] and ("/code-scanning/" in argv[1] or "/check-runs" in argv[1]):
        raise Refused("gh: no analysis found (HTTP 404)")
    if argv[:2] == ["run", "view"]:
        return run_view(argv)
    raise Refused(f"local gh: unsupported command {argv}")


def main(argv: list[str]) -> int:
    try:
        if argv[:1] == ["--run-checks"]:
            run_checks(argv[1], argv[2])
            return 0
        code, out = answer(argv, os.getcwd())
    except Refused as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    if out:
        sys.stdout.write(out + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
