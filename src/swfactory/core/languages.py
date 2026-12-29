"""Catalog of supported board interface languages and config resolution."""

from __future__ import annotations

import functools
import json
from collections.abc import Mapping
from dataclasses import dataclass
from importlib import resources
from typing import Any, NotRequired, TypedDict


@dataclass(frozen=True)
class Language:
    code: str
    name: str
    native: str
    aliases: tuple[str, ...] = ()


LANGUAGES: dict[str, Language] = {
    "en": Language(
        code="en",
        name="English",
        native="English",
        aliases=("english",),
    ),
    "es": Language(
        code="es",
        name="Spanish",
        native="Español",
        aliases=("spanish", "español", "espanol", "es-es", "castellano"),
    ),
}


def resolve(value: str) -> str | None:
    """Resolve a `[language] artifacts` code, name or alias to a catalog code, or None."""
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower().replace("_", "-")
    if not normalized:
        return None
    for lang in LANGUAGES.values():
        if normalized in (lang.code, lang.name.lower(), lang.native.lower(), *lang.aliases):
            return lang.code
    primary = normalized.split("-", 1)[0]
    for lang in LANGUAGES.values():
        if primary == lang.code or primary in lang.aliases:
            return lang.code
    return None


def board_language(cfg: Mapping[str, Any] | None) -> str:
    """Board UI language code from `[language] artifacts`, falling back to `"en"`."""
    if not isinstance(cfg, Mapping):
        return "en"
    section = cfg.get("language")
    if not isinstance(section, Mapping):
        return "en"
    artifacts = section.get("artifacts", "en")
    return (resolve(artifacts) if isinstance(artifacts, str) else None) or "en"


@functools.cache
def _en_plurals() -> dict[str, dict[str, str]]:
    """English plural templates from `templates/board/i18n/en.json`, loaded once."""
    raw = resources.files("swfactory").joinpath("templates/board/i18n/en.json").read_text(encoding="utf-8")
    data = json.loads(raw)
    return {k: v for k, v in data.items() if isinstance(v, dict)}


class BoardMsg(TypedDict):
    key: str
    count: NotRequired[int]
    params: NotRequired[dict[str, Any]]


class Said(TypedDict):
    text: str
    msg: BoardMsg


def say(key: str, *, count: int | None = None, **params: Any) -> Said:
    """Build `{"text": <English>, "msg": {"key": ..., ...}}` for a board message."""
    msg: BoardMsg = {"key": key}
    template = key
    if count is not None:
        msg["count"] = count
        forms = _en_plurals().get(key)
        if forms is not None:
            template = forms.get("one" if count == 1 else "other") or forms.get("other") or key
        fmt_params: dict[str, Any] = {"count": count, **params}
    else:
        fmt_params = params
    # A param that is itself a message (`{"text", "msg"}`) reads as its English text here; the page translates it.
    fmt_params = {k: v["text"] if isinstance(v, dict) and "msg" in v else v for k, v in fmt_params.items()}
    if params:
        msg["params"] = params
    return {"text": template.format(**fmt_params), "msg": msg}
