"""Pull request description in plain language for a technical product manager."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from swfactory.domain import design_model, language, review_policy
from swfactory.domain.records import ReviewReport
from swfactory.store.state import State

_EMPTY_MEMORY = ("", "none", "ninguna")


def _goal_first_paragraph(design_md: str) -> str:
    """First non-empty paragraph of `## Goal and scope`, stripped of HTML comments."""
    body = design_model.section(design_model.normalize(design_md), "Goal and scope") or ""
    body = re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL)
    for paragraph in re.split(r"\n\s*\n", body):
        plain = " ".join(line.strip() for line in paragraph.splitlines() if line.strip())
        if plain:
            return plain
    return ""


def _read_design(task: dict[str, Any], design_text: str | None) -> str:
    if design_text is not None:
        return design_text
    path_str = task.get("design_path")
    if path_str:
        path = Path(str(path_str))
        if path.is_file():
            return path.read_text(encoding="utf-8")
    return ""


def _format_finding(finding: Mapping[str, Any]) -> str:
    at = review_policy.where(finding)
    problem = " ".join(str(finding["problem"]).split())
    return f"- **{finding['severity']}**: {problem}" + (f" (`{at}`)" if at else "")


def _ac_status(status: str, how: Any, say: Any) -> str:
    if status == "verified" and how == "manual":
        return str(say("manual"))
    if status == "deferred":
        return str(say("deferred to CI"))
    return str(say(status))


def _review_lines(record: State, say: Any) -> list[str]:
    reviews: list[ReviewReport] = record.get("reviews") or []
    if not reviews:
        return [f"- {say('none required')}"]
    groups: dict[tuple[str, str], list[ReviewReport]] = {}
    for review in reviews:
        key = (str(review["type"]), str(review["reviewer"]))
        groups.setdefault(key, []).append(review)
    lines: list[str] = []
    for (_, reviewer), group in groups.items():
        verdict = say(str(group[-1]["verdict"]))
        if len(group) == 1:
            lines.append("- " + say("Reviewed by {reviewer}: {verdict}", reviewer=reviewer, verdict=verdict))
        else:
            lines.append("- " + say("Reviewed by {reviewer} ({rounds} rounds): {verdict}",
                                     reviewer=reviewer, rounds=len(group), verdict=verdict))
    resolved = [f for f in review_policy.findings(record).values() if f["status"] == "resolved"]
    if resolved:
        lines += [
            "",
            "<details>",
            f"<summary>{say('Resolved findings ({count})', count=len(resolved))}</summary>",
            "",
            *[_format_finding(f) for f in resolved],
            "",
            "</details>",
        ]
    return lines


def build(task: dict[str, Any], record: State, lang: str = "en",
          deferred: tuple[str, bool] | None = None, design_text: str | None = None) -> str:
    """PR description from the task in `[language] artifacts` (`lang`)."""
    def say(english: str, **fields: object) -> str:
        return language.text(lang, english, **fields)

    design_md = _read_design(task, design_text)
    what = str(record.get("summary") or "").strip() or _goal_first_paragraph(design_md)
    link = say("Task {task} of {change} · Design: `{design}`",
               task=task["id"], change=task["change"], design=task["design"])
    lines: list[str] = [what, "", link] if what else [link]

    if unfixed := review_policy.open_findings(record):
        lines += ["", f"## {say('Open findings (not confirmed as fixed)')}", ""]
        lines.extend(_format_finding(finding) for finding in unfixed)

    ac_texts = design_model.criteria_texts(design_md) if design_md else {}
    lines += ["", f"## {say('Acceptance criteria')}", ""]
    for ac, how in task["acceptance"].items():
        entry = record["acceptance"].get(ac)
        status = str(entry.get("status", "pending") if entry else "pending")
        mark = "✓ " if status == "verified" else ""
        label = _ac_status(status, how, say)
        plain = ac_texts.get(ac, "")
        if plain:
            lines.append(f"- {mark}**{ac}**: {plain} ({label})")
        else:
            lines.append(f"- {mark}**{ac}** ({label})")

    checks = record.get("checks")
    check_status = say(str(checks.get("status", "not run") if checks else "not run"))
    lines += ["", say("Local checks: {status}.", status=check_status)]
    if deferred is not None:
        named, quick_passed = deferred
        if quick_passed:
            lines += ["", say("**Related tests passed locally; full suite in CI** ({named}): do not merge it on red.",
                              named=named)]
        else:
            lines += ["", say("**Proven by this PR's CI** ({named}), not run locally: do not merge it on red.",
                              named=named)]

    lines += ["", f"## {say('Reviews')}", ""]
    lines.extend(_review_lines(record, say))

    mem = str(record.get("memory") or "").strip()
    if mem.lower() not in _EMPTY_MEMORY:
        lines += ["", f"## {say('Memory')}", "", mem]

    scope_warnings = record.get("scope_warnings") or []
    if scope_warnings:
        lines += ["", f"## {say('Changed outside the planned files')}", ""]
        items = [f"- `{path}`" for path in scope_warnings]
        if len(items) > 3:
            lines += [
                "<details>",
                f"<summary>{say('{count} files', count=len(items))}</summary>",
                "",
                *items,
                "",
                "</details>",
            ]
        else:
            lines.extend(items)

    return "\n".join(lines) + "\n"
