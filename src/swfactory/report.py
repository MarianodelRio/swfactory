"""`swfactory report`: a short, redacted block a person pastes into a GitHub bug report.

Not `swfactory doctor`: that analyzes a repository for `/factory-init` and is not safe to paste.
Here every field is on an allowlist (built by name below, never by copying a source), every string
has the home folder, the repository root, the user and host names replaced and goes through
`mask_secrets`, and a final `redacted` summary counts what was replaced. Remote URLs, repository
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

from swfactory import __version__, config, git, init, orca, paths, system
from swfactory.output import MASK, FactoryError, mask_secrets

REPORT_VERSION = 1
VERSION_TIMEOUT = 3.0
ORCA_TIMEOUT = 5.0
OVERALL_TIMEOUT = 10.0
# The agent CLIs whose presence is reported. Add one here and it appears in the report.
AGENTS = ("claude", "codex")
MAX_LISTED = 10


def build(cwd: Path) -> dict[str, Any]:
    """The report for the folder `cwd`, already redacted."""
    root = _repo_root(cwd)
    min_version = _min_version(root)
    with ThreadPoolExecutor(max_workers=8) as pool:
        orca_job = pool.submit(orca.snapshot, min_version, VERSION_TIMEOUT, ORCA_TIMEOUT, OVERALL_TIMEOUT)
        git_job = pool.submit(_probe, lambda: _first_version(git.version(VERSION_TIMEOUT)))
        gh_job = pool.submit(_gh, root or cwd)
        uv_job = pool.submit(lambda: system.probe_version("uv", timeout=VERSION_TIMEOUT)["version"])
        agent_jobs = {name: pool.submit(system.probe_version, name, None, VERSION_TIMEOUT) for name in AGENTS}
        repo_job = pool.submit(_repo, root) if root else None
        snapshot = orca_job.result()
        data: dict[str, Any] = {
            "report_version": REPORT_VERSION,
            "swfactory": _swfactory(),
            "tools": {"git": git_job.result(), "gh": gh_job.result(), "uv": uv_job.result()},
            "orca": {k: v for k, v in snapshot.items() if k != "problems"},
            "agents": {name: job.result() for name, job in agent_jobs.items()},
            "repo": repo_job.result() if repo_job else None,
        }
    data["doctor"] = _doctor(root, snapshot["problems"]) if root else None
    return _redact(data, root)


def _repo_root(cwd: Path) -> Path | None:
    try:
        return git.toplevel(cwd)
    except FactoryError:  # not a repository, or no git: the report records the rest
        return None


def _min_version(root: Path | None) -> str:
    """The configured Orca floor (the default if there is no readable config)."""
    try:
        if root and (root / ".factory" / "config.toml").is_file():
            return str(config.load_config(root / ".factory" / "config.toml")["orca"]["min_version"])
    except FactoryError:
        pass
    return str(config.DEFAULTS["orca"]["min_version"])


def _probe(fn: Callable[[], Any]) -> Any:
    """`fn()`; None if the tool is missing or failed, "timeout" if it did not answer in time."""
    try:
        return fn()
    except FactoryError as exc:
        return "timeout" if exc.code.endswith("_timeout") else None


def _first_version(text: str) -> str | None:
    return system.parse_version(text)


def _gh(cwd: Path) -> dict[str, Any]:
    version = _probe(lambda: _first_version(git.gh_version(cwd, VERSION_TIMEOUT)))
    if version is None:
        return {"version": None, "authenticated": None}
    authenticated = _probe(lambda: git.gh_authenticated(cwd, VERSION_TIMEOUT))
    return {"version": version, "authenticated": authenticated}


def _swfactory() -> dict[str, Any]:
    return {
        "version": __version__,
        "install": _install_method(),
        "python": {"version": platform.python_version(), "implementation": platform.python_implementation()},
        "os": {"system": platform.system(), "release": platform.release(), "machine": platform.machine()},
    }


def _install_method() -> str:
    """Best effort: a checkout (editable or run from source), uv tool, pipx, pip, else unknown."""
    try:
        dist = importlib.metadata.distribution("swfactory")
    except importlib.metadata.PackageNotFoundError:
        dist = None
    here = Path(__file__).resolve()
    if (here.parents[2] / "pyproject.toml").is_file() and (here.parents[2] / ".git").exists():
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


def _repo(root: Path) -> dict[str, Any]:
    """Facts about the repository, read-only: counts and names, never values or content."""
    present = (root / ".factory").is_dir()
    info: dict[str, Any] = {"factory_present": present, "schema_version": None, "tasks": {}, "config": {},
                            "template_drift": None, "board_port": None}
    if not present:
        return info
    raw = _raw_config(root / ".factory" / "config.toml")
    if raw is None:
        info["config"] = "invalid"
    else:
        info["schema_version"] = raw.get("schema_version") if isinstance(raw.get("schema_version"), int) else None
        info["config"] = _config_keys(raw)
        port = (raw.get("board") or {}).get("port") if isinstance(raw.get("board"), dict) else None
        if isinstance(port, int) and port != config.DEFAULTS["board"]["port"]:
            info["board_port"] = port
    info["tasks"] = _task_counts()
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
    """Section -> key names (never values). `templates` is only counted: its keys are file paths."""
    found: dict[str, Any] = {}
    for section, value in sorted(raw.items()):
        if section == "templates" and isinstance(value, dict):
            found[section] = f"{len(value)} entries"
        elif isinstance(value, dict):
            found[section] = sorted(str(key) for key in value)
        elif isinstance(value, list):
            found[section] = f"{len(value)} entries"
    return found


def _task_counts() -> dict[str, int]:
    """Recorded tasks per state, read straight from the state files (no rebuilds, no sync)."""
    counts: dict[str, int] = {}
    try:
        files = sorted(paths.state_dir().glob("CHG-*.json"))
    except FactoryError:
        return counts
    for file in files:
        try:
            state = json.loads(file.read_text(encoding="utf-8")).get("state")
        except (OSError, ValueError, AttributeError):
            state = "unreadable"
        key = str(state) if state else "unstarted"
        counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items()))


def _template_drift(root: Path) -> dict[str, Any]:
    """Installed `factory-template` marks against the shipped ones, as `init` writes them."""
    outdated: list[str] = []
    counts = {"checked": 0, "current": 0, "outdated": 0, "missing": 0}
    installed_any = any((root / base).is_dir() for base in init.SKILL_BASES)
    for rel, shipped_text in init._skill_files().items():
        shipped = init.MARK.search(shipped_text)
        if not shipped or not installed_any:
            continue
        for base in init.SKILL_BASES:
            path = f"{base}/{rel}"
            counts["checked"] += 1
            file = root / path
            if not file.is_file():
                counts["missing"] += 1
                continue
            found = init.MARK.search(file.read_text(encoding="utf-8", errors="ignore"))
            if found and int(found.group(2)) >= int(shipped.group(2)):
                counts["current"] += 1
            else:
                counts["outdated"] += 1
                outdated.append(f"{path}@{found.group(2) if found else 'none'} (shipped @{shipped.group(2)})")
    return {**counts, "outdated_files": outdated[:MAX_LISTED]}


def _doctor(root: Path, orca_problems: list[str]) -> dict[str, Any]:
    """Doctor's problems and warnings. `init.doctor` itself is not used: it asks Orca a dozen
    questions (each allowed 120 s), runs `git status` and `gh`, which this report already probes
    with short timeouts. The problems are Orca's (the only kind doctor raises), from the bounded
    snapshot; the warnings are doctor's own file-reading checks, run as they are."""
    problems = [f"Orca: {message}" for message in orca_problems]
    warnings = (init._permission_warnings(root) + init._stale_references(root)
                + init._shared_test_environment_warning(root))
    return {"problems_count": len(problems), "warnings_count": len(warnings), "problems": problems,
            "warnings": warnings}


# --- redaction ---------------------------------------------------------------------------------


class Redactor:
    """Replaces the repo root, the home folder and the user/host names in every string, then masks
    secrets, counting each kind."""

    def __init__(self, root: Path | None) -> None:
        self.counts = {"home_paths": 0, "repo_paths": 0, "secrets": 0}
        self.paths: list[tuple[str, str, str]] = []  # (text to find, replacement, count key)
        if root:
            self.paths += [(text, "<repo>", "repo_paths") for text in _spellings(root)]
        self.paths += [(text, "~", "home_paths") for text in _spellings(Path.home())]
        self.paths.sort(key=lambda item: -len(item[0]))
        names = {getpass.getuser() if _has_user() else "", os.environ.get("USER", ""), os.environ.get("USERNAME", ""),
                 platform.node(), socket.gethostname()}
        self.names = [re.compile(rf"(?<![\w-]){re.escape(n)}(?![\w-])") for n in sorted(names, key=len) if len(n) >= 3]

    def text(self, value: str) -> str:
        for find, replacement, key in self.paths:
            self.counts[key] += value.count(find)
            value = value.replace(find, replacement)
        for pattern in self.names:
            value = pattern.sub("<user>", value)
        before = value.count(MASK)
        value = mask_secrets(value)
        self.counts["secrets"] += value.count(MASK) - before
        return value

    def apply(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {self.text(str(key)): self.apply(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.apply(item) for item in value]
        return value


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
    redactor = Redactor(root)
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
