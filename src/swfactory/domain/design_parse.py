"""Pure parsing and validation of a change's `design.md`: acceptance criteria, the task block and
what a task needs to read of it. Git, approval and critique workflows are in `app/design.py`."""

from __future__ import annotations

import copy
import re
import shlex
from collections.abc import Callable, Collection
from typing import Any

from swfactory.core import system
from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.domain import design_model, verification

TITLE = re.compile(r"^# (?:CHG-\d+\s*[—-]\s*)?(.+)$", re.MULTILINE)
AC_ID = re.compile(r"^AC-\d{2,}$")

AC_LINE = design_model.requirement_line("AC")
C_LINE = design_model.requirement_line("C")
FENCE = re.compile(r"^```yaml\s*\n(.*?)^```\s*$", re.MULTILINE | re.DOTALL)

COMPLEXITIES = ("trivial", "normal", "complex")
# `review` is true or false; designs written before 3.5 list these types instead.
OLD_REVIEW_TYPES = ("quality", "conformance")


def parse_design(design_md: str, change_id: str, known_tasks: set[str],
                 checks: Collection[str] | None = None) -> dict[str, Any]:
    """Validate the acceptance criteria and the task block of a change and return both.

    `known_tasks` are task ids of other changes that `depends_on` may refer to.
    """
    text = design_model.normalize(design_md)
    errors: list[str] = []

    criteria_body = design_model.section(text, "Acceptance criteria")
    criteria: list[str] = []
    if criteria_body is None:
        errors.append("missing section '## Acceptance criteria'")
    else:
        for line in criteria_body.splitlines():
            if m := AC_LINE.match(line):
                criteria.append(m.group(1))
                if not m.group(2):
                    errors.append(f"{m.group(1)} has no text")
        if len(set(criteria)) != len(criteria):
            errors.append("acceptance criterion ids must be unique")
    constraints = design_model.section(text, "Constraints") or ""
    constraint_ids = [
        m.group(1) for line in constraints.splitlines()
        if (m := C_LINE.match(line)) and m.group(2)
    ]
    if len(set(constraint_ids)) != len(constraint_ids):
        errors.append("constraint ids must be unique")

    tasks = task_block(text, errors)
    if tasks is not None:
        _validate_tasks(tasks, change_id, known_tasks, criteria, errors, checks or ())

    if errors:
        message = f"the design of {change_id} has {len(errors)} problem(s)"
        raise FactoryError("design_invalid", message, EXIT_PRECONDITION, errors)
    assert tasks is not None
    return {"acceptance_criteria": criteria, "tasks": tasks}


def draft(
    text: str, change_id: str, known_tasks: set[str], checks: Collection[str],
) -> tuple[dict[str, Any] | None, int]:
    """`parse_design` of a design that may still be being written: (parsed, 0), or (None, how many
    problems remain)."""
    try:
        return parse_design(text, change_id, known_tasks, checks), 0
    except FactoryError as exc:
        return None, len(exc.details) or 1


def task_block(text: str, errors: list[str]) -> list[dict[str, Any]] | None:
    import yaml

    body = design_model.section(text, "Tasks")
    if body is None:
        errors.append("missing section '## Tasks'")
        return None
    fence = FENCE.search(body)
    if fence is None:
        errors.append("the '## Tasks' section has no ```yaml block")
        return None
    try:
        tasks = copy.deepcopy(design_model.load_yaml(fence.group(1)))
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
    ("ci_checks", lambda v: v == "local", lambda v: f"ci_checks {v!r} must be 'local' (leave it out otherwise)"),
)


def _validate_task_fields(
    task: dict[str, Any],
    name: str,
    change_id: str,
    id_pattern: re.Pattern[str],
    ids: list[str],
    own: set[str],
    known_tasks: set[str],
    errors: list[str],
) -> None:
    for field in design_model.REQUIRED:
        if field not in task:
            errors.append(f"{name}: missing field '{field}'")
    for field in task:
        if field not in design_model.REQUIRED + design_model.OPTIONAL:
            errors.append(f"{name}: unknown field '{field}'")

    if "id" in task and not id_pattern.match(str(task["id"])):
        errors.append(f"{name}: id must be {change_id}.N (for example {change_id}.1)")
    if "id" in task and ids.count(str(task["id"])) > 1:
        errors.append(f"{name}: duplicated task id")
    for field, valid, describe in FIELD_RULES:
        if field in task and not valid(task[field]):
            errors.append(f"{name}: {describe(task[field])}")

    if "depends_on" not in task:
        return
    depends = task.get("depends_on")
    if not isinstance(depends, list):
        errors.append(f"{name}: depends_on must be a list of task ids")
        return
    for dep in depends:
        if str(dep) not in own and str(dep) not in known_tasks:
            errors.append(f"{name}: depends on unknown task '{dep}'")


def _validate_verification(task: dict[str, Any], name: str, errors: list[str]) -> dict[str, Any]:
    named = task.get("verification", {})
    if not isinstance(named, dict):
        errors.append(f"{name}: verification must map names to commands")
        return {}
    for key, command in named.items():
        if not isinstance(key, str) or not verification.NAME.fullmatch(key):
            errors.append(f"{name}: verification names must contain letters, numbers, underscores or dashes")
        if not isinstance(command, str) or not command.strip():
            errors.append(f"{name}: verification {key} needs a command")
        elif problem := command_problem(command):
            errors.append(f"{name}: verification {key} {problem}")
    return named


def _validate_acceptance(
    task: dict[str, Any],
    name: str,
    criteria: list[str],
    checks: Collection[str],
    named: dict[str, Any],
    covered: set[str],
    errors: list[str],
) -> None:
    if "acceptance" not in task:
        return
    acceptance = task.get("acceptance")
    if not isinstance(acceptance, dict) or not acceptance:
        errors.append(f"{name}: acceptance must map each AC to a command or 'manual'")
        return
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


def _validate_tasks(
    tasks: list[dict[str, Any]],
    change_id: str,
    known_tasks: set[str],
    criteria: list[str],
    errors: list[str],
    checks: Collection[str],
) -> None:
    id_pattern = re.compile(rf"^{re.escape(change_id)}(?:\.[1-9]\d*|-\d{{2,}})$")
    ids = [str(t.get("id")) for t in tasks]
    own = set(ids)
    covered: set[str] = set()

    for position, task in enumerate(tasks, start=1):
        name = str(task.get("id", f"task #{position}"))
        _validate_task_fields(task, name, change_id, id_pattern, ids, own, known_tasks, errors)
        named = _validate_verification(task, name, errors)
        _validate_acceptance(task, name, criteria, checks, named, covered, errors)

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
        shlex.split(command, posix=not system.WINDOWS)  # as `task verify` reads it
    except ValueError as exc:
        return f"is not a valid command ({exc})"
    return None


def brief_warnings(tasks: list[dict[str, Any]]) -> list[str]:
    """A warning for each task without a brief: designs written before briefs existed stay valid."""
    return [f"{t.get('id')}: no brief; write 2-6 lines: the goal, what to read first, the pattern to copy and "
            "what to avoid" for t in tasks if "brief" not in t]


def task_sections(text: str, task: dict[str, Any]) -> dict[str, str]:
    """The parts of the design that concern a task, by heading: 'Goal and scope', the task's acceptance
    criteria, the whole 'Constraints', and the paragraphs of 'Approach' and 'Implementation notes' that
    name the task's id or one of the directories its `scope` globs start in. The rest stays in the file."""
    text = design_model.normalize(text)
    found: dict[str, str] = {}
    for title in ("Goal and scope", "Constraints"):
        if body := design_model.prose(text, title).strip():
            found[title] = body
    wanted = {str(ac) for ac in task.get("acceptance") or {}}
    lines = [line.strip() for line in (design_model.section(text, "Acceptance criteria") or "").splitlines()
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
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", design_model.prose(text, title).strip())
                      if p.strip() and (ident.search(p) or any(n in p for n in needles))]
        if paragraphs:
            found[title] = "\n\n".join(paragraphs)
    return found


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
