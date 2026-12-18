"""The models an agent can run, from Orca's model catalog, and turning what the person says
("opus 5.5", "GPT 6.1 Sol") into the provider's model id.

The catalog is an internal file of Orca in its settings folder: `agent-model-catalog.db` (SQLite), or
`agent-model-catalog.json` in older versions. If it
cannot be read, or does not list the agent, what the person said is completed to the provider's id
scheme when it follows it: Claude's `claude-<family>-<major>-<minor>` ("opus 5.5" is
`claude-opus-5-5`) and its aliases in lowercase (`Opus` is `opus`), and OpenAI's lowercase
`gpt-<version>-<codename>` ("GPT 6.1 Sol" and "Sol 6.1" are both `gpt-6.1-sol`). Any other name is
passed as the person wrote it (with spaces turned into dashes). A warning says so either way, unless Orca
is not in use (there is no catalog to miss).

Raises FactoryError with these codes (EXIT_USAGE):
- model_unknown: the catalog lists the agent but no model matches; `details` lists them.
- model_ambiguous: several models match; `details` lists them.
- effort_unknown: the model does not take that reasoning effort; `details` lists the ones it does.
"""

from __future__ import annotations

import base64
import json
import os
import re
import sqlite3
from contextlib import closing
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from swfactory import orca
from swfactory.output import EXIT_USAGE, FactoryError

CATALOG_DIRS = (".config/orca", "Library/Application Support/orca", "AppData/Roaming/orca")
CATALOG_DB = "agent-model-catalog.db"
CATALOG_FILE = "agent-model-catalog.json"  # older versions of Orca
# Claude's ids: claude-<family>-<major>[-<minor>][-<date>][1m]. Without the `claude-` prefix, only
# these families are completed.
CLAUDE_FAMILIES = ("opus", "sonnet", "haiku", "fable")
CLAUDE_ID = re.compile(r"(?:claude-)?([a-z]+)-(\d+(?:-\d{1,2})*)(-\d{8})?(\[1m\])?")
# Claude Code's aliases (`default` resets to the account's model); each takes a `[1m]` suffix.
CLAUDE_ALIAS = re.compile(r"(?:default|best|fable|opus|sonnet|haiku|opusplan)(?:\[1m\])?")
# OpenAI's ids for Codex: gpt-<major>[.<minor>][-<tier or variant>...], always lowercase.
GPT_ID = re.compile(r"gpt-\d+(?:\.\d+)?(?:-[a-z0-9]+)*")
# OpenAI's codenames for Codex's current models (it renames this line often; update this list when
# it does). Without the `gpt-` prefix, only these are completed, in either order with the version.
GPT_CODENAMES = ("astra", "sol", "terra", "luna")
GPT_BARE = re.compile(
    r"(?:(?P<name1>{names})-(?P<ver1>\d+(?:\.\d+)?)|(?P<ver2>\d+(?:\.\d+)?)-(?P<name2>{names}))".format(
        names="|".join(GPT_CODENAMES)))
GEMINI_CODENAMES = ("neon", "carbon", "hydrogen")
GEMINI_ID = re.compile(r"gemini-[a-z0-9.]+(?:-[a-z0-9.]+)*")
GEMINI_BARE = re.compile(
    r"(?:(?P<name1>{names})-(?P<ver1>\d+(?:\.\d+)?)|(?P<ver2>\d+(?:\.\d+)?)-(?P<name2>{names}))".format(
        names="|".join(GEMINI_CODENAMES)))


def catalog(home: Path) -> dict[str, list[dict[str, Any]]] | None:
    """Agent -> its models ({id, label, default, efforts}, and full_id when the id is an alias of it), or None
    when the catalog is unreadable."""
    return read_catalog(home)[0]


def read_catalog(home: Path) -> tuple[dict[str, list[dict[str, Any]]] | None, list[str]]:
    """(`catalog`, the agents whose newest entry cannot be read). An agent that cannot be read from the file
    is asked of Orca's CLI (once per process); one that cannot be read at all is never replaced by an older
    entry. The catalog is None when no agent could be read."""
    folders = [home / d for d in CATALOG_DIRS]
    if os.environ.get("APPDATA"):
        folders.append(Path(os.environ["APPDATA"]) / "orca")
    for folder in folders:
        rows = _db_entries(folder / CATALOG_DB)
        if rows is None:
            rows = _json_entries(folder / CATALOG_FILE)
        if rows is None:
            continue
        found: dict[str, list[dict[str, Any]]] = {}
        unreadable: list[str] = []
        for agent_name, entry in rows.items():
            models = ((entry or {}).get("discovered") or {}).get("models") if entry is not None else None
            if models is None:
                models = _orca_models(agent_name)
            if not isinstance(models, list):
                unreadable.append(agent_name)
                continue
            found[agent_name] = _normalized(agent_name, models)
        return (found or None) if unreadable else found, unreadable
    return None, []


def _normalized(agent_name: str, models: list[Any]) -> list[dict[str, Any]]:
    return [
        {"id": str(m["id"]), "label": str(m.get("label") or m["id"]), "default": bool(m.get("isDefault")),
         "efforts": [str(e["value"]) for e in m.get("efforts") or [] if isinstance(e, dict) and "value" in e],
         **({"full_id": str(m["resolvedModel"])} if m.get("resolvedModel") not in (None, m["id"]) else {})}
        for m in models
        if isinstance(m, dict) and m.get("id")
        and (agent_name != "antigravity" or str(m["id"]).startswith("gemini-"))
    ]


_orca_asked: dict[str, list[Any] | None] = {}  # agent -> what Orca's CLI answered, once per process


def _orca_models(agent_name: str) -> list[Any] | None:
    """The agent's models from `orca agent models`, when Orca is installed and running; else None."""
    if agent_name not in _orca_asked:
        found = None
        if orca.installed() and orca.ready():
            try:
                answer = orca.agent_models(agent_name)
                found = answer["models"] if isinstance(answer.get("models"), list) else None
            except (FactoryError, OSError, KeyError, AttributeError):
                found = None
        _orca_asked[agent_name] = found
    return _orca_asked[agent_name]


def _decoded(value: Any) -> Any:
    """One row's value: plain JSON, or `z1:` + base64 of zstd (recent Orca). Raises ValueError when it
    cannot be read here (no zstd before Python 3.14, or damaged)."""
    if isinstance(value, str) and value.startswith("z1:"):
        try:
            from compression import zstd  # type: ignore[import-not-found,unused-ignore]  # Python 3.14+
        except ImportError as exc:
            raise ValueError("zstd is not available") from exc
        try:
            value = zstd.decompress(base64.b64decode(value[3:])).decode("utf-8")
        except Exception as exc:  # noqa: BLE001 - whatever the decoder says, the row is unreadable
            raise ValueError("damaged row") from exc
    return json.loads(value)


def _db_entries(path: Path) -> dict[str, Any] | None:
    """Agent -> its newest entry from Orca's database (opened read-only); the value is None when that row
    cannot be read. None if the database is unreadable. A row is the agent's name, a NUL and a fingerprint."""
    if not path.is_file():
        return None
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=1)) as db:
            rows = list(db.execute("SELECT key, value FROM rows ORDER BY seq"))
    except sqlite3.Error:
        return None
    newest: dict[str, Any] = {}
    for key, value in rows:
        named = str(key).split("\0", 1)[0] if "\0" in str(key) else None
        try:
            entry = _decoded(value)
        except (TypeError, ValueError):
            if named:
                newest[named] = None  # never skipped in favour of an older entry
            continue  # not every row is an agent's entry
        agent_name = named or (str(entry.get("agent")) if isinstance(entry, dict) else None)
        if agent_name and isinstance(entry, dict):
            newest[agent_name] = entry
    return newest


def _json_entries(path: Path) -> dict[str, Any] | None:
    try:
        entries = json.loads(path.read_text(encoding="utf-8")).get("entries", [])
    except (OSError, ValueError, AttributeError):
        return None
    newest: dict[str, Any] = {}
    for entry in entries if isinstance(entries, list) else []:  # an agent's newest entry comes last, and wins
        models = ((entry or {}).get("discovered") or {}).get("models") if isinstance(entry, dict) else None
        if isinstance(models, list):
            newest[str(entry.get("agent"))] = entry
    return newest


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def resolve(agent: str, wanted: str | None, effort: str | None, home: Path,
            orca_used: bool = True) -> tuple[str | None, list[str]]:
    """The model id for what the person asked (`wanted`), checking `effort` when the catalog knows
    the model's efforts. Returns (id, warnings). Without Orca (`orca_used` False: it is not where agents
    open) there is no catalog to read, and the name is completed or passed as given without a warning."""
    if not wanted:
        return None, []
    known, unreadable = read_catalog(home) if orca_used else (None, [])  # the file of an Orca no longer used is stale
    models = (known or {}).get(agent)
    if not models:
        where = ("Orca's model catalog cannot be read" if known is None or agent in unreadable
                 else f"Orca's model catalog does not list {agent}")
        given = re.sub(r"\s+", "-", wanted.strip())
        completer = {"claude": _claude_id, "codex": _gpt_id, "antigravity": _gemini_id}.get(agent, lambda _: None)
        completed = completer(wanted)
        if completed and completed != given:
            return completed, [f"{where}: passing '{wanted}' as the {agent} model '{completed}'"] * orca_used
        return given, [f"{where}: passing the model '{given}' as given"] * orca_used
    exact = [m for m in models if m["id"] == wanted.strip()]
    matches = exact or [m for m in models if _key(m["label"]) == _key(wanted)] or \
        [m for m in models if _key(wanted) in (_key(m["id"]), _key(m.get("full_id", "")))]
    listing = [f"{m['id']} ({m['label']})" for m in models]
    alias = _claude_id(wanted) if agent == "claude" else None
    if not matches and alias and CLAUDE_ALIAS.fullmatch(alias):
        return alias, []  # Claude Code takes its aliases whether or not the catalog lists them
    if not matches and agent == "antigravity" and not effort:
        wanted_id = wanted.strip()
        if any(wanted_id.lower() == f"{m['id'].lower()}-{e.lower()}" for m in models for e in m["efforts"]):
            return wanted_id, []
    if not matches:
        raise FactoryError("model_unknown", f"{agent} has no model '{wanted}'", EXIT_USAGE, listing)
    if len(matches) > 1:
        raise FactoryError("model_ambiguous", f"'{wanted}' matches several {agent} models", EXIT_USAGE,
                           [f"{m['id']} ({m['label']})" for m in matches])
    model = matches[0]
    if effort and model["efforts"] and effort not in model["efforts"]:
        raise FactoryError("effort_unknown", f"{model['label']} does not take the effort '{effort}'", EXIT_USAGE,
                           model["efforts"])
    return model["id"], []


def for_role(cfg: dict[str, Any], agent: str, role: str, home: Path,
             orca_used: bool = True) -> tuple[str | None, str | None, list[str]]:
    """The model id and effort `[models.<agent>]` sets for `role`, resolved. Returns (id, effort,
    warnings); None means the agent's own default. An agent takes no effort without a model."""
    table = cfg["models"].get(agent, {})
    wanted, effort = table.get(role) or None, table.get(f"{role}_effort") or None
    try:
        model, warnings = resolve(agent, wanted, effort, home, orca_used)
    except FactoryError as exc:
        exc.message = f"{exc.message} (models.{agent}.{role} in .factory/config.toml)"
        raise
    if effort and not model:
        warnings.append(f"models.{agent}.{role}_effort is ignored: set models.{agent}.{role} too")
        effort = None
    return model, effort, warnings


def _claude_id(wanted: str) -> str | None:
    """What the person said as a full Claude id ("Opus 5.5", "opus-5.5" and "claude-opus-5.5" are
    all `claude-opus-5-5`), or None when it is not a family and a version (an alias such as `opus`,
    an older or a cloud provider's id)."""
    said = re.sub(r"[\s._]+", "-", re.sub(r"\s*\[", "[", wanted.strip().lower()))
    if CLAUDE_ALIAS.fullmatch(said):
        return said
    match = CLAUDE_ID.fullmatch(said)
    if match is None or not (said.startswith("claude-") or match[1] in CLAUDE_FAMILIES):
        return None
    return f"claude-{match[1]}-{match[2]}{match[3] or ''}{match[4] or ''}"


def _gpt_id(wanted: str) -> str | None:
    """What the person said as an OpenAI id ("GPT 6.1 Sol", "Sol 6.1", "gpt6.1-sol" and
    "gpt-6-1-sol" are all `gpt-6.1-sol`), or None when it is not a GPT model (an `o3`, a local
    model, or a codename this version doesn't know)."""
    said = re.sub(r"[\s_]+", "-", wanted.strip().lower())
    said = re.sub(r"^gpt-?(\d+)(?:[-.](\d)(?=-|$))?", lambda m: f"gpt-{m[1]}" + (f".{m[2]}" if m[2] else ""), said)
    if GPT_ID.fullmatch(said):
        return said
    bare = GPT_BARE.fullmatch(said)
    if bare is None:
        return None
    return f"gpt-{bare['ver1'] or bare['ver2']}-{bare['name1'] or bare['name2']}"


def _gemini_id(wanted: str) -> str | None:
    """What the person said as a Gemini id ("Gemini 4 Neon", "neon 4", "4 neon" are all `gemini-4-neon`),
    or None when it is not a Gemini model."""
    said = re.sub(r"[\s_]+", "-", wanted.strip().lower())
    if GEMINI_ID.fullmatch(said):
        return said
    bare = GEMINI_BARE.fullmatch(said)
    if bare is None:
        return None
    return f"gemini-{bare['ver1'] or bare['ver2']}-{bare['name1'] or bare['name2']}"


def list_models(home: Path, agent: str | None) -> tuple[dict[str, Any], list[str]]:
    """`swfactory models`: what Orca's catalog lists, per agent, and warnings for what cannot be read."""
    known, unreadable = read_catalog(home)
    wanted = [a for a in unreadable if agent is None or a == agent]
    if known is None:
        why = (f"Orca's model catalog cannot be read for {', '.join(wanted)}: its newest entry is compressed "
               "with zstd (needs Python 3.14 or newer) and `orca agent models` gave no answer"
               if wanted else "Orca's model catalog was not found or is not readable")
        return {"available": False, "agents": {}}, [why]
    warnings = [f"Orca's model catalog cannot be read for {', '.join(wanted)}: left out (zstd needs Python 3.14 "
                "or newer, and `orca agent models` gave no answer)"] if wanted else []
    return {"available": True, "agents": {a: m for a, m in known.items() if agent is None or a == agent}}, warnings


def unlisted_models(configured: dict[str, Any] | None, home: Path,
                    roles: tuple[str, ...] = ("lead", "reviewer", "advisor", "worker")) -> list[str]:
    """Warnings for each configured `[models.*]` / `[agents]` model that Orca's catalog for that
    agent does not list (nor `resolve` accepts), with the closest listed id when there is a clear
    one. Silent when there is no catalog for that agent."""
    if not configured:
        return []
    known = catalog(home)
    if not known:
        return []
    warnings: list[str] = []
    for agent, table in configured.get("models", {}).items():
        agent_models = known.get(agent)
        if not agent_models or not isinstance(table, dict):
            continue
        ids = [m["id"] for m in agent_models]
        for role in roles:
            wanted = table.get(role)
            if not isinstance(wanted, str) or not wanted.strip():
                continue
            try:
                resolve(agent, wanted, None, home, orca_used=True)
            except FactoryError:
                closest = _closest_model(wanted, ids)
                hint = f" (closest: {closest})" if closest else ""
                warnings.append(f'models.{agent}.{role} = "{wanted}" is not in Orca\'s {agent} catalog{hint}')
    return warnings


def _closest_model(wanted: str, ids: list[str]) -> str | None:
    if not ids:
        return None
    scored = sorted(((SequenceMatcher(None, wanted.strip().lower(), mid.lower()).ratio(), mid) for mid in ids),
                    reverse=True)
    best_score, best_id = scored[0]
    second_score = scored[1][0] if len(scored) > 1 else None
    if best_score >= 0.6 and (second_score is None or best_score - second_score >= 0.1 or best_score >= 0.85):
        return best_id
    return None
