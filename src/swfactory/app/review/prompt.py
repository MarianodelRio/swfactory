"""The reviewer's prompt: its role, the change to review, the requirements and the report it must deliver,
and the files a review keeps (the design snapshot, a long prompt, the report)."""

from __future__ import annotations

import os
import uuid
from importlib import resources
from pathlib import Path
from typing import Any

from swfactory.adapters import git
from swfactory.adapters.agents import commands as agents
from swfactory.app import task_context
from swfactory.app.agents import spawn
from swfactory.app.review import status as review_status
from swfactory.app.task_context import Context
from swfactory.core.output import redact_secrets
from swfactory.domain import design_model, proof
from swfactory.domain.records import ReviewReport, ReviewRun
from swfactory.store import paths

# Longer prompts break as a command-line argument (about 32 K on Windows).
PROMPT_LIMIT = 24 * 1024


def report_file(root: Path, run_id: str) -> Path:
    """Where the reviewer of a review saves its report. Its launcher delivers it if the reviewer cannot run
    `review-complete`."""
    return paths.reports_dir(root) / f"{run_id}.json"


def evidence_path(task_id: str, name: str, ctx: Context) -> Path:
    return ctx.store.root / "evidence" / task_id / name


def write_masked(path: Path, text: str) -> None:
    """Masked and in one step: a reader never finds half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f".{path.name}.{uuid.uuid4().hex}")
    partial.write_text(redact_secrets(text), encoding="utf-8")
    os.replace(partial, path)


def snapshot_design(task_id: str, text: str, ctx: Context) -> str:
    """Keep the approved design once per digest; return its path relative to the state dir."""
    name = f"design-{design_model.digest(text).removeprefix('sha256:')[:12]}.md"
    path = evidence_path(task_id, name, ctx)
    if not path.is_file():
        write_masked(path, text)
    return path.relative_to(ctx.store.root).as_posix()


def launch_prompt(task: dict[str, Any], run: ReviewRun, previous: ReviewReport | None,
                   cwd: Path, ctx: Context) -> str:
    """The prompt to launch; one over PROMPT_LIMIT goes to a file and a pointer is launched."""
    prompt = redact_secrets(_prompt(task, run, previous, cwd, ctx))
    if len(prompt.encode("utf-8")) <= PROMPT_LIMIT:
        return prompt
    path = evidence_path(task["id"], f"review-{run['id']}.md", ctx)
    write_masked(path, prompt)
    return (f"You are the reviewer of task {task['id']}, review {run['id']}, commit {run['commit']}.\n"
            f"Your full instructions are in {path.resolve()}. Read that whole file before doing anything else "
            "and follow it exactly: it holds your role, what to review and how to deliver your report.")


def _change(run: ReviewRun, previous: ReviewReport | None, cwd: Path) -> str:
    commit, base = run["commit"], run["base_commit"]
    if run.get("empty_diff"):
        return ("The diff against the base is empty (the work is already on the base branch, or nothing was "
                "committed): review the tree at this commit against the requirements.")
    start = run["delta"]["from_commit"] if previous else base
    text = ""
    incoming = run.get("delta", {}).get("incoming") if previous else None
    if previous:
        text = (f"This is a delta review: review {run['delta']['from_run']} (verdict {previous['verdict']}) covered "
                f"commit {start}. Review the change since then and what it could break; a requirement it does "
                "not touch needs no new reading.\n")
    if incoming:
        text += ("The base branch moved since that review and brought in changes to files this task changed: "
                 f"{', '.join(incoming)}. They are part of this change (commits of the base, not the task's own "
                 "work): review what they could break in the task and what the task must now do differently.\n")
    text += (f"Changed (`git diff --stat {start}..{commit}`, without lockfiles and generated files):\n"
             f"{git.diff_stat(start, commit, cwd)}\n"
             f"Commits:\n{git.run(['log', '--reverse', '--oneline', f'{start}..{commit}'], cwd)}\n"
             f"Read the hunks one file at a time: `git diff {start}..{commit} -- <path>`.")
    if previous:
        text += f" The whole task, for context only: `git diff {base}..{commit} -- <path>`."
    return text


def _requirements(run: ReviewRun) -> str:
    lines = []
    for key, text in run["requirements"].items():
        line = f"- {key}: {' '.join(text.split())}"
        if key.startswith("AC-"):
            line += (f" [{run['acceptance_status'].get(key, 'pending')}, evidence "
                     f"{run['acceptance_evidence'].get(key) or 'none'}]")
        lines.append(line)
    return "\n".join(lines)


def _integration_brief(task: dict[str, Any], run: ReviewRun, cwd: Path, ctx: Context) -> str:
    """Whole-change scope and instructions, added to the prompt only for an integration review."""
    others = review_status.other_tasks(task, ctx)
    task_lines = []
    for other in others:
        record = ctx.store.read_task(other["id"])
        files = git.commits_files((record.get("commits") if record else None) or [], cwd)
        if files:
            listing = ", ".join(files)
        elif scope := other.get("scope"):
            listing = f"scope: {', '.join(scope)}"
        else:
            listing = "no files recorded"
        task_lines.append(f"- {other['id']} ({other['title']}): {listing}")
    snapshot_text = (ctx.store.root / run["design_snapshot"]).read_text(encoding="utf-8")
    other_acs = [f"- {key}: {' '.join(text.split())}"
                 for key, text in proof.all_acceptance_criteria(snapshot_text).items()
                 if key not in run["requirements"]]
    lines = [
        f"Whole-change review: {task['id']} is the last task of {task['change']} (all other tasks are done). "
        "Review this task's diff AND the whole change together. Read the earlier tasks' files at HEAD:",
        *task_lines,
    ]
    if other_acs:
        lines.append("Other change acceptance criteria (for whole-change review; do not add them to coverage):")
        lines.extend(other_acs)
    lines.append(
        "Check across the whole change: all change ACs and constraints, clauses split across tasks, "
        "the failure path to the user when a later or async step fails, data written by more than one task, "
        "one end-to-end trace across tasks, and operational files (scripts, runbooks) that list what was added. "
        "Report whole-change defects as ordinary findings (even outside this task's scope); "
        "`coverage` still covers only this task's Requirements above."
    )
    return "\n".join(lines)


def _prompt(task: dict[str, Any], run: ReviewRun, previous: ReviewReport | None, cwd: Path,
            ctx: Context) -> str:

    role = resources.files("swfactory").joinpath("templates/roles/reviewer.md").read_text(encoding="utf-8")
    role = role.partition("\n")[2]  # without the template mark
    parts = [
        role,
        f"Task {task['id']}: {task['title']}\nCommit {run['commit']}, base {run['base_commit']}.\n"
        f"Approved design: {(ctx.store.root / run['design_snapshot']).resolve()} "
        f"(read this snapshot, not {task['design']}, which may have changed).",
        _change(run, previous, cwd),
        f"Requirements (evidence paths are relative to {ctx.store.root.resolve()}):\n"
        f"{_requirements(run)}",
        "Other recorded evidence you may cite: "
        + ", ".join(p for p in run["evidence"] if p not in run["acceptance_evidence"].values()),
    ]
    if run.get("integration"):
        parts.append(_integration_brief(task, run, cwd, ctx))
    instructions = task_context.task_config(ctx)["review"].get("instructions", [])
    if instructions:
        parts.append("This repository's review instructions (read them in the checkout and apply them; a "
                     "violation is a finding of kind rule): " + ", ".join(instructions))
    if "deferred" in run["acceptance_status"].values():
        parts.append("A deferred criterion is left to the PR's CI and was not run here: judge the code and its "
                     "tests by reading them; being deferred is not a reason to fail.")
    open_findings = [f for f in run["previous_findings"].values() if f["status"] != "resolved"]
    if open_findings:
        parts.append("Open findings of earlier reviews; assess each blocker and major one in finding_status:\n"
                     + "\n".join(f"- {f['id']} ({f['severity']}) {f.get('file', '')}:{f.get('line', '')} "
                                 f"{' '.join(f['problem'].split())}" for f in open_findings))
    parts.append(spawn.person_language_note(task_context.task_config(ctx)))
    if (agent_name := run.get("agent")) and (provider_note := agents.prompt_note(str(agent_name), "reviewer")):
        parts.append(provider_note)
    where = report_file(ctx.store.root, run["id"]).resolve()
    parts.append(
        f"Report: save this JSON as {where}\n(or outside the repository if you cannot), then run\n"
        f"swfactory task review-complete {task['id']} --review {run['id']} --file <path> --json\n"
        "If that fails, end your turn: swfactory delivers the saved file.\n"
        f'{{"commit": "{run["commit"]}", "verdict": "pass|fail",\n'
        ' "findings": [{"severity": "blocker|major|minor", "kind": "quality|conformance|rule", "problem": "...", '
        '"file": "...", "line": 1, "fix": "..."}],\n'
        ' "coverage": {"AC-01": {"status": "satisfied|violated|unverified|not_applicable", '
        '"evidence": ["<reference above>"], "note": "..."}},\n'
        ' "finding_status": {"<earlier id>": {"status": "resolved|unresolved|partial|disputed", "reason": "..."}},\n'
        ' "diagnosis": "on a fail, why"}\n'
        "coverage has every requirement above and no other; a satisfied AC cites its own evidence. findings holds "
        "new ones only.")
    return "\n\n".join(p.strip() for p in parts) + "\n"
