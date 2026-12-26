"""Catalog of supported board interface languages and config resolution."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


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
