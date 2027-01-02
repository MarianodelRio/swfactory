"""Pull request description in plain language for a technical product manager."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from swfactory.domain import artifact_text, design_model, review_policy, verification
from swfactory.domain.records import ReviewReport
from swfactory.store.state import State

_EMPTY_MEMORY = ("", "none", "ninguna")


def _goal_first_paragraph(design_md: str) -> str:
    """First non-empty paragraph of `## Goal and scope`, stripped of HTML comments."""
    body = design_model.prose(design_model.normalize(design_md), "Goal and scope")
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


def _table_cell(text: str) -> str:
    """Single-line Markdown table cell with pipe characters escaped."""
    return " ".join(text.split()).replace("|", r"\|")


def _code_span(text: str) -> str:
    """Inline Markdown code span safe for a table cell."""
    escaped = _table_cell(text)
    runs = [len(m.group(0)) for m in re.finditer(r"`+", escaped)]
    fence = "`" * (max(runs, default=0) + 1)
    pad = " " if escaped.startswith("`") or escaped.endswith("`") else ""
    return f"{fence}{pad}{escaped}{pad}{fence}"


def _ac_proof(how: Any, entry: Mapping[str, Any] | None, task: Mapping[str, Any],
              run_commands: Mapping[str, str], say: Any) -> str:
    if how == "manual":
        return _table_cell(str(say("manual")))
    if isinstance(how, str):
        cmd = how
    elif (ref := verification.reference(how)) is not None:
        kind, name = ref
        exec_id = str(entry.get("execution") or "") if entry else ""
        named = task.get("verification")
        if kind == "verification" and isinstance(named, Mapping) and name in named:
            cmd = str(named[name])
        elif exec_id and exec_id in run_commands:
            cmd = run_commands[exec_id]
        elif f"{kind}:{name}" in run_commands:
            cmd = run_commands[f"{kind}:{name}"]
        else:
            cmd = verification.describe(how)
    else:
        cmd = str(how)
    return _code_span(cmd)


def _acceptance_table(task: dict[str, Any], record: State, design_md: str, say: Any) -> list[str]:
    acceptance = task["acceptance"]
    if not acceptance:
        return []
    ac_texts = design_model.criteria_texts(design_md) if design_md else {}
    run_commands = {str(run["id"]): str(run["command"]) for run in record.get("verification_runs") or []
                    if "id" in run and "command" in run}
    headers = (say("Criterion"), say("How it was proved"), say("Result"), say("Commit"))
    rows = [
        "| " + " | ".join(_table_cell(str(h)) for h in headers) + " |",
        "| --- | --- | --- | --- |",
    ]
    for ac, how in acceptance.items():
        entry = record["acceptance"].get(ac)
        status = str(entry.get("status", "pending") if entry else "pending")
        plain = ac_texts.get(ac, "")
        criterion = _table_cell(f"**{ac}**: {plain}" if plain else f"**{ac}**")
        proof = _ac_proof(how, entry, task, run_commands, say)
        label = say("deferred to CI") if status == "deferred" else say(status)
        result = _table_cell(("✓ " if status == "verified" else "") + str(label))
        commit = str(entry.get("commit") or "").strip() if entry else ""
        commit_cell = _code_span(commit[:7]) if commit else ""
        rows.append(f"| {criterion} | {proof} | {result} | {commit_cell} |")
    return rows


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
        return artifact_text.text(lang, english, **fields)

    design_md = _read_design(task, design_text)
    what = str(record.get("summary") or "").strip() or _goal_first_paragraph(design_md)
    link = say("Task {task} of {change} · Design: `{design}`",
               task=task["id"], change=task["change"], design=task["design"])
    lines: list[str] = [what, "", link] if what else [link]

    if unfixed := review_policy.open_findings(record):
        lines += ["", f"## {say('Open findings (not confirmed as fixed)')}", ""]
        lines.extend(_format_finding(finding) for finding in unfixed)

    lines += ["", f"## {say('Acceptance criteria')}", ""]
    lines.extend(_acceptance_table(task, record, design_md, say))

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
