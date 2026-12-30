"""`swfactory report`: a short, redacted block a person pastes into a GitHub bug report.

Not `swfactory doctor`: that analyzes a repository for `/factory-init` and is not safe to paste.
Here every field is on an allowlist (built by name below, never by copying a source), every string
has the home folder, the repository root, the user and host names replaced and goes through
`redact_secrets`, and a final `redacted` summary counts what was replaced. Remote URLs, repository
names, config values and task content are never read into the report.

Nothing here changes anything: no sync, no fetch, no state writes. The probes are bounded
(3 s per version, 5 s for Orca) and run in parallel; a probe that runs out of time records
"timeout". Missing tools are facts in the report, never errors (the command exits 0).
"""

from __future__ import annotations

import getpass
import importlib.metadata
import json
import os
import platform
import re
import socket
import sys
import tomllib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import swfactory
from swfactory.adapters import agents as agent_providers
from swfactory.adapters import git, github, hosts, orca
from swfactory.app.agents import spawn
from swfactory.app.init import skills as init_skills
from swfactory.app.init import trust
from swfactory.app.init import warnings as init_warnings
from swfactory.core import system
from swfactory.core.output import MASK, FactoryError, redact_secrets
from swfactory.store import config, paths
from swfactory.store.state import TASK_STATES

REPORT_VERSION = 1
VERSION_TIMEOUT = 3.0
ORCA_TIMEOUT = 5.0
OVERALL_TIMEOUT = 10.0
MAX_LISTED = 10


UNAVAILABLE = "unavailable"
VERSION_FLOOR = re.compile(r"\d+(\.\d+)*")
# swfactory's config schema: section -> the key names it knows. Anything else is only counted.
KNOWN_KEYS: dict[str, tuple[str, ...]] = {
    "orca": tuple(config.DEFAULTS["orca"]),
    "terminal": tuple(config.DEFAULTS["terminal"]),
    "review": (*config.DEFAULTS["review"], *config.OLD_REVIEW_KEYS, "max_rounds", "instructions"),
    "git": (*config.DEFAULTS["git"], "base"),
    "workspace": (*config.DEFAULTS["workspace"], "root", "setup", "archive", "port_base", "env"),
    "language": tuple(config.DEFAULTS["language"]),
    "board": tuple(config.DEFAULTS["board"]),
    "agents": (*config.DEFAULTS["agents"], *config.OLD_MODEL_KEYS),
    "models": config.AGENT_NAMES,
    "memory": ("paths", "behavior_paths"),
    "docs": tuple(config.DEFAULTS["docs"]),
    "verify": (*config.DEFAULTS["verify"], "max_parallel", "ready"),
    "pilot": tuple(config.DEFAULTS["pilot"]),
    "init": ("swfactory_version", "agent_settings"),
}
# Known sections whose entries the person names (check names, environments, approval categories,
# template paths): only counted, never listed.
FREE_FORM = ("checks", "environments", "approvals", "templates")
# Words that are labels in the report: a user or host name equal to one is not replaced.
LABEL_WORDS = frozenset({"git", "gh", "uv", *config.AGENT_NAMES, "orca", "root", "admin", "test", "user", "swfactory",
                         "python", "linux", "darwin", "windows", "local", "none", "true", "false", "unknown"})
MIN_NAME_LENGTH = 4


def build(cwd: Path) -> dict[str, Any]:
    """The report for the folder `cwd`, already redacted. A section that fails unexpectedly is
    recorded as "unavailable": the report never crashes."""
    root = _repo_root(cwd)
    raw_cfg = _raw_config(root / ".factory" / "config.toml") if root and (root / ".factory").is_dir() else {}
    floor, shown_floor = _min_version(raw_cfg)
    setting = _terminal_setting(raw_cfg)
    with ThreadPoolExecutor(max_workers=8) as pool:
        orca_job = pool.submit(orca.snapshot, floor, VERSION_TIMEOUT, ORCA_TIMEOUT, OVERALL_TIMEOUT)
        git_job = pool.submit(lambda: _probe(lambda: system.parse_version(git.version(VERSION_TIMEOUT))))
        gh_job = pool.submit(_gh, root or cwd)
        uv_job = pool.submit(lambda: system.probe_version("uv", timeout=VERSION_TIMEOUT)["version"])
        agent_jobs = {p.name: pool.submit(p.probe_version, VERSION_TIMEOUT)
                      for p in agent_providers.PROVIDERS}
        repo_job = pool.submit(_repo, root, raw_cfg) if root else None
        snapshot = _guard(orca_job.result)
        orca_facts: Any = UNAVAILABLE
        problems: list[str] = []
        if isinstance(snapshot, dict):
            orca_facts = {k: v for k, v in snapshot.items() if k != "problems"}
            orca_facts["min_version"] = shown_floor
            problems = list(snapshot["problems"]) if setting == "orca" else []  # Orca is optional
        data: dict[str, Any] = {
            "report_version": REPORT_VERSION,
            "swfactory": _guard(_swfactory),
            "tools": _guard(lambda: {"git": _guard(git_job.result), "gh": _guard(gh_job.result),
                                     "uv": _guard(uv_job.result)}),
            "orca": orca_facts,
            "terminal": _guard(lambda: _terminal(setting, snapshot)),
            "agents": _guard(lambda: {name: _guard(job.result) for name, job in agent_jobs.items()}),
            "repo": _guard(repo_job.result) if repo_job else None,
        }
        agents = _guard(lambda: trust.repo_agents(root)) if root else None
        selected = agents if isinstance(agents, tuple) else None
        data["trust"] = _guard(lambda: _trust(root, selected)) if root else None
        data["permissions"] = _guard(lambda: _permissions(selected)) if root else None
    data["doctor"] = _guard(lambda: _doctor(root, problems)) if root else None
    return _redact(data, root)


def _guard(fn: Callable[[], Any]) -> Any:
    """`fn()`, or "unavailable" if it fails in any unexpected way: one broken probe must not cost
    the person the rest of the report."""
    try:
        return fn()
    except Exception:  # noqa: BLE001 - the report must never crash
        return UNAVAILABLE


def _repo_root(cwd: Path) -> Path | None:
    try:
        return git.toplevel(cwd, VERSION_TIMEOUT)
    except Exception:  # noqa: BLE001 - not a repository, no git, a timeout: the report records the rest
        return None


def _min_version(raw: dict[str, Any] | None) -> tuple[str, str]:
    """(the Orca floor to check against, the floor to show). The floor is configured text, so it
    is shown only if it looks like a version number, else "invalid" (and the default is checked)."""
    default = str(config.DEFAULTS["orca"]["min_version"])
    section = (raw or {}).get("orca")
    if not isinstance(section, dict) or "min_version" not in section:
        return default, default
    value = section["min_version"]
    if isinstance(value, str) and VERSION_FLOOR.fullmatch(value):
        return value, value
    return default, "invalid"


def _terminal_setting(raw: dict[str, Any] | None) -> str:
    """`[terminal] open`, shown only when it is one of the values that exist, else "other"."""
    section = (raw or {}).get("terminal")
    value = section.get("open") if isinstance(section, dict) else None
    if value is None:
        return str(config.DEFAULTS["terminal"]["open"])
    return value if value in ("auto", *hosts.opener_names()) else "other"


def _terminal(setting: str, snapshot: Any) -> dict[str, Any]:
    """Where agents open with this setting. Orca counts as running if the bounded snapshot found it so
    (nothing more is asked of it); otherwise the operating system's terminal, else manual."""
    orca_up = isinstance(snapshot, dict) and snapshot.get("meets_min") and snapshot.get("reachable") \
        and snapshot.get("local") and snapshot.get("missing_commands") == []
    if setting == "orca" or (setting == "auto" and orca_up):
        opener: Any = "orca" if orca_up else None
    elif setting in ("auto", "other"):
        try:
            opener = spawn.detect().name
        except FactoryError:
            opener = "manual"
    elif setting == "manual":
        opener = "manual"
    else:
        try:
            opener = spawn.resolve(setting, "0").name
        except FactoryError:
            opener = None  # that terminal is not here
    return {"setting": setting, "opener": opener}


def _trust(root: Path | None, agents: tuple[str, ...] | None = None) -> dict[str, Any]:
    """Per installed agent: whether it trusts the main checkout in its own settings (not Orca's accounts'
    files, which would need Orca's answer). Only a state, never a path or the files' content."""
    main = paths.main_checkout(root)
    found: dict[str, Any] = {}
    for agent in (config.AGENT_NAMES if agents is None else agents):
        states = [trust.check(t)[0] for t in trust.targets(main, None, (agent,))]
        if states:
            found[agent] = (trust.UNREADABLE if trust.UNREADABLE in states else
                            trust.UNTRUSTED if trust.UNTRUSTED in states else trust.TRUSTED)
    return found


def _permissions(agents: tuple[str, ...] | None = None) -> dict[str, Any]:
    """Per installed agent that needs saved allow rules: a state and the missing rules, never a path."""
    found: dict[str, Any] = {}
    for target in trust.rule_targets(agents):
        state, missing, _ = trust.check_rules(target)
        found[target.agent] = {"state": state, "missing": missing}
    return found


def _probe(fn: Callable[[], Any]) -> Any:
    """`fn()`; None if the tool is missing or failed, "timeout" if it did not answer in time."""
    try:
        return fn()
    except FactoryError as exc:
        return "timeout" if exc.code.endswith("_timeout") else None


def _gh(cwd: Path) -> dict[str, Any]:
    version = _probe(lambda: system.parse_version(github.gh_version(cwd, VERSION_TIMEOUT)))
    if version is None:
        return {"version": None, "authenticated": None}
    authenticated = _probe(lambda: github.gh_authenticated(cwd, VERSION_TIMEOUT))
    return {"version": version, "authenticated": authenticated}


def _swfactory() -> dict[str, Any]:
    from swfactory import __version__

    return {
        "version": __version__,
        "install": _install_method(),
        "python": {"version": platform.python_version(), "implementation": platform.python_implementation()},
        "os": {"system": platform.system(), "release": platform.release(), "machine": platform.machine()},
    }


def checkout_root() -> Path:
    """The folder two levels above the `swfactory` package (`src/swfactory`): a checkout's root when run from
    one. Found from the package, not this file, so moving this module cannot break it."""
    return Path(swfactory.__file__).resolve().parents[2]


def _install_method() -> str:
    """Best effort: a checkout (editable or run from source), uv tool, pipx, pip, else unknown."""
    try:
        dist = importlib.metadata.distribution("swfactory")
    except importlib.metadata.PackageNotFoundError:
        dist = None
    root = checkout_root()
    if (root / "pyproject.toml").is_file() and (root / ".git").exists():
        return "dev checkout"
    if dist is not None:
        if re.search(r'"editable":\s*true', dist.read_text("direct_url.json") or ""):
            return "dev checkout"
    prefix = Path(sys.prefix).as_posix().lower()
    if "/uv/tools/" in prefix:
        return "uv tool"
    if "/pipx/venvs/" in prefix:
        return "pipx"
    installer = (dist.read_text("INSTALLER") or "").strip() if dist is not None else ""
    return "pip" if installer in ("pip", "uv") else "unknown"


def _repo(root: Path, raw: dict[str, Any] | None) -> dict[str, Any]:
    """Facts about the repository, read-only: counts and names, never values or content."""
    present = (root / ".factory").is_dir()
    info: dict[str, Any] = {"factory_present": present, "schema_version": None, "tasks": {}, "config": {},
                            "template_drift": None, "board_port": None}
    if not present:
        return info
    if raw is None:
        info["config"] = "invalid"
    else:
        info["schema_version"] = raw.get("schema_version") if isinstance(raw.get("schema_version"), int) else None
        info["config"] = _config_keys(raw)
        port = (raw.get("board") or {}).get("port") if isinstance(raw.get("board"), dict) else None
        if isinstance(port, int) and port != config.DEFAULTS["board"]["port"]:
            info["board_port"] = port
    info["tasks"] = _task_counts(root)
    info["template_drift"] = _template_drift(root)
    return info


def _raw_config(path: Path) -> dict[str, Any] | None:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (tomllib.TOMLDecodeError, OSError, UnicodeDecodeError):
        return None


def _config_keys(raw: dict[str, Any]) -> dict[str, Any]:
    """Known sections -> known key names; free-form tables and unknown names only as counts."""
    found: dict[str, Any] = {}
    custom = 0
    for section, value in sorted(raw.items()):
        if section == "schema_version":
            continue
        if section in FREE_FORM:
            members = value.get("categories") if section == "approvals" and isinstance(value, dict) else None
            members = members if isinstance(members, dict) else value
            found[section] = f"{len(members) if isinstance(members, dict | list) else 0} entries"
            if section == "approvals" and isinstance(value, dict):
                custom += len([key for key in value if key != "categories"])
        elif section in KNOWN_KEYS and isinstance(value, dict):
            known = [key for key in KNOWN_KEYS[section] if key in value]
            found[section] = sorted(known)
            custom += len(value) - len(known)
        else:
            custom += 1
    found["custom_keys"] = custom
    return found


def _task_counts(root: Path) -> dict[str, int]:
    """Recorded tasks per state, read straight from the state files (no rebuilds, no sync). Only
    known states are named; any other value counts as "other"."""
    counts: dict[str, int] = {}
    try:
        files = sorted(paths.state_dir(root).glob("CHG-*.json"))
    except FactoryError:
        return counts
    for file in files:
        try:
            state = json.loads(file.read_text(encoding="utf-8")).get("state")
        except (OSError, ValueError, AttributeError):
            key = "unreadable"
        else:
            if not state:
                key = "unstarted"
            else:
                key = state if isinstance(state, str) and state in TASK_STATES else "other"
        counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items()))


def _template_drift(root: Path) -> dict[str, Any]:
    """Installed `factory-template` marks against the shipped ones, as `init` writes them."""
    outdated: list[str] = []
    counts = {"checked": 0, "current": 0, "outdated": 0, "missing": 0, "unreadable": 0}
    installed_any = any((root / base).is_dir() for base in init_skills.SKILL_BASES)
    for file in init_skills.skill_files_status(root) if installed_any else []:
        counts["checked"] += 1
        if file.missing:
            counts["missing"] += 1
        elif file.unreadable:
            counts["unreadable"] += 1
        elif file.installed is not None and file.installed >= file.shipped:
            counts["current"] += 1
        else:
            counts["outdated"] += 1
            found = file.installed if file.installed is not None else "none"
            outdated.append(f"{file.path}@{found} (shipped @{file.shipped})")
    return {**counts, "outdated_files": outdated[:MAX_LISTED]}


def _doctor(root: Path, orca_problems: list[str]) -> dict[str, Any]:
    """Doctor's problems and warnings. `init.doctor` itself is not used: it asks Orca a dozen
    questions (each allowed 120 s), runs `git status` and `gh`, which this report already probes
    with short timeouts. The problems are Orca's (fixed sentences, from the bounded snapshot).
    The warnings are doctor's own file-reading checks, run as they are, but only counted per fixed
    category: their text names files and paths, which is free text a person must not paste."""
    problems = [f"Orca: {message}" for message in orca_problems]
    warnings: dict[str, Any] = {}
    for category, check in init_warnings.DOCTOR_FILE_CHECKS.items():
        warnings[category] = _count_warnings(check, root)
    total = sum(count for count in warnings.values() if isinstance(count, int))
    return {"problems_count": len(problems), "warnings_count": total, "problems": problems, "warnings": warnings}


def _count_warnings(check: Callable[[Path], list[str]], root: Path) -> Any:
    return _guard(lambda: len(check(root)))


# --- redaction ---------------------------------------------------------------------------------


class Redactor:
    """Replaces the repo root, the home folder and the user/host names in free-text values, then
    masks secrets, counting each kind. Keys and fixed labels are never touched."""

    def __init__(self, root: Path | None, labels: frozenset[str]) -> None:
        self.counts = {"home_paths": 0, "repo_paths": 0, "names": 0, "secrets": 0}
        windows = os.name == "nt"
        found: list[tuple[str, str, str]] = []  # (spelling, replacement, count key)
        if root:
            found += [(text, "<repo>", "repo_paths") for text in _spellings(root)]
        found += [(text, "~", "home_paths") for text in _spellings(Path.home())]
        found.sort(key=lambda item: -len(item[0]))  # the repo inside the home goes first
        self.paths = [(path_pattern(text, windows), replacement, key) for text, replacement, key in found]
        self.names = [re.compile(rf"(?<![\w-]){re.escape(name)}(?![\w-])")
                      for name in sorted(usable_names(_account_names(), labels), key=len)]

    def text(self, value: str) -> str:
        for pattern, replacement, key in self.paths:
            value, count = pattern.subn(replacement, value)
            self.counts[key] += count
        for pattern in self.names:
            value, count = pattern.subn("<user>", value)
            self.counts["names"] += count
        before = value.count(MASK)
        value = redact_secrets(value)
        self.counts["secrets"] += value.count(MASK) - before
        return value

    def apply(self, value: Any) -> Any:
        """Free-text values only: dict keys are fixed labels and stay as they are."""
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {key: self.apply(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.apply(item) for item in value]
        return value


def path_pattern(text: str, windows: bool) -> re.Pattern[str]:
    """A pattern for the folder `text`. With `windows`, either slash matches either slash and case
    does not matter (as on a Windows file system); otherwise it is an exact match."""
    if not windows:
        return re.compile(re.escape(text))
    parts = [re.escape(part) for part in re.split(r"[\\/]", text)]
    return re.compile(r"[\\/]".join(parts), re.IGNORECASE)


def usable_names(names: set[str], labels: frozenset[str]) -> set[str]:
    """The user/host names safe to search for: not short, and not a word the report itself uses."""
    return {name for name in names if len(name) >= MIN_NAME_LENGTH and name.lower() not in labels}


def _account_names() -> set[str]:
    names = {os.environ.get("USER", ""), os.environ.get("USERNAME", ""), platform.node(), socket.gethostname()}
    if _has_user():
        names.add(getpass.getuser())
    return names


def _label_words(data: Any) -> frozenset[str]:
    """Every word of every key in the report, and the fixed label words."""
    words = set(LABEL_WORDS)

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                words.update(part.lower() for part in re.split(r"[^A-Za-z0-9]+", str(key)) if part)
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(data)
    return frozenset(words)


def _has_user() -> bool:
    try:
        getpass.getuser()
    except (KeyError, OSError, ImportError):
        return False
    return True


def _spellings(path: Path) -> list[str]:
    """How a folder may be written: as is, resolved, and with forward slashes (a Windows path)."""
    found = {str(path), path.as_posix()}
    try:
        resolved = path.resolve()
        found |= {str(resolved), resolved.as_posix()}
    except OSError:
        pass
    return [text for text in found if len(text) > 1]


def _redact(data: dict[str, Any], root: Path | None) -> dict[str, Any]:
    redactor = Redactor(root, _label_words(data))
    clean: dict[str, Any] = redactor.apply(data)
    clean["redacted"] = dict(redactor.counts)
    return clean


# --- markdown ----------------------------------------------------------------------------------


def markdown(data: dict[str, Any]) -> str:
    """The report as one collapsible block of `key: value` lines, ready to paste into an issue."""
    lines: list[str] = []
    for group, value in data.items():
        if group == "report_version":
            continue
        if lines:
            lines.append("")
        lines.append(f"[{group}]")
        lines += _flat(value, "") if value is not None else ["not in a git repository"]
    body = "\n".join(lines).replace("```", "'''").replace("</details>", "<\\/details>")
    return (f"<details><summary>swfactory report v{data['report_version']}</summary>\n\n```text\n{body}\n```\n\n"
            "</details>")


def _flat(value: Any, prefix: str) -> list[str]:
    if isinstance(value, dict) and value:
        lines: list[str] = []
        for key, item in value.items():
            lines += _flat(item, f"{prefix}{key}.")
        return lines
    name = prefix.rstrip(".")
    if isinstance(value, list) and len(value) > 1 and all(isinstance(item, str) and " " in item for item in value):
        return [f"{name}[{n}]: {item}" for n, item in enumerate(value, 1)]
    return [f"{name}: {_text(value)}"]


def _text(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, list):
        return ", ".join(_text(item) for item in value) if value else "none"
    if isinstance(value, dict):
        return "none"
    return str(value)
