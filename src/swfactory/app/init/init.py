"""`swfactory doctor` and `swfactory init`: analysis, plan, apply, backups and restore.

`doctor` only reads: it never writes to the repository, to Orca or to an agent's configuration.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from swfactory.adapters import agents as agent_providers
from swfactory.adapters import git, orca
from swfactory.adapters import github as github_adapter
from swfactory.adapters.agents.commands import swfactory_program
from swfactory.app import memory
from swfactory.app.agents import models
from swfactory.app.init import apply as init_apply
from swfactory.app.init import config as init_config
from swfactory.app.init import detect as init_detect
from swfactory.app.init import docs as init_docs
from swfactory.app.init import facts, trial, trust
from swfactory.app.init import files as init_files
from swfactory.app.init import plan as init_plan
from swfactory.app.init import skills as init_skills
from swfactory.app.init import warnings as init_warnings
from swfactory.core import system
from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.store import config


def doctor(root: Path, main_checkout: Path) -> dict[str, Any]:
    """Everything `/factory-init` needs to propose a plan , without changes."""
    problems: list[str] = []
    warnings: list[str] = []
    configured = config.load_config(root / ".factory" / "config.toml") if (root / ".factory").is_dir() else None

    projects = facts.projects(root)
    checks = init_detect.checks(root, configured)
    github, github_problem = facts.github(root)
    setting = str((configured or config.DEFAULTS)["terminal"]["open"])
    orca_facts = init_detect.orca_facts(main_checkout, configured, problems, setting)
    terminal = init_detect.terminal_facts(configured, setting, warnings)

    report: dict[str, Any] = {
        "git": {
            "root": str(root),
            "base_branch": init_detect.base_branch(main_checkout, configured),
            "branch": git.current_branch(root),
            "pending_changes": len(git.run(["status", "--porcelain"], root).splitlines()),
            "worktrees": [str(p) for p in git.worktree_paths(root)],
        },
        "machine": facts.machine(),
        "orca": orca_facts,
        "terminal": terminal,
        "agents": {agent: trust.installed(agent) for agent in config.AGENT_NAMES},
        "gh": github_adapter.gh_state(root),
        "stack": init_detect.stack(root, projects),
        "projects": projects,
        "commands": facts.commands(root, projects),
        "checks": checks,
        "ci": sorted(p.relative_to(root).as_posix() for p in (root / ".github" / "workflows").glob("*.y*ml")),
        "ci_jobs": facts.ci_jobs(root),
        "ci_parallel_tests": facts.ci_parallel_tests(root, checks.get("test")),
        "compose": facts.compose(root, projects),
        "worktree_hooks": facts.worktree_hooks(root),
        "github": github,
        "instructions": init_detect.instructions(root),
        "factory": {"installed": configured is not None},
        "detected_adr_location": init_detect.adr_location(root, configured),
    }
    # Whether the repository uses GitHub code scanning (true, false, or null when it cannot be known): the
    # `[git] code_scanning` decision is asked only when it does.
    report["git"]["code_scanning"] = (github_adapter.code_scanning_enabled(root, facts.GH_TIMEOUT)
                                      if report["gh"]["authenticated"] else None)
    if not any(report["agents"].values()):
        warnings.append("no agent was found (claude, codex or agy): install one, or check that it is on PATH")
    if configured is not None and not configured["checks"]:
        warnings.append("[checks] is empty in .factory/config.toml: a task needs at least one to finish")
    agents = trust.configured_agents(configured)
    report["trust"] = init_detect.trust_facts(main_checkout, terminal, warnings, agents)
    report["permissions"] = init_detect.rule_facts(warnings, agents)
    report["agent_settings"] = init_detect.agent_settings(root, configured, report["agents"])
    if (hint := init_detect.setup_hint(root, configured)) is not None:
        report["setup_hint"] = hint
    report["quiet_checks"] = {kind: {"command": command, "quiet": quiet}
                              for kind, command in report["checks"].items()
                              if (quiet := init_detect.quiet_command(command))}
    if configured is None and any(v == "ask" for v in report["checks"].values()):
        warnings.append("some check commands were not found: ask the person for them")
    if github_problem:
        warnings.append(github_problem if github else f"GitHub settings were not read: {github_problem}")
    warnings += init_warnings.old_model_key_warnings(configured)
    if orca_facts["installed"]:  # the catalog of an Orca no longer used is stale
        warnings += models.unlisted_models(configured, Path.home(), config.MODEL_ROLES)
    warnings += init_warnings.old_review_key_warnings(configured)
    warnings += init_warnings.board_language_warning(configured)
    warnings += init_warnings.agents_mcp_warning(configured)
    warnings += init_warnings.effort_warnings(configured)
    warnings += init_warnings.deploy_command_warnings(configured)
    warnings += init_warnings.permission_warnings(root, agents)
    warnings += init_warnings.stale_references(root)
    shared_ds = init_warnings.shared_test_environment_warning(root)
    warnings += shared_ds
    warnings += init_warnings.verify_ready_warning(root, configured=configured, shared_datastore=bool(shared_ds))
    warnings += init_warnings.check_command_warnings(root, configured=configured)
    warnings += init_warnings.skill_drift_warnings(root, configured=configured)
    if configured is not None:
        warnings += trial.record_warnings(root, main_checkout, configured)
    report["hooks"], hook_warnings = _hook_reports(report["agents"])
    warnings += hook_warnings
    report["problems"] = problems
    report["warnings"] = warnings
    return report


def _hook_reports(installed: dict[str, bool]) -> tuple[dict[str, Any], list[str]]:
    """For each provider that keeps a global hook file, whether that file is present and current."""
    program = swfactory_program()
    found: dict[str, Any] = {}
    warnings: list[str] = []
    for provider in agent_providers.PROVIDERS:
        status = provider.hook_status(program, system.WINDOWS)
        if status is None:
            continue
        found[provider.name] = status
        if installed.get(provider.name) and not status["current"]:
            warnings.append(f"{provider.label}'s hook file is not current ({status['path']}): "
                            "it is rewritten at launch and by swfactory install-skill")
    return found, warnings


def install_provider_hooks(home: Path | None = None) -> list[str]:
    """Write each provider's global hook file. The paths this call changed."""
    program = swfactory_program()
    written = []
    for provider in agent_providers.PROVIDERS:
        path = provider.install_hooks(program, system.WINDOWS, home=home)
        if path is not None:
            written.append(str(path))
    return written


GITIGNORE_LINE = ".factory/state/"


def build_plan(root: Path, main_checkout: Path, deletes: list[tuple[str, str]], use_candidate: bool = True,
               use_agent_settings: bool = True, report: dict[str, Any] | None = None) -> init_plan.Plan:
    """What `/factory-init` would do in this repo, without changing anything. A detected `[docs.adr]`
    candidate counts as the repo's setting unless `use_candidate` is False (the person excluded it);
    `use_agent_settings` is the same for the agent settings. `report` is a doctor report the caller
    already has for this repo."""
    report = report or doctor(root, main_checkout)
    configured = config.load_config(root / ".factory" / "config.toml") if (root / ".factory").is_dir() else None
    recorded: dict[str, str] = dict((configured or {}).get("templates", {}))
    plan = init_plan.Plan()
    plan.report, plan.recorded = report, recorded
    plan.migrate = report["instructions"]["migrate"]
    plan.detected_adr_location = [report["detected_adr_location"]] if report["detected_adr_location"] else []
    candidate = report["detected_adr_location"] if use_candidate else None
    plan.adr = candidate or (configured or config.DEFAULTS)["docs"]["adr"]
    plan.adr_dir = memory.adr_dir(plan.adr)
    plan.language = (configured or config.DEFAULTS)["language"]["artifacts"]
    plan.terminal = report["terminal"]
    plan.trust = init_plan.trust_items(report)
    plan.permissions = init_plan.rule_items(report)
    covered = [f" {marker} " for marker, items in ((init_detect.NOT_TRUSTED, plan.trust),
                                                   (init_detect.NO_RULE, plan.permissions)) if items]
    plan.warnings = [w for w in report["warnings"] if not any(marker in w for marker in covered)] + [
        w for provider in agent_providers.PROVIDERS
        if report["agents"].get(provider.name) for w in provider.init_warnings
    ]

    installed = {f"{base}/{rel}": content
                 for rel, content in init_skills.skill_files().items() for base in init_skills.SKILL_BASES}
    for provider in agent_providers.PROVIDERS:
        for path, template in provider.init_templates.items():
            installed[path] = init_skills.read_template(template)
    for path, content in installed.items():
        current = init_files.read(root, path)
        if current is None or current == content or recorded.get(path) == init_files.sha(current):
            plan.write(root, path, content, "update to the current Factory template")
            plan.tracked[path] = init_files.sha(content)
        else:
            plan.customized.append({"path": path, "diff": init_files.diff(path, current, content)})

    init_docs.docs(root, plan)
    init_plan.deletions(root, plan, deletes)
    init_plan.provider_configs(root, plan, init_plan.missing_agent_settings(plan) if use_agent_settings else {})
    gitignore = init_files.read(root, ".gitignore")
    if gitignore is None or GITIGNORE_LINE not in gitignore.splitlines():
        text = (gitignore or "") + ("" if not gitignore or gitignore.endswith("\n") else "\n") + GITIGNORE_LINE + "\n"
        plan.write(root, ".gitignore", text, "ignore the Factory's local state")
    adr = plan.detected_adr_location[0] if plan.detected_adr_location else None
    current = init_files.read(root, init_config.CONFIG_PATH)
    if current is not None:
        moved_body, moved = init_config.move_model_keys(init_config.without_templates(current))
        _, added, by_hand = init_config.add_missing_keys(moved_body)
        plan.config = moved + added
        if by_hand:
            plan.warnings.append(f"{init_config.CONFIG_PATH} lacks {', '.join(by_hand)}, which could not be inserted "
                                 "safely: add them by hand")
    plan.obsolete = init_warnings.obsolete(
        configured if configured is not None else config.load_config(root / init_config.CONFIG_PATH))
    text = init_config.config_text(root, report, plan.tracked, adr)
    plan.write(root, init_config.CONFIG_PATH, text, "add missing keys, record the version and template hashes")
    plan.orca = init_plan.orca_actions(main_checkout, report, plan)
    customized = {c["path"] for c in plan.customized}
    init_plan.task_workspaces(main_checkout, {p: c for p, c in installed.items() if p not in customized}, plan)
    return plan


def _write_plan_files(
    root: Path,
    state_dir: Path,
    plan: init_plan.Plan,
    created: list[str],
    modified: list[str],
    deleted: list[str],
) -> Path:
    backup = init_apply.backup_dir(state_dir)
    for path in modified + deleted:
        target = backup / "files" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / path, target)
    manifest = {"created": created, "modified": modified, "deleted": deleted}
    (backup / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    def write(path: str) -> None:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(plan.writes[path], encoding="utf-8", newline="\n")  # LF on every OS

    for path in created + modified:
        if path != init_config.CONFIG_PATH:
            write(path)
    for path in deleted:
        (root / path).unlink()
        init_files.remove_empty_parents(root, Path(path).parent)
    if init_config.CONFIG_PATH in created + modified:  # last: it records the version once everything else is written
        write(init_config.CONFIG_PATH)
    return backup


@dataclass(frozen=True)
class _ExternalActions:
    results: list[dict[str, Any]]
    trusted: list[dict[str, Any]]
    allowed: list[dict[str, Any]]
    updated: list[dict[str, Any]]
    warnings: list[str]


def _apply_external_actions(
    plan: init_plan.Plan,
    excluded: Callable[[str], bool],
    root: Path,
    main_checkout: Path,
) -> _ExternalActions:
    results = []
    install_provider_hooks()
    # The plan's own notes stay; what the doctor found is read again, so it does not list what was just fixed.
    warnings = [w for w in plan.warnings if w not in plan.report["warnings"]]
    for action in plan.orca:
        if excluded(action["id"]):
            continue
        try:
            command = action["command"]
            orca.run_plain(command) if command[0] == "skills" else orca.run(command)
            results.append({"id": action["id"], "ok": True})
        except FactoryError as exc:
            results.append({"id": action["id"], "ok": False, "error": exc.message})
            warnings.append(f"Orca action {action['id']} failed: {exc.message}")
    trusted, more = init_apply.apply_trust(plan, excluded)
    warnings += more
    allowed, more = init_apply.apply_rules(plan, excluded)
    warnings += more
    updated, more = init_apply.update_workspaces(plan, excluded)
    warnings += more + doctor(root, main_checkout)["warnings"]
    return _ExternalActions(results=results, trusted=trusted, allowed=allowed, updated=updated, warnings=warnings)


def apply_init(
    root: Path, main_checkout: Path, state_dir: Path, plan_id: str, deletes: list[tuple[str, str]], excludes: list[str]
) -> tuple[dict[str, Any], list[str]]:
    """Apply exactly the confirmed plan (same id), minus the excluded items, with backups. Nothing
    is committed."""
    plan = build_plan(root, main_checkout, deletes)
    data = plan.data()
    if data["plan_id"] != plan_id:
        message = "the repository changed since that plan was shown (or the --delete options differ): plan again"
        raise FactoryError("plan_changed", message, EXIT_PRECONDITION,
                           next="swfactory init --plan --json, confirm it, then swfactory init --apply <its plan_id>")

    def excluded(path: str) -> bool:
        return any(path == ex.rstrip("/") or path.startswith(ex.rstrip("/") + "/") for ex in excludes)

    skip_adr = bool(plan.detected_adr_location) and excluded(init_detect.ADR_ID)  # decisions stay in the default folder
    declined = bool(plan.agent_settings) and excluded(init_plan.AGENT_SETTINGS_ID)
    record = "declined" if declined else ""
    if plan.agent_settings and not all(excluded(path) for path in plan.agent_settings[0]["files"]):
        record = record or "applied"
    if skip_adr or declined:
        plan = build_plan(root, main_checkout, deletes, use_candidate=not skip_adr,
                          use_agent_settings=not declined, report=plan.report)

    # The [templates] table keeps the old hash of an excluded skill file, so it is not seen as customized later.
    def file_of(key: str) -> str:
        return key.split("#", 1)[0]  # AGENTS_KEY tracks a section of AGENTS.md

    tracked = {p: h for p, h in plan.tracked.items() if not excluded(file_of(p))}
    tracked |= {p: plan.recorded[p] for p in plan.tracked if excluded(file_of(p)) and p in plan.recorded}
    adr = plan.detected_adr_location[0] if plan.detected_adr_location and not excluded(init_detect.ADR_ID) else None
    config_text = init_config.config_text(root, plan.report, tracked, adr, record)
    if not excluded(init_config.CONFIG_PATH):
        plan.create = [i for i in plan.create if i["path"] != init_config.CONFIG_PATH]
        plan.modify = [i for i in plan.modify if i["path"] != init_config.CONFIG_PATH]
        plan.write(root, init_config.CONFIG_PATH, config_text,
                   "add missing keys, record the version and template hashes")

    created = [init_files.safe_path(root, i["path"]) for i in plan.create if not excluded(i["path"])]
    modified = [init_files.safe_path(root, i["path"]) for i in plan.modify if not excluded(i["path"])]
    deleted = [init_files.safe_path(root, i["path"]) for i in plan.delete if not excluded(i["path"])]
    backup = _write_plan_files(root, state_dir, plan, created, modified, deleted)
    ext = _apply_external_actions(plan, excluded, root, main_checkout)
    data = {"backup": backup.name, "created": created, "modified": modified, "deleted": deleted,
            "customized": [c["path"] for c in plan.customized], "orca": ext.results, "trust": ext.trusted,
            "permissions": ext.allowed,
            "workspaces": ext.updated}
    return data, ext.warnings


def restore(root: Path, state_dir: Path, name: str) -> dict[str, Any]:
    """Put back every file a run of `init --apply` modified or deleted."""
    backup = state_dir / "backups" / name
    manifest_file = backup / "manifest.json"
    if not manifest_file.is_file():
        raise FactoryError("backup_not_found", f"no backup named {name} in {state_dir / 'backups'}", EXIT_PRECONDITION)
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    restored = []
    for path in manifest["modified"] + manifest["deleted"]:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(backup / "files" / path, root / path)
        restored.append(path)
    return {"backup": name, "restored": restored, "created_left": manifest["created"]}


# The skills `install-skill` puts in the user's folders, before any repository has the Factory.
USER_SKILLS = ("factory-init/", "factory-swarm/")


def install_skill(home: Path) -> dict[str, Any]:
    """Install the `factory-init` skill for this user (Claude and Codex), so `/factory-init` works in
    a repository that has no Factory yet, with `factory-swarm`, which it investigates with."""
    files = {rel: content for rel, content in init_skills.skill_files().items() if rel.startswith(USER_SKILLS)}
    written = []
    for base in init_skills.SKILL_BASES:
        for rel, content in files.items():
            target = home / base / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists() or target.read_text(encoding="utf-8") != content:
                target.write_text(content, encoding="utf-8", newline="\n")
                written.append(str(target))
    written += install_provider_hooks(home)
    return {"installed": [str(home / base / skill.rstrip("/")) for base in init_skills.SKILL_BASES
                          for skill in USER_SKILLS],
            "written": written}
