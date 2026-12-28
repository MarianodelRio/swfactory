"""The few texts swfactory writes for people in `[language] artifacts`: commit messages and the pull
request's description. English is the default; Spanish is the only translation. Only prose is translated: ids,
statuses, headings of files other tools read and code stay as they are, and nothing parses these texts."""

from __future__ import annotations

# `[language] artifacts` / `person` values that mean Spanish: a code (`es`, `es-ES`, `es_MX`) or the name.
SPANISH = ("es", "spanish", "español", "espanol", "castellano")
# Language codes written out by name; any other value is used as written.
LANGUAGE_NAMES = {"ca": "Catalan", "de": "German", "en": "English", "es": "Spanish", "fr": "French",
                  "it": "Italian", "ja": "Japanese", "ko": "Korean", "nl": "Dutch", "pl": "Polish",
                  "pt": "Portuguese", "ru": "Russian", "zh": "Chinese"}

# English template -> Spanish template, with the same `{fields}`.
ES = {
    "Approve {change}": "Aprueba {change}",
    "Reject {change}": "Rechaza {change}",
    "Update the Factory skills to the current templates (swfactory init)":
        "Actualiza las skills de la Factory a las plantillas actuales (swfactory init)",
    "Task {task} of change {change} (design: `{design}`).": "Tarea {task} del cambio {change} (diseño: `{design}`).",
    "Task {task} of {change} · Design: `{design}`": "Tarea {task} de {change} · Diseño: `{design}`",
    "Open findings (not confirmed as fixed)": "Hallazgos abiertos (sin confirmar como corregidos)",
    "Acceptance criteria": "Criterios de aceptación",
    "verified": "verificado",
    "manual": "manual",
    "deferred to CI": "diferido a CI",
    "pending": "pendiente",
    "failed": "fallido",
    "not_run": "no ejecutado",
    "Local checks: {status}.": "Comprobaciones locales: {status}.",
    "passed": "pasadas",
    "not run": "no ejecutadas",
    "**Proven by this PR's CI** ({named}), not run locally: do not merge it on red.":
        "**Probado por la CI de esta PR** ({named}), no ejecutado en local: no la fusiones si está en rojo.",
    "**Related tests passed locally; full suite in CI** ({named}): do not merge it on red.":
        "**Tests relacionados pasados en local; suite completa en CI** ({named}): no la fusiones si está en rojo.",
    "Reviews": "Revisiones",
    "none required": "ninguna necesaria",
    "Reviewed by {reviewer}: {verdict}": "Revisado por {reviewer}: {verdict}",
    "Reviewed by {reviewer} ({rounds} rounds): {verdict}": "Revisado por {reviewer} ({rounds} rondas): {verdict}",
    "pass": "aprobado",
    "fail": "rechazado",
    "Resolved findings ({count})": "Hallazgos resueltos ({count})",
    "Memory": "Memoria",
    "Changed outside the planned files": "Cambios fuera de los archivos previstos",
    "{count} files": "{count} archivos",
}


def is_spanish(language: str) -> bool:
    return language.strip().lower().replace("_", "-").split("-")[0] in SPANISH


def display_name(language: str) -> str:
    """Human-readable name for a `[language]` setting; unknown codes or names are returned as written."""
    clean = language.strip()
    primary = clean.replace("_", "-").split("-", 1)[0].lower()
    if primary in SPANISH:
        return "Spanish"
    return LANGUAGE_NAMES.get(primary, clean)


def text(language: str, english: str, **fields: object) -> str:
    """`english` (a template with `{fields}`) in `language`; any language but Spanish gets the English."""
    return (ES.get(english, english) if is_spanish(language) else english).format(**fields)
