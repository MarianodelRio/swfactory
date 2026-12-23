"""`swfactory doctor` and `swfactory init`: analysis, plan, apply, backups and restore.

`doctor` only reads: it never writes to the repository, to Orca or to an agent's configuration.
"""

from __future__ import annotations

import difflib
import functools
import hashlib
import json
import re
import shlex
import shutil
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from importlib import resources
from pathlib import Path, PurePosixPath
from typing import Any

from swfactory import (
    config,
    facts,
    git,
    language,
    memory,
    models,
    orca,
    spawn,
    system,
    terminals,
    trust,
    workspaces,
)
from swfactory.output import EXIT_PRECONDITION, FactoryError, is_secret_file, mask_secrets
from swfactory.state import TaskStore

NOT_TRUSTED = "does not trust"
TRUST_ID = "trust-"  # the plan items "trust-claude" and "trust-codex", for --exclude
CHECK_KINDS = ("test", "lint", "typecheck", "build")
OTHER_INSTRUCTIONS = (".cursorrules", ".cursor/rules", ".windsurfrules", "GEMINI.md", ".github/copilot-instructions.md")
# Quieter, cheaper sessions: provider -> (file in the repo, the values init proposes there). Claude's go in `env`.
AGENT_SETTINGS: dict[str, tuple[str, dict[str, Any]]] = {
    "claude": (".claude/settings.json", {
        "CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION": "false",
        "CLAUDE_CODE_ENABLE_AWAY_SUMMARY": "0",
        "CLAUDE_CODE_DISABLE_AGENT_PROGRESS_SUMMARIES": "1",
        "CLAUDE_CODE_GOAL_CHECKIN_MINUTES": "0",
        "BASH_MAX_OUTPUT_LENGTH": "12000",
    }),
    "codex": (".codex/config.toml", {
        "tool_output_token_limit": 12000,
        "model_reasoning_summary": "none",
        "model_verbosity": "low",
    }),
}
AGENT_SETTINGS_ID = "agent-settings"  # the plan item's id, for --exclude
# Tool as it appears in a check command -> the arguments that make its output shorter. Suggestions only.
QUIET_FLAGS: dict[str, tuple[str, ...]] = {
    "pytest": ("-q", "--no-header", "-rN", "--tb=short"),
    "ruff check": ("--output-format=concise",),
    "mypy": ("--no-pretty", "--hide-error-context"),
    "npm test": ("--", "--silent"),
    "npm run test": ("--", "--silent"),
    "eslint": ("--format=unix",),
}


def doctor(root: Path, main_checkout: Path) -> dict[str, Any]:
    """Everything `/factory-init` needs to propose a plan , without changes."""
    problems: list[str] = []
    warnings: list[str] = []
    configured = config.load_config(root / ".factory" / "config.toml") if (root / ".factory").is_dir() else None

    projects = facts.projects(root)
    checks = _checks(root, configured)
    github, github_problem = facts.github(root)
    setting = str((configured or config.DEFAULTS)["terminal"]["open"])
    orca_facts = _orca(main_checkout, configured, problems, setting)
    terminal = _terminal(configured, setting, warnings)

    report: dict[str, Any] = {
        "git": {
            "root": str(root),
            "base_branch": _base_branch(main_checkout, configured),
            "branch": git.current_branch(root),
            "pending_changes": len(git.run(["status", "--porcelain"], root).splitlines()),
            "worktrees": [str(p) for p in git.worktree_paths(root)],
        },
        "machine": facts.machine(),
        "orca": orca_facts,
        "terminal": terminal,
        "agents": {agent: trust.installed(agent) for agent in config.AGENT_NAMES},
        "gh": git.gh_state(root),
        "stack": _stack(root, projects),
        "projects": projects,
        "commands": facts.commands(root, projects),
        "checks": checks,
        "ci": sorted(p.relative_to(root).as_posix() for p in (root / ".github" / "workflows").glob("*.y*ml")),
        "ci_jobs": facts.ci_jobs(root),
        "ci_parallel_tests": facts.ci_parallel_tests(root, checks.get("test")),
        "compose": facts.compose(root, projects),
        "worktree_hooks": facts.worktree_hooks(root),
        "github": github,
        "instructions": _instructions(root),
        "factory": {"installed": configured is not None},
        "detected_adr_location": _adr_location(root, configured),
    }
    # Whether the repository uses GitHub code scanning (true, false, or null when it cannot be known): the
    # `[git] code_scanning` decision is asked only when it does.
    report["git"]["code_scanning"] = (git.code_scanning_enabled(root, 30)
                                      if report["gh"]["authenticated"] else None)
    if not any(report["agents"].values()):
        warnings.append("no agent was found (claude, codex or agy): install one, or check that it is on PATH")
    if configured is not None and not configured["checks"]:
        warnings.append("[checks] is empty in .factory/config.toml: a task needs at least one to finish")
    report["trust"] = _trust(main_checkout, terminal, warnings)
    report["agent_settings"] = _agent_settings(root, configured, report["agents"])
    report["quiet_checks"] = {kind: {"command": command, "quiet": quiet}
                              for kind, command in report["checks"].items() if (quiet := quiet_command(command))}
    if configured is None and any(v == "ask" for v in report["checks"].values()):
        warnings.append("some check commands were not found: ask the person for them")
    if github_problem:
        warnings.append(github_problem if github else f"GitHub settings were not read: {github_problem}")
    warnings += _old_model_key_warnings(configured)
    if orca_facts["installed"]:  # the catalog of an Orca no longer used is stale
        warnings += models.unlisted_models(configured, Path.home(), config.MODEL_ROLES)
    warnings += _old_review_key_warnings(configured)
    warnings += _agents_mcp_warning(configured)
    warnings += _antigravity_effort_warnings(configured)
    warnings += _permission_warnings(root)
    warnings += _stale_references(root)
    warnings += _shared_test_environment_warning(root)
    warnings += _verify_ready_warning(root)
    warnings += _check_command_warnings(root)
    warnings += _skill_drift_warnings(root)
    report["problems"] = problems
    report["warnings"] = warnings
    return report


def _base_branch(main_checkout: Path, configured: dict[str, Any] | None) -> str | None:
    """The base branch swfactory will use, or None when it cannot be told yet."""
    try:
        return workspaces.base_branch(main_checkout, ((configured or {}).get("git") or {}).get("base"))
    except FactoryError:
        return None


def _orca(main_checkout: Path, configured: dict[str, Any] | None, problems: list[str], setting: str) -> dict[str, Any]:
    """Orca's facts. Orca is optional: that it is missing or stopped is a problem only when
    `[terminal] open` is `orca`."""
    min_version = (configured or config.DEFAULTS)["orca"]["min_version"]
    if not orca.installed():
        if setting == "orca":
            problems.append("Orca: Orca is not installed or `orca` is not on PATH (`[terminal] open` is \"orca\")")
        return {"ok": False, "installed": False, "problem": "Orca is not installed"}
    try:
        info = orca.check(min_version)
    except FactoryError as exc:
        if setting == "orca":
            problems.append(f"Orca: {exc.message}")
        return {"ok": False, "installed": True, "problem": exc.message}
    result: dict[str, Any] = {"ok": True, "installed": True, "version": info["version"]}
    result["repo_registered"], result["external_worktrees_shown"] = False, False
    try:
        repo = orca.run(["repo", "show", "--repo", f"path:{main_checkout}"])["repo"]
        result["repo_registered"] = True
        result["external_worktrees_shown"] = repo.get("externalWorktreeVisibility") == "show"
    except (FactoryError, AttributeError):
        pass  # not registered
    try:
        skills = orca.run(["skills", "installed"])["skills"]
        result["orca_skills_installed"] = any(s.get("name") == "orca-cli" for s in skills)
    except (FactoryError, KeyError, TypeError):
        result["orca_skills_installed"] = None
    return result


def _terminal(configured: dict[str, Any] | None, setting: str, warnings: list[str]) -> dict[str, Any]:
    """Where agents will open: the setting and what it resolves to now (`opener`: orca, a terminal's
    name or manual; None when the setting cannot be met)."""
    min_version = str((configured or config.DEFAULTS)["orca"]["min_version"])
    try:
        found = spawn.resolve(setting, min_version)
    except FactoryError as exc:
        if exc.code == "terminal_unavailable" or setting != "orca":
            warnings.append(f"[terminal] open = \"{setting}\" cannot be met here: {exc.message}")
        return {"setting": setting, "opener": None, "problem": exc.message}
    return {"setting": setting, "opener": found.name, "label": terminals.LABELS.get(found.name, found.name)}


def _trust(main_checkout: Path, terminal: dict[str, Any], warnings: list[str]) -> dict[str, Any]:
    """For each installed agent, whether it trusts the main checkout (so it does not ask on its first
    launch there) in each of its configuration files: the person's own and, when Orca is where agents
    open, each Orca account's."""
    accounts = orca.accounts() if terminal.get("opener") == "orca" else {}
    found: dict[str, Any] = {}
    for agent in config.AGENT_NAMES:
        files = []
        for target in trust.targets(main_checkout, accounts, (agent,)):
            checked, problem = trust.check(target)
            files.append({"file": str(target.file), "key": target.key, "state": checked,
                          **({"problem": problem} if problem else {})})
        if not files:
            continue
        states = {f["state"] for f in files}
        state = (trust.UNREADABLE if trust.UNREADABLE in states else
                 trust.UNTRUSTED if trust.UNTRUSTED in states else trust.TRUSTED)
        found[agent] = {"state": state, "files": files, "fix": trust.fix_hint(agent, main_checkout)}
        if state == trust.UNTRUSTED:
            warnings.append(f"{agent} {NOT_TRUSTED} this repository yet, so its first launch asks about it: "
                            f"{found[agent]['fix']}")
        for item in files:
            if item["state"] == trust.UNREADABLE:
                warnings.append(f"trust of {agent} not checked: {item['problem']}")
    return found


def _stack(root: Path, projects: list[dict[str, Any]]) -> list[str]:
    """Stacks shown by the root's manifests (tracked or not) or by any project's."""
    markers = {"python": ("pyproject.toml", "setup.py", "requirements.txt"), "node": ("package.json",),
               "go": ("go.mod",), "rust": ("Cargo.toml",)}
    found = {name for name, files in markers.items() if any((root / f).exists() for f in files)}
    found.update(name for project in projects for name in project["stack"])
    return [name for name in facts.STACKS if name in found]


def _checks(root: Path, configured: dict[str, Any] | None) -> dict[str, str]:
    """Check commands from the config, package.json, pyproject.toml or the Makefile; "ask" if
    there is no evidence."""
    team = {name: check["command"] for name, check in (configured or {}).get("checks", {}).items()}
    sources = [team, _node_checks(root), _python_checks(root),
               _make_checks(root)]
    return {kind: next((s[kind] for s in sources if kind in s), "ask") for kind in CHECK_KINDS}


def _node_checks(root: Path) -> dict[str, str]:
    path = root / "package.json"
    if not path.exists():
        return {}
    try:
        scripts = json.loads(path.read_text(encoding="utf-8")).get("scripts", {})
    except (json.JSONDecodeError, AttributeError):
        return {}
    runner = "pnpm" if (root / "pnpm-lock.yaml").exists() else "yarn" if (root / "yarn.lock").exists() else "npm"
    return {kind: f"{runner} run {kind}" for kind in CHECK_KINDS if kind in scripts}


def _python_checks(root: Path) -> dict[str, str]:
    path = root / "pyproject.toml"
    if not path.exists():
        return {}
    try:
        tools = tomllib.loads(path.read_text(encoding="utf-8")).get("tool", {})
    except tomllib.TOMLDecodeError:
        return {}
    found = {}
    if "pytest" in tools:
        found["test"] = "pytest"
    if "ruff" in tools:
        found["lint"] = "ruff check ."
    if "mypy" in tools:
        found["typecheck"] = "mypy src" if (root / "src").is_dir() else "mypy ."
    return found


def _make_checks(root: Path) -> dict[str, str]:
    path = root / "Makefile"
    if not path.exists():
        return {}
    targets = set(re.findall(r"^([A-Za-z][\w-]*):", path.read_text(encoding="utf-8"), re.MULTILINE))
    return {kind: f"make {kind}" for kind in CHECK_KINDS if kind in targets}


def quiet_command(command: str) -> str | None:
    """`command` with the quiet arguments of the tool it names that it does not set yet, or None."""
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    options = {word.split("=")[0] for word in words}
    for tool, flags in QUIET_FLAGS.items():
        names = tool.split()
        if any(words[i:i + len(names)] == names for i in range(len(words))):
            extra = [flag for flag in flags if flag.split("=")[0] not in options]
            return " ".join([command, *extra]) if extra and extra != ["--"] else None
    return None


def _agent_settings(root: Path, configured: dict[str, Any] | None, installed: dict[str, bool | None]) -> dict[str, Any]:
    """The recorded decision and, for each provider the config names (else each installed one), which
    of the proposed values its settings file has, lacks or sets differently."""
    cfg = configured or config.DEFAULTS
    used = {cfg["agents"]["lead"], cfg["agents"]["reviewer"], *cfg["models"]}
    providers = [a for a in config.AGENT_NAMES if a in used] or [a for a in config.AGENT_NAMES if installed.get(a)]
    providers = [a for a in providers if a in AGENT_SETTINGS]  # Antigravity has no settings file per repository
    found: dict[str, Any] = {}
    for agent in providers:
        path, wanted = AGENT_SETTINGS[agent]
        state: dict[str, Any] = {"file": path, "present": [], "missing": [], "different": {}}
        found[agent] = state
        try:
            text = _read(root, path) or ""
            current = json.loads(text or "{}").get("env", {}) if agent == "claude" else tomllib.loads(text)
            if not isinstance(current, dict):
                raise TypeError("env is not an object")
        except (ValueError, AttributeError, TypeError) as exc:
            state["invalid"] = str(exc)
            continue
        for key, value in wanted.items():
            if key not in current:
                state["missing"].append(key)
            elif str(current[key]) == str(value):
                state["present"].append(key)
            else:
                state["different"][key] = current[key]
    return {"record": (configured or {}).get("init", {}).get("agent_settings", "propose"), "providers": found}


def _instructions(root: Path) -> dict[str, Any]:
    skills = []
    for base in SKILL_BASES:
        if (root / base).is_dir():
            skills += sorted(p.relative_to(root).as_posix() for p in (root / base).iterdir() if p.is_dir())
    return {
        "agents_md": (root / "AGENTS.md").exists(),
        "claude_md": (root / "CLAUDE.md").exists(),
        "readme": any((root / name).exists() for name in ("README.md", "README.rst", "README")),
        "docs": _doc_files(root),
        "skills": skills,
        "other": [name for name in OTHER_INSTRUCTIONS if (root / name).exists()],
        "migrate": _migration(root),
    }


def _migration(root: Path) -> list[dict[str, str]]:
    """What another workflow left in the repository: instruction files, skills, agents and commands
    of other setups, task or progress trackers, and a docs index under another name. The agent reads
    each one and proposes keeping it, moving what is worth keeping into AGENTS.md or docs/ and
    deleting it, or turning pending work into designs."""
    found: list[dict[str, str]] = []
    for path in OTHER_INSTRUCTIONS:
        if (root / path).is_file():
            found.append({"path": path, "kind": "instructions"})
    for base in SKILL_BASES:
        if (root / base).is_dir():
            found += [{"path": p.relative_to(root).as_posix(), "kind": "skill"} for p in sorted((root / base).iterdir())
                      if p.is_dir() and not p.name.startswith("factory-")]
    for base in TOOL_DIRS:
        folder = root / base
        if folder.is_dir():
            kind = "agent" if base.endswith("agents") else "command" if "rules" not in base else "instructions"
            found += [{"path": p.relative_to(root).as_posix(), "kind": kind} for p in sorted(folder.rglob("*"))
                      if p.is_file()]
    found += [{"path": name, "kind": "tracker"} for name in TRACKERS if (root / name).is_file()]
    for base in TRACKER_DIRS:
        if (root / base).is_dir():
            found += [{"path": p.relative_to(root).as_posix(), "kind": "tracker"}
                      for p in sorted((root / base).rglob("*.md"))]
    if (root / "docs/README.md").is_file():
        found.append({"path": "docs/README.md", "kind": "docs-index"})
    return found


# A loose, best-effort look for decision records kept outside docs/decisions/: a folder under docs/
# with at least ADR_MIN_FILES Markdown files named like a numbered record (`0001-x.md`, `ADR-001-x.md`)
# whose text has a decision-record heading or bold label. It only proposes; the person confirms.
ADR_MIN_FILES = 2
ADR_NAME = re.compile(r"^(?:adr[-_]?)?\d", re.IGNORECASE)
ADR_MARKER = re.compile(r"^\s*(?:#{1,6}\s*|[*_]{2})(?:status|estado|decision|decisi[oó]n|context|contexto|"
                        r"consequences|consecuencias)\b", re.IGNORECASE | re.MULTILINE)
ADR_STATUS_LINE = re.compile(r"^\s*[*_]*(?:status|estado)[*_]*\s*:", re.IGNORECASE | re.MULTILINE)
# Written to [docs.adr] as given: memory.check compiles it without flags, so the flags go inline.
ADR_SUPERSEDED = (r"(?im)^\s*[*_]*(?:status|estado)[*_]*\s*:[*_\s]*"
                  r"(?:superseded|deprecated|replaced|sustituid|reemplazad|obsolet)")
ADR_ID = "docs.adr"  # the plan item's id, for --exclude


def _adr_location(root: Path, configured: dict[str, Any] | None) -> dict[str, Any] | None:
    """A folder under docs/ (other than docs/decisions/) that already holds decision records, as a
    `[docs.adr]` candidate; None when the repo configured `[docs.adr]` or has no such folder."""
    if configured is not None and configured["docs"]["adr"]:
        return None
    docs = root / "docs"
    if not docs.is_dir():
        return None
    best: tuple[str, list[Path]] | None = None
    for folder in sorted([docs, *(p for p in docs.rglob("*") if p.is_dir())]):
        relative = folder.relative_to(root).as_posix()
        if relative == "docs/decisions" or relative.startswith("docs/decisions/"):
            continue
        records = [p for p in sorted(folder.glob("*.md")) if p.is_file() and ADR_NAME.match(p.name)
                   and ADR_MARKER.search(p.read_text(encoding="utf-8", errors="replace"))]
        if len(records) >= ADR_MIN_FILES and (best is None or len(records) > len(best[1])):
            best = (relative, records)
    if best is None:
        return None
    relative, records = best
    prefixed = sum(1 for p in records if p.name.lower().startswith("adr")) * 2 > len(records)
    candidate: dict[str, Any] = {
        "id": ADR_ID, "dir": relative,
        "filename_regex": r"(?i)^adr[-_]?(\d+)[-_.].*\.md$" if prefixed else r"^(\d+)[-_.].*\.md$",
        "files": [p.relative_to(root).as_posix() for p in records],
    }
    if any(ADR_STATUS_LINE.search(p.read_text(encoding="utf-8", errors="replace")) for p in records):
        candidate["superseded_marker"] = ADR_SUPERSEDED
    return candidate


def _permission_warnings(root: Path) -> list[str]:
    """Claude Code settings that skip permission prompts (then approval rests on the skills' rules)."""
    warnings = []
    for path in (root / ".claude/settings.json", root / ".claude/settings.local.json",
                 Path.home() / ".claude/settings.json"):
        try:
            mode = json.loads(path.read_text(encoding="utf-8")).get("permissions", {}).get("defaultMode")
        except (OSError, json.JSONDecodeError, AttributeError):
            continue
        if mode == "bypassPermissions":
            warnings.append(f"{path} skips permission prompts: approving then rests only on the skills' rules")
    return warnings


# Names that older versions wrote into a repository's instructions, and what replaced them.
STALE_NAMES = (
    (re.compile(r"/factory-implement\b"), "/factory-implement", "/factory-build"),
    (re.compile(r"`factory (?:task|design|board|doctor|init|status)\b"), "the `factory` command", "`swfactory`"),
)


def _old_model_key_warnings(configured: dict[str, Any] | None) -> list[str]:
    keys = config.old_model_keys(configured) if configured else []
    if not keys:
        return []
    return [f"{', '.join(keys)}: models are now set per provider in [models.<agent>]; /factory-init moves them "
            "(one with no agent in agents.lead or agents.reviewer is ignored: move it by hand)"]


def _old_review_key_warnings(configured: dict[str, Any] | None) -> list[str]:
    keys = [f"review.{key}" for key in config.OLD_REVIEW_KEYS if key in (configured or {}).get("review", {})]
    if not keys:
        return []
    return [f"{', '.join(keys)}: the review is now one `review.mode`; /factory-init replaces them with it"]


def _agents_mcp_warning(configured: dict[str, Any] | None) -> list[str]:
    if configured is None or configured["agents"]["mcp"] == "all":
        return []
    lead = configured["agents"].get("lead", "")
    reviewer = configured["agents"].get("reviewer", "")
    other_models = any(p in configured.get("models", {}) for p in ("codex", "antigravity"))
    if lead == "claude" and reviewer in ("", "claude") and not other_models:
        return []
    return ["agents.mcp only applies to Claude Code; Codex and Antigravity ignore it"]


def _antigravity_effort_warnings(configured: dict[str, Any] | None) -> list[str]:
    if configured is None:
        return []
    table = configured.get("models", {}).get("antigravity", {})
    if not isinstance(table, dict):
        return []
    return [f"{role}: Antigravity ignores effort; the model's default is used"
            for role in config.MODEL_ROLES if str(table.get(f"{role}_effort") or "").strip()]


def _stale_references(root: Path) -> list[str]:
    """Instructions and docs that still name a renamed skill or command. Decisions are history
    and are not checked."""
    files = [root / name for name in ("AGENTS.md", "CLAUDE.md", "README.md")]
    files += sorted(p for p in (root / "docs").rglob("*.md") if "decisions" not in p.relative_to(root).parts)
    warnings = []
    for file in files:
        try:
            text = file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for pattern, old, new in STALE_NAMES:
            if pattern.search(text):
                warnings.append(f"{file.relative_to(root).as_posix()} still mentions {old}: it is now {new}")
    return warnings


def _check_command_warnings(root: Path) -> list[str]:
    """`[checks]` and `[verify] ready` commands that can never run, since they run without a shell."""
    loaded = config.load_config(root / ".factory" / "config.toml")
    commands = {f"checks.{name}": check for name, check in loaded["checks"].items()}
    if "ready" in loaded["verify"]:
        commands["verify.ready"] = loaded["verify"]["ready"]
    warnings = [f"{key} {reason}" for key, check in commands.items()
                if (reason := system.shell_only(check["command"]))]
    warnings += [f"{key}.quick {reason}" for key, check in commands.items()
                 if check.get("quick") and (reason := system.shell_only(check["quick"]))]
    return warnings


# Doctor's file-reading warnings by fixed category. Public, so `swfactory report` can count them
# per category without reaching into private helpers (their messages hold paths: free text).
DOCTOR_FILE_CHECKS: dict[str, Callable[[Path], list[str]]] = {
    "permission_prompts_skipped": _permission_warnings,
    "stale_reference": _stale_references,
    "check_commands": _check_command_warnings,
}


COMPOSE_DIRS = (".", "deploy", "deploy/compose", "docker", "infra", "ops")
DATASTORE_WORD = r"(?:postgres|mysql|mariadb|mongo|redis)"
DATASTORE_SERVICE = re.compile(
    rf"^\s*{DATASTORE_WORD}[\w-]*:\s*$|^\s*image:\s*\S*{DATASTORE_WORD}", re.IGNORECASE | re.MULTILINE
)
ISOLATION_HINT = re.compile(r"(?i)testcontainers|pgtestdb|pg[-_]?template")


def _shared_test_environment_warning(root: Path) -> list[str]:
    """A loose, best-effort signal only: a Compose file with what looks like a long-lived
    datastore service, and no sign (in the usual dependency manifests) that tests provision
    their own isolated instance, nor an Orca setup hook that prepares each worktree. This never
    claims the tests actually depend on that shared service, only that it is worth a person
    looking — `/factory-design` is where the actual evidence, risk and a decoupling approach (if
    warranted) would be worked out; this only flags the raw fact, the same way other `doctor()`
    warnings do."""
    compose = [p for d in COMPOSE_DIRS for p in sorted((root / d).glob("*compose*.y*ml")) if p.is_file()]
    if not any(_looks_like_datastore(p) for p in compose) or facts.worktree_hooks(root)["setup"]:
        return []
    manifests = [root / name for name in ("pyproject.toml", "package.json", "requirements.txt", "go.mod")]
    if any(ISOLATION_HINT.search(p.read_text(encoding="utf-8", errors="replace")) for p in manifests if p.is_file()):
        return []
    return ["a Compose service here looks like a long-lived datastore, with no sign (in the usual "
            "dependency files) that tests provision their own isolated instance: if your checks "
            "depend on that shared service, consider a /factory-design to look at decoupling them "
            "(e.g. an ephemeral per-task database cloned from a migrated template) before running "
            "several tasks on it concurrently"]


def _verify_ready_warning(root: Path) -> list[str]:
    """A shared datastore, no setup hook and no `[verify] ready`: a stopped service would read as
    a failing check."""
    if (not _shared_test_environment_warning(root)  # which is empty when there is a setup hook
            or "ready" in config.load_config(root / ".factory" / "config.toml")["verify"]):
        return []
    return ["[verify] ready is not set: if your checks need that Compose datastore, set it to a command that "
            "fails when the datastore is down (e.g. `make db-ready`), so `task verify` says the environment "
            "is not ready instead of reporting a failed check"]


def _looks_like_datastore(path: Path) -> bool:
    try:
        return bool(DATASTORE_SERVICE.search(path.read_text(encoding="utf-8", errors="replace")))
    except OSError:
        return False


MAX_EXAMPLES = 5


def _skill_drift_warnings(root: Path) -> list[str]:
    """Installed Factory skills that don't match this CLI: at most one warning for the older (or
    missing) files, one for the newer ones and one for those edited by hand."""
    if not any((root / base).is_dir() for base in SKILL_BASES):
        return []
    path = root / ".factory" / "config.toml"
    recorded = config.load_config(path).get("templates", {}) if (root / ".factory").is_dir() else {}
    files = skill_files_status(root, recorded)
    if all(f.missing for f in files):  # only other skills here: the Factory is not installed
        return []
    readable = [f for f in files if not f.unreadable]
    kept = [f for f in readable if not f.customized]
    cases = (
        ([f for f in kept if f.installed is None or f.installed < f.shipped],
         "older than this swfactory ships, or missing: run /factory-init with no task in progress "
         "(from the base branch, or a branch from it if the base branch requires PRs; running tasks "
         "keep their own copy)"),
        ([f for f in kept if f.installed is not None and f.installed > f.shipped],
         "newer than this swfactory ships: this swfactory is older than the repository's skills, "
         "upgrade it (uv tool upgrade swfactory)"),
        ([f for f in readable if f.customized],
         "customized: /factory-init won't overwrite them, review them by hand"),
    )
    return [f"{len(drifted)} Factory skill file(s) {what}. For example: "
            + "; ".join(_describe(f) for f in drifted[:MAX_EXAMPLES])
            for drifted, what in cases if drifted]


def _describe(file: SkillFile) -> str:
    installed = "missing" if file.missing else "no mark" if file.installed is None else f"@{file.installed}"
    return f"{file.path} {installed}, shipped @{file.shipped}"


DOCTOR_FILE_CHECKS |= {"shared_test_environment": _shared_test_environment_warning,
                       "verify_ready_unset": _verify_ready_warning, "skills_outdated": _skill_drift_warnings}


# --- init: plan, apply, restore -------------------------------------------------

SKILL_BASES = (".claude/skills", ".agents/skills")
# Roles each skill reads; a managed review carries the reviewer's role in its launch prompt.
SKILL_ROLES = {"factory-design": ("designer", "design_critic"),
               "factory-build": ("lead", "planner"),
               "factory-quick": ("reviewer",)}
ASK_RULES = ["Bash(swfactory design approve:*)", "Bash(swfactory design reject:*)"]
CODEX_RULES = ".codex/rules/factory.rules"  # Codex's equivalent of ASK_RULES
# Antigravity's equivalent: a hook that makes it ask the person (the engine answers `agent-event`). The file is the
# team's too, so init merges this one entry and leaves the rest, as it does with `.claude/settings.json`.
ANTIGRAVITY_HOOKS = ".agents/hooks.json"
ANTIGRAVITY_HOOK_NAME = "swfactory-approvals"
ANTIGRAVITY_HOOK: dict[str, Any] = {"PreToolUse": [{"matcher": "run_command", "hooks": [
    {"type": "command", "command": "swfactory agent-event antigravity.PreToolUse", "timeout": 10}]}]}
GITIGNORE_LINE = ".factory/state/"
SMALL_REPO_FILES = 30
DOCS_SMALL = ("conventions.md",)
DOCS_NORMAL = ("index.md", "product.md", "architecture.md", "conventions.md", "working-agreements.md",
               "decisions/index.md")
# Renamed in 2.0: the index of decisions is docs/decisions/index.md (a README is for people).
OLD_DECISIONS_INDEX = "docs/decisions/README.md"
# Other workflows a repository may have, offered for migration: instruction files, skills, agents
# and commands of other setups, and task or progress trackers.
TRACKERS = ("TODO.md", "TODO", "ROADMAP.md", "PLAN.md", "PLANS.md", "STATUS.md", "PROGRESS.md", "BACKLOG.md",
            "TASKS.md", "NOTES.md")
TRACKER_DIRS = ("tasks", "plans", "todo", ".tasks", "docs/plans", "docs/tasks", "docs/roadmap")
TOOL_DIRS = (".claude/agents", ".claude/commands", ".codex/prompts", ".cursor/rules")
DELETABLE_SUFFIXES = (".md", ".mdc", ".rst")
# Folders of other workflows whose files (any kind) /factory-init may delete when the person agrees;
# never the Factory's own skills.
MIGRATION_ROOTS = tuple(f"{base}/" for base in (*TOOL_DIRS, *TRACKER_DIRS)) + tuple(
    f"{base}/" for base in SKILL_BASES)
# Never deleted or modified by init: approved designs, working agreements and the decisions (see
# `_is_decision`, since a repo says where it keeps them).
PROTECTED = (".factory/", "docs/working-agreements.md")
# The [templates] header (maybe with a comment) and its `"path" = "hash"` lines.
TEMPLATES_SECTION = re.compile(r'^[ \t]*\[templates\][^\n]*\n(?:[ \t]*(?:"[^"\n]*"[ \t]*=[^\n]*)?\n?)*', re.MULTILINE)
MARK = re.compile(r"<!-- factory-template: ([\w./-]+)@(\d+) -->")
CONFIG_PATH = ".factory/config.toml"
# Tables of `config.DEFAULTS` whose scalar keys an existing config gets when it lacks them.
RECONCILED_TABLES = ("orca", "terminal", "review", "git", "language", "board", "agents", "verify")
UNWRITTEN_KEYS = {("agents", "mcp"), ("git", "code_scanning")}  # written only when chosen: the default needs no line


@dataclass(frozen=True)
class Workaround:
    """Something a repository did to get around a swfactory limit that `since` removed."""

    id: str
    since: str
    detect: Callable[[Path, dict[str, Any]], str | None]  # (root, loaded config) -> evidence
    advice: str


def _shell_wrapped_checks(root: Path, loaded: dict[str, Any]) -> str | None:
    """Checks (and `[verify] ready`) written as `bash -c '…'` or `sh -c '…'`."""
    commands = {f"checks.{name}": check["command"] for name, check in loaded["checks"].items()}
    if "ready" in loaded["verify"]:
        commands["verify.ready"] = loaded["verify"]["ready"]["command"]
    found = []
    for key, command in commands.items():
        try:
            words = shlex.split(command)
        except ValueError:
            continue
        if not words or PurePosixPath(words[0]).name not in ("bash", "sh"):
            continue
        # Only the shell's own options, before its first operand, make it a wrapper.
        for word in words[1:]:
            if not word.startswith("-"):
                break
            if re.fullmatch(r"-[A-Za-z]*c", word):
                found.append(f"{key} = {json.dumps(command)}")
                break
    return "; ".join(found) or None


# Suggestions only: `init` never rewrites what these point at.
WORKAROUNDS = (
    Workaround(
        id="shell-wrapped-check", since="3.5.0", detect=_shell_wrapped_checks,
        advice='a check can name its folder, `{ command = "…", cwd = "…" }`: use that, or a Makefile '
               "target for several steps, instead of wrapping the command in a shell",
    ),
)


def _obsolete(root: Path, loaded: dict[str, Any]) -> list[dict[str, str]]:
    return [{"id": w.id, "since": w.since, "evidence": mask_secrets(evidence), "advice": w.advice}
            for w in WORKAROUNDS if (evidence := w.detect(root, loaded))]


def _template(path: str) -> str:
    return resources.files("swfactory").joinpath(f"templates/{path}").read_text(encoding="utf-8")


@dataclass(frozen=True)
class SkillFile:
    """One shipped skill file in one skills folder of a repository, against this CLI's template."""

    path: str
    shipped: int
    installed: int | None = None  # its mark; None if it is missing, unreadable or has none
    missing: bool = False
    unreadable: bool = False
    customized: bool = False  # edited by hand: `init` keeps it (the same rule as `build_plan`)


def skill_files_status(root: Path, recorded: Mapping[str, str] | None = None) -> list[SkillFile]:
    """Every marked skill file this CLI ships, in each of `SKILL_BASES`, as it is in the repository.
    `recorded` is `[templates]` from the config: the hashes `init` installed."""
    recorded = recorded or {}
    found = []
    for rel, template in _skill_files().items():
        mark = MARK.search(template)
        if not mark:
            continue
        shipped = int(mark.group(2))
        for base in SKILL_BASES:
            path = f"{base}/{rel}"
            file = root / path
            try:
                if not file.is_file():
                    found.append(SkillFile(path, shipped, missing=True))
                    continue
                text = file.read_text(encoding="utf-8", errors="ignore")
            except (OSError, ValueError):
                found.append(SkillFile(path, shipped, unreadable=True))
                continue
            customized = text != template and recorded.get(path) != _sha(text)
            installed = MARK.search(text)
            found.append(SkillFile(path, shipped, int(installed.group(2)) if installed else None,
                                   customized=customized))
    return found


@functools.cache
def _skill_files() -> dict[str, str]:
    """Relative path inside a skills folder -> content, for the skills and what they reference.
    Read once per process: the templates do not change while it runs, and callers do not modify it."""
    files: dict[str, str] = {}
    base = resources.files("swfactory").joinpath("templates/skills")
    for skill in sorted(p.name for p in base.iterdir() if p.is_dir()):
        stack = [(base.joinpath(skill), skill)]
        while stack:
            folder, rel = stack.pop()
            for entry in folder.iterdir():
                if entry.is_dir():
                    stack.append((entry, f"{rel}/{entry.name}"))
                elif entry.name.endswith(".md"):
                    files[f"{rel}/{entry.name}"] = entry.read_text(encoding="utf-8")
    for skill, roles in SKILL_ROLES.items():
        for role in roles:
            files[f"{skill}/references/roles/{role}.md"] = _template(f"roles/{role}.md")
    files["factory-design/references/design-template.md"] = _template("design/design.md")
    files["factory-build/references/adr-template.md"] = _template("docs/decisions/adr.md")
    return dict(sorted(files.items()))


def _sha(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _diff(path: str, old: str, new: str) -> str:
    return "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), f"a/{path}", f"b/{path}"))


def _read(root: Path, path: str) -> str | None:
    file = root / path
    return file.read_text(encoding="utf-8") if file.is_file() else None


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
        old = _read(root, path)
        if old == new:
            return
        self.writes[path] = new
        if old is None:
            self.create.append({"path": path})
        else:
            self.modify.append({"path": path, "reason": reason, "diff": _diff(path, old, new)})

    def data(self) -> dict[str, Any]:
        body = {"create": self.create, "modify": self.modify, "delete": self.delete, "respect": self.respect,
                "migrate": self.migrate, "detected_adr_location": self.detected_adr_location,
                "agent_settings": self.agent_settings, "customized": self.customized, "config": self.config,
                "obsolete": self.obsolete, "orca": self.orca, "terminal": self.terminal, "trust": self.trust,
                "workspaces": self.workspaces, "warnings": self.warnings}
        fingerprint = json.dumps([body, self.writes, self.tracked, self.deleted_content, self.workspace_writes],
                                 sort_keys=True)
        return {"plan_id": hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()[:12], **body}


def build_plan(root: Path, main_checkout: Path, deletes: list[tuple[str, str]], use_candidate: bool = True,
               use_agent_settings: bool = True, report: dict[str, Any] | None = None) -> Plan:
    """What `/factory-init` would do in this repo, without changing anything. A detected `[docs.adr]`
    candidate counts as the repo's setting unless `use_candidate` is False (the person excluded it);
    `use_agent_settings` is the same for the agent settings. `report` is a doctor report the caller
    already has for this repo."""
    report = report or doctor(root, main_checkout)
    configured = config.load_config(root / ".factory" / "config.toml") if (root / ".factory").is_dir() else None
    recorded: dict[str, str] = dict((configured or {}).get("templates", {}))
    plan = Plan()
    plan.report, plan.recorded = report, recorded
    plan.migrate = report["instructions"]["migrate"]
    plan.detected_adr_location = [report["detected_adr_location"]] if report["detected_adr_location"] else []
    candidate = report["detected_adr_location"] if use_candidate else None
    plan.adr = candidate or (configured or config.DEFAULTS)["docs"]["adr"]
    plan.adr_dir = memory.adr_dir(plan.adr)
    plan.language = (configured or config.DEFAULTS)["language"]["artifacts"]
    plan.terminal = report["terminal"]
    plan.trust = _trust_items(report)
    plan.warnings = [w for w in report["warnings"] if not (plan.trust and f" {NOT_TRUSTED} " in w)] + [
        f"Codex asks before approve/reject through {CODEX_RULES} (a prompt rule): "
        "it loads only if this project is trusted in Codex"
    ]

    installed = {f"{base}/{rel}": content for rel, content in _skill_files().items() for base in SKILL_BASES}
    installed[CODEX_RULES] = _template("codex/factory.rules")
    for path, content in installed.items():
        current = _read(root, path)
        if current is None or current == content or recorded.get(path) == _sha(current):
            plan.write(root, path, content, "update to the current Factory template")
            plan.tracked[path] = _sha(content)
        else:
            plan.customized.append({"path": path, "diff": _diff(path, current, content)})

    _docs(root, plan)
    _deletions(root, plan, deletes)
    _settings(root, plan, _missing_agent_settings(plan) if use_agent_settings else {})
    _antigravity_hooks(root, plan)
    gitignore = _read(root, ".gitignore")
    if gitignore is None or GITIGNORE_LINE not in gitignore.splitlines():
        text = (gitignore or "") + ("" if not gitignore or gitignore.endswith("\n") else "\n") + GITIGNORE_LINE + "\n"
        plan.write(root, ".gitignore", text, "ignore the Factory's local state")
    adr = plan.detected_adr_location[0] if plan.detected_adr_location else None
    current = _read(root, CONFIG_PATH)
    if current is not None:
        moved_body, moved = _move_model_keys(_without_templates(current))
        _, added, by_hand = _add_missing_keys(moved_body)
        plan.config = moved + added
        if by_hand:
            plan.warnings.append(f"{CONFIG_PATH} lacks {', '.join(by_hand)}, which could not be inserted "
                                 "safely: add them by hand")
    plan.obsolete = _obsolete(root, config.load_config(root / CONFIG_PATH))
    text = _config_text(root, report, plan.tracked, adr)
    plan.write(root, CONFIG_PATH, text, "add missing keys, record the version and template hashes")
    plan.orca = _orca_actions(root, main_checkout, report, plan)
    customized = {c["path"] for c in plan.customized}
    _task_workspaces(main_checkout, {p: c for p, c in installed.items() if p not in customized}, plan)
    return plan


# Task states whose workspace may still get a lead agent (by rework, recover or a relaunch).
WORKSPACE_STATES = ("in_progress", "in_review", "blocked", "interrupted", "to_merge")
WORKSPACE_COMMIT = "Update the Factory skills to the current templates (swfactory init)"


def _task_workspaces(main_checkout: Path, skills: dict[str, str], plan: Plan) -> None:
    """Each live task workspace whose Factory skills differ from the current templates: the files to
    write and the retired skills to delete there, committed on its branch on apply."""
    store = TaskStore(main_checkout / ".factory" / "state")
    shipped = {path.split("/")[2] for path in skills if path.startswith(SKILL_BASES)}
    for record_path in sorted((main_checkout / ".factory" / "state").glob("CHG-*.json")):
        record = store.read_task(record_path.stem)
        if not record or record.get("state") not in WORKSPACE_STATES or not record.get("workspace"):
            continue
        workspace = workspaces.path_of(record["workspace"])
        if not workspace.is_dir() or workspace.resolve() == main_checkout.resolve():
            continue
        writes = {path: content for path, content in skills.items() if _read(workspace, path) != content}
        retired = sorted(file.relative_to(workspace).as_posix() for base in SKILL_BASES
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


def _update_workspaces(plan: Plan, excluded: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """Write the current skills in each planned task workspace and commit only those paths."""
    results: list[dict[str, Any]] = []
    warnings: list[str] = []
    for item in plan.workspaces:
        if excluded(item["id"]) or excluded(item["task"]):
            continue
        workspace = Path(item["path"])
        try:
            for path, content in plan.workspace_writes[item["task"]].items():
                target = workspace / safe_path(workspace, path)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8", newline="\n")
            for path in item["delete"]:
                (workspace / safe_path(workspace, path)).unlink(missing_ok=True)
                _remove_empty_parents(workspace, Path(path).parent)
            commit = git.commit_paths(item["write"] + item["delete"],
                                     language.text(plan.language, WORKSPACE_COMMIT), workspace)
            results.append({"task": item["task"], "ok": True, "commit": commit})
        except (FactoryError, OSError) as exc:
            message = exc.message if isinstance(exc, FactoryError) else str(exc)
            results.append({"task": item["task"], "ok": False, "error": message})
            warnings.append(f"the skills of the workspace of {item['task']} were not updated: {message}")
    return results, warnings


def _docs(root: Path, plan: Plan) -> None:
    _agents_section(root, plan)
    # A repo that keeps its decisions elsewhere gets no default index, and nothing protected there.
    default_adr = plan.adr_dir == memory.DEFAULT_ADR_DIR
    claude = _read(root, "CLAUDE.md")
    if claude is None:
        plan.write(root, "CLAUDE.md", _template("docs/CLAUDE.md"), "")
    elif "@AGENTS.md" not in claude.splitlines():
        plan.write(root, "CLAUDE.md", claude.rstrip("\n") + "\n\n@AGENTS.md\n", "import AGENTS.md")
    # The repo's own size: files the Factory installs (skills, config, docs) do not count.
    installed = {"AGENTS.md", "CLAUDE.md", "README.md", CODEX_RULES, *(f"docs/{doc}" for doc in DOCS_NORMAL)}
    factory_dirs = (".factory/", f"{memory.DEFAULT_ADR_DIR}/", *(f"{base}/factory-" for base in SKILL_BASES))
    own = [f for f in git.run(["ls-files"], root).splitlines()
           if f not in installed and not f.startswith(factory_dirs)]
    for doc in DOCS_SMALL if len(own) < SMALL_REPO_FILES else DOCS_NORMAL:
        path = f"docs/{doc}"
        if (default_adr or doc != "decisions/index.md") and _read(root, path) is None:
            plan.write(root, path, _template(path), "")
    old_index = _read(root, OLD_DECISIONS_INDEX)
    renaming = default_adr and old_index is not None and _read(root, "docs/decisions/index.md") is None
    for path in _existing_docs(root):
        if path not in plan.writes and not (renaming and path == OLD_DECISIONS_INDEX):
            plan.respect.append({"path": path, "reason": "existing documentation is kept and linked"})
    if _read(root, "README.md") is None and not (root / "README.rst").exists() and not (root / "README").exists():
        plan.write(root, "README.md", _template("docs/README.md"), "")
    if renaming and old_index is not None:
        plan.write(root, "docs/decisions/index.md", old_index.replace("docs/decisions/README.md@1",
                                                                     "docs/decisions/index.md@1"), "")
        for path in ["AGENTS.md", *(p for p in _doc_files(root) if "/" not in p.removeprefix("docs/"))]:
            text = plan.writes.get(path, _read(root, path))
            if text and "decisions/README.md" in text:
                plan.write(root, path, text.replace("decisions/README.md", "decisions/index.md"),
                           "the decisions index is now docs/decisions/index.md")


def _doc_files(root: Path) -> list[str]:
    folder = root / "docs"
    return sorted(p.relative_to(root).as_posix() for p in folder.rglob("*.md")) if folder.is_dir() else []


def _existing_docs(root: Path) -> list[str]:
    return [p for p in _doc_files(root) if (root / p).read_text(encoding="utf-8").strip()]


AGENTS_SECTION = "## Software Factory"
# `[language] artifacts` codes written out in AGENTS.md; any other value is used as written.
LANGUAGE_NAMES = {"ca": "Catalan", "de": "German", "en": "English", "es": "Spanish", "fr": "French",
                  "it": "Italian", "ja": "Japanese", "ko": "Korean", "nl": "Dutch", "pl": "Polish",
                  "pt": "Portuguese", "ru": "Russian", "zh": "Chinese"}
AGENTS_KEY = "AGENTS.md#software-factory"  # its hash in [templates]
# The Factory section of AGENTS.md as older versions installed it: replaced like an untouched file.
PAST_AGENTS_SECTIONS = frozenset({
    "sha256:94cb0a75b1a2bae65ff385032f3819a94fc9779970d1f5a057e4a6d4a3fde8a8",  # 2.0
    "sha256:7dad3f117ff19a39e4517f4e6ccf2874614baeb5fc402a76dc38c47d31665d55",  # during 2.0 development
    "sha256:f5805cf88ee68ff2dd23f7def59327853c635052999f6a6c90af641de31616e1",  # 1.0 and 1.1
    "sha256:100f93f3f4e3c5c124477223bd74991fe849eaba1f73918caef866c3c0c6c4d1",  # before 1.0
    "sha256:7e78452d455d473ec953fed3801fc7ef71f2f1eb0fac64a291c8ed3d3a468ca6",  # before 1.0
})


def _section_span(text: str) -> tuple[int, int] | None:
    """Where the Factory section of AGENTS.md is: from its heading (maybe with more words) to the
    next `## ` heading."""
    match = re.search(rf"^{AGENTS_SECTION}\b[^\n]*$", text, re.MULTILINE)
    if match is None:
        return None
    following = re.search(r"^## ", text[match.end():], re.MULTILINE)
    return match.start(), match.end() + following.start() if following else len(text)


def _section(text: str) -> str | None:
    span = _section_span(text)
    return text[span[0]:span[1]].rstrip() if span else None


def _agents_template(plan: Plan) -> str:
    """The AGENTS.md template with the repo's language and decisions folder filled in."""
    language = plan.language.strip()
    name = LANGUAGE_NAMES.get(language.split("-")[0].lower(), language)
    template = _template("docs/AGENTS.md").replace("{language}", name)
    if plan.adr_dir == memory.DEFAULT_ADR_DIR:
        return template
    return template.replace("`docs/decisions/`", f"`{plan.adr_dir}/`").replace(
        " (ADRs; index in `docs/decisions/index.md`)", " (ADRs)")


def _agents_section(root: Path, plan: Plan) -> None:
    """Create AGENTS.md, add the Factory section to it, or bring that section up to date when the
    person has not edited it (its recorded hash, or a version an older Factory installed)."""
    template = _agents_template(plan)
    wanted = _section(template)
    assert wanted is not None
    agents = _read(root, "AGENTS.md")
    if agents is None:
        plan.write(root, "AGENTS.md", template, "")
        plan.tracked[AGENTS_KEY] = _sha(wanted)
        return
    span = _section_span(agents)
    if span is None:
        plan.write(root, "AGENTS.md", agents.rstrip("\n") + "\n\n" + wanted + "\n", "add the Factory section")
        plan.tracked[AGENTS_KEY] = _sha(wanted)
        return
    current = agents[span[0]:span[1]].rstrip()
    rest = agents[span[1]:]
    updated = agents[:span[0]] + wanted + ("\n\n" + rest if rest.strip() else "\n")
    if current == wanted or _sha(current) in (plan.recorded.get(AGENTS_KEY), *PAST_AGENTS_SECTIONS):
        plan.write(root, "AGENTS.md", updated, "update the Factory section to the current template")
        plan.tracked[AGENTS_KEY] = _sha(wanted)
    else:
        plan.customized.append({"path": "AGENTS.md", "diff": _diff("AGENTS.md", agents, updated)})


def _deletions(root: Path, plan: Plan, deletes: list[tuple[str, str]]) -> None:
    proposed: dict[str, str] = {}
    current = set(_skill_files())
    for base in SKILL_BASES:
        folder = root / base
        if not folder.is_dir():
            continue
        for skill in folder.iterdir():
            if not skill.name.startswith("factory-"):
                continue
            for file in sorted(skill.rglob("*")):
                if (file.is_file() and file.relative_to(folder).as_posix() not in current
                        and MARK.search(file.read_text(encoding="utf-8", errors="ignore"))):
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
    plan.deleted_content = {p: _sha((root / p).read_text(encoding="utf-8", errors="replace")) for p in proposed}


def safe_path(root: Path, path: str) -> str:
    """`path` as a clean repo-relative path; refused if it leaves the repository or goes through a
    symbolic link."""
    relative = Path(path)
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise FactoryError("unsafe_path", f"{path} is not a path inside the repository", EXIT_PRECONDITION)
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise FactoryError("unsafe_path", f"{path} goes through a symbolic link", EXIT_PRECONDITION)
    return relative.as_posix()


def _deletable_files(root: Path, path: str, adr: dict[str, str]) -> list[str]:
    """`path`, or every file of a folder of another workflow (a skill, agents, commands, trackers)."""
    try:
        clean = safe_path(root, path)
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
        path = safe_path(root, path)
    except FactoryError as exc:
        raise FactoryError("delete_not_allowed", exc.message, EXIT_PRECONDITION) from exc
    file = root / path
    parts = Path(path).parts
    allowed = (
        file.is_file()
        and not is_secret_file(path)
        and not ({"tests", "test"} & set(parts))
        and not path.startswith((".github/workflows/", ".gitlab-ci", ".circleci/", *PROTECTED,
                                 *(f"{base}/factory-" for base in SKILL_BASES)))
        and not _is_decision(path, adr)
        and (file.suffix in DELETABLE_SUFFIXES or path in OTHER_INSTRUCTIONS or path in TRACKERS
             or path.startswith(MIGRATION_ROOTS))
    )
    if not allowed:
        message = f"{path} cannot be deleted by /factory-init (missing, code, tests, CI, a secret or protected)"
        raise FactoryError("delete_not_allowed", message, EXIT_PRECONDITION)
    return path


def _missing_agent_settings(plan: Plan) -> dict[str, dict[str, Any]]:
    """Provider -> the values to add, unless the person declined them. What cannot be merged or is set
    differently is reported and left as it is."""
    found = plan.report["agent_settings"]
    if found["record"] == "declined":
        return {}
    missing: dict[str, dict[str, Any]] = {}
    for agent, state in found["providers"].items():
        path, wanted = AGENT_SETTINGS[agent]
        if "invalid" in state:
            plan.warnings.append(f"{path} could not be merged ({state['invalid']}): add the agent settings by hand")
        for key, value in state["different"].items():
            plan.warnings.append(f"{path} keeps {key} = {json.dumps(value, default=str)} "
                                 f"(proposed: {json.dumps(wanted[key])})")
        if state["missing"]:
            missing[agent] = {key: wanted[key] for key in state["missing"]}
    if missing:
        plan.agent_settings = [{"id": AGENT_SETTINGS_ID, "files": [AGENT_SETTINGS[a][0] for a in missing]}]
    return missing


def _antigravity_hooks(root: Path, plan: Plan) -> None:
    """Add Antigravity's approval hook to `.agents/hooks.json`, keeping every other entry and its order. An
    invalid file is left alone and reported; with the entry already there nothing changes."""
    current = _read(root, ANTIGRAVITY_HOOKS)
    try:
        hooks = json.loads(current) if current and current.strip() else {}
        if not isinstance(hooks, dict):
            raise TypeError("the file is not an object")
    except (json.JSONDecodeError, TypeError) as exc:
        plan.warnings.append(f"{ANTIGRAVITY_HOOKS} could not be merged ({exc}): add the "
                             f"{ANTIGRAVITY_HOOK_NAME} hook by hand")
        plan.respect.append({"path": ANTIGRAVITY_HOOKS, "reason": "not valid hooks JSON"})
        return
    if hooks.get(ANTIGRAVITY_HOOK_NAME) == ANTIGRAVITY_HOOK:
        return
    hooks[ANTIGRAVITY_HOOK_NAME] = ANTIGRAVITY_HOOK
    plan.write(root, ANTIGRAVITY_HOOKS, json.dumps(hooks, indent=2, ensure_ascii=False) + "\n",
               "Antigravity asks before approve/reject")


def _settings(root: Path, plan: Plan, missing: dict[str, dict[str, Any]]) -> None:
    """`permissions.ask` for approve and reject in Claude Code and the agent settings that are
    `missing`, merged into existing settings."""
    reason = "quieter, cheaper agent sessions"
    if "codex" in missing:
        path = AGENT_SETTINGS["codex"][0]
        lines = "".join(f"{key} = {json.dumps(value)}\n" for key, value in missing["codex"].items())
        # Top-level keys go before any table.
        plan.write(root, path, lines + (_read(root, path) or ""), reason)
        plan.warnings.append(f"{path} loads only if this project is trusted in Codex")
    current = _read(root, ".claude/settings.json")
    try:
        settings = json.loads(current) if current else {}
        ask = settings.setdefault("permissions", {}).setdefault("ask", [])
        if not isinstance(ask, list):
            raise TypeError("permissions.ask is not a list")
    except (json.JSONDecodeError, AttributeError, TypeError) as exc:
        plan.warnings.append(f".claude/settings.json could not be merged ({exc}): add the 'ask' rules by hand")
        plan.respect.append({"path": ".claude/settings.json", "reason": "not valid settings JSON"})
        return
    ask.extend(rule for rule in ASK_RULES if rule not in ask)
    why = "always ask before approve/reject"
    if "claude" in missing:
        settings.setdefault("env", {}).update(missing["claude"])
        why += f"; {reason}"
    plan.write(root, ".claude/settings.json", json.dumps(settings, indent=2, ensure_ascii=False) + "\n", why)


def _config_text(root: Path, report: dict[str, Any], tracked: dict[str, str], adr: dict[str, Any] | None,
                 agent_settings: str = "") -> str:
    """`.factory/config.toml`: created from the defaults and detected checks; an existing one keeps
    every value, gets the keys it lacks and has its `[templates]` section replaced. Both record the
    version in `[init]`, with `agent_settings` ("applied" or "declined") if given. A confirmed
    `adr` candidate adds its keys to `[docs.adr]` (which, being a candidate, the config does not set
    yet)."""
    current = _read(root, CONFIG_PATH)
    if current is None:
        checks = {k: v for k, v in report["checks"].items() if v != "ask"}
        d = config.DEFAULTS
        lines = [f"schema_version = {d['schema_version']}", "",
                 "[checks]", *[f"{k} = {json.dumps(v)}" for k, v in checks.items()], ""]
        for table in RECONCILED_TABLES:
            lines += [f"[{table}]", *[f"{k} = {json.dumps(v)}" for k, v in d[table].items()
                                        if (table, k) not in UNWRITTEN_KEYS], ""]
        body = "\n".join(lines).rstrip("\n")
    else:
        body = _add_missing_keys(_move_model_keys(_without_templates(current))[0])[0]
    from swfactory import __version__

    body = _set_git_base(body, report["git"].get("base_branch") or _default_branch(root))
    body = _record_init(body, "swfactory_version", __version__)
    if agent_settings:
        body = _record_init(body, "agent_settings", agent_settings)
    if adr:
        keys = "\n".join(f"{k} = {json.dumps(adr[k])}" for k in ("dir", "filename_regex", "superseded_marker")
                         if k in adr)
        header = re.search(r"^[ \t]*\[docs\.adr\][^\n]*$", body, re.MULTILINE)
        if header:
            body = f"{body[:header.end()]}\n{keys}{body[header.end():]}"
        else:
            body = f"{body}\n\n[docs.adr]\n{keys}"
    table = "\n".join(f"{json.dumps(path)} = {json.dumps(sha)}" for path, sha in sorted(tracked.items()))
    return f"{body}\n\n[templates]\n{table}\n"


def _set_git_base(body: str, base: str) -> str:
    """Set `[git] base` when the config has none, so the base branch is written down (an existing
    one is kept). Written in a way this cannot edit safely, the config stays as it is."""
    if tomllib.loads(body).get("git", {}).get("base"):
        return body
    line = f"base = {json.dumps(base)}"
    header = _table_header("git").search(body)
    candidate = f"{body}\n\n[git]\n{line}" if header is None else f"{body[:header.end()]}\n{line}{body[header.end():]}"
    try:
        wanted = tomllib.loads(candidate)
    except tomllib.TOMLDecodeError:
        return body
    return candidate if wanted.get("git", {}).get("base") == base else body


def _without_templates(text: str) -> str:
    return TEMPLATES_SECTION.sub("", text.replace("\r\n", "\n")).rstrip("\n")


def _table_header(table: str) -> re.Pattern[str]:
    return re.compile(rf"^[ \t]*\[[ \t]*{table}[ \t]*\][ \t]*(?:#[^\n]*)?$", re.MULTILINE)


def _move_review_keys(body: str) -> tuple[str, list[dict[str, Any]]]:
    """`body` with `review.quality` / `review.conformance` replaced by the `review.mode` they mean
    (one already set wins). Written in a way this cannot edit safely, they stay."""
    data = tomllib.loads(body)
    review = data.get("review", {})
    old = {key: review[key] for key in config.OLD_REVIEW_KEYS if key in review}
    if not old:
        return body, []
    mode = review.get("mode") or config.review_mode(old)
    candidate = re.sub(rf"^[ \t]*(?:review[ \t]*\.[ \t]*)?(?:{'|'.join(old)})[ \t]*=.*\n?", "", body,
                       flags=re.MULTILINE).rstrip("\n")
    if "mode" not in review:
        if _table_header("review").search(candidate):
            candidate = _table_header("review").sub(lambda found: f'{found[0]}\nmode = "{mode}"', candidate, count=1)
        else:  # dotted keys at the top of the file
            candidate = f'review.mode = "{mode}"\n{candidate}'.lstrip("\n")
    wanted = {**{key: value for key, value in review.items() if key not in old}, "mode": mode}
    if tomllib.loads(candidate) != {**data, "review": wanted}:
        return body, []
    return candidate, [{"key": f"review.{key}", "action": "move", "to": "review.mode", "value": value}
                       for key, value in old.items()]


def _move_model_keys(body: str) -> tuple[str, list[dict[str, Any]]]:
    """`body` with each old `agents.*_model` / `*_effort` key moved to `[models.<its agent>]` and the old
    review keys to `review.mode`, and what moved. A key with a value and no agent, or one written in a
    way this cannot edit without changing anything else, stays where it is (`doctor` keeps warning)."""
    moved: list[dict[str, Any]] = []
    for key in config.OLD_MODEL_KEYS:
        data = tomllib.loads(body)
        agents = data.get("agents", {})
        role, _, kind = key.partition("_")
        agent, value = agents.get(role), agents.get(key)
        if value is None or (value and agent not in config.AGENT_NAMES):
            continue
        header = _table_header("agents").search(body)
        if header is None:
            continue
        end = re.compile(r"^[ \t]*\[", re.MULTILINE).search(body, header.end())
        stop = end.start() if end else len(body)
        section, count = re.subn(rf"^[ \t]*{key}[ \t]*=[^\n]*(?:\n|$)", "", body[header.end():stop],
                                 flags=re.MULTILINE)
        if not count:
            continue
        candidate = (body[:header.end()] + section + body[stop:]).rstrip("\n")
        wanted = {**data, "agents": {k: v for k, v in agents.items() if k != key}}
        target = role if kind == "model" else f"{role}_effort"
        if value and target not in data.get("models", {}).get(agent, {}):
            line = f"{target} = {json.dumps(value)}"
            table = _table_header(rf"models\.{agent}").search(candidate)
            candidate = (f"{candidate[:table.end()]}\n{line}{candidate[table.end():]}" if table
                         else f"{candidate}\n\n[models.{agent}]\n{line}")
            models_ = data.get("models", {})
            wanted["models"] = {**models_, agent: {**models_.get(agent, {}), target: value}}
        try:
            if tomllib.loads(candidate) != wanted:
                continue
        except tomllib.TOMLDecodeError:
            continue
        body = candidate
        moved.append({"key": f"agents.{key}", "action": "move",
                      "to": f"models.{agent}.{target}" if value else None, "value": value})
    body, review_moved = _move_review_keys(body)
    return body, moved + review_moved


def _add_missing_keys(body: str) -> tuple[str, list[dict[str, Any]], list[str]]:
    """`body` (a config's TOML) with the default keys it lacks, what was added, and the keys that
    could not be added without breaking or changing the file (an inline table, for example)."""
    added: list[dict[str, Any]] = []
    by_hand: list[str] = []
    for table in RECONCILED_TABLES:
        data = tomllib.loads(body)
        present = data.get(table, {})
        old_review = table == "review" and any(key in present for key in config.OLD_REVIEW_KEYS)
        missing = {key: value for key, value in config.DEFAULTS[table].items()
                   if key not in present and (table, key) not in UNWRITTEN_KEYS
                   and not (old_review and key == "mode")
                   and not (key == "max_failed_rounds" and "max_rounds" in present)}
        if not missing:
            continue
        from swfactory import __version__

        lines = [f"{key} = {json.dumps(value)}  # added by swfactory {__version__}: default"
                 for key, value in missing.items()]
        wanted = {**data, table: {**present, **missing}}
        header = _table_header(table).search(body)
        if header:
            candidates = ["\n".join([body[:header.end()], *lines]) + body[header.end():]]
        else:  # a new table, or dotted keys at the top for one already written that way
            candidates = ["\n".join([body, "", f"[{table}]", *lines]).lstrip("\n"),
                          "\n".join([*(f"{table}.{line}" for line in lines), body])]
        for candidate in candidates:
            try:
                parsed = tomllib.loads(candidate)
            except tomllib.TOMLDecodeError:
                continue
            if parsed == wanted:
                body = candidate
                added += [{"key": f"{table}.{key}", "action": "add", "value": value} for key, value in missing.items()]
                break
        else:
            by_hand += [f"{table}.{key}" for key in missing]
    return body, added, by_hand


def _record_init(body: str, key: str, value: str) -> str:
    """Set `[init] <key>`: what `apply_init` did (it writes the config last)."""
    line = f"{key} = {json.dumps(value)}"
    header = _table_header("init").search(body)
    if header is None:
        candidate = f"{body}\n\n[init]\n{line}"
        try:
            tomllib.loads(candidate)
        except tomllib.TOMLDecodeError:  # `init` written inline or as dotted keys: left as it is
            return body
        return candidate
    following = re.search(r"^[ \t]*\[", body[header.end():], re.MULTILINE)
    end = header.end() + following.start() if following else len(body)
    section, count = re.subn(rf"^[ \t]*{key}[ \t]*=[^\n]*$", lambda _: line, body[header.end():end],
                             flags=re.MULTILINE)
    return body[:header.end()] + (section if count else f"\n{line}{section}") + body[end:]


def _trust_items(report: dict[str, Any]) -> list[dict[str, Any]]:
    """One item per installed agent that does not trust the main checkout yet: the files to change (those
    that are readable and lack it) and the key each gets."""
    items = []
    for agent, found in report["trust"].items():
        files = [f for f in found["files"] if f["state"] == trust.UNTRUSTED]
        if files:
            items.append({"id": f"{TRUST_ID}{agent}", "agent": agent, "files": [f["file"] for f in files],
                          "key": files[0]["key"],
                          "note": f"adds {agent}'s trust of this repository to its own settings; "
                                  f"close {agent} sessions that use them first, since {agent} may rewrite the file "
                                  "while it runs and undo the change"})
    return items


def _orca_actions(root: Path, main_checkout: Path, report: dict[str, Any], plan: Plan) -> list[dict[str, Any]]:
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


def _default_branch(root: Path) -> str:
    try:
        return git.run(["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], root).removeprefix("origin/")
    except FactoryError:
        for name in ("main", "master"):  # origin/HEAD is unset after `git remote add` + `fetch`
            if git.ref_exists(f"origin/{name}", root):
                return name
        return git.current_branch(root) or "main"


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

    skip_adr = bool(plan.detected_adr_location) and excluded(ADR_ID)  # decisions stay in the default folder
    declined = bool(plan.agent_settings) and excluded(AGENT_SETTINGS_ID)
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
    adr = plan.detected_adr_location[0] if plan.detected_adr_location and not excluded(ADR_ID) else None
    config_text = _config_text(root, plan.report, tracked, adr, record)
    if not excluded(CONFIG_PATH):
        plan.create = [i for i in plan.create if i["path"] != CONFIG_PATH]
        plan.modify = [i for i in plan.modify if i["path"] != CONFIG_PATH]
        plan.write(root, CONFIG_PATH, config_text, "add missing keys, record the version and template hashes")

    created = [safe_path(root, i["path"]) for i in plan.create if not excluded(i["path"])]
    modified = [safe_path(root, i["path"]) for i in plan.modify if not excluded(i["path"])]
    deleted = [safe_path(root, i["path"]) for i in plan.delete if not excluded(i["path"])]
    backup = _backup_dir(state_dir)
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
        if path != CONFIG_PATH:
            write(path)
    for path in deleted:
        (root / path).unlink()
        _remove_empty_parents(root, Path(path).parent)
    if CONFIG_PATH in created + modified:  # last: it records the version once everything else is written
        write(CONFIG_PATH)

    results = []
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
    trusted, more = _apply_trust(plan, excluded)
    warnings += more
    updated, more = _update_workspaces(plan, excluded)
    warnings += more + doctor(root, main_checkout)["warnings"]
    data = {"backup": backup.name, "created": created, "modified": modified, "deleted": deleted,
            "customized": [c["path"] for c in plan.customized], "orca": results, "trust": trusted,
            "workspaces": updated}
    return data, warnings


def _apply_trust(plan: Plan, excluded: Callable[[str], bool]) -> tuple[list[dict[str, Any]], list[str]]:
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


def _remove_empty_parents(root: Path, folder: Path) -> None:
    """Remove the folders a deletion left empty (a deleted skill's folder), up to the repository."""
    while folder.parts and (root / folder).is_dir() and not any((root / folder).iterdir()):
        (root / folder).rmdir()
        folder = folder.parent


def _backup_dir(state_dir: Path) -> Path:
    base = state_dir / "backups" / datetime.now().strftime("%Y%m%d-%H%M%S")
    candidate, n = base, 1
    while candidate.exists():
        candidate, n = base.with_name(f"{base.name}-{n}"), n + 1
    candidate.mkdir(parents=True)
    return candidate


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
    files = {rel: content for rel, content in _skill_files().items() if rel.startswith(USER_SKILLS)}
    written = []
    for base in SKILL_BASES:
        for rel, content in files.items():
            target = home / base / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists() or target.read_text(encoding="utf-8") != content:
                target.write_text(content, encoding="utf-8", newline="\n")
                written.append(str(target))
    return {"installed": [str(home / base / skill.rstrip("/")) for base in SKILL_BASES
                          for skill in USER_SKILLS],
            "written": written}
