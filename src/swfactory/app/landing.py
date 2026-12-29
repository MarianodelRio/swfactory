"""Merging one pull request so that what is merged is what was tested.

A green CI proves the branch on top of the base it had when it ran. If the base moved since, two
green pull requests can break it together. `land` therefore takes the repository's turn
(`<state>/locks/landing.lock`), compares the branch with the remote base (`origin/<base>`, never
the local one, which may hold the person's own unpushed commits), merges the base into the branch
and pushes if it moved, waits for the CI of the pushed commit, and only then merges the pull request,
and only if its head is still that commit. If the base moves during the wait it goes round again,
within the time it was given.

It knows nothing about tasks' records: it takes the branch, the folder of its worktree and the
pull request number, and returns whether it merged or why not, with the next step in the text.
Whatever stops it leaves the pull request open and the branch intact; running it again resumes.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from swfactory.adapters import git, github
from swfactory.core.output import FactoryError
from swfactory.store import locks

CI_TIMEOUT = 30.0
CI_POLL_SECONDS = 30
TURN_POLL_SECONDS = 5
# Right after a push GitHub may not have registered the PR's checks yet: "no checks" this soon is
# treated as still pending, so a fresh push is never merged before its CI starts.
CI_GRACE_SECONDS = 90


@dataclass
class Result:
    merged: bool
    reason: str | None = None  # why it did not merge, ending with what to do next
    conflicts: list[str] = field(default_factory=list)
    ci: dict[str, Any] | None = None  # the last CI answer
    updated: str | None = None  # the commit made by merging the base into the branch, if it did
    commit: str | None = None  # the head that was merged (or the last one tested)
    code_scanning: dict[str, Any] | None = None  # `github.code_scanning_alerts` of the PR, when it was read
    code: str | None = None  # why it did not merge, as a fixed code (`ci_pending`, `turn_busy`, `base_moved`...)


@dataclass(frozen=True)
class _LandRequest:
    branch: str
    worktree: Path | None
    number: int
    base: str
    main: Path
    state_root: Path
    task_id: str | None
    deferred: str
    proven: str | None
    checks: Callable[[Path], dict[str, Any]] | None
    pushed: float | None
    deadline: float
    code_scanning: str = "off"
    gate: Callable[[str], str | None] | None = None
    on_update: Callable[[str], None] | None = None


def _fetch_tip(branch: str, upstream: str, number: int, main: Path, *, updated: str | None = None) -> str | Result:
    try:
        git.fetch(main)
    except FactoryError as exc:
        return Result(False, f"PR #{number} was not merged: origin could not be fetched ({exc.message}); "
                      "publish again", updated=updated, code="fetch_failed")
    tip = git.commit_of(f"refs/heads/{branch}", main)
    if tip is None or not git.ref_exists(upstream, main):
        return Result(False, f"PR #{number} was not merged: the branch {branch} or {upstream} is not here",
                      updated=updated, code="branch_missing")
    return tip


def land(*, branch: str, worktree: Path | None, number: int, minutes: int, base: str, main_checkout: Path,
         state_root: Path, task_id: str | None = None, deferred: str = "",
         proven: str | None = None, checks: Callable[[Path], dict[str, Any]] | None = None,
         code_scanning: str = "off", gate: Callable[[str], str | None] | None = None,
         pushed_ago: float | None = None, on_update: Callable[[str], None] | None = None) -> Result:
    """Merge pull request `number` of `branch` into `base`. `minutes` is the most it waits in total
    (the turn and the CI together; 0 waits for nothing). `worktree` is where the branch is checked
    out. `deferred` names what the task left to CI. A pull request without CI is merged as it is only
    at the commit `proven` (the one its checks already passed on); at any other, such as the base just
    merged in now or in an earlier try, `checks(folder)` runs the project checks in the worktree first
    (`{"passed": bool, "checks": {...}}`). The task's verify lock is held while the worktree changes.
    `code_scanning` is `[git] code_scanning`: `block` refuses to merge a PR that adds code scanning alerts
    (one that cannot be read does not stop it), `warn` reports them in the result, `off` asks nothing.
    `gate(tip)` is called with the final commit right before merging; if it returns a reason, the merge
    stops with it. `pushed_ago` is how many seconds ago the caller published the branch's last commit,
    or None when its CI has had all the time it needs to register its checks. `on_update(commit)` is told
    each commit made here by merging the base in."""
    started = time.monotonic()
    deadline = started + minutes * 60
    pushed = None if pushed_ago is None else started - pushed_ago
    upstream = f"origin/{base}"
    tip = _fetch_tip(branch, upstream, number, main_checkout)
    if isinstance(tip, Result):
        return tip
    if git.is_ancestor(upstream, tip, main_checkout):
        # Up to date with the base: wait for CI outside the turn so other merges are not blocked.
        ci, error = _wait_for_ci(number, tip, deadline, main_checkout, pushed)
        if blocker := _ci_blocker(number, ci, error, deferred):
            return Result(False, blocker, ci=ci, commit=tip, code=_ci_code(ci))
    who = task_id or branch
    again = f"swfactory task publish {task_id}" if task_id else "the publish command"
    req = _LandRequest(
        branch=branch, worktree=worktree, number=number, base=base, main=main_checkout,
        state_root=state_root, task_id=task_id, deferred=deferred, proven=proven,
        checks=checks, pushed=pushed, deadline=deadline, code_scanning=code_scanning,
        gate=gate, on_update=on_update,
    )
    while True:
        with locks.landing_turn(state_root, who) as (held, holder):
            if held:
                return _land(req)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            by = f"{holder.get('task', 'another task')} (since {holder.get('started_at', 'unknown')})"
            return Result(False, f"PR #{number} was not merged: {by} is being merged, and only one is merged at a "
                          f"time; run {again} again once it ends, or wait with --wait-ci <minutes>",
                          code="turn_busy")
        time.sleep(min(TURN_POLL_SECONDS, remaining))


def _land(req: _LandRequest) -> Result:
    upstream = f"origin/{req.base}"
    updated: str | None = None
    pushed = req.pushed
    proven = req.proven
    while True:
        tip = _fetch_tip(req.branch, upstream, req.number, req.main, updated=updated)
        if isinstance(tip, Result):
            return tip
        if not git.is_ancestor(upstream, tip, req.main):
            outcome = _update(req.branch, req.worktree, req.number, upstream, req.task_id,
                              req.state_root, req.on_update)
            if isinstance(outcome, Result):
                outcome.updated = updated
                outcome.code = outcome.code or "update_failed"
                return outcome
            tip, updated, pushed = outcome, outcome, time.monotonic()
        ci, error = _wait_for_ci(req.number, tip, req.deadline, req.main, pushed)
        blocker = _ci_blocker(req.number, ci, error, req.deferred)
        if blocker:
            return Result(False, blocker, ci=ci, updated=updated, commit=tip, code=_ci_code(ci))
        if ci is not None and ci["status"] == "none" and req.checks is not None and tip != proven:
            if stop := _check(req.number, tip, req.worktree, req.checks, req.task_id, req.state_root):
                return Result(False, stop, ci=ci, updated=updated, commit=tip, code="checks_failed")
            proven = tip
        try:
            git.fetch(req.main)
            moved = not git.is_ancestor(upstream, tip, req.main)
        except FactoryError as exc:
            return Result(False, f"PR #{req.number} was not merged: origin could not be fetched ({exc.message}); "
                          "publish again", ci=ci, updated=updated, commit=tip, code="fetch_failed")
        if moved:
            if time.monotonic() >= req.deadline:
                return Result(False, f"PR #{req.number} was not merged: {upstream} moved meanwhile, so what was tested "
                              "is no longer what would be merged; publish again (add --wait-ci <minutes> to wait "
                              "for the new CI)", ci=ci, updated=updated, commit=tip, code="base_moved")
            continue
        scan = (_wait_for_scanning(req.number, req.base, tip, req.deadline, req.main)
                if req.code_scanning == "block"
                else github.code_scanning_alerts(req.number, req.base, req.main, CI_TIMEOUT, head=tip)
                if req.code_scanning != "off"
                else None)
        if req.code_scanning == "block" and scan:
            if scan["status"] == "pending":
                return Result(False,
                              f"PR #{req.number} was not merged: code scanning has not analysed the head commit yet "
                              f"(pending); run swfactory task publish again (it reuses PR #{req.number}), or wait with "
                              "--wait-ci <minutes>",
                              ci=ci, updated=updated, commit=tip, code_scanning=scan, code="scanning_pending")
            if scan["status"] == "ok" and scan["count"]:
                return Result(False, scanning_blocker(req.number, scan), ci=ci, updated=updated, commit=tip,
                              code_scanning=scan, code="scanning_alerts")
        if req.gate is not None and (stop := req.gate(tip)):
            return Result(False, stop, ci=ci, updated=updated, commit=tip, code_scanning=scan, code="review_gate")
        try:
            github.pr_merge(req.number, req.main, tip)
        except FactoryError as exc:
            return Result(False, f"PR #{req.number} could not be merged ({exc.message}); it stays open for the person",
                          ci=ci, updated=updated, commit=tip, code_scanning=scan, code="merge_refused")
        return Result(True, ci=ci, updated=updated, commit=tip, code_scanning=scan)


def alert_places(scan: dict[str, Any], limit: int = 5) -> str:
    """The first alerts of a scan as `rule path:line URL`, separated by `; `, with how many more there are."""
    shown = [f"{a['rule']} {a['path']}:{a['line']} {a['url']}".strip() for a in scan["new"][:limit]]
    more = scan["count"] - len(shown)
    return "; ".join(shown) + (f"; and {more} more" if more > 0 else "")


def scanning_blocker(number: int, scan: dict[str, Any]) -> str:
    """Why `[git] code_scanning = "block"` stops the merge of PR `number`."""
    count = scan["count"]
    return (f"PR #{number} was not merged: it adds {count} new code scanning alert{'s' if count != 1 else ''} "
            f"({alert_places(scan)}); fix them or dismiss them on GitHub, then publish again, or merge the PR "
            "yourself")


def _verify_lock(state_root: Path, task_id: str | None) -> AbstractContextManager[None]:
    return locks.task_verify(state_root, task_id) if task_id else contextlib.nullcontext()


def _update(branch: str, worktree: Path | None, number: int, upstream: str, task_id: str | None,
            state_root: Path, on_update: Callable[[str], None] | None = None) -> str | Result:
    """Merge `upstream` into the branch in its worktree and push it: the new head, or why not."""
    stop = f"PR #{number} was not merged: {upstream} has commits the branch lacks, and "
    if worktree is None or not worktree.is_dir():
        return Result(False, stop + f"its worktree is missing, so they cannot be merged in: merge {upstream} "
                      f"into {branch} yourself and publish again")
    try:
        on = git.current_branch(worktree)
        if on != branch:
            return Result(False, stop + f"its worktree is on {on or 'no branch'}, not {branch}: check out {branch} "
                          "there and publish again")
        if git.ref_exists("MERGE_HEAD", worktree):
            return Result(False, stop + "its worktree is in the middle of a merge: finish it (or "
                          "`git merge --abort`) and publish again")
        changed, _untracked = git.uncommitted(worktree)
        if changed:
            return Result(False, stop + f"its worktree has uncommitted changes ({', '.join(changed[:5])}): commit "
                          "or discard them and publish again")
        with _verify_lock(state_root, task_id):
            conflicts = git.merge(upstream, worktree)
            if conflicts:
                git.merge_abort(worktree)  # the worktree is exactly as it was
                update = f"swfactory task update {task_id}" if task_id else f"git merge {upstream}"
                verify = f", run swfactory task verify {task_id}" if task_id else ""
                return Result(False, stop + f"merging them conflicts in {', '.join(conflicts)}: run {update}, "
                              f"resolve the conflicts{verify} and publish again", conflicts=conflicts, code="conflicts")
            merged = git.run(["rev-parse", "HEAD"], worktree)
            if on_update is not None:  # before the push: the commit exists even if that fails
                on_update(merged)
            git.push_branch(branch, worktree)
            return merged
    except FactoryError as exc:
        return Result(False, stop + f"{exc.message}; fix that and publish again")


def _check(number: int, tip: str, worktree: Path | None, checks: Callable[[Path], dict[str, Any]],
           task_id: str | None, state_root: Path) -> str | None:
    """Run the project checks on `tip`, for a PR that has no CI. Why they did not pass, or None."""
    stop = f"PR #{number} was not merged: it has no CI, and the project checks have not run on its last commit; "
    if worktree is None or not worktree.is_dir():
        return stop + "its worktree is missing, so they cannot run: check it and merge it yourself"
    try:
        if git.head(worktree) != tip or git.uncommitted(worktree)[0]:
            return stop + ("its worktree has uncommitted changes or is on another commit: leave it at the branch's "
                           "last commit and publish again")
        with _verify_lock(state_root, task_id):
            outcome = checks(worktree)
    except FactoryError as exc:
        if exc.code == "checks_missing":
            return None  # nothing to run
        return f"PR #{number} was not merged: it has no CI and the project checks could not run ({exc.message})"
    if outcome["passed"]:
        return None
    failed = [name for name, check in outcome["checks"].items() if check["status"] != "passed"]
    return (f"PR #{number} was not merged: it has no CI, and on its last commit the project checks do not pass "
            f"({', '.join(failed)}); fix it in the worktree, verify and publish again")


def _wait_for_scanning(number: int, base: str, head: str, deadline: float, cwd: Path) -> dict[str, Any]:
    """The code scanning alerts of PR `number` at `head`, polled while pending until `deadline`."""
    while True:
        scan = github.code_scanning_alerts(number, base, cwd, CI_TIMEOUT, head=head)
        remaining = deadline - time.monotonic()
        if scan["status"] != "pending" or remaining <= 0:
            return scan
        time.sleep(min(CI_POLL_SECONDS, remaining))


def _wait_for_ci(number: int, head: str, deadline: float, cwd: Path,
                 pushed: float | None) -> tuple[dict[str, Any] | None, str]:
    """The CI of commit `head` of the PR, polled while it is pending (or unreadable) until
    `deadline`. Returns the last answer, or None and why it could not be read. After a push GitHub
    may still show the previous commit's checks: they only count once the PR's head is `head`.
    `pushed` is when it was pushed (`time.monotonic()`): no checks within `CI_GRACE_SECONDS` of it
    counts as pending; None means long enough ago."""
    while True:
        ci, error = None, ""
        try:
            if github.pr_head(number, cwd, CI_TIMEOUT) != head:
                ci = {"status": "pending", "failed": [], "pending": ["(GitHub has not seen the pushed commit yet)"]}
            else:
                ci = github.pr_checks(number, cwd, CI_TIMEOUT)
        except FactoryError as exc:
            error = exc.message
        if ci and ci["status"] == "none" and pushed is not None and time.monotonic() - pushed < CI_GRACE_SECONDS:
            ci = {**ci, "status": "pending", "pending": ["(no checks registered yet)"]}
        remaining = deadline - time.monotonic()
        if (ci and ci["status"] != "pending") or remaining <= 0:
            return ci, error
        time.sleep(min(CI_POLL_SECONDS, remaining))


def wait_for_ci(number: int, head: str, minutes: int, cwd: Path) -> tuple[dict[str, Any] | None, str]:
    """The CI of commit `head` of the PR, waiting up to `minutes` while it is pending (or unreadable);
    `head` is taken as pushed just now. Returns the last answer, or None and why it could not be read.
    It takes no lock and changes nothing."""
    started = time.monotonic()
    return _wait_for_ci(number, head, started + minutes * 60, cwd, started)


def _ci_code(ci: dict[str, Any] | None) -> str:
    """The reason code of a CI answer that stops the merge."""
    if ci is None:
        return "ci_unreadable"
    return {"failed": "ci_failed", "pending": "ci_pending"}.get(ci["status"], "ci_missing")


def _ci_blocker(number: int, ci: dict[str, Any] | None, error: str, deferred: str = "") -> str | None:
    """Why the PR must not be merged given its CI, or None when it may. `deferred` names what the
    task left to CI: then a PR without checks is not merged, since nothing proved it."""
    again = f"run swfactory task publish again (it reuses PR #{number}), or wait with --wait-ci <minutes>"
    if ci is None:
        return f"PR #{number} was not merged: its CI could not be read ({error}); {again}"
    if ci["status"] == "failed":
        return (f"PR #{number} was not merged: CI failed ({', '.join(ci['failed'])}); fix the task, "
                "do not merge it by hand")
    if ci["status"] == "pending":
        return f"PR #{number} was not merged: CI is still running ({', '.join(ci['pending'])}); {again}"
    if ci["status"] == "none" and deferred:
        return (f"PR #{number} was not merged: it has no CI checks, but this task left {deferred} to CI; "
                "check the repository's CI, then publish again")
    return None
