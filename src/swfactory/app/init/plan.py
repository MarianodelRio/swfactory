"""What `init` would do: the `Plan` and the steps that fill it. Nothing is written."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path, PurePosixPath
from typing import Any

from swfactory.adapters import agents as agent_providers
from swfactory.adapters import git
from swfactory.app import memory, workspaces
from swfactory.app.init import detect as init_detect
from swfactory.app.init import files as init_files
from swfactory.app.init import skills as init_skills
from swfactory.app.init import trust
from swfactory.core import languages
from swfactory.core.output import EXIT_PRECONDITION, FactoryError, is_secret_file
from swfactory.store import config
from swfactory.store.state import TaskStore

TRUST_ID = "trust-"  # the plan items "trust-claude" and "trust-codex", for --exclude
AGENT_SETTINGS_ID = "agent-settings"  # the plan item's id, for --exclude
# Renamed in 2.0: the index of decisions is docs/decisions/index.md (a README is for people).
OLD_DECISIONS_INDEX = "docs/decisions/README.md"
DELETABLE_SUFFIXES = (".md", ".mdc", ".rst")
# Folders of other workflows whose files (any kind) /factory-init may delete when the person agrees;
# never the Factory's own skills.
MIGRATION_ROOTS = tuple(f"{base}/" for base in (*init_detect.TOOL_DIRS, *init_detect.TRACKER_DIRS)) + tuple(
    f"{base}/" for base in init_skills.SKILL_BASES)
# Never deleted or modified by init: approved designs, working agreements and the decisions (see
# `_is_decision`, since a repo says where it keeps them).
PROTECTED = (".factory/", "docs/working-agreements.md")


class Plan:
    """The four lists, the config changes, the Orca actions and the exact content each write will have."""

    def __init__(self) -> None:
        self.create: list[dict[str, str]] = []
        self.modify: list[dict[str, str]] = []
        self.delete: list[dict[str, str]] = []
        self.respect: list[dict[str, str]] = []
        self.migrate: list[dict[str, str]] = []
        # 0 or 1 `[docs.adr]` candidate (id "docs.adr"): decision records found outside
        # docs/decisions/, written to .factory/config.toml on apply unless excluded.
        self.detected_adr_location: list[dict[str, Any]] = []
        # 0 or 1 proposal of AGENT_SETTINGS (id "agent-settings"), with the files it changes.
        self.agent_settings: list[dict[str, Any]] = []
        # The `[docs.adr]` and `[language]` this plan is made for (see `build_plan`).
        self.adr: dict[str, str] = {}
        self.adr_dir = memory.DEFAULT_ADR_DIR
        self.language = config.DEFAULTS["language"]["artifacts"]
        self.customized: list[dict[str, str]] = []
        # Keys of `DEFAULTS` an existing config lacks, and workarounds no longer needed.
        self.config: list[dict[str, Any]] = []
        self.obsolete: list[dict[str, str]] = []
        self.orca: list[dict[str, Any]] = []
        # The agents' own settings that mark the main checkout as trusted (ids "trust-claude", "trust-codex"):
        # outside the repository, applied only on the confirmation, each file backed up beside itself.
        self.trust: list[dict[str, Any]] = []
        # Allow rules an agent's own settings lack (id "rules-antigravity"): handled like trust.
        self.permissions: list[dict[str, Any]] = []
        self.terminal: dict[str, Any] = {}
        # Task workspaces whose branch has older Factory skills (id "workspace:<task>"): the lead
        # relaunched there (rework, recover) reads the skills of its own branch.
        self.workspaces: list[dict[str, Any]] = []
        self.workspace_writes: dict[str, dict[str, str]] = {}
        self.warnings: list[str] = []
        self.writes: dict[str, str] = {}
        self.tracked: dict[str, str] = {}  # skill files whose installed hash goes to [templates]
        self.recorded: dict[str, str] = {}  # hashes already in [templates]
        self.report: dict[str, Any] = {}
        self.deleted_content: dict[str, str] = {}

    def write(self, root: Path, path: str, new: str, reason: str) -> None:
        old = init_files.read(root, path)
        if old == new:
            return
        self.writes[path] = new
        if old is None:
            self.create.append({"path": path})
        else:
            self.modify.append({"path": path, "reason": reason, "diff": init_files.diff(path, old, new)})

    def data(self) -> dict[str, Any]:
        body = {"create": self.create, "modify": self.modify, "delete": self.delete, "respect": self.respect,
                "migrate": self.migrate, "detected_adr_location": self.detected_adr_location,
                "agent_settings": self.agent_settings, "customized": self.customized, "config": self.config,
                "obsolete": self.obsolete, "orca": self.orca, "terminal": self.terminal, "trust": self.trust,
                "permissions": self.permissions,
                "workspaces": self.workspaces, "warnings": self.warnings,
                "languages": [{"code": lang.code, "name": lang.name, "native": lang.native}
                              for lang in languages.LANGUAGES.values()]}
        fingerprint = json.dumps([body, self.writes, self.tracked, self.deleted_content, self.workspace_writes],
                                 sort_keys=True)
        return {"plan_id": hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()[:12], **body}


# Task states whose workspace may still get a lead agent (by rework, recover or a relaunch).
WORKSPACE_STATES = ("in_progress", "in_review", "blocked", "interrupted", "to_merge")


def task_workspaces(main_checkout: Path, skills: dict[str, str], plan: Plan) -> None:
    """Each live task workspace whose Factory skills differ from the current templates: the files to
    write and the retired skills to delete there, committed on its branch on apply."""
    store = TaskStore(main_checkout / ".factory" / "state")
    shipped = {path.split("/")[2] for path in skills if path.startswith(init_skills.SKILL_BASES)}
    for record_path in sorted((main_checkout / ".factory" / "state").glob("CHG-*.json")):
        record = store.read_task(record_path.stem)
        ws = record.get("workspace") if record else None
        if not record or record.get("state") not in WORKSPACE_STATES or not ws:
            continue
        workspace = workspaces.path_of(ws)
        if not workspace.is_dir() or workspace.resolve() == main_checkout.resolve():
            continue
        writes = {path: content for path, content in skills.items() if init_files.read(workspace, path) != content}
        retired = sorted(file.relative_to(workspace).as_posix() for base in init_skills.SKILL_BASES
                         for folder in (workspace / base).glob("factory-*")
                         if folder.is_dir() and folder.name not in shipped
                         for file in folder.rglob("*") if file.is_file())
        if not writes and not retired:
            continue
        task_id = record_path.stem
        try:
            changed, untracked = git.uncommitted(workspace)
        except FactoryError as exc:
            plan.warnings.append(f"the workspace of {task_id} was not checked: {exc.message}")
            continue
        touched = sorted(set(changed + untracked) & (set(writes) | set(retired)))
        if touched:
            plan.warnings.append(f"the workspace of {task_id} has uncommitted changes to its Factory skills "
                                 f"({', '.join(touched[:3])}): its skills are not updated")
            continue
        plan.workspaces.append({"id": f"workspace:{task_id}", "task": task_id, "state": record["state"],
                                "path": str(workspace), "write": sorted(writes), "delete": retired})
        plan.workspace_writes[task_id] = writes


def deletions(root: Path, plan: Plan, deletes: list[tuple[str, str]]) -> None:
    proposed: dict[str, str] = {}
    current = set(init_skills.skill_files())
    for base in init_skills.SKILL_BASES:
        folder = root / base
        if not folder.is_dir():
            continue
        for skill in folder.iterdir():
            if not skill.name.startswith("factory-"):
                continue
            for file in sorted(skill.rglob("*")):
                if (file.is_file() and file.relative_to(folder).as_posix() not in current
                        and init_skills.MARK.search(file.read_text(encoding="utf-8", errors="ignore"))):
                    proposed[file.relative_to(root).as_posix()] = "leftover from an earlier Factory version"
    if (root / "docs").is_dir():
        for file in sorted((root / "docs").rglob("*.md")):
            if not file.read_text(encoding="utf-8").strip():
                proposed[file.relative_to(root).as_posix()] = "empty document"
    if (root / OLD_DECISIONS_INDEX).is_file() and (plan.writes.get("docs/decisions/index.md")
                                                   or (root / "docs/decisions/index.md").is_file()):
        proposed[OLD_DECISIONS_INDEX] = "renamed to docs/decisions/index.md"
    for path, reason in deletes:
        for name in _deletable_files(root, path, plan.adr):
            proposed[name] = reason
    plan.delete = [{"path": p, "reason": r} for p, r in sorted(proposed.items())]
    plan.deleted_content = {p: init_files.sha((root / p).read_text(encoding="utf-8", errors="replace"))
                            for p in proposed}


def _deletable_files(root: Path, path: str, adr: dict[str, str]) -> list[str]:
    """`path`, or every file of a folder of another workflow (a skill, agents, commands, trackers)."""
    try:
        clean = init_files.safe_path(root, path)
    except FactoryError as exc:
        raise FactoryError("delete_not_allowed", exc.message, EXIT_PRECONDITION) from exc
    if (root / clean).is_dir() and clean.startswith(MIGRATION_ROOTS):
        return [_check_deletable(root, p.relative_to(root).as_posix(), adr)
                for p in sorted((root / clean).rglob("*")) if p.is_file()]
    return [_check_deletable(root, clean, adr)]


def _is_decision(path: str, adr: dict[str, str]) -> bool:
    """Whether `path` belongs to the repo's decision records: anything in their folder, or only the
    records themselves when that folder is `docs/` or the root, which hold much more."""
    folder = memory.adr_dir(adr)
    if folder in (".", "docs"):
        name = memory.adr_settings(adr)["filename_regex"]
        return PurePosixPath(path).parent.as_posix() == folder and re.match(name, PurePosixPath(path).name) is not None
    return path.startswith(f"{folder}/")


def _check_deletable(root: Path, path: str, adr: dict[str, str]) -> str:
    """Only documentation and instruction files may be deleted; never code, tests, CI, secrets,
    approved designs, decisions or working agreements."""
    try:
        path = init_files.safe_path(root, path)
    except FactoryError as exc:
        raise FactoryError("delete_not_allowed", exc.message, EXIT_PRECONDITION) from exc
    file = root / path
    parts = Path(path).parts
    allowed = (
        file.is_file()
        and not is_secret_file(path)
        and not ({"tests", "test"} & set(parts))
        and not path.startswith((".github/workflows/", ".gitlab-ci", ".circleci/", *PROTECTED,
                                 *(f"{base}/factory-" for base in init_skills.SKILL_BASES)))
        and not _is_decision(path, adr)
        and (file.suffix in DELETABLE_SUFFIXES or path in init_detect.OTHER_INSTRUCTIONS or path in init_detect.TRACKERS
             or path.startswith(MIGRATION_ROOTS))
    )
    if not allowed:
        message = f"{path} cannot be deleted by /factory-init (missing, code, tests, CI, a secret or protected)"
        raise FactoryError("delete_not_allowed", message, EXIT_PRECONDITION)
    return path


def missing_agent_settings(plan: Plan) -> dict[str, dict[str, Any]]:
    """Provider -> the values to add, unless the person declined them. What cannot be merged or is set
    differently is reported and left as it is."""
    found = plan.report["agent_settings"]
    if found["record"] == "declined":
        return {}
    missing: dict[str, dict[str, Any]] = {}
    files: list[str] = []
    for agent, state in found["providers"].items():
        provider = agent_providers.get(agent)
        path = provider.repo_settings_file
        wanted = provider.repo_settings_defaults
        if "invalid" in state:
            plan.warnings.append(f"{path} could not be merged ({state['invalid']}): add the agent settings by hand")
        for key, value in state["different"].items():
            plan.warnings.append(f"{path} keeps {key} = {json.dumps(value, default=str)} "
                                 f"(proposed: {json.dumps(wanted[key])})")
        if state["missing"]:
            missing[agent] = {key: wanted[key] for key in state["missing"]}
            if path is not None:
                files.append(path)
    if missing:
        plan.agent_settings = [{"id": AGENT_SETTINGS_ID, "files": files}]
    return missing


def provider_configs(root: Path, plan: Plan, missing: dict[str, dict[str, Any]]) -> None:
    """Apply each provider's repository config plan (approval rules/hooks and missing agent settings)."""
    def read(path: str) -> str | None:
        return init_files.read(root, path)

    # A stable sort: the providers that install first, then the rest in registry order.
    for provider in sorted(agent_providers.PROVIDERS, key=lambda p: not p.installs_first):
        result = provider.plan_install(read, missing.get(provider.name, {}))
        for path, content, reason in result.writes:
            plan.write(root, path, content, reason)
        for path, reason in result.respect:
            plan.respect.append({"path": path, "reason": reason})
        plan.warnings.extend(result.warnings)


def trust_items(report: dict[str, Any]) -> list[dict[str, Any]]:
    """One item per installed agent that does not trust the main checkout yet: the files to change (those
    that are readable and lack it) and the key each gets."""
    items = []
    for agent, found in report["trust"].items():
        files = [f for f in found["files"] if f["state"] == trust.UNTRUSTED]
        if files:
            provider = agent_providers.find(agent)
            item_id = provider.trust_id if provider and provider.trust_id else f"{TRUST_ID}{agent}"
            items.append({"id": item_id, "agent": agent, "files": [f["file"] for f in files],
                          "key": files[0]["key"],
                          "note": f"adds {agent}'s trust of this repository to its own settings; "
                                  f"close {agent} sessions that use them first, since {agent} may rewrite the file "
                                  "while it runs and undo the change"})
    return items


def rule_items(report: dict[str, Any]) -> list[dict[str, Any]]:
    """One item per installed agent whose own settings lack allow rules it needs."""
    return [{"id": f"rules-{agent}", "agent": agent, "file": found["file"], "rules": found["missing"],
             "note": f"lets {agent} run these commands without asking, in every repository of this machine; "
                     f"close {agent} sessions first, since {agent} may rewrite the file and undo the change"}
            for agent, found in report["permissions"].items() if found["missing"]]


def orca_actions(main_checkout: Path, report: dict[str, Any], plan: Plan) -> list[dict[str, Any]]:
    """Orca's actions, only when Orca is installed and agents open in it (`[terminal] open` is auto or orca)."""
    info = report["orca"]
    if not info.get("installed", True) or report["terminal"]["setting"] not in ("auto", "orca"):
        return []
    if not info.get("ok"):
        plan.warnings.append(f"Orca actions skipped: {info.get('problem')}")
        return []
    actions: list[dict[str, Any]] = []
    if not info.get("repo_registered"):
        actions.append({"id": "repo-add", "command": ["repo", "add", "--path", str(main_checkout)]})
    if not info.get("external_worktrees_shown"):
        actions.append({"id": "show-worktrees", "command": [
            "repo", "set", "--repo", f"path:{main_checkout}", "--external-worktree-visibility", "show"]})
    verb = "update" if info.get("orca_skills_installed") else "install"
    actions.append({"id": f"skills-{verb}", "command": ["skills", verb, "--skill", "orca-cli"], "global": True})
    return actions
