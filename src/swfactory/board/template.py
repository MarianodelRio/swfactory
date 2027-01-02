"""The board page's template: `templates/board/page.html` with `styles.css` and the JavaScript parts
put in at their markers. To add a piece of the page, put it in the part it belongs to, or add a new
file under `templates/board/js/` and list it in `PARTS` (the order is the order in the page)."""

from __future__ import annotations

import functools
import json
from importlib import resources
from typing import Any

# Ordered JS modules assembled into `templates/board/page.html` at the `/*__PART js__*/` marker
# (`/*__PART styles.css__*/` receives `styles.css`). No globbing: order is explicit.
PARTS: tuple[str, ...] = (
    "js/core.js",
    "js/actions.js",
    "js/usage.js",
    "js/pilot.js",
    "js/config.js",
    "js/quick.js",
    "js/status.js",
    "js/planning.js",
    "js/development.js",
    "js/activity.js",
    "js/drawer.js",
    "js/design.js",
    "js/team.js",
    "js/boot.js",
)


@functools.lru_cache(maxsize=1)
def template() -> str:
    """Assemble `templates/board/page.html` from `styles.css` and `PARTS`."""
    root = resources.files("swfactory").joinpath("templates/board")
    skeleton = root.joinpath("page.html").read_text(encoding="utf-8")
    css = root.joinpath("styles.css").read_text(encoding="utf-8").removesuffix("\n")
    js = "".join(root.joinpath(rel).read_text(encoding="utf-8") for rel in PARTS).removesuffix("\n")
    return skeleton.replace("/*__PART styles.css__*/", css, 1).replace("/*__PART js__*/", js, 1)


@functools.cache
def catalog(lang: str) -> dict[str, Any]:
    """Read and cache one board language catalog (`templates/board/i18n/<lang>.json`)."""
    root = resources.files("swfactory").joinpath("templates/board/i18n")
    target = root.joinpath(f"{lang}.json")
    if not target.is_file():
        target = root.joinpath("en.json")
    if not target.is_file():
        return {}
    loaded = json.loads(target.read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, dict) else {}
