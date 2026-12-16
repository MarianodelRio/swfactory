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
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import tempfile
import tomllib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from swfactory import system
from swfactory.config import AGENT_PROGRAMS

TRUSTED, UNTRUSTED, UNREADABLE = "trusted", "not_trusted", "unreadable"
CLAUDE_FILE = ".claude.json"
CODEX_FILE = "config.toml"
BACKUP_INFIX = ".swfactory-bak-"
which = shutil.which  # a seam for the tests: whether an agent is installed


class TrustError(Exception):
    """A file that cannot be read or edited safely; the message is shown to the person."""


@dataclass(frozen=True)
class Target:
    agent: str
    file: Path
    key: str  # the repository as that agent's file names it


def installed(agent: str) -> bool:
    return which(AGENT_PROGRAMS.get(agent, agent)) is not None


def _env_dir(variable: str) -> Path | None:
    value = os.environ.get(variable, "").strip()
    return Path(value).expanduser() if value else None


def claude_files(account_homes: list[str]) -> list[Path]:
    """Every `.claude.json` a Claude Code started by swfactory may read: the one of this environment
    and the one of each Orca account's home."""
    configured = _env_dir("CLAUDE_CONFIG_DIR")
    homes = [configured if configured else Path.home(), *(Path(h) for h in account_homes if h)]
    return list(dict.fromkeys(home / CLAUDE_FILE for home in homes))


def codex_files(account_homes: list[str]) -> list[Path]:
    homes = [_env_dir("CODEX_HOME") or Path.home() / ".codex", *(Path(h) for h in account_homes if h)]
    return list(dict.fromkeys(home / CODEX_FILE for home in homes))


def claude_key(main: Path) -> str:
    """Claude names a repository by its absolute path, with forward slashes on every system."""
    return main.as_posix()


def codex_key(main: Path) -> str:
    """Codex's `project_trust_key`: the canonical path, without Windows' `\\\\?\\` prefix, in lowercase
    on Windows."""
    try:
        text = str(main.resolve())
    except OSError:
        text = str(main)
    if system.WINDOWS:
        text = text.removeprefix("\\\\?\\").lower()
    return text


def targets(main: Path, accounts: dict[str, Any] | None = None, agents: tuple[str, ...] = ("claude", "codex"),
            ) -> list[Target]:
    """The files to check or change, for each installed agent among `agents`. `accounts` is
    `orca.accounts()`, given only when Orca is in use."""
    found: list[Target] = []
    for agent in agents:
        if not installed(agent):
            continue
        homes = [str(a["home"]) for a in ((accounts or {}).get(agent) or {}).get("accounts", []) if a.get("home")]
        if agent == "claude":
            found += [Target(agent, f, claude_key(main)) for f in claude_files(homes)]
        elif agent == "codex":
            found += [Target(agent, f, codex_key(main)) for f in codex_files(homes)]
        # Antigravity: none. swfactory gives it the folder's trust per launch (`--add-dir`), so nothing is written.
    return found


def _read(file: Path) -> str | None:
    try:
        return file.read_bytes().decode("utf-8")  # bytes: its line ends are kept
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise TrustError(f"{file} cannot be read: {type(exc).__name__}") from exc


# --- Claude ------------------------------------------------------------------------------------


def _claude_data(text: str | None, file: Path) -> dict[str, Any]:
    if text is None or not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise TrustError(f"{file} is not valid JSON ({exc})") from exc
    if not isinstance(data, dict) or not isinstance(data.get("projects", {}), dict):
        raise TrustError(f"{file} has an unexpected shape")
    return data


def _claude_entry(data: dict[str, Any], key: str) -> str | None:
    """The spelling under `projects` that names the repository (any slash, on Windows any case)."""
    return next((k for k in data.get("projects", {}) if system.same_path(k, key)), None)


def _claude_trusted(data: dict[str, Any], key: str) -> bool:
    found = _claude_entry(data, key)
    entry = data["projects"][found] if found is not None else None
    return isinstance(entry, dict) and entry.get("hasTrustDialogAccepted") is True


def set_claude_trust(text: str | None, key: str, file: Path) -> str | None:
    """`text` (a `.claude.json`) with the repository trusted, or None when it already is. Only that key
    changes: a project entry that is missing is created with nothing else in it."""
    data = _claude_data(text, file)
    if _claude_trusted(data, key):
        return None
    projects = data.setdefault("projects", {})
    found = _claude_entry(data, key) or key
    entry = projects.get(found)
    if entry is None:
        projects[found] = entry = {}
    if not isinstance(entry, dict):
        raise TrustError(f"{file} has an unexpected value for the project {found}")
    entry["hasTrustDialogAccepted"] = True
    ending = "\n" if text and text.endswith("\n") else ""
    new = json.dumps(data, indent=2, ensure_ascii=False)
    try:
        new.encode("utf-8")
    except UnicodeEncodeError:  # half an emoji (a cut prompt in the history) exists only as a \\u escape
        new = json.dumps(data, indent=2)
    return new + ending


# --- Codex -------------------------------------------------------------------------------------


def _codex_data(text: str | None, file: Path) -> dict[str, Any]:
    try:
        data = tomllib.loads(text or "")
    except tomllib.TOMLDecodeError as exc:
        raise TrustError(f"{file} is not valid TOML ({exc})") from exc
    if not isinstance(data.get("projects", {}), dict):
        raise TrustError(f"{file} has an unexpected shape")
    return data


def _codex_entry(data: dict[str, Any], key: str) -> str | None:
    wanted = os.path.normcase(key) if system.WINDOWS else key
    return next((k for k in data.get("projects", {}) if (os.path.normcase(k) if system.WINDOWS else k) == wanted),
                None)


def _codex_trusted(data: dict[str, Any], key: str) -> bool:
    found = _codex_entry(data, key)
    entry = data["projects"][found] if found is not None else None
    return isinstance(entry, dict) and entry.get("trust_level") == "trusted"


def _toml_key(key: str) -> str:
    return json.dumps(key, ensure_ascii=False)  # a TOML basic string, as Codex writes it


def set_codex_trust(text: str | None, key: str, file: Path) -> str | None:
    """`text` (a `config.toml`) with the repository trusted, or None when it already is. The table
    `[projects."<key>"]` is appended when absent; when present, its `trust_level` is set. The rest of
    the file is not touched."""
    data = _codex_data(text, file)
    if _codex_trusted(data, key):
        return None
    body = text or ""
    line_end = "\r\n" if "\r\n" in body else "\n"
    expected = copy.deepcopy(data)
    found = _codex_entry(data, key)
    if found is None:
        sep = ("" if body.endswith("\n") else line_end) + line_end if body.strip() else ""
        new = f'{body}{sep}[projects.{_toml_key(key)}]{line_end}trust_level = "trusted"{line_end}'
    else:
        new = _set_level(body, found, file, line_end)
    entry = expected.setdefault("projects", {}).setdefault(found if found is not None else key, {})
    if not isinstance(entry, dict):
        raise TrustError(f"{file} has an unexpected value for the project {found}")
    entry["trust_level"] = "trusted"
    if _codex_data(new, file) != expected:  # that one key and nothing else
        raise TrustError(f"{file} could not be edited safely")
    return new


def _set_level(body: str, found: str, file: Path, line_end: str) -> str:
    spellings = {f"[projects.{_toml_key(found)}]"}
    if "'" not in found:
        spellings.add(f"[projects.'{found}']")
    lines = body.splitlines(keepends=True)
    start = next((i for i, line in enumerate(lines) for s in spellings
                  if line.strip().startswith(s) and line.strip()[len(s):].lstrip()[:1] in ("", "#")), None)
    if start is None:  # an inline table or dotted keys: not edited by text
        raise TrustError(f"{file} writes the project {found} in a form that is not edited safely")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
    level = next((i for i in range(start + 1, end) if re.match(r"\s*trust_level\s*=", lines[i])), None)
    if level is not None:
        lines[level] = f'trust_level = "trusted"{line_end if lines[level].endswith(chr(10)) else ""}'
    else:
        if not lines[start].endswith("\n"):
            lines[start] += line_end
        lines.insert(start + 1, f'trust_level = "trusted"{line_end}')
    return "".join(lines)


# --- Both --------------------------------------------------------------------------------------


def _edit(target: Target, text: str | None) -> str | None:
    setter = set_claude_trust if target.agent == "claude" else set_codex_trust
    return setter(text, target.key, target.file)


def _has_folder(target: Target) -> None:
    """Claude's folder is never invented: it must have run with it once. Codex's is made."""
    if target.agent == "claude" and not target.file.parent.is_dir():
        raise TrustError(f"{target.file.parent} does not exist: claude has not been used with it yet")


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
    if agent == "claude":
        return (f'run /factory-init, or set projects["{claude_key(main)}"].hasTrustDialogAccepted to true '
                f"in {CLAUDE_FILE}, or open claude in {main} once and accept the question")
    return (f'run /factory-init, or add [projects.{_toml_key(codex_key(main))}] with trust_level = "trusted" '
            f"to {CODEX_FILE}, or open codex in {main} once and accept the question")


def stamp(now: datetime | None = None) -> str:
    return (now or datetime.now()).strftime("%Y%m%d-%H%M%S")


def apply(target: Target, when: str) -> str | None:
    """Trust the repository in `target.file`: read it again, change that one key and replace the file
    atomically with its permissions, after copying it next to itself once (`<file>.swfactory-bak-<when>`).
    Returns the backup's name, or None when nothing had to change. Raises TrustError."""
    _has_folder(target)
    try:
        file = target.file.resolve() if target.file.is_symlink() else target.file  # a dotfiles link stays a link
    except (OSError, RuntimeError) as exc:  # a loop
        raise TrustError(f"{target.file} cannot be read: {type(exc).__name__}") from exc
    text = _read(file)
    new = _edit(target, text)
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
