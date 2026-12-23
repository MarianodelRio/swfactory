"""Changes: digest, ids and the task block of `design.md`.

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
Plus the codes of factory.git (commit_failed, ...) and factory.workspaces (base_branch_unknown).
"""

from __future__ import annotations

import copy
import functools
import hashlib
import json
import re
import shlex
import shutil
import unicodedata
from collections.abc import Callable, Hashable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from swfactory import config, critiques, git, language, sync, system, tasks, verification, workspaces
from swfactory.output import EXIT_PRECONDITION, FactoryError
from swfactory.state import TaskStore, now

# A change is `CHG-12` (`CHG-0012` before 2.0, still accepted). Its folder is the id, or the id and a
# slug (`CHG-12-weekly-recurrence`). Its tasks are `CHG-12.1`, `CHG-12.2` (`CHG-0012-01` before).
CHANGE_ID = re.compile(r"^CHG-(\d+)$")
CHANGE_FOLDER = re.compile(r"^(CHG-(\d+))(?:-([a-z][a-z0-9-]*))?$")
SLUG = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+){0,5}$")
TITLE = re.compile(r"^# (?:CHG-\d+\s*[—-]\s*)?(.+)$", re.MULTILINE)
AC_ID = re.compile(r"^AC-\d{2,}$")


def requirement_line(prefix: str) -> re.Pattern[str]:
    """`- AC-01: text` (or `C-01`): group 1 is the id, group 2 the text, possibly empty. The one pattern
    the design check and the review requirements share, so what is approved is what a review finds."""
    return re.compile(rf"^[ \t]*-[ \t]*({prefix}-\d{{2,}}):[ \t]*(.*?)[ \t]*$")


AC_LINE = requirement_line("AC")
FENCE = re.compile(r"^```yaml\s*\n(.*?)^```\s*$", re.MULTILINE | re.DOTALL)

REQUIRED = ("id", "title", "depends_on", "complexity", "review", "acceptance")
OPTIONAL = ("scope", "integrate", "verification", "ci_checks", "brief")
COMPLEXITIES = ("trivial", "normal", "complex")
# `review` is true or false; designs written before 3.5 list these types instead.
OLD_REVIEW_TYPES = ("quality", "conformance")


@functools.cache
def _loader() -> type:
    """The safe YAML loader, built on first use: importing `yaml` costs about 50 ms. The C loader parses
    several times faster; PyYAML built without libyaml has only the Python one."""
    import yaml

    class UniqueKeyLoader(getattr(yaml, "CSafeLoader", yaml.SafeLoader)):  # type: ignore[misc]
        """PyYAML keeps the last of two equal keys; a design that repeats an AC would lose a command."""

        def construct_mapping(self, node: Any, deep: bool = False) -> Any:
            seen: set[Any] = set()
            for key_node, _ in node.value:
                key = self.construct_object(key_node, deep=True)
                if isinstance(key, Hashable) and key in seen:
                    raise yaml.constructor.ConstructorError(
                        None, None, f"found duplicate key {key!r}", key_node.start_mark)
                seen.add(key)
            return super().construct_mapping(node, deep)

    return UniqueKeyLoader


@functools.lru_cache(maxsize=256)
def load_yaml(text: str) -> Any:
    """The parsed YAML of `text`, once per content: the board reads the same files every few seconds.
    The result is shared between callers: read it, never change it."""
    import yaml

    return yaml.load(text, Loader=_loader())  # noqa: S506 - a safe loader


def normalize(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def digest(design_md: str) -> str:
    """SHA-256 of `design.md` with line breaks normalized to LF."""
    return "sha256:" + hashlib.sha256(normalize(design_md).encode("utf-8")).hexdigest()


CRITIQUE_STALE_MINUTES = 45  # a critique started and never answered after this long is abandoned


def critique_status(change_id: str, state_root: Path, text: str) -> dict[str, Any]:
    """The critical review of `change_id` relative to the current design `text`: `status` is `none`
    (no record), `running`, `reviewed` (`blockers` = the open ones, maybe none), `other_version`
    (the latest review saw another version; it carries its blockers) or `abandoned` (started, never
    answered, older than CRITIQUE_STALE_MINUTES)."""
    current = digest(text)
    shown: dict[str, Any] = {"status": "none", "round": None, "verdict": None, "blockers": [],
                             "reviewed_digest": None, "current_digest": current}
    rounds = (critiques.read(state_root, change_id) or {}).get("rounds") or []
    if not rounds:
        return shown
    same = [r for r in rounds if r.get("design_digest") == current]
    latest = same[-1] if same else rounds[-1]
    outcome = latest.get("result")
    shown.update(round=latest.get("id"), reviewed_digest=latest.get("design_digest"),
                 verdict=outcome.get("verdict") if outcome else None,
                 blockers=list(outcome.get("blockers") or []) if outcome else [])
    if outcome is None:
        started = _parse_time(latest.get("started_at"))
        stale = started is not None and (datetime.now(UTC) - started).total_seconds() > CRITIQUE_STALE_MINUTES * 60
        shown["status"] = "abandoned" if stale else "running"
    else:
        shown["status"] = "reviewed" if same else "other_version"
        started = _parse_time(latest.get("started_at"))
        recorded = _parse_time(outcome.get("at"))
        if started is not None and recorded is not None:
            elapsed = (recorded - started).total_seconds()
            if elapsed < 60:
                shown["too_fast"] = True
                shown["elapsed_seconds"] = max(0, int(elapsed))
    return shown


def _parse_time(value: Any) -> datetime | None:
    try:
        return datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def critique_warnings(change_id: str, critique: dict[str, Any]) -> list[str]:
    """What the person should know before approving, from `critique_status`: [] when the review
    passed, was never recorded or was abandoned. The only place the wording lives."""
    blockers: list[str] = critique["blockers"]
    count = f"{len(blockers)} blocker{'' if len(blockers) == 1 else 's'}"
    warnings: list[str] = []
    if critique["status"] == "running":
        warnings = [f"The critical review of {change_id} is still running: its findings are not in yet"]
    elif critique["status"] == "other_version":
        text = f"The design of {change_id} changed after its critical review: the reviewed version was another"
        warnings = [text + (f", and it had {count}" if blockers else "")] + [f"blocker: {b}" for b in blockers]
    elif critique["status"] == "reviewed" and blockers:
        warnings = [f"The critical review of {change_id} left {count} open"] + [f"blocker: {b}" for b in blockers]
    if critique.get("too_fast"):
        n = critique.get("elapsed_seconds", 0)
        warnings.append(
            f"the critique of {change_id} was recorded {n} s after it started: "
            "no critic could have read the design in that time"
        )
    return warnings


def approval_warnings(change_id: str, changes_dir: Path, state_root: Path) -> list[str]:
    """`critique_warnings` for the design as it is now (the terminal shows them before it asks)."""
    text = _design_text(_folder(change_id, changes_dir))
    return critique_warnings(change_id, critique_status(change_id, state_root, text))


def start_critique(change_id: str, changes_dir: Path, state_root: Path, agent: str | None) -> dict[str, Any]:
    """Record that the critical review of the design as it is now has started."""
    folder = _folder(change_id, changes_dir)
    if not (folder / "design.md").exists():
        raise FactoryError("design_invalid", f"{change_id} has no design.md to review", EXIT_PRECONDITION)
    current = digest((folder / "design.md").read_text(encoding="utf-8"))
    started = critiques.start(state_root, change_id, current, agent)
    return {"change": change_id, "round": started["id"], "design_digest": current}


def record_critique(change_id: str, changes_dir: Path, state_root: Path, round_id: str | None, verdict: str,
                    blockers: list[str], notes: str | None) -> dict[str, Any]:
    """Record what the critical review found; returns the critique as `show` reports it."""
    folder = _folder(change_id, changes_dir)
    done = critiques.result(state_root, change_id, round_id, verdict, blockers, notes)
    return {"change": change_id, "round": done.get("id"), "critique": critique_status(
        change_id, state_root, _design_text(folder))}


def change_folders(changes_dir: Path) -> list[tuple[str, Path]]:
    """(change id, folder) of every change, in number order."""
    found = []
    if changes_dir.is_dir():
        for entry in changes_dir.iterdir():
            match = CHANGE_FOLDER.match(entry.name)
            if match and entry.is_dir():
                found.append((int(match.group(2)), match.group(1), entry))
    return [(change_id, folder) for _, change_id, folder in sorted(found, key=lambda f: (f[0], f[1]))]


def change_folder(changes_dir: Path, change_id: str) -> Path | None:
    """The folder of `change_id` (with or without its slug), or None."""
    return next((folder for found, folder in change_folders(changes_dir) if found == change_id), None)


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
    local_folder = change_folder(local_changes, change_id)
    main_folder = change_folder(main_changes, change_id)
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


def full_id(text: str) -> str:
    """What the person types (`12`, `12.1`, `chg-12.1`, `CHG-12.1`) as the canonical id."""
    text = text.strip()
    if re.fullmatch(r"\d+(?:\.\d+|-\d{2,})?", text):
        return f"CHG-{text}"
    if re.fullmatch(r"chg-\d+(?:\.\d+|-\d{2,})?", text, re.IGNORECASE):
        return "CHG-" + text[4:]
    return text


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
    numbers = [int(change_id.removeprefix("CHG-")) for change_id, _ in change_folders(changes_dir)]
    if changes_dir.is_dir():
        numbers += [int(m.group(1)) for entry in changes_dir.iterdir()
                    if (m := re.fullmatch(r"\.CHG-(\d+)\.reserved", entry.name))]
    return f"CHG-{max(numbers, default=0) + 1}"


def section(text: str, title: str) -> str | None:
    """Body of the `## <title>` section, or None if there is none."""
    match = re.search(rf"^## {re.escape(title)}[ \t]*$(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    return match.group(1) if match else None


def parse_design(design_md: str, change_id: str, known_tasks: set[str],
                 checks: dict[str, config.Check] | None = None) -> dict[str, Any]:
    """Validate the acceptance criteria and the task block of a change and return both.

    `known_tasks` are task ids of other changes that `depends_on` may refer to.
    """
    text = normalize(design_md)
    errors: list[str] = []

    criteria_body = section(text, "Acceptance criteria")
    criteria: list[str] = []
    if criteria_body is None:
        errors.append("missing section '## Acceptance criteria'")
    else:
        criteria = []
        for line in criteria_body.splitlines():
            if m := AC_LINE.match(line):
                criteria.append(m.group(1))
                if not m.group(2):
                    errors.append(f"{m.group(1)} has no text")
        if len(set(criteria)) != len(criteria):
            errors.append("acceptance criterion ids must be unique")
    constraints = section(text, "Constraints") or ""
    constraint_ids = re.findall(r"^\s*-\s*(C-\d{2,}):\s*\S", constraints, re.MULTILINE)
    if len(set(constraint_ids)) != len(constraint_ids):
        errors.append("constraint ids must be unique")

    tasks = _task_block(text, errors)
    if tasks is not None:
        _validate_tasks(tasks, change_id, known_tasks, criteria, errors, checks or {})

    if errors:
        message = f"the design of {change_id} has {len(errors)} problem(s)"
        raise FactoryError("design_invalid", message, EXIT_PRECONDITION, errors)
    assert tasks is not None
    return {"acceptance_criteria": criteria, "tasks": tasks}


def _task_block(text: str, errors: list[str]) -> list[dict[str, Any]] | None:
    import yaml

    body = section(text, "Tasks")
    if body is None:
        errors.append("missing section '## Tasks'")
        return None
    fence = FENCE.search(body)
    if fence is None:
        errors.append("the '## Tasks' section has no ```yaml block")
        return None
    try:
        tasks = copy.deepcopy(load_yaml(fence.group(1)))
    except yaml.YAMLError as exc:
        errors.append(f"the task block is not valid YAML: {exc}")
        return None
    if not isinstance(tasks, list) or not tasks or not all(isinstance(t, dict) for t in tasks):
        errors.append("the task block must be a non-empty list of tasks")
        return None
    return tasks


# (field, valid when, what is wrong), checked in this order on the fields a task has.
FIELD_RULES: tuple[tuple[str, Callable[[Any], object], Callable[[Any], str]], ...] = (
    ("title", lambda v: isinstance(v, str) and v.strip(), lambda _: "title must be a non-empty text"),
    ("complexity", lambda v: v in COMPLEXITIES,
     lambda v: f"complexity '{v}' must be one of {', '.join(COMPLEXITIES)}"),
    ("review", lambda v: isinstance(v, bool) or (isinstance(v, list) and all(r in OLD_REVIEW_TYPES for r in v)),
     lambda v: f"review {v!r} must be true or false"),
    ("scope", lambda v: isinstance(v, list) and all(isinstance(g, str) and g for g in v),
     lambda _: "scope must be a list of path globs"),
    ("brief", lambda v: isinstance(v, str) and v.strip(), lambda _: "brief must be a non-empty text"),
    ("integrate", lambda v: v in config.INTEGRATE_MODES,
     lambda v: f"integrate {v!r} must be one of {', '.join(config.INTEGRATE_MODES)}"),
    ("ci_checks", lambda v: v == "local", lambda v: f"ci_checks {v!r} must be 'local' (leave it out otherwise)"),
)


def _validate_tasks(
    tasks: list[dict[str, Any]],
    change_id: str,
    known_tasks: set[str],
    criteria: list[str],
    errors: list[str],
    checks: dict[str, config.Check],
) -> None:
    id_pattern = re.compile(rf"^{re.escape(change_id)}(?:\.[1-9]\d*|-\d{{2,}})$")
    ids = [str(t.get("id")) for t in tasks]
    own = set(ids)
    covered: set[str] = set()

    for position, task in enumerate(tasks, start=1):
        name = str(task.get("id", f"task #{position}"))
        for field in REQUIRED:
            if field not in task:
                errors.append(f"{name}: missing field '{field}'")
        for field in task:
            if field not in REQUIRED + OPTIONAL:
                errors.append(f"{name}: unknown field '{field}'")

        if "id" in task and not id_pattern.match(str(task["id"])):
            errors.append(f"{name}: id must be {change_id}.N (for example {change_id}.1)")
        if "id" in task and ids.count(str(task["id"])) > 1:
            errors.append(f"{name}: duplicated task id")
        for field, valid, describe in FIELD_RULES:
            if field in task and not valid(task[field]):
                errors.append(f"{name}: {describe(task[field])}")

        depends = task.get("depends_on")
        if "depends_on" in task:
            if not isinstance(depends, list):
                errors.append(f"{name}: depends_on must be a list of task ids")
            else:
                for dep in depends:
                    if str(dep) not in own and str(dep) not in known_tasks:
                        errors.append(f"{name}: depends on unknown task '{dep}'")

        named = task.get("verification", {})
        if not isinstance(named, dict):
            errors.append(f"{name}: verification must map names to commands")
            named = {}
        for key, command in named.items():
            if not isinstance(key, str) or not verification.NAME.fullmatch(key):
                errors.append(f"{name}: verification names must contain letters, numbers, underscores or dashes")
            if not isinstance(command, str) or not command.strip():
                errors.append(f"{name}: verification {key} needs a command")
            elif problem := command_problem(command):
                errors.append(f"{name}: verification {key} {problem}")

        acceptance = task.get("acceptance")
        if "acceptance" in task:
            if not isinstance(acceptance, dict) or not acceptance:
                errors.append(f"{name}: acceptance must map each AC to a command or 'manual'")
            else:
                for ac, how in acceptance.items():
                    if not AC_ID.match(str(ac)):
                        errors.append(f"{name}: '{ac}' is not an AC id (AC-NN)")
                    elif ac not in criteria:
                        errors.append(f"{name}: {ac} is not in '## Acceptance criteria'")
                    if isinstance(how, dict):
                        ref = verification.reference(how)
                        if ref is None:
                            errors.append(f"{name}: {ac} needs {{check: name}} or {{verification: name}}")
                        elif ref[1] not in (checks if ref[0] == "check" else named):
                            errors.append(f"{name}: {ac} references missing {ref[0]} '{ref[1]}'")
                    elif not isinstance(how, str) or not how.strip():
                        errors.append(f"{name}: {ac} needs a command or 'manual'")
                    elif how != "manual" and (problem := command_problem(how)):
                        errors.append(f"{name}: {ac} {problem}")
                    covered.add(str(ac))

    for ac in criteria:
        if ac not in covered:
            errors.append(f"{ac} is covered by no task")

    cycle = _find_cycle(tasks, own)
    if cycle:
        errors.append(f"dependency cycle: {' -> '.join(cycle)}")


# Outside quotes a shell would read these; `task verify` runs a command without a shell, so they
# would reach the program as text. Inside quotes they are text anyway (`bash -c "a | b"` is fine).
SHELL_OPERATORS = {"|": "a pipe", "&": "'&' or '&&'", ";": "';'", "<": "a redirection", ">": "a redirection",
                   "*": "a glob", "`": "a command substitution"}
SHELL_EXPANSION = re.compile(r"\$[({\w]")
SHELL_HINT = "`task verify` runs it without a shell: wrap it as bash -c '...' or make the AC manual"


def command_problem(command: str) -> str | None:
    """Why an AC command would not run as written under `task verify`, or None."""
    quote, escaped = None, False
    for index, char in enumerate(command):
        if escaped:
            escaped = False
        elif quote:
            if char == "\\" and quote == '"' and not system.WINDOWS:  # `\"` stays inside the quotes
                escaped = True
            elif char == quote:
                quote = None
        elif char == "\\" and not system.WINDOWS:  # `\|` is a literal `|` (Windows paths use `\`)
            escaped = True
        elif char in "'\"":
            quote = char
        elif char in SHELL_OPERATORS:
            return f"uses {SHELL_OPERATORS[char]}; {SHELL_HINT}"
        elif SHELL_EXPANSION.match(command, index):
            return f"uses a shell expansion ($); {SHELL_HINT}"
    try:
        shlex.split(command)
    except ValueError as exc:
        return f"is not a valid command ({exc})"
    return None


def definition(task: dict[str, Any]) -> dict[str, Any]:
    """The part of a task that the approved design defines (what `tasks.yaml` keeps)."""
    return {key: task[key] for key in REQUIRED + OPTIONAL if key in task}


def brief_warnings(tasks: list[dict[str, Any]]) -> list[str]:
    """A warning for each task without a brief: designs written before briefs existed stay valid."""
    return [f"{t.get('id')}: no brief; write 2-6 lines: the goal, what to read first, the pattern to copy and "
            "what to avoid" for t in tasks if "brief" not in t]


def task_sections(text: str, task: dict[str, Any]) -> dict[str, str]:
    """The parts of the design that concern a task, by heading: 'Goal and scope', the task's acceptance
    criteria, the whole 'Constraints', and the paragraphs of 'Approach' and 'Implementation notes' that
    name the task's id or one of the directories its `scope` globs start in. The rest stays in the file."""
    text = normalize(text)
    found: dict[str, str] = {}
    for title in ("Goal and scope", "Constraints"):
        if body := _plain(section(text, title)):
            found[title] = body
    wanted = {str(ac) for ac in task.get("acceptance") or {}}
    lines = [line.strip() for line in (section(text, "Acceptance criteria") or "").splitlines()
             if (m := AC_LINE.match(line)) and m.group(1) in wanted]
    if lines:
        found["Acceptance criteria"] = "\n".join(lines)
    needles = []
    for glob in task.get("scope") or []:
        prefix = re.split(r"[*?\[{]", str(glob))[0].rstrip("/")
        if prefix:
            needles.append(prefix)
    ident = re.compile(rf"{re.escape(str(task.get('id')))}(?!\w)")
    for title in ("Approach", "Implementation notes"):
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", _plain(section(text, title)))
                      if p.strip() and (ident.search(p) or any(n in p for n in needles))]
        if paragraphs:
            found[title] = "\n\n".join(paragraphs)
    return found


def _plain(body: str | None) -> str:
    return re.sub(r"<!--.*?-->", "", body or "", flags=re.DOTALL).strip()


def command_warnings(tasks: list[dict[str, Any]], root: Path, checks: dict[str, Any] | None = None) -> list[str]:
    """AC commands whose program is not found here: a sentence instead of a command, or a tool
    that `task verify` will not find either. A warning, since the workspace may differ. `checks`
    are the project's, when the caller already loaded them."""
    warnings = []
    if checks is None:
        checks = config.load_config(root / ".factory/config.toml")["checks"]
    for task in tasks:
        commands: dict[tuple[str, str], list[str]] = {}  # (command, cwd) -> what runs it
        for name, check in checks.items():
            commands.setdefault((check["command"], check["cwd"]), []).append(f"check:{name}")
        named = task.get("verification") or {}
        for ac, how in (task.get("acceptance") or {}).items():
            if how == "manual":
                continue
            cwd = ""
            if isinstance(how, dict):
                ref = verification.reference(how)
                if ref is None or ref[1] not in (checks if ref[0] == "check" else named):
                    continue
                if ref[0] == "check":
                    command, cwd = checks[ref[1]]["command"], checks[ref[1]]["cwd"]
                else:
                    command = named[ref[1]]
            else:
                command = how
                commands.setdefault((command, ""), []).append(ac)
            program = system.program(command)
            if not (shutil.which(program) or (root / cwd / program).is_file()):
                warnings.append(f"{task['id']}: {ac} runs '{program}', which is not found here: "
                                "check it is a command, or make the AC manual")
        for obligations in commands.values():
            if len(obligations) > 1 and any(o.startswith("AC-") for o in obligations):
                warnings.append(f"{task['id']}: duplicate command for {', '.join(obligations)}; "
                                "use explicit shared check/verification references when one execution suffices")

    return warnings


def _find_cycle(tasks: list[dict[str, Any]], own: set[str]) -> list[str] | None:
    graph = {
        str(t.get("id")): [str(d) for d in t.get("depends_on") or [] if str(d) in own]
        for t in tasks
        if isinstance(t.get("depends_on", []), list)
    }
    visiting: list[str] = []
    done: set[str] = set()

    def visit(node: str) -> list[str] | None:
        if node in visiting:
            return visiting[visiting.index(node) :] + [node]
        if node in done:
            return None
        visiting.append(node)
        for dep in graph.get(node, []):
            found = visit(dep)
            if found:
                return found
        visiting.pop()
        done.add(node)
        return None

    for node in graph:
        found = visit(node)
        if found:
            return found
    return None


def scope_overlaps(tasks: list[dict[str, Any]]) -> list[str]:
    """Pairs of tasks that may touch the same files (their `scope` globs overlap) although neither
    depends on the other: they could run in parallel and conflict, or one may really need the
    other. A warning for the designer, not an error."""
    own = {str(t.get("id")) for t in tasks}
    graph = {str(t.get("id")): {str(d) for d in t.get("depends_on") or [] if str(d) in own} for t in tasks}

    def reaches(start: str, goal: str) -> bool:
        seen, stack = set(), [start]
        while stack:
            node = stack.pop()
            if node == goal:
                return True
            if node not in seen:
                seen.add(node)
                stack.extend(graph.get(node, ()))
        return False

    def prefix(glob: str) -> str:
        return re.split(r"[*?\[]", glob, maxsplit=1)[0]

    scoped = [(str(t.get("id")), [prefix(g) for g in t.get("scope") or [] if isinstance(g, str)]) for t in tasks]
    warnings = []
    for n, (first, first_scope) in enumerate(scoped):
        for second, second_scope in scoped[n + 1:]:
            if reaches(first, second) or reaches(second, first):
                continue
            shared = [a for a in first_scope for b in second_scope if a.startswith(b) or b.startswith(a)]
            if shared:
                warnings.append(f"{first} and {second} may touch the same files ({shared[0] or '**'}) but neither "
                                "depends on the other: add depends_on if one needs the other, or split the scope")
    return warnings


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
    parsed = parse_design(text, change_id, known_tasks(changes_dir, exclude=change_id), checks)
    warnings = (scope_overlaps(parsed["tasks"]) + command_warnings(parsed["tasks"], changes_dir.parent.parent, checks)
                + brief_warnings(parsed["tasks"]))
    return {"change": change_id, "digest": digest(text), **parsed}, warnings


def show(change_id: str, changes_dir: Path, store: TaskStore, main_changes_dir: Path) -> dict[str, Any]:
    """Change state, digest, criteria, tasks with their stored state, approval or rejection.
    An invalid design is still shown, with its problems. Whether the design changed after its
    approval is decided on the main checkout's files, which own the shared task state."""
    folder = _folder(change_id, changes_dir)
    text = _design_text(folder)
    try:
        parsed = parse_design(text, change_id, known_tasks(changes_dir, exclude=change_id),
                              config.load_config(changes_dir.parent / "config.toml")["checks"])
        problems: list[str] = []
    except FactoryError as exc:  # parse_design only raises design_invalid
        parsed, problems = {"acceptance_criteria": [], "tasks": []}, exc.details

    approval = _read_json(folder / "approval.json")
    rejection = _read_json(folder / "rejection.json")
    current = digest(text)
    sync_with_main(change_id, main_changes_dir, store)

    task_list = []
    for task in parsed["tasks"]:
        stored = store.read_task(task["id"])
        task_list.append({**task, "state": stored["state"] if stored else None})
    if rejection is not None:
        state = "rejected"
    elif approval is None or approval.get("design_digest") != current:
        state = "awaiting_approval"
    elif task_list and all(t["state"] == "done" for t in task_list):
        state = "done"
    else:
        state = "approved"

    title = TITLE.search(normalize(text))
    return {
        "change": change_id,
        "title": title.group(1).strip() if title else None,
        "state": state,
        "digest": current,
        "acceptance_criteria": parsed["acceptance_criteria"],
        "tasks": task_list,
        "approval": approval,
        "rejection": rejection,
        "problems": problems,
        "critique": critique_status(change_id, store.root, text),
    }


def sync_with_main(change_id: str, main_changes_dir: Path, store: TaskStore) -> None:
    """Block or restore the change's tasks from the main checkout's design and approval."""
    folder = change_folder(main_changes_dir, change_id)
    if folder is None or approval_of(folder) is None or not (folder / "design.md").exists():
        return
    tasks.sync_with_design(approved_task_ids(folder), is_current(folder), store,
                           change_id=change_id, ctx=tasks.Context(main_changes_dir.parent.parent, store))


def is_current(folder: Path) -> bool:
    """Whether the change is approved for the design it has now."""
    approval = approval_of(folder)
    return approval is not None and approval.get("design_digest") == digest(
        (folder / "design.md").read_text(encoding="utf-8"))


def approval_of(folder: Path) -> dict[str, Any] | None:
    return _read_json(folder / "approval.json")


def approved_task_ids(folder: Path) -> list[str]:
    """Task ids of the change's `tasks.yaml` (the last approved task list)."""
    path = folder / "tasks.yaml"
    if not path.exists():
        return []
    data = load_yaml(path.read_text(encoding="utf-8")) or {}
    return [str(t["id"]) for t in data.get("tasks", []) if isinstance(t, dict) and "id" in t]


def known_tasks(changes_dir: Path, exclude: str) -> set[str]:
    """Ids of approved tasks of other changes (their `tasks.yaml`)."""
    return {task_id for change_id, folder in change_folders(changes_dir) if change_id != exclude
            for task_id in approved_task_ids(folder)}


def _folder(change_id: str, changes_dir: Path) -> Path:
    folder = change_folder(changes_dir, change_id)
    if folder is None:
        message = f"{change_id} does not exist in {changes_dir}"
        raise FactoryError("change_not_found", message, EXIT_PRECONDITION)
    return folder


def _design_text(folder: Path) -> str:
    path = folder / "design.md"
    if not path.exists():
        raise FactoryError("change_not_found", f"{path} does not exist yet", EXIT_PRECONDITION)
    return path.read_text(encoding="utf-8")


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def approve(
    change_id: str, changes_dir: Path, message: str, method: str, main_checkout: Path, store: TaskStore,
    confirm: bool = False,
) -> tuple[dict[str, Any], list[str]]:
    """Approve the current design: on the base branch, with an explicit message (`chat`), the
    typed id (`terminal`) or the board's approve button (`board`, its message names the change);
    commit only the change folder, on top of the latest remote base, and push it. A critical review
    that is running, has open blockers or saw another version of the design refuses with
    `critique_unconfirmed` unless `confirm` (a warning, not a block). On re-approval the task ids
    are kept and tasks blocked by the design change return to their state."""
    folder = _folder(change_id, changes_dir)
    _refuse_rejected(change_id, folder)
    text = _design_text(folder)
    removed = _removed_tasks(text, folder)
    cfg = config.load_config(changes_dir.parent / "config.toml")
    checks = cfg["checks"]
    try:
        parsed = parse_design(text, change_id, known_tasks(changes_dir, exclude=change_id), checks)
    except FactoryError as exc:
        exc.details += removed
        raise
    if removed:
        message = f"the design of {change_id} removes approved tasks"
        raise FactoryError("design_invalid", message, EXIT_PRECONDITION, removed)
    current = digest(text)
    previous = _read_json(folder / "approval.json")
    if previous and previous.get("design_digest") == current:
        raise FactoryError("already_approved", f"{change_id} is already approved", EXIT_PRECONDITION)
    if method == "terminal" and message.strip() != change_id:
        message = f"typed '{message.strip()}', expected {change_id}: not approved"
        raise FactoryError("approval_not_confirmed", message, EXIT_PRECONDITION)
    if method in ("chat", "board") and not _names_change(message, change_id):
        message = f"the approval message must name {change_id} explicitly (e.g. 'approve {change_id}')"
        raise FactoryError("approval_not_explicit", message, EXIT_PRECONDITION)
    critique = critique_status(change_id, store.root, text)
    asked = critique_warnings(change_id, critique)  # same text as `current`
    if asked and not confirm:
        raise FactoryError("critique_unconfirmed", f"{change_id} has a critical review to read before approving",
                           EXIT_PRECONDITION, asked,
                           next="approve again with --confirm-critique, only if the person still wants to")
    email, base = _ready_to_commit(change_id, folder, main_checkout)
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
    warnings += tasks.sync_with_design(approved_task_ids(folder), True, store,
                                       change_id=change_id, ctx=tasks.Context(main_checkout, store))
    warnings += sync.push_approvals(main_checkout, base)
    warnings += command_warnings(parsed["tasks"], changes_dir.parent.parent, checks)
    warnings += brief_warnings(parsed["tasks"])
    return {"change": change_id, "digest": current, "commit": commit, "tasks": parsed["tasks"]}, warnings


def reject(change_id: str, changes_dir: Path, reason: str, main_checkout: Path,
           state_dir: Path, method: str = "chat") -> tuple[dict[str, Any], list[str]]:
    """Reject a change (final): write `rejection.json` on the base branch, commit and push it.
    `method` is how the person said so: `chat` (the CLI) or `board` (a typed reason on the board)."""
    folder = _folder(change_id, changes_dir)
    _refuse_rejected(change_id, folder)
    text = _design_text(folder)
    cfg = config.load_config(changes_dir.parent / "config.toml")
    email, base = _ready_to_commit(change_id, folder, main_checkout)
    warnings = sync.refresh(main_checkout, state_dir, base)
    rejection = {
        "change": change_id,
        "design_digest": digest(text),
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
    block = _task_block(normalize(text), []) or []
    ids = {str(t.get("id")) for t in block}
    missing = [i for i in approved_task_ids(folder) if i not in ids]
    return [f"{i} was approved before and cannot be removed" for i in missing]


def _refuse_rejected(change_id: str, folder: Path) -> None:
    if (folder / "rejection.json").exists():
        message = f"{change_id} was rejected; create a new change to take it up again"
        raise FactoryError("change_rejected", message, EXIT_PRECONDITION)


def _ready_to_commit(change_id: str, folder: Path, main_checkout: Path) -> tuple[str, str]:
    """The session is on the base branch and has a Git identity; return its email and the base."""
    cfg = config.load_config(main_checkout / ".factory" / "config.toml")
    base = workspaces.base_branch(main_checkout, cfg["git"].get("base"))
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
    return language.text(cfg["language"]["artifacts"], english, change=change_id)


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
