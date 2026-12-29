"""The text of `.factory/config.toml`: created, or reconciled keeping every value."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from typing import Any

from swfactory.adapters import git
from swfactory.app.init import files as init_files
from swfactory.core.output import FactoryError
from swfactory.store import config

# The [templates] table: its header and every line up to the next table header (keys, comments, blank lines).
TEMPLATES_SECTION = re.compile(r'^[ \t]*\[templates\][^\n]*(?:\n(?![ \t]*\[)[^\n]*)*\n?', re.MULTILINE)
CONFIG_PATH = ".factory/config.toml"
# Tables of `config.DEFAULTS` whose scalar keys an existing config gets when it lacks them.
RECONCILED_TABLES = ("orca", "terminal", "review", "git", "language", "board", "agents", "verify")
UNWRITTEN_KEYS = {("agents", "mcp"), ("git", "code_scanning")}  # written only when chosen: the default needs no line


def config_text(root: Path, report: dict[str, Any], tracked: dict[str, str], adr: dict[str, Any] | None,
                 agent_settings: str = "") -> str:
    """`.factory/config.toml`: created from the defaults and detected checks; an existing one keeps
    every value, gets the keys it lacks and has its `[templates]` section replaced. Both record the
    version in `[init]`, with `agent_settings` ("applied" or "declined") if given. A confirmed
    `adr` candidate adds its keys to `[docs.adr]` (which, being a candidate, the config does not set
    yet)."""
    current = init_files.read(root, CONFIG_PATH)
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
        body = add_missing_keys(move_model_keys(without_templates(current))[0])[0]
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


def without_templates(text: str) -> str:
    return TEMPLATES_SECTION.sub("", text.replace("\r\n", "\n")).rstrip("\n")


def _table_header(table: str) -> re.Pattern[str]:
    return re.compile(rf"^[ \t]*\[[ \t]*{table}[ \t]*\][ \t]*(?:#[^\n]*)?$", re.MULTILINE)


def _move_review_keys(body: str) -> tuple[str, list[dict[str, Any]]]:
    """`body` with `review.quality` / `review.conformance` replaced by the `review.mode` they mean
    (one already set wins). Written in a way this cannot edit safely, they stay."""
    try:
        data = tomllib.loads(body)
    except tomllib.TOMLDecodeError:
        return body, []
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


def move_model_keys(body: str) -> tuple[str, list[dict[str, Any]]]:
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


def add_missing_keys(body: str) -> tuple[str, list[dict[str, Any]], list[str]]:
    """`body` (a config's TOML) with the default keys it lacks, what was added, and the keys that
    could not be added without breaking or changing the file (an inline table, for example)."""
    added: list[dict[str, Any]] = []
    by_hand: list[str] = []
    for table in RECONCILED_TABLES:
        data = tomllib.loads(body)
        present = data.get(table, {})
        old_review = table == "review" and any(key in present for key in config.OLD_REVIEW_KEYS)
        missing = {key: (present["artifacts"] if table == "language" and key == "person"
                         and isinstance(present.get("artifacts"), str) else value)
                   for key, value in config.DEFAULTS[table].items()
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


def _default_branch(root: Path) -> str:
    try:
        return git.run(["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], root).removeprefix("origin/")
    except FactoryError:
        for name in ("main", "master"):  # origin/HEAD is unset after `git remote add` + `fetch`
            if git.ref_exists(f"origin/{name}", root):
                return name
        return git.current_branch(root) or "main"
