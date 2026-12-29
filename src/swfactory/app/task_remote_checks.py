"""Remote checks for tasks: GitHub PR CI, code scanning alerts, and environment deploy checks.

Raises FactoryError with these codes:
- not_merged (EXIT_PRECONDITION): `task check-deploy` for a task that is not `done` (merged).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, cast

from swfactory.adapters import git, github, runner
from swfactory.app import landing, task_catalog, task_context
from swfactory.app.task_context import Context
from swfactory.core import system
from swfactory.core.output import EXIT_PRECONDITION, FactoryError, mask_secrets, report_error
from swfactory.domain.records import DeployEntry, DeployStatus
from swfactory.store import config
from swfactory.store.state import State, now

CI_TIMEOUT_SHOW = 10.0

DEPLOY_STATUSES = ("succeeded", "pending", "failed", "rolled_back")
DEPLOY_SETTLED = ("succeeded", "failed", "rolled_back")
DEPLOY_CHECK_SECONDS = 60


def pr_call(record: State, call: Callable[[int], dict[str, Any]]) -> dict[str, Any] | None:
    """What GitHub says of the task's pull request; None without one or without a usable `gh`."""
    pull_request = record.get("pull_request")
    if not pull_request:
        return None
    try:
        return call(int(pull_request["number"]))
    except FactoryError as exc:
        report_error("pr_call", exc.message, n=pull_request["number"])
        return None


def ci_status(record: State, ctx: Context) -> dict[str, Any] | None:
    """The CI of a published task's PR, read live; None without a PR or without `gh`. A `gh` that cannot
    answer reads as `status` `unreadable` with its `error`."""
    pull_request = record.get("pull_request")
    if not pull_request:
        return None
    try:
        return github.pr_checks(int(pull_request["number"]), ctx.main_checkout, CI_TIMEOUT_SHOW)
    except FactoryError as exc:
        if exc.code == "gh_unavailable":  # no `gh` at all: the factory works without CI
            return None
        report_error("ci", exc.message, n=pull_request["number"])
        return {"status": "unreadable", "error": mask_secrets(exc.message), "failed": [], "pending": []}


def code_scanning_view(mode: str, scan: dict[str, Any], pull_request: Mapping[str, Any]) -> dict[str, Any]:
    """What `[git] code_scanning = mode` makes of a scan (`github.code_scanning_alerts`) of a PR: `status` is
    `alerts` (new ones), `ok` (none), `pending` (head not analysed yet) or `unavailable` (with `why`);
    `blocked` when `block` stops the merge."""
    if scan["status"] == "pending":
        return {"mode": mode, "status": "pending", "count": 0, "new": [], "blocked": False}
    if scan["status"] != "ok":
        return {"mode": mode, "status": "unavailable", "why": scan["why"], "count": 0, "new": [], "blocked": False}
    number, count = pull_request["number"], scan["count"]
    url = str(pull_request.get("url") or "").rsplit("/pull/", 1)[0]
    return {"mode": mode, "status": "alerts" if count else "ok", "count": count, "new": scan["new"],
            "blocked": mode == "block" and count > 0,
            "url": f"{url}/security/code-scanning?query=pr%3A{number}" if url.startswith("https://") else None}


def scanning_line(scan: dict[str, Any], number: int) -> str:
    """`PR #n adds N new code scanning alerts (rule path:line URL; ...)`, with what `block` did."""
    count = scan["count"]
    noun = f"new code scanning alert{'s' if count != 1 else ''}"
    line = f"PR #{number} adds {count} {noun} ({landing.alert_places(scan)})"
    return line + ("; automatic merge is stopped" if scan["blocked"] else "")


def code_scanning_status(record: State, ctx: Context) -> dict[str, Any] | None:
    """The new code scanning alerts of a published task's PR, read live (never raises); None when
    `[git] code_scanning` is `off`, or without a PR or a base."""
    mode = str(task_context.task_config(ctx)["git"]["code_scanning"])
    pull_request, base = record.get("pull_request"), ctx.base()
    if mode == "off" or not pull_request or base is None:
        return None
    workspace = record.get("workspace")
    branch = workspace.get("branch") if workspace else None
    commits = record.get("commits") or []
    head = (git.commit_of(f"refs/heads/{branch}", ctx.main_checkout) if branch else None) or (
        commits[-1] if commits else None)
    scan = github.code_scanning_alerts(int(pull_request["number"]), base, ctx.main_checkout, CI_TIMEOUT_SHOW, head=head)
    return code_scanning_view(mode, scan, pull_request)


def record_deploys(ctx: Context) -> list[str]:
    """Observe, for each merged (`done`) task, every environment's `deploy_check` and record its
    result under `deploy`. swfactory never deploys anything: the repo's own read-only command
    reports. Only environments without a settled fact for the task are checked here (`task
    check-deploy` always checks again). Returns warnings (never raises, never blocks)."""
    environments = [env for env in task_context.task_config(ctx)["environments"] if env.get("deploy_check")]
    if not environments or not ctx.store.root.is_dir():
        return []
    warnings: list[str] = []
    for path in sorted(ctx.store.root.glob("*.events.jsonl")):
        task_id = path.name.removesuffix(".events.jsonl")
        record = ctx.store.read_task(task_id)
        if record is None or record["state"] != "done":
            continue
        warnings += _check_deploys(task_id, record, environments, False, ctx)[1]
    return warnings


def _check_deploys(task_id: str, record: State, environments: list[dict[str, Any]], recheck: bool,
                   ctx: Context) -> tuple[list[str], list[str]]:
    """Run the deploy checks of `environments` for one merged task; (environments recorded,
    warnings). A check that cannot run or prints no usable JSON is a gap: nothing is written."""
    checked: list[str] = []
    warnings: list[str] = []
    head: str | None = None
    for env in environments:
        name = env["name"]
        previous = (record.get("deploy") or {}).get(name)
        if not recheck and previous and previous.get("status") in DEPLOY_SETTLED:
            continue
        # No merged SHA is stored (a squash merge makes a new one): the base branch's head when first
        # checked stands for it, and is kept so later checks ask about the same commit.
        sha = (previous.get("checked_sha") if previous else None) or head or _base_head(ctx)
        if not sha:
            return checked, warnings + [f"cannot check the deploys of {task_id}: {ctx.base_error() or 'no base'}"]
        head = head or sha
        fact = _run_deploy_check(env, sha, ctx.main_checkout)
        if fact is None:
            warnings.append(f"the deploy check of {name} gave no usable result for {task_id}: not recorded")
            continue
        checked.append(name)
        if previous and {k: v for k, v in fact.items() if k != "checked_at"} == \
                {k: v for k, v in previous.items() if k != "checked_at"}:
            continue  # the same fact again: nothing to write

        def apply(current: State, name: str = name, fact: DeployEntry = fact) -> State:
            if current["state"] != "done":
                return current  # something else changed it meanwhile
            current["deploy"] = {**(current.get("deploy") or {}), name: fact}
            return current

        ctx.store.update_task(task_id, apply, "deploy_observed")
    return checked, warnings


def _base_head(ctx: Context) -> str | None:
    base = ctx.base()
    for ref in (f"origin/{base}", base) if base else ():
        if git.ref_exists(ref, ctx.main_checkout):
            return git.run(["rev-parse", ref], ctx.main_checkout)
    return None


def _run_deploy_check(env: dict[str, Any], sha: str, cwd: Path) -> DeployEntry | None:
    """Run one environment's `deploy_check` with `{sha}` and `{environment}` filled in. It must
    exit 0 and print `{"status", "sha", "checked_at"}`; anything else is None (no fact)."""
    if system.shell_only(env["deploy_check"]):
        return None  # `a && b` would run `a` with literal arguments
    try:
        command = system.command_line(env["deploy_check"])
    except ValueError:
        return None
    if isinstance(command, list):
        command = [arg.replace("{sha}", sha).replace("{environment}", env["name"]) for arg in command]
    else:
        command = command.replace("{sha}", sha).replace("{environment}", env["name"])
    done = runner.run_capture(command, cwd, DEPLOY_CHECK_SECONDS)
    if done is None or done[0] != 0:
        return None
    try:
        output = json.loads(done[1])
    except json.JSONDecodeError:
        return None
    if not isinstance(output, dict) or output.get("status") not in DEPLOY_STATUSES:
        return None
    reported_sha, checked_at = output.get("sha"), output.get("checked_at")
    return {"status": cast(DeployStatus, output["status"]),
            "sha": reported_sha if isinstance(reported_sha, str) else None,
            "checked_at": checked_at if isinstance(checked_at, str) else now(), "checked_sha": sha,
            "source": f"environments.{env['name']}.deploy_check"}


def check_deploy(task_id: str, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """`task check-deploy`: run every environment's deploy check for one merged task now, and
    report each environment's `deploy_command` (never run) for the commit checked."""
    _, record = task_catalog.started_task(task_id, ctx)
    if record["state"] != "done":
        raise FactoryError("not_merged", f"{task_id} is {record['state']}: only a merged (done) task is deployed",
                           EXIT_PRECONDITION)
    declared = task_context.task_config(ctx)["environments"]
    config.validate_deploy_commands(declared)
    environments = [env for env in declared if env.get("deploy_check")]
    checked: list[str] = []
    warnings: list[str] = []
    if environments:
        checked, warnings = _check_deploys(task_id, record, environments, True, ctx)
        record = ctx.store.read_task(task_id) or record
    else:
        warnings.append("no environment in .factory/config.toml has a deploy_check")
    data = {"task": task_id, "checked": checked, "deploy": record.get("deploy") or {}}
    commands, command_warnings = _deploy_commands(record, declared, ctx)
    warnings += command_warnings
    if commands:
        data["deploy_commands"] = commands
    return data, warnings


def _deploy_commands(
    record: State, environments: list[dict[str, Any]], ctx: Context
) -> tuple[dict[str, str], list[str]]:
    """Each environment's `deploy_command` for a merged task: `{sha}` is the commit its deploy was
    checked for (or the base head), `{ref}` the base branch, `{tag}` the first version tag that
    contains that commit. Commands with an unresolved placeholder are omitted with a warning."""
    declared = [env for env in environments if env.get("deploy_command")]
    if not declared:
        return {}, []
    head, ref = _base_head(ctx), ctx.base()
    deploy = record.get("deploy") or {}
    tags_by_sha: dict[str, str | None] = {}
    commands: dict[str, str] = {}
    warnings: list[str] = []
    for env in declared:
        name = env["name"]
        template = env["deploy_command"]
        sha = (entry.get("checked_sha") if (entry := deploy.get(name)) else None) or head
        tag: str | None = None
        if "{tag}" in template and sha is not None:
            if sha not in tags_by_sha:
                tags_by_sha[sha] = git.first_version_tag(sha, ctx.main_checkout)
            tag = tags_by_sha[sha]
        missing = [p for p, v in zip(config.DEPLOY_COMMAND_PLACEHOLDERS, (sha, ref, tag), strict=True)
                   if p in template and not v]
        if "{tag}" in missing:
            why = f"no version tag contains {sha} yet" if sha is not None else "the base commit is unknown"
            warnings.append(f"environments[{name}].deploy_command needs {{tag}}, and {why}: tag a release first")
            continue
        if missing:
            warnings.append(
                f"environments[{name}].deploy_command cannot fill {', '.join(missing)}: {ctx.base_error() or 'no base'}"
            )
            continue
        commands[name] = config.fill_deploy_command(template, sha, ref, tag)
    return commands, warnings
