"""Read-only facts about a repository for `swfactory doctor`: its projects, the commands they
offer, its CI jobs, Compose services, Orca worktree hooks and GitHub settings.

Nothing here fails doctor: an unreadable file is skipped or listed with its `error`, and the text
taken from the repository is masked.
"""

from __future__ import annotations

import json
import os
import re
import sys
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

import yaml

from swfactory.adapters import git
from swfactory.adapters import github as github_adapter
from swfactory.core.output import FactoryError, redact_secrets

STACKS = ("python", "node", "go", "rust")
MAX_DEPTH = 3  # folders below the root where a manifest is still looked for
MAX_RUN_LINES = 20
GH_TIMEOUT = 30.0
COMPOSE_PATTERNS = ("compose*.y*ml", "docker-compose*.y*ml")
ORCA_YAML = ("orca.yaml", "orca.yml")
JUSTFILES = ("justfile", "Justfile", ".justfile")
# File name pattern -> the stack it shows, None for a manifest that does not name one.
MANIFESTS: tuple[tuple[str, str | None], ...] = (
    ("pyproject.toml", "python"), ("setup.py", "python"), ("requirements*.txt", "python"),
    ("package.json", "node"), ("go.mod", "go"), ("Cargo.toml", "rust"), ("Makefile", None),
    *((name, None) for name in JUSTFILES), *((pattern, None) for pattern in COMPOSE_PATTERNS),
)
# A rule line: not indented, not `.PHONY`-like, a pattern, a variable or an assignment.
MAKE_RULE = re.compile(r"^([^\s:=#$%.][^:=#$%\n]*?)[ \t]*::?(?![:=])", re.MULTILINE)
QUOTED = re.compile(r"\"[^\"\n]*\"|'[^'\n]*'")
JUST_RECIPE = re.compile(r"^@?([A-Za-z_][\w-]*)(?:[ \t]+[^:#\n]*?)?[ \t]*:(?!=)", re.MULTILINE)
YAML_ERRORS = (OSError, ValueError, RecursionError, yaml.YAMLError)


def projects(root: Path) -> list[dict[str, Any]]:
    """Every folder, up to `MAX_DEPTH`, with a manifest tracked by git: `{path, stack, files}`."""
    found: dict[str, dict[str, str | None]] = {}
    for tracked in git.tracked_files(root):
        name = tracked.rpartition("/")[2]  # the cheap checks first: most files are no manifest
        if tracked.count("/") > MAX_DEPTH:
            continue
        for pattern, stack in MANIFESTS:
            if fnmatch(name, pattern):
                if (root / tracked).is_file():
                    found.setdefault(PurePosixPath(tracked).parent.as_posix(), {})[name] = stack
                break
    return [{"path": folder, "stack": [s for s in STACKS if s in files.values()], "files": sorted(files)}
            for folder, files in sorted(found.items())]


def commands(root: Path, found: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Every Makefile target, `package.json` script and `justfile` recipe of the projects, as
    `{path, tool, name, command}`. `command` is the script's text for npm, and how to call it for
    make and just."""
    result: list[dict[str, str]] = []
    for project in found:
        for file in project["files"]:
            where = root / project["path"] / file
            if file == "Makefile":
                names = [n for line in MAKE_RULE.findall(read_text(where)) for n in line.split()]
                entries = [("make", name, f"make {name}") for name in dict.fromkeys(names)]
            elif file in JUSTFILES:
                names = JUST_RECIPE.findall(QUOTED.sub('""', read_text(where)))
                entries = [("just", name, f"just {name}") for name in dict.fromkeys(names)]
            elif file == "package.json":
                entries = [("npm", name, command) for name, command in package_scripts(where)]
            else:
                continue
            result += [{"path": project["path"], "tool": tool, "name": redact_secrets(name),
                        "command": redact_secrets(command)} for tool, name, command in entries]
    return result


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def package_scripts(path: Path) -> list[tuple[str, str]]:
    try:
        scripts = json.loads(read_text(path))["scripts"].items()
    except (ValueError, RecursionError, KeyError, TypeError, AttributeError):
        return []
    return [(name, command) for name, command in scripts if isinstance(command, str)]


def _yaml_mapping(path: Path) -> dict[Any, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("not a YAML mapping")
    return data


def _sub_mapping(data: dict[Any, Any], key: str) -> dict[Any, Any]:
    value = data.get(key) or {}
    if not isinstance(value, dict):
        raise ValueError(f"`{key}` is not a mapping")
    return value


def _error(exc: Exception) -> str:
    return redact_secrets(" ".join(str(exc).split()))


def _text(value: Any) -> str | None:
    return None if value is None else redact_secrets(str(value))


def ci_jobs(root: Path) -> list[dict[str, Any]]:
    """Per workflow file, its triggers and jobs; `{file, error}` for one that cannot be read."""
    result: list[dict[str, Any]] = []
    for path in sorted((root / ".github" / "workflows").glob("*.y*ml")):
        file = path.relative_to(root).as_posix()
        try:
            data = _yaml_mapping(path)
            jobs = _sub_mapping(data, "jobs")
        except YAML_ERRORS as exc:
            result.append({"file": file, "error": _error(exc)})
            continue
        # YAML 1.1 reads the unquoted key `on` as true.
        on = data.get("on", data.get(True))
        triggers = [on] if isinstance(on, str) else list(on) if isinstance(on, list | dict) else []
        result.append({"file": file, "triggers": [str(t) for t in triggers],
                       "jobs": [_job(str(key), job) for key, job in jobs.items()]})
    return result


def _job(key: str, job: Any) -> dict[str, Any]:
    job = job if isinstance(job, dict) else {}
    services, steps, timeout = job.get("services"), job.get("steps"), job.get("timeout-minutes")
    runs = []
    for step in steps if isinstance(steps, list) else []:
        script = step.get("run") if isinstance(step, dict) else None
        if isinstance(script, str) and script.strip():
            runs.append(redact_secrets(script.strip().splitlines()[0]))
    return {
        "id": key,
        "name": _text(job.get("name")),
        "services": [str(name) for name in services] if isinstance(services, dict) else [],
        "timeout_minutes": timeout if isinstance(timeout, int | float) else _text(timeout),
        "run": runs[:MAX_RUN_LINES],
    }


def compose(root: Path, found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per Compose file of the projects, its services (`name`, `image`)."""
    result = []
    for project in found:
        for file in project["files"]:
            if not any(fnmatch(file, pattern) for pattern in COMPOSE_PATTERNS):
                continue
            path = (PurePosixPath(project["path"]) / file).as_posix()
            try:
                services = _sub_mapping(_yaml_mapping(root / path), "services")
            except YAML_ERRORS as exc:
                result.append({"path": path, "services": [], "error": _error(exc)})
                continue
            result.append({"path": path, "services": [
                {"name": str(name), "image": _text(spec.get("image")) if isinstance(spec, dict) else None}
                for name, spec in services.items()]})
    return result


def worktree_scripts(root: Path) -> dict[str, str]:
    """The scripts the repo's `orca.yaml` runs for a worktree, by hook name (`setup`, `archive`); hooks
    set in Orca's UI are not read. A file that cannot be read or parsed counts as no script."""
    scripts: dict[str, str] = {}
    for name in ORCA_YAML:
        try:
            found = _yaml_mapping(root / name).get("scripts")
        except YAML_ERRORS:
            continue
        if isinstance(found, dict):
            for hook in ("setup", "archive"):
                script = found.get(hook)
                if isinstance(script, str) and script.strip():
                    scripts.setdefault(hook, script)
    return scripts


def worktree_hooks(root: Path) -> dict[str, bool]:
    """Which scripts the repo's `orca.yaml` runs for a worktree."""
    scripts = worktree_scripts(root)
    return {"setup": "setup" in scripts, "archive": "archive" in scripts}


def github(root: Path) -> tuple[dict[str, Any] | None, str | None]:
    """The GitHub repository's settings and the rules of its default branch, or None and why (no
    `gh`, no login, no GitHub remote, or any other failure)."""
    try:
        repo = github_adapter.repo_settings(root, GH_TIMEOUT)
        branch = repo["defaultBranchRef"]["name"]
        methods = (("merge", "mergeCommitAllowed"), ("squash", "squashMergeAllowed"),
                   ("rebase", "rebaseMergeAllowed"))
        found: dict[str, Any] = {
            "visibility": repo["visibility"].lower(),
            "default_branch": branch,
            "merge_methods": [method for method, key in methods if repo[key]],
            "delete_branch_on_merge": bool(repo["deleteBranchOnMerge"]),
            "rules": None,
            "required_checks": None,
        }
    except FactoryError as exc:
        return None, redact_secrets(exc.message)
    except (ValueError, KeyError, TypeError, AttributeError):
        return None, "gh gave an answer swfactory does not understand"
    # The rules endpoint can be refused (a private repository on some plans): keep the rest.
    try:
        rules = github_adapter.branch_rules(repo["nameWithOwner"], quote(branch, safe=""), root, GH_TIMEOUT)
        found["rules"] = list(dict.fromkeys(rule["type"] for rule in rules))
        found["required_checks"] = list(dict.fromkeys(
            check["context"] for rule in rules if rule["type"] == "required_status_checks"
            for check in rule["parameters"]["required_status_checks"]))
    except FactoryError as exc:
        return found, f"the rules of {branch} could not be read: {redact_secrets(exc.message)}"
    except (ValueError, KeyError, TypeError, AttributeError):
        return found, f"the rules of {branch} could not be read: gh gave an answer swfactory does not understand"
    return found, None


PARALLEL_TEST_FLAG = re.compile(r"(?:^|\s)(?:-n(?:\s|\d|=)|--shard(?:\s|=|$))")
PYTEST_WORD = re.compile(r"\bpytest\b")


def read_meminfo() -> tuple[int, int] | None:
    """`(MemTotal, MemAvailable)` in kB from `/proc/meminfo` on Linux, or None."""
    if sys.platform != "linux":
        return None
    try:
        text = Path("/proc/meminfo").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    values: dict[str, int] = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        if key in ("MemTotal", "MemAvailable"):
            parts = rest.split()
            if parts:
                try:
                    values[key] = int(parts[0])
                except ValueError:
                    return None
    if "MemTotal" in values and "MemAvailable" in values:
        return values["MemTotal"], values["MemAvailable"]
    return None


def machine() -> dict[str, int | None]:
    """Host CPU cores and Linux memory in MB (None off Linux or when `/proc/meminfo` is unreadable)."""
    mem = read_meminfo()
    return {
        "cores": os.cpu_count(),
        "total_memory_mb": mem[0] // 1024 if mem is not None else None,
        "available_memory_mb": mem[1] // 1024 if mem is not None else None,
    }


def ci_parallel_tests(root: Path, test_command: str | None) -> bool | None:
    """Whether a CI workflow runs `pytest` with `-n` or `--shard` while `test_command` does not;
    None when there are no workflows or `test_command` is unknown."""
    if not test_command or test_command == "ask":
        return None
    files = sorted((root / ".github" / "workflows").glob("*.y*ml"))
    if not files:
        return None
    ci_parallel = False
    readable = False
    for path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        readable = True
        if PYTEST_WORD.search(text) and PARALLEL_TEST_FLAG.search(text):
            ci_parallel = True
            break
    if not readable:
        return None
    if not ci_parallel:
        return False
    return not bool(PARALLEL_TEST_FLAG.search(test_command))
