"""The few texts swfactory writes for people in `[language] artifacts`: commit messages and the pull
request's description. English is the default; Spanish is the only translation. Only prose is translated: ids,
statuses, headings of files other tools read and code stay as they are, and nothing parses these texts."""

from __future__ import annotations

# `[language] artifacts` values that mean Spanish: a code (`es`, `es-ES`, `es_MX`) or the name.
SPANISH = ("es", "spanish", "español", "espanol", "castellano")

# English template -> Spanish template, with the same `{fields}`.
ES = {
    "Approve {change}": "Aprueba {change}",
    "Reject {change}": "Rechaza {change}",
    "Update the Factory skills to the current templates (swfactory init)":
        "Actualiza las skills de la Factory a las plantillas actuales (swfactory init)",
    "Task {task} of change {change} (design: `{design}`).": "Tarea {task} del cambio {change} (diseño: `{design}`).",
    "Open findings (not confirmed as fixed)": "Hallazgos abiertos (sin confirmar como corregidos)",
    "Acceptance criteria": "Criterios de aceptación",
    "{ac} ({how}): {status} — evidence `{evidence}`": "{ac} ({how}): {status} — evidencia `{evidence}`",
    "no evidence": "sin evidencia",
    "Project checks: {status}.": "Comprobaciones del proyecto: {status}.",
    "**Proven by this PR's CI** ({named}), not run locally: do not merge it on red.":
        "**Probado por la CI de esta PR** ({named}), no ejecutado en local: no la fusiones si está en rojo.",
    "**Related tests passed locally; full suite in CI** ({named}): do not merge it on red.":
        "**Tests relacionados pasados en local; suite completa en CI** ({named}): no la fusiones si está en rojo.",
    "Reviews": "Revisiones",
    "none required": "ninguna necesaria",
    "{type} by {reviewer}, round {round}: {verdict}": "{type} de {reviewer}, ronda {round}: {verdict}",
    "Memory": "Memoria",
    "none": "ninguna",
    "Pending": "Pendiente",
    "changed outside the task scope: `{path}`": "cambiado fuera del alcance de la tarea: `{path}`",
    "nothing": "nada",
}


def is_spanish(language: str) -> bool:
    return language.strip().lower().replace("_", "-").split("-")[0] in SPANISH


def text(language: str, english: str, **fields: object) -> str:
    """`english` (a template with `{fields}`) in `language`; any language but Spanish gets the English."""
    return (ES.get(english, english) if is_spanish(language) else english).format(**fields)
