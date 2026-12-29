"""Render the board HTML page and offline HTML snapshot."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from swfactory.app.task_context import Context
from swfactory.board import collect as board_collect
from swfactory.board import details, timeline
from swfactory.board import template as board_page
from swfactory.core import languages
from swfactory.core.output import EXIT_ERROR, EXIT_USAGE, FactoryError
from swfactory.store import config


def page(data: dict[str, Any] | None = None, token: str = "", lang: str = "en") -> str:
    """The board page; with `data` the board is embedded (a snapshot) and does not poll. `token` is
    the running board's action token: only the live page gets it (a snapshot has no actions)."""
    code = languages.resolve(lang) or "en"
    html = board_page.template()
    embedded = "null" if data is None else _script_json(data)
    return (html
            .replace("__BOARD_LANG__", code)
            .replace("__BOARD_LANG_JSON__", _script_json(code))
            .replace("__BOARD_I18N__", _script_json(board_page.catalog(code)))
            .replace("__BOARD_TOKEN__", _script_json(token))
            .replace("__BOARD_DATA__", embedded))


def _script_json(value: Any) -> str:
    """JSON safe inside <script>: no "<", ">" or "&" can end it or start a comment."""
    return json.dumps(value).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def repo_language(main_checkout: Path) -> str:
    """Configured board language code for `main_checkout`, defaulting to `"en"`."""
    try:
        cfg = config.load_config(main_checkout / ".factory" / "config.toml")
    except FactoryError:
        return "en"
    return languages.board_language(cfg)


def snapshot(ctx: Context, home: Path, out: Path) -> dict[str, Any]:
    if not out.parent.is_dir():
        raise FactoryError("usage_error", f"folder does not exist: {out.parent}", EXIT_USAGE)
    data = board_collect.collect(ctx, home)
    designs = {}  # a snapshot has no server to read a design from: it carries them, masked
    for change in data["changes"]:
        try:
            designs[change["id"]] = details.design_text(ctx, change["id"])
        except FactoryError:  # no design.md yet
            continue
    data["designs"] = designs
    timelines = {}
    for task in data["tasks"]:
        try:
            timelines[task["id"]] = timeline.task_timeline(ctx.store.root, task["id"])
        except FactoryError:
            continue
    data["timelines"] = timelines
    try:
        out.write_text(page(data, lang=repo_language(ctx.main_checkout)), encoding="utf-8")
    except OSError as exc:
        raise FactoryError("snapshot_write_failed", f"cannot write {out}: {exc}", EXIT_ERROR) from exc
    return {"snapshot": str(out)}
