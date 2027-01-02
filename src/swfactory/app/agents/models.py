"""The models an agent can run, from Orca's model catalog, and turning what the person says
("opus 5.5", "GPT 6.1 Sol") into the provider's model id.

The catalog is an internal file of Orca in its settings folder: `agent-model-catalog.db` (SQLite), or
`agent-model-catalog.json` in older versions. If it
cannot be read, or does not list the agent, what the person said is completed to the provider's id
scheme when it follows it: Claude's `claude-<family>-<major>-<minor>` ("opus 5.5" is
`claude-opus-5-5`) and its aliases in lowercase (`Opus` is `opus`), and OpenAI's lowercase
`gpt-<version>-<codename>` ("GPT 6.1 Sol" and "Sol 6.1" are both `gpt-6.1-sol`). Any other name is
passed as the person wrote it (with spaces turned into dashes). A warning says so either way, unless Orca
is not in use (there is no catalog to miss). A provider that reports its own models (`local_models`)
is used the same way when the catalog has none for it, and then there is no missing-catalog warning.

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

from swfactory.adapters import agents as agent_providers
from swfactory.adapters import orca
from swfactory.core.output import EXIT_USAGE, FactoryError
from swfactory.store import config

CATALOG_DIRS = (".config/orca", "Library/Application Support/orca", "AppData/Roaming/orca")
CATALOG_DB = "agent-model-catalog.db"
CATALOG_FILE = "agent-model-catalog.json"  # older versions of Orca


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
    provider = agent_providers.find(agent_name)
    return [
        {"id": str(m["id"]), "label": str(m.get("label") or m["id"]), "default": bool(m.get("isDefault")),
         "efforts": [str(e["value"]) for e in m.get("efforts") or [] if isinstance(e, dict) and "value" in e],
         **({"full_id": str(m["resolvedModel"])} if m.get("resolvedModel") not in (None, m["id"]) else {})}
        for m in models
        if isinstance(m, dict) and m.get("id")
        and (provider is None or provider.accepts_catalog_model(str(m["id"])))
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
    provider = agent_providers.find(agent)
    if not models and provider is not None:
        models = provider.local_models()
    if not models:
        where = ("Orca's model catalog cannot be read" if known is None or agent in unreadable
                 else f"Orca's model catalog does not list {agent}")
        given = re.sub(r"\s+", "-", wanted.strip())
        completed = provider.complete_model(wanted) if provider is not None else None
        if completed and completed != given:
            return completed, [f"{where}: passing '{wanted}' as the {agent} model '{completed}'"] * orca_used
        return given, [f"{where}: passing the model '{given}' as given"] * orca_used
    return _resolve_from_models(agent, wanted, effort, models, provider)


def _resolve_from_models(agent: str, wanted: str, effort: str | None, models: list[dict[str, Any]],
                         provider: agent_providers.AgentProvider | None) -> tuple[str, list[str]]:
    """`resolve` against the catalog's `models` for `agent`, already read."""
    exact = [m for m in models if m["id"] == wanted.strip()]
    matches = exact or [m for m in models if _key(m["label"]) == _key(wanted)] or \
        [m for m in models if _key(wanted) in (_key(m["id"]), _key(m.get("full_id", "")))]
    listing = [f"{m['id']} ({m['label']})" for m in models]
    if not matches and provider is not None:
        resolved = provider.resolve_unlisted_model(wanted, effort, models)
        if resolved is not None:
            return resolved, []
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


def list_models(home: Path, agent: str | None) -> tuple[dict[str, Any], list[str]]:
    """`swfactory models`: what Orca's catalog lists, per agent, plus a provider's own list when the
    catalog has none for it, and warnings for what cannot be read."""
    known, unreadable = read_catalog(home)
    wanted = [a for a in unreadable if agent is None or a == agent]
    agents = {a: m for a, m in (known or {}).items() if agent is None or a == agent}
    for provider in agent_providers.PROVIDERS:
        if (agent is not None and provider.name != agent) or provider.name in agents:
            continue
        local = provider.local_models()
        if local:
            agents[provider.name] = local
    if not agents and known is None:
        why = (f"Orca's model catalog cannot be read for {', '.join(wanted)}: its newest entry is compressed "
               "with zstd (needs Python 3.14 or newer) and `orca agent models` gave no answer"
               if wanted else "Orca's model catalog was not found or is not readable")
        return {"available": False, "agents": {}}, [why]
    warnings = [f"Orca's model catalog cannot be read for {', '.join(wanted)}: left out (zstd needs Python 3.14 "
                "or newer, and `orca agent models` gave no answer)"] if wanted else []
    return {"available": True, "agents": agents}, warnings


def unlisted_models(configured: dict[str, Any] | None, home: Path,
                    roles: tuple[str, ...] = config.MODEL_ROLES) -> list[str]:
    """Warnings for each configured `[models.*]` / `[agents]` model that Orca's catalog for that
    agent does not list (nor `resolve` accepts), with the closest listed id when there is a clear
    one. Silent when that agent has no catalog and does not report its own models."""
    if not configured:
        return []
    known = catalog(home) or {}
    warnings: list[str] = []
    for agent, table in configured.get("models", {}).items():
        agent_models = known.get(agent)
        if not agent_models:
            provider = agent_providers.find(agent)
            agent_models = provider.local_models() if provider is not None else None
        if not agent_models or not isinstance(table, dict):
            continue
        ids = [m["id"] for m in agent_models]
        provider = agent_providers.find(agent)
        for role in roles:
            wanted = table.get(role)
            if not isinstance(wanted, str) or not wanted.strip():
                continue
            try:
                _resolve_from_models(agent, wanted, None, agent_models, provider)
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
