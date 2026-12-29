"""First-time trust: the "do you trust this folder?" question an agent asks in a repository it has not
seen, which an unattended agent cannot answer. `/factory-init` marks the main checkout as trusted in
each installed agent's own user configuration; worktrees of the repository inherit it.

- Claude Code: `projects["<repository>"].hasTrustDialogAccepted = true` in `<config dir>/.claude.json`,
  where the config dir is `$CLAUDE_CONFIG_DIR` or, when unset, the home folder (`~/.claude.json`). Orca
  terminals run Claude with `CLAUDE_CONFIG_DIR` set to the account's home, so each Orca account has its
  own file.
- Codex: `[projects."<repository>"] trust_level = "trusted"` in `$CODEX_HOME/config.toml`
  (`~/.codex/config.toml`). Codex writes the key as the canonical path (on Windows without the `\\\\?\\`
  prefix and in lowercase) in a table of its own, and looks it up the same way.

Both files belong to the agent, not to swfactory, and may hold credentials: this module reads and writes
them only here, changes nothing but that one key (the rest is kept, to the byte for Codex's TOML), never
prints or returns their content, keeps their permissions and leaves a backup of each file it changes next
to it. A file it cannot parse or edit safely is left alone and reported. Claude rewrites `.claude.json`
while it runs, so the file is read again right before the write and written at once; a Claude running in
that config can still overwrite the change, which is why init recommends having none open.

The same care applies to the saved allow rules some agents need so that they do not stop to ask (today
Antigravity's `permissions.allow`): `/factory-init` adds only the missing ones.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from swfactory.adapters import agents as agent_providers
from swfactory.adapters.agents.base import TrustError
from swfactory.adapters.agents.claude import set_claude_trust
from swfactory.adapters.agents.codex import set_codex_trust
from swfactory.core import system
from swfactory.store import config
from swfactory.store.config import AGENT_PROGRAMS

__all__ = [
    "BACKUP_INFIX",
    "TRUSTED",
    "UNREADABLE",
    "UNTRUSTED",
    "RuleTarget",
    "Target",
    "TrustError",
    "apply",
    "apply_rules",
    "check",
    "check_rules",
    "fix_hint",
    "installed",
    "rule_targets",
    "set_claude_trust",
    "set_codex_trust",
    "stamp",
    "targets",
    "which",
]

TRUSTED, UNTRUSTED, UNREADABLE = "trusted", "not_trusted", "unreadable"
BACKUP_INFIX = ".swfactory-bak-"
which = shutil.which  # a seam for the tests: whether an agent is installed


@dataclass(frozen=True)
class Target:
    agent: str
    file: Path
    key: str  # the repository as that agent's file names it


def installed(agent: str) -> bool:
    provider = agent_providers.find(agent)
    program = provider.program if provider and provider.program else AGENT_PROGRAMS.get(agent, agent)
    return which(program) is not None


def configured_agents(configured: dict[str, Any] | None) -> tuple[str, ...] | None:
    """The agents configured in `[agents]`, or None when none is pinned (so any installed agent can
    be used by default)."""
    if configured is None:
        return None
    agents_cfg = configured.get("agents")
    if not isinstance(agents_cfg, dict):
        return None
    if not str(agents_cfg.get("lead") or "").strip():
        return None
    names = agent_providers.names()
    found = [value for value in agents_cfg.values() if isinstance(value, str) and value in names]
    return tuple(dict.fromkeys(found)) if found else None


def repo_agents(root: Path | None) -> tuple[str, ...] | None:
    """`configured_agents` for `root`'s `.factory/config.toml`, or None when absent or unpinned."""
    if root is None or not (root / ".factory" / "config.toml").is_file():
        return None
    return configured_agents(config.load_config(root / ".factory" / "config.toml"))


def targets(main: Path, accounts: dict[str, Any] | None = None,
            agents: tuple[str, ...] | None = None) -> list[Target]:
    """The files to check or change, for each installed agent among `agents` (default: all registered
    providers). `accounts` is `orca.accounts()`, given only when Orca is in use."""
    found: list[Target] = []
    selected = agent_providers.names() if agents is None else agents
    for agent in selected:
        provider = agent_providers.find(agent)
        if provider is None or not installed(agent):
            continue
        homes = [str(a["home"]) for a in ((accounts or {}).get(agent) or {}).get("accounts", []) if a.get("home")]
        key = provider.trust_key(main)
        found += [Target(agent, f, key) for f in provider.trust_files(homes)]
    return found


@dataclass(frozen=True)
class RuleTarget:
    agent: str
    file: Path  # the settings that hold its saved allow rules


def rule_targets(agents: tuple[str, ...] | None = None) -> list[RuleTarget]:
    """The settings to check or change, for each installed agent among `agents` that needs allow rules."""
    found: list[RuleTarget] = []
    for agent in agent_providers.names() if agents is None else agents:
        provider = agent_providers.find(agent)
        file = provider.permissions_file() if provider and installed(agent) else None
        if file is not None:
            found.append(RuleTarget(agent, file))
    return found


def _read(file: Path) -> str | None:
    try:
        return file.read_bytes().decode("utf-8")  # bytes: its line ends are kept
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise TrustError(f"{file} cannot be read: {type(exc).__name__}") from exc


def _edit(target: Target, text: str | None) -> str | None:
    provider = agent_providers.find(target.agent)
    if provider is None:
        return None
    return provider.edit_trust(text, target.key, target.file)


def _has_folder(target: Target) -> None:
    """Some providers require their config directory to already exist (never invented)."""
    provider = agent_providers.find(target.agent)
    if provider is not None and provider.requires_trust_dir and not target.file.parent.is_dir():
        raise TrustError(f"{target.file.parent} does not exist: {target.agent} has not been used with it yet")


def _private_copy(folder: Path, text: str, like: Path | None) -> Path:
    """A new file in `folder` holding `text`, readable only by the person from the start, then with the
    permissions of `like`."""
    fd, name = tempfile.mkstemp(dir=folder, prefix=".", suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(text.encode("utf-8"))
            out.flush()
            os.fsync(out.fileno())
        if like is not None:
            shutil.copymode(like, tmp)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return tmp


def _put(folder: Path, text: str, like: Path | None, place: Path) -> None:
    tmp = _private_copy(folder, text, like)
    try:
        system.replace(tmp, place)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def check(target: Target) -> tuple[str, str | None]:
    """(`trusted`, `not_trusted` or `unreadable`, and why it is unreadable). Reads only."""
    try:
        _has_folder(target)
        return (TRUSTED if _edit(target, _read(target.file)) is None else UNTRUSTED), None
    except TrustError as exc:
        return UNREADABLE, str(exc)


def fix_hint(agent: str, main: Path) -> str:
    """What to run, or the exact key to set by hand."""
    provider = agent_providers.find(agent)
    return provider.trust_fix_hint(main) if provider else ""


def check_rules(target: RuleTarget) -> tuple[str, list[str], str | None]:
    """(`trusted`, `not_trusted` or `unreadable`, the missing rules, why it is unreadable). Reads only."""
    provider = agent_providers.find(target.agent)
    try:
        if not target.file.parent.is_dir():
            raise TrustError(f"{target.file.parent} does not exist: {target.agent} has not been used yet")
        missing = provider.missing_permissions(_read(target.file), target.file) if provider else []
    except TrustError as exc:
        return UNREADABLE, [], str(exc)
    return (UNTRUSTED if missing else TRUSTED), missing, None


def stamp(now: datetime | None = None) -> str:
    return (now or datetime.now()).strftime("%Y%m%d-%H%M%S")


def apply(target: Target, when: str) -> str | None:
    """Trust the repository in `target.file` (see `_rewrite`). Raises TrustError."""
    _has_folder(target)
    return _rewrite(target.file, lambda text: _edit(target, text), when)


def apply_rules(target: RuleTarget, when: str) -> str | None:
    """Add the missing allow rules to `target.file` (see `_rewrite`). Raises TrustError."""
    provider = agent_providers.find(target.agent)
    problem = check_rules(target)[2]
    if provider is None or problem:
        raise TrustError(problem or f"unknown agent {target.agent}")
    return _rewrite(target.file, lambda text: provider.add_permissions(text, target.file), when)


def _rewrite(path: Path, edit: Callable[[str | None], str | None], when: str) -> str | None:
    """Read `path` again, `edit` it and replace the file atomically with its permissions, after copying it
    next to itself once (`<file>.swfactory-bak-<when>`). Returns the backup's name (the file's when it was
    new), or None when nothing had to change. Raises TrustError."""
    try:
        file = path.resolve() if path.is_symlink() else path  # a dotfiles link stays a link
    except (OSError, RuntimeError) as exc:  # a loop
        raise TrustError(f"{path} cannot be read: {type(exc).__name__}") from exc
    text = _read(file)
    new = edit(text)
    if new is None:
        return None
    backup = None
    try:
        file.parent.mkdir(parents=True, exist_ok=True)  # Codex's folder exists once it has run
        if text is not None:
            backup = file.with_name(file.name + BACKUP_INFIX + when)
            if not backup.exists():  # two in one second: the first one holds the original
                _put(file.parent, text, file, backup)
        _put(file.parent, new, file if text is not None else None, file)
    except OSError as exc:
        raise TrustError(f"{file} could not be written ({type(exc).__name__})") from exc
    return backup.name if backup else file.name
