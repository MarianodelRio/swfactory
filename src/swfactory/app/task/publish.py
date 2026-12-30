"""Task publishing: pushing the task branch, opening/merging its PR, and waiting on CI.

Raises FactoryError with these codes:
- usage_error (EXIT_USAGE): `--wait-ci` given a negative number of minutes.
- publish_running (EXIT_PRECONDITION): `task publish` while another publish for the same task holds the lock.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

from swfactory.adapters import git, github, hosts
from swfactory.app import sync, task_context
from swfactory.app.review import reviews
from swfactory.app.review import status as review_status
from swfactory.app.task import cards as task_cards
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import evidence as task_evidence
from swfactory.app.task import execution as task_execution
from swfactory.app.task import landing, pr_body
from swfactory.app.task import merges as task_merges
from swfactory.app.task import remote_checks as task_remote_checks
from swfactory.app.task import verify as task_verify
from swfactory.app.task_context import Context
from swfactory.core import clock
from swfactory.core.languages import Said, say
from swfactory.core.output import EXIT_PRECONDITION, EXIT_USAGE, FactoryError, redact_secrets
from swfactory.domain import review_policy, task_states
from swfactory.domain.records import PullRequest
from swfactory.store import locks
from swfactory.store import pilot as store_pilot
from swfactory.store.state import State, now

# A merge that stops for one of these has not failed: it is waited for, or `why` already has its own code.
_NOT_FAILED = frozenset({"turn_busy", "base_moved", "fetch_failed", "incoming_review", "ci_pending", "ci_failed",
                         "scanning_pending", "scanning_alerts", "task_changed"})


def publish(task_id: str, ctx: Context, wait_ci: int = 0, merge: bool = False) -> tuple[dict[str, Any], list[str]]:
    """Push the task branch (only it, never forced) and open its PR against the base branch, or
    reuse the open one. With `merge` (the engine: Autopilot, or a merge the person asked for) the PR is
    merged right away, unless its CI failed or is still running after `wait_ci` minutes. Without
    `merge`, `wait_ci` waits for the CI of the pushed commit and reports it, never merging. Without a
    usable `gh` the PR (and the merge) is left to the person."""
    if wait_ci < 0:
        raise FactoryError("usage_error", "--wait-ci takes minutes, 0 or more", EXIT_USAGE)
    with locks.publishing(ctx.store.root, task_id) as free:
        if not free:
            raise FactoryError("publish_running", f"{task_id} is already being published", EXIT_PRECONDITION,
                               next=f"once it ends, read the result: swfactory task show {task_id}")
        data, warnings = _publish(task_id, ctx, wait_ci, merge)
    if wait_ci and not merge and data["pull_request"] and not data["merged"]:
        warnings += _wait_pr_ci(task_id, data, ctx, wait_ci)  # the lock is released: nothing is held while waiting
    return data, warnings


def _wait_pr_ci(task_id: str, data: dict[str, Any], ctx: Context, minutes: int) -> list[str]:
    """`--wait-ci`: wait for the CI of the pushed commit and put it in `data["ci"]` with what to do next.
    Never merges, never updates the branch; a PR merged meanwhile is recorded as merged."""
    number, branch = data["pull_request"]["number"], data["branch"]
    head = git.commit_of(f"refs/heads/{branch}", ctx.main_checkout)
    if head is None:
        return []
    ci, error = landing.wait_for_ci(number, head, minutes, ctx.main_checkout)
    warnings: list[str] = []
    try:
        pr = github.pr_state(number, ctx.main_checkout)
    except FactoryError:
        pr = {}
    if pr.get("state") == "MERGED":  # the person merged it while swfactory waited
        warnings += sync.refresh(ctx.main_checkout, ctx.store.root, ctx.base_or_raise())
        warnings += task_merges.apply_merge(task_id, "to_merge", True, pr.get("mergedAt") or now(), False, ctx)
        data.update(merged=True, state="done", ci=ci)
        return warnings
    data["ci"] = ci
    again = f"swfactory task publish {task_id} --wait-ci <minutes>"
    if ci is None:
        warning = f"PR #{number} is published, but its CI could not be read ({error})"
        data["next_step"] = f"{warning}; publish again with `{again}`, or check the CI yourself"
    elif ci["status"] == "failed":
        warning = f"PR #{number} is published, but its CI failed ({', '.join(ci['failed'])})"
        data["next_step"] = _ci_failed_next_step(task_id, warning, ctx, data)
    elif ci["status"] == "pending":
        warning = f"PR #{number} is published, but its CI is still running ({', '.join(ci['pending'])})"
        data["next_step"] = f"{warning}; publish again with `{again}`, or tell the person"
    else:
        data["next_step"] = f"CI {ci['status']}: {who_merges(task_id, number, ctx)}"
        return warnings
    return [*warnings, warning]


def who_merges(task_id: str, number: int, ctx: Context) -> str:
    """What an agent tells the person about PR `number`: the mode decides who merges it."""
    if store_pilot.read(ctx.store.root)["mode"] == "autopilot":
        return f"Autopilot merges PR #{number} once CI and the review pass: do not merge it yourself"
    return f"PR #{number} waits for the person: when they ask to merge it, run swfactory task merge {task_id}"


def _ci_failed_next_step(task_id: str, warning: str, ctx: Context, data: dict[str, Any] | None = None) -> str:
    """Next step when CI failed on publish: `--ci` once when enabled and unused, else ask the person."""
    record = ctx.store.read_task(task_id)
    cfg = task_context.task_config(ctx)
    if ci_fix := (record.get("ci_fix") if record else None):
        if data is not None:
            data["ci_fix"] = ci_fix
        return (f"{warning}; automatic CI fix already used: ask the person or run "
                f"swfactory task rework {task_id} --feedback \"<what to fix>\"")
    if cfg["git"]["ci_fix"] == "off":
        return (f"{warning}; automatic CI fix is off: ask the person or run "
                f"swfactory task rework {task_id} --feedback \"<what to fix>\"")
    return f"{warning}; run one automatic CI fix: swfactory task rework {task_id} --ci --json"


_SCANNING_WHY = {"no_permission": "no permission", "not_enabled": "it is not enabled for the repository"}


def _open_pr(
    task_id: str,
    task: dict[str, Any],
    record: State,
    branch: str,
    base: str,
    cfg: dict[str, Any],
    ctx: Context,
) -> tuple[PullRequest | None, list[str]]:
    try:
        github.gh_version(ctx.main_checkout)
        lang = cfg["language"]["artifacts"]
        judge = task_context.freshness_judge(record, cfg, ctx)
        left_checks, left_acceptance = task_evidence.deferred_to_ci(record, judge)
        ci_deferred = ((task_evidence.named_deferred(left_checks, left_acceptance),
                        task_evidence.deferred_quick_passed(record))
                       if left_checks else None)
        body = pr_body.build(task, record, lang, deferred=ci_deferred)
        pr = github.pr_for_branch(branch, ctx.main_checkout) or github.pr_create(
            base, branch, f"{task_id}: {task['title']}", redact_secrets(body),
            ctx.main_checkout,
        )
        return cast(PullRequest, pr), []
    except FactoryError as exc:
        if exc.code not in ("gh_unavailable", "gh_failed", "gh_timeout"):
            raise
        return None, [f"{exc.message}: the branch {branch} is pushed; open the PR against {base} yourself"]


@dataclass(frozen=True)
class _LandOutcome:
    merged: bool
    ci: dict[str, Any] | None
    blocker: str | None
    reason: str | None
    conflicts: list[str]
    scan: dict[str, Any] | None
    updated_head: str | None
    warnings: list[str]


def _land_pr(
    task_id: str,
    task: dict[str, Any],
    record: State,
    branch: str,
    base: str,
    pull_request: PullRequest,
    wait_ci: int,
    attempts: int,
    finished_at: str | None,
    cfg: dict[str, Any],
    scan_mode: str,
    gate_out: dict[str, Any],
    ctx: Context,
) -> _LandOutcome:
    warnings: list[str] = []
    left_checks, left_acceptance = task_evidence.deferred_to_ci(
        record, task_context.freshness_judge(record, cfg, ctx))
    deferred = (task_evidence.named_deferred(left_checks, left_acceptance)
                if left_checks or left_acceptance else "")
    landed = landing.land(
        branch=branch, worktree=task_context.workspace_path(record), number=pull_request["number"],
        minutes=wait_ci, base=base, main_checkout=ctx.main_checkout, state_root=ctx.store.root,
        task_id=task_id, deferred=deferred, proven=finished_at,
        checks=lambda folder: task_execution.run_checks(folder, ctx)[0], code_scanning=scan_mode,
        gate=_merge_gate(
            lambda: _changed(task_id, attempts, pull_request["number"], ctx),
            lambda: _uncovered(task_id, finished_at, branch, base, pull_request["number"], ctx),
            _incoming_gate(task_id, task, pull_request["number"], base, cfg, ctx, warnings, gate_out),
            gate_out),
        on_update=lambda commit: _record_base_merge(task_id, commit, ctx),
        pushed_ago=_published_ago(record))
    blocker = landed.reason
    reason = gate_out.get("uncovered") or landed.code
    if reason == "review_gate" and gate_out.get("review_of_incoming", {}).get("started"):
        reason = "incoming_review"
    if landed.updated:
        warnings.append(f"the base was merged into {branch} ({landed.updated[:9]}): the checks and reviews "
                        "recorded so far ran on the previous commit")
    if not landed.merged and landed.ci and landed.ci.get("status") == "failed" and blocker:
        blocker = _ci_failed_next_step(task_id, blocker, ctx)
    if blocker:
        warnings.append(blocker)
    return _LandOutcome(
        merged=landed.merged, ci=landed.ci, blocker=blocker, reason=reason,
        conflicts=landed.conflicts, scan=landed.code_scanning,
        updated_head=landed.updated, warnings=warnings,
    )


def _publish(task_id: str, ctx: Context, wait_ci: int, merge: bool = False) -> tuple[dict[str, Any], list[str]]:
    task, record = task_catalog.started_task(task_id, ctx)
    if record["state"] == "done" and (pr := record.get("pull_request")) and not pr.get("closed"):
        done_ws = record.get("workspace")
        return {
            "task": task_id,
            "branch": done_ws.get("branch") if done_ws else None,
            "pull_request": pr,
            "merged": True,
            "already_merged": True,
            "state": "done",
            "ci": None,
        }, [f"PR #{pr['number']} was already merged"]
    if record["state"] != "to_merge":
        task_states.reject(record, "publish",
                           f"it is {record['state']}; only a finished task waiting to be merged is published")
    attempts = len(record["attempts"])
    base = ctx.base_or_raise()
    ws = record["workspace"]
    assert ws is not None
    branch = ws["branch"]
    git.push_branch(branch, ctx.main_checkout)

    cfg = task_context.task_config(ctx)
    pull_request, warnings = _open_pr(task_id, task, record, branch, base, cfg, ctx)

    merged, merged_at = False, None
    ci: dict[str, Any] | None = None
    blocker: str | None = None
    reason: str | None = None  # why it did not merge, as a fixed code
    conflicts: list[str] = []
    scan: dict[str, Any] | None = None  # the PR's new code scanning alerts, when they were read
    scan_mode = str(cfg["git"]["code_scanning"])
    gate_out: dict[str, Any] = {}

    head = git.commit_of(f"refs/heads/{branch}", ctx.main_checkout)

    def apply(state: State) -> State:
        task_states.require(state, ("to_merge",), "publish")  # it may have been merged meanwhile
        state["pull_request"] = pull_request if pull_request else state.get("pull_request")
        state["published_at"] = state.get("published_at") or now()  # the first time: merge order
        state.pop("merge_failed", None)  # this attempt decides again
        if pull_request and head:  # when this commit and this PR were first published: its CI starts then
            seen = state.get("ci_since")
            if not seen or seen.get("head") != head or seen.get("pr") != pull_request["number"]:
                state["ci_since"] = {"head": head, "pr": pull_request["number"], "at": now()}
        return state

    record = ctx.store.update_task(task_id, apply, "publish")
    warnings += task_cards.card(task, record, ctx)
    if pull_request:
        warnings += hosts.link_pull_request(task_context.workspace_path(record), pull_request["number"])
        commits = record.get("commits") or []
        finished_at = commits[-1] if commits else None
        if finished_at and finished_at == head and record.get("evidence_commit") != finished_at:
            mark_warnings = mark_proven(finished_at, _proven_words(record), ctx)
            warnings += mark_warnings
            if not mark_warnings:
                ctx.store.update_task(task_id, lambda s: {**s, "evidence_commit": finished_at}, "evidence_status")
        uncovered = (_uncovered(task_id, finished_at, branch, base, pull_request["number"], ctx)
                     if merge else None)
        if uncovered and uncovered[0] == "verify_needed":
            uncovered = _verify_head(task_id, str(finished_at), branch, base, pull_request["number"], ctx,
                                     warnings)
            record = ctx.store.read_task(task_id) or record
        if uncovered:
            reason, blocker = uncovered
            warnings.append(blocker)
        elif merge:
            outcome = _land_pr(
                task_id, task, record, branch, base, pull_request, wait_ci, attempts,
                finished_at, cfg, scan_mode, gate_out, ctx,
            )
            merged, ci, blocker = outcome.merged, outcome.ci, outcome.blocker
            reason, conflicts, scan = outcome.reason, outcome.conflicts, outcome.scan
            warnings += outcome.warnings
            if outcome.updated_head:
                head = outcome.updated_head
        if scan is None and scan_mode != "off" and not merged:
            scan = github.code_scanning_alerts(pull_request["number"], base, ctx.main_checkout,
                                            task_remote_checks.CI_TIMEOUT_SHOW, head=head)
        if merged:
            try:
                merged_at = github.pr_state(pull_request["number"], ctx.main_checkout).get("mergedAt")
            except FactoryError:
                merged_at = None
    elif merge:
        reason = "no_pull_request"
        warnings.append(f"PR could not be opened without gh, so {branch} cannot be merged into {base} automatically")
    if reason and not merged and reason not in _NOT_FAILED:
        _record_merge_failed(task_id, reason, conflicts, ctx)
    if merged:
        warnings += sync.refresh(ctx.main_checkout, ctx.store.root, base)
        warnings += task_merges.apply_merge(task_id, "to_merge", True, merged_at or now(), False, ctx)
    data: dict[str, Any] = {"task": task_id, "branch": branch, "pull_request": pull_request,
                            "merged": merged, "state": "done" if merged else "to_merge", "ci": ci}
    if ci_fix := record.get("ci_fix"):
        data["ci_fix"] = ci_fix
    if scan is not None and pull_request:
        shown = task_remote_checks.code_scanning_view(scan_mode, scan, pull_request)
        data["code_scanning"] = shown
        if shown["count"] and not (shown["blocked"] and reason == "scanning_alerts"):
            warnings.append(task_remote_checks.scanning_line(shown, pull_request["number"]))
        elif shown["status"] == "pending" and reason not in ("scanning_pending", "scanning_alerts"):
            warnings.append(f"code scanning has not analysed PR #{pull_request['number']}'s head commit yet (pending)")
        elif shown["status"] == "unavailable" and scan_mode == "block":
            warnings.append(f"code scanning could not be read ({_SCANNING_WHY.get(shown['why'], 'error')}): "
                            "the merge was not stopped by it")
    if blocker:
        data["next_step"] = blocker
    if reason and not merged:
        data["reason"] = reason
    if "review_of_incoming" in gate_out:
        data["review_of_incoming"] = gate_out["review_of_incoming"]
    if conflicts:
        data["conflicts"] = conflicts
    return data, warnings


def _merge_failed_words(reason: str, conflicts: list[str]) -> Said:
    if conflicts:
        files = ", ".join(conflicts[:5]) + (f" (+{len(conflicts) - 5})" if len(conflicts) > 5 else "")
        return say("The merge failed: conflicts in {files}.", files=files)
    words = {
        "merge_refused": say("GitHub refused the merge."),
        "commits_added": say("Commits were added after the task was finished."),
        "verify_needed": say("The base was merged by hand and nothing verified the result."),
        "verify_failed": say("The verify of the result did not pass."),
        "checks_failed": say("The checks failed on the updated branch."),
        "no_pull_request": say("The pull request could not be opened."),
    }
    return words.get(reason) or say("The merge failed: {reason}.", reason=reason.replace("_", " "))


def _record_merge_failed(task_id: str, reason: str, conflicts: list[str], ctx: Context) -> None:
    """Keep why the merge of the finished work failed: the card shows it until the work or the PR changes."""
    def apply(state: State) -> State:
        commits = state.get("commits") or []
        state["merge_failed"] = {**_merge_failed_words(reason, conflicts), "at": now(),
                                 "commit": commits[-1] if commits else None}
        return state

    ctx.store.update_task(task_id, apply, "merge_failed")


def _published_ago(record: State) -> float | None:
    """Seconds since the commit of the PR was first published, or None when that is not known."""
    ci_since = record.get("ci_since")
    at = clock.parse_time(ci_since["at"] if ci_since else None)
    return None if at is None else max(0.0, time.time() - at.timestamp())


def _start_incoming_review(
    task_id: str,
    base: str,
    incoming: list[str],
    reasons: list[str],
    ctx: Context,
    warnings: list[str],
    out: dict[str, Any],
) -> str:
    run_id: str | None = None
    started = False
    try:
        started_data, start_warnings = reviews.start(task_id, None, ctx)
        warnings.extend(start_warnings)
        run_id = str(started_data["review_id"])
        started = bool(started_data.get("launched")) or bool(started_data.get("reused"))
    except FactoryError as exc:
        warnings.append(exc.message)
    out["review_of_incoming"] = {
        "incoming": incoming,
        "reasons": reasons,
        "run": run_id,
        "started": started,
    }
    files = ", ".join(incoming[:5]) + (f" and {len(incoming) - 5} more" if len(incoming) > 5 else "")
    if started:
        return (f"code in files this task changed came in from {base} since its review ({files}): "
                "a review of only that has started; publish again when it passes")
    return (f"code in files this task changed came in from {base} since its review ({files}): "
            f"start a review of only that with swfactory task review {task_id}, then publish again")


def _incoming_gate(task_id: str, task: dict[str, Any], pr_number: int, base: str,
                   cfg: dict[str, Any], ctx: Context, warnings: list[str],
                   out: dict[str, Any]) -> Callable[[str], str | None] | None:
    latest = ctx.store.read_task(task_id)
    if latest is None or (not review_status.review_runs_of(latest)
                          and not review_status.needs_review(task, cfg, ctx)):
        return None

    def gate(_tip: str) -> str | None:
        current = ctx.store.read_task(task_id) or latest
        statuses = review_status.gates(task, current, cfg, ctx)
        if not statuses or statuses.get(review_policy.REVIEW) == "passed":
            return None
        status = statuses[review_policy.REVIEW]
        runs = review_status.review_runs_of(current)
        last_run = runs[-1] if runs else None
        if status == "stale" and last_run is not None:
            judge = task_context.freshness_judge(current, cfg, ctx)
            decision = judge(last_run["commit"]) if judge else None
            if decision is not None and decision.review == "repeat_incoming":
                return _start_incoming_review(
                    task_id, base, list(decision.incoming), list(decision.reasons), ctx, warnings, out,
                )
        # Only a review of what came in stops the merge here; any other review state was settled by
        # finish and merges as before.
        delta = last_run.get("delta") if last_run is not None else None
        if last_run is None or not delta or not delta.get("incoming"):
            return None
        if status in task_states.UNFINISHED_RUNS:
            incoming = list(delta.get("incoming") or [])
            judge = task_context.freshness_judge(current, cfg, ctx)
            from_commit = delta.get("from_commit")
            decision = judge(from_commit) if judge and from_commit else None
            out["review_of_incoming"] = {
                "incoming": incoming,
                "reasons": decision.reasons if decision else [],
                "run": last_run["id"],
                "started": True,
            }
            return (f"a review of what came in from {base} is still running ({last_run['id']}): "
                    f"wait for it with swfactory task wait {task_id} --review {last_run['id']}, then publish again")
        if status == "failed":
            return (f"PR #{pr_number} was not merged: the review of what came in from {base} found problems; "
                    f"run swfactory task rework {task_id} --feedback \"<what to fix>\", "
                    "or merge the PR yourself")
        return None

    return gate


def _added_after(finished_at: str | None, branch: str, base: str, ctx: Context) -> int:
    """Commits of the branch made after the task was finished, other than merges (`_hand_merged` looks at
    those)."""
    if not finished_at:
        return 0
    return len(_since_finish(finished_at, branch, base, "--no-merges", ctx))


def _since_finish(finished_at: str, branch: str, base: str, which: str, ctx: Context) -> list[str]:
    """The `which` (`--merges`, `--no-merges`) commits of the branch made after `finished_at`, the base's
    own ones aside."""
    cwd, upstream = ctx.main_checkout, f"origin/{base}"
    skip = [f"^{upstream}"] if git.ref_exists(upstream, cwd) else []
    return git.run(["rev-list", which, f"refs/heads/{branch}", f"^{finished_at}", *skip], cwd).split()


def _uncovered(task_id: str, finished_at: str | None, branch: str, base: str,
               number: int, ctx: Context) -> tuple[str, str] | None:
    """Why the branch holds something nothing has verified, as a code and the next step, or None."""
    stop = f"PR #{number} was not merged: "
    if added := _added_after(finished_at, branch, base, ctx):
        return "commits_added", (
            f"{stop}{added} commit(s) were added after the task was finished, so its checks and review do not "
            f"cover them; run swfactory task rework {task_id} --feedback \"<what changed>\", or merge the PR "
            "yourself")
    if finished_at and _hand_merged(task_id, finished_at, branch, base, ctx):
        return "verify_needed", (
            f"{stop}{base} was merged into {branch} after the task was finished and no passed verify covers the "
            f"result; run swfactory task verify {task_id}, then publish again")
    return None


def _hand_merged(task_id: str, finished_at: str, branch: str, base: str,
                 ctx: Context) -> bool:
    """Whether a merge made after the finish, not by publish itself (its CI proves those), is not covered
    by the last passed verify. `[verify] after_update` and docs-only rules apply as for any base update."""
    record = ctx.store.read_task(task_id)
    assert record is not None
    ours = record.get("base_merges") or []
    merges = [c for c in _since_finish(finished_at, branch, base, "--merges", ctx) if c not in ours]
    if not merges:
        return False
    if not task_evidence.last_verify_passed(record):
        return True
    checks = record["checks"]
    assert checks is not None
    if all(git.is_ancestor(c, checks["commit"], ctx.main_checkout) for c in merges):
        return False
    judge = task_context.freshness_judge(record, task_context.task_config(ctx), ctx)
    return judge is None or task_evidence.stale_checks_reason(record, judge) is not None


def _verify_head(task_id: str, finished_at: str, branch: str, base: str, number: int,
                 ctx: Context, warnings: list[str]) -> tuple[str, str] | None:
    """Run the task's verify on the head about to be merged, which nothing covers: None once it passes."""
    stop = f"PR #{number} was not merged: {base} was merged into {branch} after the task was finished, and "
    record = ctx.store.read_task(task_id)
    assert record is not None
    cwd = task_context.workspace_path(record)
    if (not cwd.is_dir() or git.head(cwd) != git.commit_of(f"refs/heads/{branch}", ctx.main_checkout)
            or git.uncommitted(cwd)[0]):
        return "verify_needed", (
            f"{stop}it cannot be verified: its worktree is missing, on another commit or has uncommitted changes; "
            f"leave it at the last commit of {branch} and publish again")
    data, more = task_verify.verify(task_id, ctx)
    warnings.extend(more)
    if data["status"] == "pass" and not _hand_merged(task_id, finished_at, branch, base, ctx):
        return None
    failed = ", ".join(item["id"] for item in data["failed"]) or "the worktree changed while it ran"
    return "verify_failed", (
        f"{stop}the verify of the result did not pass ({failed}); run swfactory task rework {task_id} "
        "--feedback \"<what to fix>\"")


def _record_base_merge(task_id: str, commit: str, ctx: Context) -> None:
    def apply(state: State) -> State:
        state["base_merges"] = [*(state.get("base_merges") or []), commit]
        return state

    ctx.store.update_task(task_id, apply, "base_merge")


def _changed(task_id: str, attempts: int, number: int, ctx: Context) -> tuple[str, str] | None:
    """Why the task is no longer the one this publish began with, as a code and the next step, or None."""
    record = ctx.store.read_task(task_id)
    assert record is not None
    if record["state"] == "to_merge" and len(record["attempts"]) == attempts:
        return None
    return "task_changed", (
        f"PR #{number} was not merged: {task_id} changed while it was being published (now {record['state']}, "
        f"attempt {len(record['attempts'])}); check it with swfactory task show {task_id}")


def _merge_gate(changed: Callable[[], tuple[str, str] | None], uncovered: Callable[[], tuple[str, str] | None],
                then: Callable[[str], str | None] | None, out: dict[str, Any]) -> Callable[[str], str | None]:
    """The last look before merging: the task or the branch may have changed while publish waited."""
    def gate(tip: str) -> str | None:
        if found := changed() or uncovered():
            out["uncovered"], why = found
            return why
        return then(tip) if then else None

    return gate


def mark_proven(commit: str, words: str, ctx: Context) -> list[str]:
    """Set swfactory's status on a pushed commit. It never stops what was being done: a warning at most."""
    try:
        github.set_evidence_status(commit, words, ctx.main_checkout)
    except FactoryError as exc:
        return [f"the pull request does not show swfactory's status ({exc.message})"]
    return []


def _proven_words(record: State) -> str:
    """What the finished task proved, in one line: "5/5 criteria, checks passed, reviewed"."""
    found = [(entry or {}).get("status") for entry in record["acceptance"].values()]
    left = found.count("deferred")
    checks = record.get("checks")
    return ", ".join([f"{found.count('verified')}/{len(found)} criteria" + (f" ({left} left to CI)" if left else ""),
                      f"checks {checks.get('status', 'not run') if checks else 'not run'}",
                      *(["reviewed"] if record["reviews"] else [])])
