"""Changes: approval, rejection, critiques and design checks (the pure model of a change is in
`domain/design_model`, its parsing and validation in `domain/design_parse`, its files are read by
`store/designs`).

Raises FactoryError with these codes:
- design_invalid (EXIT_PRECONDITION): the task block or the acceptance criteria are not valid;
  `details` lists every problem found.
- change_not_found (EXIT_PRECONDITION): the change folder or its `design.md` does not exist.
- change_rejected (EXIT_PRECONDITION): the change was rejected; a new change must be created.
- already_approved (EXIT_PRECONDITION): the current design is already approved.
- approval_not_explicit (EXIT_PRECONDITION): the approval message does not name the change.
- approval_not_confirmed (EXIT_PRECONDITION): the id typed in the terminal is not the change id.
- not_on_base_branch (EXIT_PRECONDITION): approve and reject only run on the base branch.
- git_identity_missing (EXIT_PRECONDITION): `git config user.email` is not set.
- design_copy_stale (EXIT_PRECONDITION): the change folder in this worktree differs from the
  main checkout's; run the command from the main checkout.
Plus the codes of adapters/git (commit_failed, ...) and app/workspaces (base_branch_unknown).
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from swfactory.adapters import git
from swfactory.app import sync, workspaces
from swfactory.app.design import planning
from swfactory.app.init import command_check
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task_context import Context
from swfactory.core import clock
from swfactory.core.languages import Said, say
from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.domain import artifact_text, design_model
from swfactory.domain.design_parse import (
    TITLE,
    brief_warnings,
    parse_design,
    scope_overlaps,
    task_block,
)
from swfactory.domain.records import CritiqueRound
from swfactory.store import config, critiques, designs, runs
from swfactory.store.state import TaskStore, now

SLUG = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+){0,5}$")
CRITIQUE_STALE_MINUTES = 45  # a critique started and never answered after this long is abandoned
CRITIQUE_TOO_FAST_SECONDS = 60  # a critique completed faster than this is flagged as suspiciously fast


def critique_status(change_id: str, state_root: Path, text: str) -> dict[str, Any]:
    """The critical review of `change_id` relative to the current design `text`: `status` is `none`
    (no record), `running`, `reviewed` (`blockers` = the open ones, maybe none), `other_version`
    (the latest review saw another version; it carries its blockers) or `abandoned` (started, never
    answered, and older than CRITIQUE_STALE_MINUTES or its designer's run finished). A newest round
    still `running` wins over earlier ones, whatever version it reads."""
    current = design_model.digest(text)
    shown: dict[str, Any] = {"status": "none", "round": None, "verdict": None, "blockers": [],
                             "reviewed_digest": None, "current_digest": current}
    record = critiques.read(state_root, change_id)
    rounds = record["rounds"] if record is not None else []
    if not rounds:
        return shown
    same = [r for r in rounds if r.get("design_digest") == current]
    newest = rounds[-1]
    latest = newest if newest.get("result") is None and not _abandoned(state_root, newest) else (
        same[-1] if same else newest)
    outcome = latest.get("result")
    shown.update(round=latest.get("id"), reviewed_digest=latest.get("design_digest"),
                 verdict=outcome.get("verdict") if outcome else None,
                 blockers=list(outcome.get("blockers") or []) if outcome else [])
    if outcome is None:
        shown["status"] = "abandoned" if _abandoned(state_root, latest) else "running"
    else:
        shown["status"] = "reviewed" if same else "other_version"
        started = clock.parse_time(latest.get("started_at"))
        recorded = clock.parse_time(outcome.get("at"))
        if started is not None and recorded is not None:
            elapsed = (recorded - started).total_seconds()
            if elapsed < CRITIQUE_TOO_FAST_SECONDS:
                shown["too_fast"] = True
                shown["elapsed_seconds"] = max(0, int(elapsed))
    return shown


def _abandoned(state_root: Path, round_: CritiqueRound) -> bool:
    """Whether a round with no result can no longer get one: too old, or its designer's run finished."""
    run_id = round_.get("run")
    if run_id and runs.liveness_of(state_root, run_id) == "finished":
        return True
    started = clock.parse_time(round_.get("started_at"))
    return started is not None and (datetime.now(UTC) - started).total_seconds() > CRITIQUE_STALE_MINUTES * 60


def critique_warnings_say(change_id: str, critique: dict[str, Any]) -> list[Said | dict[str, str]]:
    """Translatable `say` entries for `critique_warnings`."""
    blockers: list[str] = critique["blockers"]
    warnings: list[Said | dict[str, str]] = []
    if critique["status"] == "running":
        warnings = [say("The critical review of {id} is still running: its findings are not in yet", id=change_id)]
    elif critique["status"] == "other_version":
        warnings = [say(
            "The design of {id} changed after its critical review: the reviewed version was another, and it had {count} blocker",  # noqa: E501
            count=len(blockers), id=change_id,
        ) if blockers else say(
            "The design of {id} changed after its critical review: the reviewed version was another", id=change_id,
        )]
        warnings += [{"text": f"blocker: {b}"} for b in blockers]
    elif critique["status"] == "reviewed" and blockers:
        warnings = [say("The critical review of {id} left {count} blocker open", count=len(blockers), id=change_id)]
        warnings += [{"text": f"blocker: {b}"} for b in blockers]
    if critique.get("too_fast"):
        n = critique.get("elapsed_seconds", 0)
        warnings.append(say(
            "the critique of {id} was recorded {n} s after it started: no critic could have read the design in that time",  # noqa: E501
            id=change_id, n=n,
        ))
    return warnings


def critique_warnings(change_id: str, critique: dict[str, Any]) -> list[str]:
    """What the person should know before approving, from `critique_status`: [] when the review
    passed, was never recorded or was abandoned. The only place the wording lives."""
    return [str(entry["text"]) for entry in critique_warnings_say(change_id, critique)]


def approval_warnings(change_id: str, changes_dir: Path, state_root: Path) -> list[str]:
    """`critique_warnings` for the design as it is now (the terminal shows them before it asks);
    refuses first while its review runs."""
    text = _design_text(_folder(change_id, changes_dir))
    critique = critique_status(change_id, state_root, text)
    _refuse_reviewing(change_id, critique)
    return critique_warnings(change_id, critique)


def _refuse_reviewing(change_id: str, critique: dict[str, Any]) -> None:
    if critique["status"] == "running":
        raise FactoryError("critique_running", f"the critical review of {change_id} is still running: approve it "
                           "when it has answered", EXIT_PRECONDITION, next="wait for the review, then approve again")


def start_critique(change_id: str, changes_dir: Path, state_root: Path, agent: str | None) -> dict[str, Any]:
    """Record that the critical review of the design as it is now has started."""
    folder = _folder(change_id, changes_dir)
    if not (folder / "design.md").exists():
        raise FactoryError("design_invalid", f"{change_id} has no design.md to review", EXIT_PRECONDITION)
    current = design_model.digest((folder / "design.md").read_text(encoding="utf-8"))
    started = critiques.start(state_root, change_id, current, agent, os.environ.get(runs.RUN_VARIABLE) or None)
    return {"change": change_id, "round": started["id"], "design_digest": current}


def record_critique(change_id: str, changes_dir: Path, state_root: Path, round_id: str | None, verdict: str,
                    blockers: list[str], notes: str | None) -> dict[str, Any]:
    """Record what the critical review found; returns the critique as `show` reports it."""
    folder = _folder(change_id, changes_dir)
    done = critiques.result(state_root, change_id, round_id, verdict, blockers, notes,
                            os.environ.get(runs.RUN_VARIABLE) or None)
    return {"change": change_id, "round": done.get("id"), "critique": critique_status(
        change_id, state_root, _design_text(folder))}


CHANGE_FILES = ("design.md", "tasks.yaml", "approval.json", "rejection.json")


def _folder_snapshot(folder: Path) -> tuple[bytes | None, ...]:
    return tuple((folder / name).read_bytes() if (folder / name).is_file() else None for name in CHANGE_FILES)


def resolve_changes_dir(
    change_id: str,
    local_changes: Path,
    main_checkout: Path,
    action: str,
    *,
    fallback_to_main: bool = True,
) -> Path:
    """Choose the changes directory for `change_id`: refuse a stale worktree copy with
    `design_copy_stale`, and read a change that only exists in `main_checkout` from there."""
    main = main_checkout.resolve()
    main_changes = main / ".factory" / "changes"
    if workspaces.same_folder(local_changes, main_changes):
        return local_changes
    local_folder = designs.change_folder(local_changes, change_id)
    main_folder = designs.change_folder(main_changes, change_id)
    if local_folder is None:
        return main_changes if (fallback_to_main and main_folder is not None) else local_changes
    if main_folder is not None and _folder_snapshot(local_folder) != _folder_snapshot(main_folder):
        raise FactoryError(
            "design_copy_stale",
            f"the copy of {change_id} in this worktree differs from the main checkout {main}",
            EXIT_PRECONDITION,
            next=f"run it from the main checkout: cd {main} && swfactory design {action} {change_id}",
        )
    return local_changes


full_id = design_model.full_id

FILLER = {"a", "an", "the", "and", "or", "of", "to", "for", "with", "in", "on", "by"}


def slugify(text: str, words: int = 4, length: int = 32) -> str:
    """A short kebab-case slug of `text` for folder and branch names."""
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()  # "Añadir" -> "Anadir"
    parts = [w for w in re.sub(r"[^a-z0-9]+", " ", plain.lower()).split() if w not in FILLER][:words]
    while len(parts) > 1 and len("-".join(parts)) > length:  # whole words only
        parts.pop()
    slug = "-".join(parts)[:length]
    return slug if slug and slug[0].isalpha() else f"x-{slug}".strip("-")


def next_change_id(changes_dir: Path) -> str:
    """The next free `CHG-N` after the highest change number (also counting reserved numbers, the
    empty `.CHG-N.reserved` folders, which Git does not track)."""
    numbers = [int(change_id.removeprefix("CHG-")) for change_id, _ in designs.change_folders(changes_dir)]
    if changes_dir.is_dir():
        numbers += [int(m.group(1)) for entry in changes_dir.iterdir()
                    if (m := re.fullmatch(r"\.CHG-(\d+)\.reserved", entry.name))]
    return f"CHG-{max(numbers, default=0) + 1}"


def reserve_change(changes_dir: Path, slug: str | None = None) -> dict[str, Any]:
    """Create the folder of the next free change id (`CHG-N-<slug>`); two sessions never get the
    same number: a number is taken when its plain `CHG-N` lock folder is created."""
    if slug is not None and not SLUG.match(slug):
        raise FactoryError("slug_invalid", f"'{slug}' is not a short kebab-case slug (e.g. weekly-recurrence)",
                           EXIT_PRECONDITION)
    changes_dir.mkdir(parents=True, exist_ok=True)
    while True:
        change_id = next_change_id(changes_dir)
        folder = changes_dir / (f"{change_id}-{slug}" if slug else change_id)
        try:
            (changes_dir / f".{change_id}.reserved").mkdir()
        except FileExistsError:
            continue
        folder.mkdir()
        return {"change": change_id, "folder": folder.name, "design": str(folder / "design.md")}


def register(change_id: str, changes_dir: Path) -> tuple[dict[str, Any], list[str]]:
    """Validate the `design.md` of a reserved change; warn about tasks that may collide."""
    folder = _folder(change_id, changes_dir)
    _refuse_rejected(change_id, folder)
    text = _design_text(folder)
    checks = config.load_config(changes_dir.parent / "config.toml")["checks"]
    parsed = parse_design(text, change_id, designs.known_tasks(changes_dir, exclude=change_id), checks)
    commands, found = command_check.report(parsed["tasks"], changes_dir.parent.parent, checks)
    warnings = scope_overlaps(parsed["tasks"]) + commands + brief_warnings(parsed["tasks"])
    return {"change": change_id, "digest": design_model.digest(text), **parsed, "command_warnings": found}, warnings


def reserve_or_register(
    change_id: str | None, slug: str | None, idea: str | None,
    changes_dir: Path, main_checkout: Path, state_root: Path | None,
) -> tuple[dict[str, Any], list[str]]:
    """Reserve the next change id (retiring the board idea it came from, in `state_root`) or validate an
    existing design."""
    if change_id is None:
        reserved = reserve_change(changes_dir, slug)
        warnings = planning.retire_idea(state_root, idea, reserved["change"]) if idea and state_root else []
        return reserved, warnings
    resolved = resolve_changes_dir(change_id, changes_dir, main_checkout, "register")
    return register(change_id, resolved)


def show(change_id: str, changes_dir: Path, store: TaskStore, main_changes_dir: Path) -> dict[str, Any]:
    """Change state, digest, criteria, tasks with their stored state, approval or rejection.
    An invalid design is still shown, with its problems. Whether the design changed after its
    approval is decided on the main checkout's files, which own the shared task state."""
    folder = _folder(change_id, changes_dir)
    text = _design_text(folder)
    found: list[dict[str, Any]] = []
    try:
        checks = config.load_config(changes_dir.parent / "config.toml")["checks"]
        parsed = parse_design(text, change_id, designs.known_tasks(changes_dir, exclude=change_id), checks)
        problems: list[str] = []
        found = command_check.report(parsed["tasks"], changes_dir.parent.parent, checks)[1]
    except FactoryError as exc:  # parse_design only raises design_invalid
        parsed, problems = {"acceptance_criteria": [], "tasks": []}, exc.details

    meta = designs.read_change_meta(folder)
    current = design_model.digest(text)
    sync_with_main(change_id, main_changes_dir, store)

    task_list = []
    for task in parsed["tasks"]:
        stored = store.read_task(task["id"])
        task_list.append({**task, "state": stored["state"] if stored else None})
    if meta.rejected:
        state = "rejected"
    elif not meta.is_current:
        state = "awaiting_approval"
    elif task_list and all(t["state"] == "done" for t in task_list):
        state = "done"
    else:
        state = "approved"

    title = TITLE.search(design_model.normalize(text))
    return {
        "change": change_id,
        "title": title.group(1).strip() if title else None,
        "state": state,
        "digest": current,
        "acceptance_criteria": parsed["acceptance_criteria"],
        "tasks": task_list,
        "approval": meta.approval,
        "rejection": (meta.rejection or {}) if meta.rejected else None,
        "problems": problems,
        "command_warnings": found,
        "critique": critique_status(change_id, store.root, text),
    }


def sync_with_main(change_id: str, main_changes_dir: Path, store: TaskStore) -> None:
    """Block or restore the change's tasks from the main checkout's design and approval."""
    folder = designs.change_folder(main_changes_dir, change_id)
    if folder is None or not (folder / "design.md").exists():
        return
    meta = designs.read_change_meta(folder)
    if meta.approval is None:
        return
    task_catalog.sync_with_design(designs.approved_task_ids(folder), meta.is_current, store,
                                  change_id=change_id, ctx=Context(main_changes_dir.parent.parent, store),
                                  digest=meta.approval.get("design_digest"))


def _folder(change_id: str, changes_dir: Path) -> Path:
    folder = designs.change_folder(changes_dir, change_id)
    if folder is None:
        message = f"{change_id} does not exist in {changes_dir}"
        raise FactoryError("change_not_found", message, EXIT_PRECONDITION)
    return folder


def _design_text(folder: Path) -> str:
    path = folder / "design.md"
    if not path.exists():
        raise FactoryError("change_not_found", f"{path} does not exist yet", EXIT_PRECONDITION)
    return path.read_text(encoding="utf-8")


def _validate_approval(
    change_id: str, changes_dir: Path, folder: Path, text: str,
    message: str, method: str, confirm: bool, seen: str | None, store_root: Path,
) -> tuple[dict[str, Any], dict[str, Any], str, dict[str, Any], list[str]]:
    current = design_model.digest(text)
    if seen and seen != current:
        raise FactoryError("design_changed", f"the design of {change_id} changed since it was shown: not approved",
                           EXIT_PRECONDITION, next="read the design again, then approve")
    removed = _removed_tasks(text, folder)
    cfg = config.load_config(changes_dir.parent / "config.toml")
    checks = cfg["checks"]
    try:
        parsed = parse_design(text, change_id, designs.known_tasks(changes_dir, exclude=change_id), checks)
    except FactoryError as exc:
        exc.details += removed
        raise
    if removed:
        raise FactoryError("design_invalid", f"the design of {change_id} removes approved tasks",
                           EXIT_PRECONDITION, removed)
    previous = designs.read_json(folder / "approval.json")
    if previous and previous.get("design_digest") == current:
        raise FactoryError("already_approved", f"{change_id} is already approved", EXIT_PRECONDITION)
    if method == "terminal" and message.strip() != change_id:
        raise FactoryError("approval_not_confirmed",
                           f"typed '{message.strip()}', expected {change_id}: not approved", EXIT_PRECONDITION)
    if method in ("chat", "board") and not _names_change(message, change_id):
        raise FactoryError("approval_not_explicit",
                           f"the approval message must name {change_id} explicitly (e.g. 'approve {change_id}')",
                           EXIT_PRECONDITION)
    critique = critique_status(change_id, store_root, text)
    _refuse_reviewing(change_id, critique)
    asked = critique_warnings(change_id, critique)  # same text as `current`
    if asked and not confirm:
        raise FactoryError("critique_unconfirmed", f"{change_id} has a critical review to read before approving",
                           EXIT_PRECONDITION, asked,
                           next="approve again with --confirm-critique, only if the person still wants to")
    return cfg, parsed, current, critique, asked


def prepare_terminal_approval(
    change_id: str, changes_dir: Path, main_checkout: Path, store: TaskStore,
) -> tuple[list[str], str]:
    """Warnings and current digest to show before asking the person to type the change id."""
    lines = approval_warnings(change_id, changes_dir, store.root)
    shown = show(change_id, changes_dir, store, main_checkout / ".factory" / "changes")
    return lines, str(shown["digest"])


def approve_change(
    change_id: str, changes_dir: Path, message: str, method: str, main_checkout: Path, store: TaskStore,
    confirm: bool = False, seen: str | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Approve a change and finish any post-approval designer cleanup."""
    data, warnings = approve(change_id, changes_dir, message, method, main_checkout, store, confirm, seen)
    return data, warnings + planning.finish_approval(store.root, change_id)


def approve(
    change_id: str, changes_dir: Path, message: str, method: str, main_checkout: Path, store: TaskStore,
    confirm: bool = False, seen: str | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Approve the current design: on the base branch, with an explicit message (`chat`), the
    typed id (`terminal`) or the board's approve button (`board`, its message names the change);
    commit only the change folder, on top of the latest remote base, and push it. While a critical
    review runs it refuses with `critique_running`; one with open blockers, or that saw another
    version of the design, refuses with `critique_unconfirmed` unless `confirm` (a warning, not a
    block). A `seen` digest (what the person saw) that is not the current one refuses with `design_changed`.
    On re-approval the task ids are kept and tasks blocked by the design change return to their state."""
    folder = _folder(change_id, changes_dir)
    _refuse_rejected(change_id, folder)
    text = _design_text(folder)
    cfg, parsed, current, critique, asked = _validate_approval(
        change_id, changes_dir, folder, text, message, method, confirm, seen, store.root,
    )
    checks = cfg["checks"]
    email, base = _ready_to_commit(change_id, folder, main_checkout, cfg)
    warnings = sync.refresh(main_checkout, store.root, base)

    approval = {
        "change": change_id,
        "design_digest": current,
        "approved_by": email,
        "approved_at": now(),
        "method": method,
        "message": message,
        "critique": {
            "status": critique["status"],
            "round": critique["round"],
            "verdict": critique.get("verdict"),
        },
        "confirmed_over_warning": bool(asked and confirm),
    }
    import yaml

    tasks_yaml = {"change": change_id, "design_digest": current, "tasks": parsed["tasks"]}
    files = {
        "approval.json": json.dumps(approval, indent=2, ensure_ascii=False) + "\n",
        "tasks.yaml": yaml.safe_dump(tasks_yaml, sort_keys=False, allow_unicode=True),
    }
    commit = _write_and_commit(folder, files, _message(cfg, "Approve {change}", change_id))
    warnings += task_catalog.sync_with_design(designs.approved_task_ids(folder), True, store,
                                              change_id=change_id, ctx=Context(main_checkout, store),
                                              digest=current)
    warnings += sync.push_approvals(main_checkout, base)
    commands, found = command_check.report(parsed["tasks"], changes_dir.parent.parent, checks)
    warnings += commands + brief_warnings(parsed["tasks"])
    return {"change": change_id, "digest": current, "commit": commit, "tasks": parsed["tasks"],
            "command_warnings": found}, warnings


def reject(change_id: str, changes_dir: Path, reason: str, main_checkout: Path,
           state_dir: Path, method: str = "chat") -> tuple[dict[str, Any], list[str]]:
    """Reject a change (final): write `rejection.json` on the base branch, commit and push it.
    `method` is how the person said so: `chat` (the CLI) or `board` (a typed reason on the board)."""
    folder = _folder(change_id, changes_dir)
    _refuse_rejected(change_id, folder)
    text = _design_text(folder)
    cfg = config.load_config(changes_dir.parent / "config.toml")
    email, base = _ready_to_commit(change_id, folder, main_checkout, cfg)
    warnings = sync.refresh(main_checkout, state_dir, base)
    rejection = {
        "change": change_id,
        "design_digest": design_model.digest(text),
        "rejected_by": email,
        "rejected_at": now(),
        "method": method,
        "reason": reason,
    }
    files = {"rejection.json": json.dumps(rejection, indent=2, ensure_ascii=False) + "\n"}
    commit = _write_and_commit(folder, files, _message(cfg, "Reject {change}", change_id))
    warnings += sync.push_approvals(main_checkout, base)
    return {"change": change_id, "commit": commit}, warnings


def _names_change(message: str, change_id: str) -> bool:
    """Whether `message` names the change, however loosely the id is written (`CHG 1`, `chg1`,
    `CHG_01`). `CHG-1.1` is a task, not the change."""
    number = int(change_id.rsplit("-", 1)[1])
    return re.search(rf"\bCHG[-_ ]?0*{number}(?!\w|\.\d)", message, re.IGNORECASE) is not None


def _removed_tasks(text: str, folder: Path) -> list[str]:
    """Problems for approved task ids missing from the design: nothing is deleted."""
    block = task_block(design_model.normalize(text), []) or []
    ids = {str(t.get("id")) for t in block}
    missing = [i for i in designs.approved_task_ids(folder) if i not in ids]
    return [f"{i} was approved before and cannot be removed" for i in missing]


def _refuse_rejected(change_id: str, folder: Path) -> None:
    if (folder / "rejection.json").exists():
        message = f"{change_id} was rejected; create a new change to take it up again"
        raise FactoryError("change_rejected", message, EXIT_PRECONDITION)


def _ready_to_commit(change_id: str, folder: Path, main_checkout: Path,
                     cfg: dict[str, Any] | None = None) -> tuple[str, str]:
    """The session is on the base branch and has a Git identity; return its email and the base."""
    loaded = cfg if cfg is not None else config.load_config(main_checkout / ".factory" / "config.toml")
    base = workspaces.base_branch(main_checkout, loaded["git"].get("base"))
    branch = git.current_branch(folder)
    if branch != base:
        where = branch or "a detached HEAD"
        message = f"this session is on '{where}', not on the base branch '{base}'; run `git switch {base}`"
        if git.toplevel(folder) != main_checkout.resolve():
            message = (f"this session is on '{where}' in a worktree: approvals and rejections are made by "
                       f"the person from the main checkout `{main_checkout}` on '{base}' (`swfactory design "
                       f"approve {change_id}` or `design reject` there); a lead agent should block its "
                       "task and tell the person")
        raise FactoryError("not_on_base_branch", message, EXIT_PRECONDITION)
    email = git.config_value("user.email", folder)
    if not email:
        raise FactoryError("git_identity_missing", "set `git config user.email` first", EXIT_PRECONDITION)
    return email, base


def _message(cfg: dict[str, Any], english: str, change_id: str) -> str:
    """A commit message in `[language] artifacts`."""
    return artifact_text.text(cfg["language"]["artifacts"], english, change=change_id)


def _write_and_commit(folder: Path, files: dict[str, str], message: str) -> str:
    """Write `files` in the change folder and commit only that folder; undo the writes if the
    commit fails."""
    previous = {name: (folder / name).read_text(encoding="utf-8") if (folder / name).exists() else None
                for name in files}
    for name, content in files.items():
        (folder / name).write_text(content, encoding="utf-8", newline="\n")
    root = git.toplevel(folder)
    try:
        return git.commit_paths([folder.relative_to(root).as_posix()], message, root)
    except FactoryError:
        for name, before in previous.items():
            if before is None:
                (folder / name).unlink(missing_ok=True)
            else:
                (folder / name).write_text(before, encoding="utf-8", newline="\n")
        raise
