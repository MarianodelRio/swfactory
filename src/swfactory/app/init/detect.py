"""What `doctor` finds in the repository and on the machine. It only reads."""

from __future__ import annotations

import json
import re
import shlex
import tomllib
from pathlib import Path
from typing import Any

from swfactory.adapters import agents as agent_providers
from swfactory.adapters import hosts, orca
from swfactory.app import workspaces
from swfactory.app.agents import spawn
from swfactory.app.init import facts, trust
from swfactory.app.init import files as init_files
from swfactory.app.init import skills as init_skills
from swfactory.core import system
from swfactory.core.output import FactoryError
from swfactory.store import config

NOT_TRUSTED = "does not trust"
NO_RULE = "has no saved allow rule"
CHECK_KINDS = ("test", "lint", "typecheck", "build")
PYTHON_RUNNERS = (("uv.lock", "uv run "), ("poetry.lock", "poetry run "), ("pdm.lock", "pdm run "))
NODE_RUNNERS = ("bun", "pnpm", "yarn", "npm")
NODE_LOCKFILES = (("bun.lock", "bun"), ("bun.lockb", "bun"), ("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"))
_SETUP_COMMANDS: dict[str, str] = {
    "uv": "uv sync",
    "poetry": "poetry install",
    "pdm": "pdm install",
    "bun": "bun install --frozen-lockfile",
    "pnpm": "pnpm install --frozen-lockfile",
    "yarn": "yarn install --frozen-lockfile",
    "npm": "npm ci",
}
NODE_SCRIPT_NAMES: dict[str, tuple[str, ...]] = {
    "test": ("test",),
    "lint": ("lint",),
    "typecheck": ("typecheck", "type-check", "type:check"),
    "build": ("build",),
}
OTHER_INSTRUCTIONS = (".cursorrules", ".cursor/rules", ".windsurfrules", "GEMINI.md", ".github/copilot-instructions.md")
# Tool as it appears in a check command -> the arguments that make its output shorter. Suggestions only.
QUIET_FLAGS: dict[str, tuple[str, ...]] = {
    "pytest": ("-q", "--no-header", "-rN", "--tb=short"),
    "ruff check": ("--output-format=concise",),
    "mypy": ("--no-pretty", "--hide-error-context"),
    "npm test": ("--", "--silent"),
    "npm run test": ("--", "--silent"),
    "eslint": ("--format=unix",),
}


def base_branch(main_checkout: Path, configured: dict[str, Any] | None) -> str | None:
    """The base branch swfactory will use, or None when it cannot be told yet."""
    try:
        return workspaces.base_branch(main_checkout, ((configured or {}).get("git") or {}).get("base"))
    except FactoryError:
        return None


def orca_facts(main_checkout: Path, configured: dict[str, Any] | None, problems: list[str],
               setting: str) -> dict[str, Any]:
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


def terminal_facts(configured: dict[str, Any] | None, setting: str, warnings: list[str]) -> dict[str, Any]:
    """Where agents will open: the setting and what it resolves to now (`opener`: orca, a terminal's
    name or manual; None when the setting cannot be met)."""
    min_version = str((configured or config.DEFAULTS)["orca"]["min_version"])
    try:
        found = spawn.resolve(setting, min_version)
    except FactoryError as exc:
        if exc.code == "terminal_unavailable" or setting != "orca":
            warnings.append(f"[terminal] open = \"{setting}\" cannot be met here: {exc.message}")
        return {"setting": setting, "opener": None, "problem": exc.message}
    return {"setting": setting, "opener": found.name, "label": getattr(found, "label", found.name)}


def trust_facts(main_checkout: Path, terminal: dict[str, Any], warnings: list[str],
                agents: tuple[str, ...] | None = None) -> dict[str, Any]:
    """For each installed agent among `agents` (default: all), whether it trusts the main checkout
    (so it does not ask on its first launch there) in each of its configuration files: the person's
    own and, when Orca is where agents open, each Orca account's."""
    host = hosts.host(str(terminal.get("opener") or ""))
    accounts = host.accounts() if host is not None else {}
    found: dict[str, Any] = {}
    for agent in (config.AGENT_NAMES if agents is None else agents):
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


def rule_facts(warnings: list[str], agents: tuple[str, ...] | None = None) -> dict[str, Any]:
    """For each installed agent among `agents` (default: all) that needs saved allow rules, which
    ones its own settings lack."""
    found: dict[str, Any] = {}
    for target in trust.rule_targets(agents):
        state, missing, problem = trust.check_rules(target)
        found[target.agent] = {"state": state, "file": str(target.file), "missing": missing,
                               **({"problem": problem} if problem else {})}
        if missing:
            warnings.append(f"{target.agent} {NO_RULE} for {', '.join(missing)}, so those commands stay in its "
                            f"sandbox: run /factory-init, or add them to permissions.allow in {target.file}")
        if problem:
            warnings.append(f"allow rules of {target.agent} not checked: {problem}")
    return found


def stack(root: Path, projects: list[dict[str, Any]]) -> list[str]:
    """Stacks shown by the root's manifests (tracked or not) or by any project's."""
    markers = {"python": ("pyproject.toml", "setup.py", "requirements.txt"), "node": ("package.json",),
               "go": ("go.mod",), "rust": ("Cargo.toml",)}
    found = {name for name, files in markers.items() if any((root / f).exists() for f in files)}
    found.update(name for project in projects for name in project["stack"])
    return [name for name in facts.STACKS if name in found]


def checks(root: Path, configured: dict[str, Any] | None) -> dict[str, str]:
    """Check commands from the config, Makefile, justfile, package.json, Python, Go or Rust;
    "ask" if there is no evidence."""
    team = {name: check["command"] for name, check in (configured or {}).get("checks", {}).items()}
    sources = [team, _make_checks(root), _just_checks(root), _node_checks(root),
               _python_checks(root), _go_checks(root), _rust_checks(root)]
    return {kind: next((s[kind] for s in sources if kind in s), "ask") for kind in CHECK_KINDS}


def setup_hint(root: Path, configured: dict[str, Any] | None) -> str | None:
    """Install command suggested by the root lockfile when `[workspace] setup` is unset, or None."""
    if (configured or {}).get("workspace", {}).get("setup"):
        return None
    candidates = [
        *((lock, cmd.split()[0]) for lock, cmd in PYTHON_RUNNERS),
        *NODE_LOCKFILES,
        ("package-lock.json", "npm"),
    ]
    return next((_SETUP_COMMANDS[tool] for lock, tool in candidates if (root / lock).exists()), None)


def _node_checks(root: Path) -> dict[str, str]:
    path = root / "package.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    if not isinstance(data, dict):
        return {}
    scripts = data.get("scripts")
    if not isinstance(scripts, dict):
        return {}
    pm = data.get("packageManager")
    pm_name = pm.split("@", 1)[0].strip() if isinstance(pm, str) else ""
    runner = (pm_name if pm_name in NODE_RUNNERS else
              next((name for lock, name in NODE_LOCKFILES if (root / lock).exists()), "npm"))
    found: dict[str, str] = {}
    for kind, candidates in NODE_SCRIPT_NAMES.items():
        for name in candidates:
            script = scripts.get(name)
            if not isinstance(script, str):
                continue
            if kind == "test" and "no test specified" in script:
                continue
            found[kind] = f"{runner} run {name}"
            break
    return found


def _python_deps(items: Any) -> set[str]:
    if not isinstance(items, list):
        return set()
    names: set[str] = set()
    for item in items:
        if isinstance(item, str) and (match := re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)", item.strip())):
            names.add(match.group(1).lower().replace("_", "-"))
    return names


def _python_checks(root: Path) -> dict[str, str]:
    data: dict[str, Any] = {}
    pyproject = root / "pyproject.toml"
    if pyproject.exists():
        try:
            loaded = tomllib.loads(pyproject.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, tomllib.TOMLDecodeError):
            pass
    raw_tools = data.get("tool")
    tools_table: dict[str, Any] = raw_tools if isinstance(raw_tools, dict) else {}
    evidence: set[str] = {k for k in ("pytest", "ruff", "mypy") if k in tools_table}
    if isinstance(dep_groups := data.get("dependency-groups"), dict):
        for group in dep_groups.values():
            evidence.update(_python_deps(group))
    if isinstance(project := data.get("project"), dict):
        if isinstance(opt := project.get("optional-dependencies"), dict):
            for group in opt.values():
                evidence.update(_python_deps(group))
    if isinstance(poetry := tools_table.get("poetry"), dict):
        if isinstance(dev_deps := poetry.get("dev-dependencies"), dict):
            evidence.update(str(k).lower().replace("_", "-") for k in dev_deps)
        if isinstance(groups := poetry.get("group"), dict):
            for group in groups.values():
                if isinstance(group, dict) and isinstance(deps := group.get("dependencies"), dict):
                    evidence.update(str(k).lower().replace("_", "-") for k in deps)
    for req_file in sorted(root.glob("requirements*.txt")):
        if req_file.is_file():
            lines = [line.split("#", 1)[0].strip()
                     for line in req_file.read_text(encoding="utf-8", errors="replace").splitlines()]
            evidence.update(_python_deps([line for line in lines if line and not line.startswith("-")]))
    if (root / "pytest.ini").exists():
        evidence.add("pytest")
    if (root / "ruff.toml").exists() or (root / ".ruff.toml").exists():
        evidence.add("ruff")
    if (root / "mypy.ini").exists():
        evidence.add("mypy")
    runner = next((cmd for lock, cmd in PYTHON_RUNNERS if (root / lock).exists()), "")
    found: dict[str, str] = {}
    if "pytest" in evidence:
        found["test"] = f"{runner}pytest"
    if "ruff" in evidence:
        found["lint"] = f"{runner}ruff check ."
    if "mypy" in evidence:
        found["typecheck"] = f"{runner}mypy src" if (root / "src").is_dir() else f"{runner}mypy ."
    return found


def _make_checks(root: Path) -> dict[str, str]:
    path = root / "Makefile"
    if not path.exists():
        return {}
    targets = {name for line in facts.MAKE_RULE.findall(path.read_text(encoding="utf-8", errors="replace"))
               for name in line.split()}
    return {kind: f"make {kind}" for kind in CHECK_KINDS if kind in targets}


def _just_checks(root: Path) -> dict[str, str]:
    path = next((root / name for name in facts.JUSTFILES if (root / name).is_file()), None)
    if path is None:
        return {}
    text = facts.QUOTED.sub('""', path.read_text(encoding="utf-8", errors="replace"))
    recipes = set(facts.JUST_RECIPE.findall(text))
    return {kind: f"just {kind}" for kind in CHECK_KINDS if kind in recipes}


def _go_checks(root: Path) -> dict[str, str]:
    if not (root / "go.mod").exists():
        return {}
    return {"test": "go test ./...", "lint": "go vet ./...", "build": "go build ./..."}


def _rust_checks(root: Path) -> dict[str, str]:
    if not (root / "Cargo.toml").exists():
        return {}
    return {"test": "cargo test", "build": "cargo build"}


def quiet_command(command: str) -> str | None:
    """`command` with the quiet arguments of the tool it names that it does not set yet, or None."""
    try:
        words = shlex.split(command, posix=not system.WINDOWS)
    except ValueError:
        return None
    options = {word.split("=")[0] for word in words}
    for tool, flags in QUIET_FLAGS.items():
        names = tool.split()
        if any(words[i:i + len(names)] == names for i in range(len(words))):
            extra = [flag for flag in flags if flag.split("=")[0] not in options]
            return " ".join([command, *extra]) if extra and extra != ["--"] else None
    return None


def agent_settings(root: Path, configured: dict[str, Any] | None, installed: dict[str, bool | None]) -> dict[str, Any]:
    """The recorded decision and, for each provider the config names (else each installed one), which
    of the proposed values its settings file has, lacks or sets differently."""
    cfg = configured or config.DEFAULTS
    used = {cfg["agents"]["lead"], cfg["agents"]["reviewer"], *cfg["models"]}
    providers = [p for p in agent_providers.PROVIDERS if p.name in used] or [
        p for p in agent_providers.PROVIDERS if installed.get(p.name)
    ]
    providers = [p for p in providers if p.repo_settings_file is not None]
    found: dict[str, Any] = {}
    for provider in providers:
        path = str(provider.repo_settings_file)
        wanted = provider.repo_settings_defaults
        state: dict[str, Any] = {"file": path, "present": [], "missing": [], "different": {}}
        found[provider.name] = state
        try:
            text = init_files.read(root, path) or ""
            current = provider.read_repo_settings(text)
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


def instructions(root: Path) -> dict[str, Any]:
    skills = []
    for base in init_skills.SKILL_BASES:
        if (root / base).is_dir():
            skills += sorted(p.relative_to(root).as_posix() for p in (root / base).iterdir() if p.is_dir())
    return {
        "agents_md": (root / "AGENTS.md").exists(),
        "claude_md": (root / "CLAUDE.md").exists(),
        "readme": any((root / name).exists() for name in ("README.md", "README.rst", "README")),
        "docs": init_files.doc_files(root),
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
    for base in init_skills.SKILL_BASES:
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


def adr_location(root: Path, configured: dict[str, Any] | None) -> dict[str, Any] | None:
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


# Other workflows a repository may have, offered for migration: instruction files, skills, agents
# and commands of other setups, and task or progress trackers.
TRACKERS = ("TODO.md", "TODO", "ROADMAP.md", "PLAN.md", "PLANS.md", "STATUS.md", "PROGRESS.md", "BACKLOG.md",
            "TASKS.md", "NOTES.md")
TRACKER_DIRS = ("tasks", "plans", "todo", ".tasks", "docs/plans", "docs/tasks", "docs/roadmap")
TOOL_DIRS = (".claude/agents", ".claude/commands", ".codex/prompts", ".cursor/rules")
