"""Pure model of a change: ids, sections, digest, YAML loading and phase. Its files are read by
`store/designs.py`."""

from __future__ import annotations

import functools
import hashlib
import re
from collections.abc import Hashable, Sequence
from typing import Any, Literal

ChangePhase = Literal["in_design", "awaiting_approval", "approved", "in_development", "done", "rejected"]

# A change is `CHG-12` (`CHG-0012` before 2.0, still accepted). Its folder is the id, or the id and a
# slug (`CHG-12-weekly-recurrence`). Its tasks are `CHG-12.1`, `CHG-12.2` (`CHG-0012-01` before).
CHANGE_ID = re.compile(r"^CHG-(\d+)$")
CHANGE_FOLDER = re.compile(r"^(CHG-(\d+))(?:-([a-z][a-z0-9-]*))?$")

IDEA_MAX = 1000
IDEA_TITLE_MAX = 80


def full_id(text: str) -> str:
    """What the person types (`12`, `12.1`, `chg-12.1`, `CHG-12.1`) as the canonical id."""
    text = text.strip()
    if re.fullmatch(r"\d+(?:\.\d+|-\d{2,})?", text):
        return f"CHG-{text}"
    if re.fullmatch(r"chg-\d+(?:\.\d+|-\d{2,})?", text, re.IGNORECASE):
        return "CHG-" + text[4:]
    return text


def requirement_line(prefix: str) -> re.Pattern[str]:
    """`- AC-01: text` (or `C-01`): group 1 is the id, group 2 the text, possibly empty. The one pattern
    the design check and the review requirements share, so what is approved is what a review finds."""
    return re.compile(rf"^[ \t]*-[ \t]*({prefix}-\d{{2,}}):[ \t]*(.*?)[ \t]*$")


REQUIRED = ("id", "title", "depends_on", "complexity", "review", "acceptance")
OPTIONAL = ("scope", "verification", "ci_checks", "brief")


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


def section(text: str, title: str) -> str | None:
    """Body of the `## <title>` section, or None if there is none."""
    match = re.search(rf"^## {re.escape(title)}[ \t]*$(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    return match.group(1) if match else None


def prose(text: str, title: str) -> str:
    """Body of the `## <title>` section without HTML comments, "" if there is none."""
    return re.sub(r"<!--.*?-->", "", section(text, title) or "", flags=re.DOTALL)


def criteria_texts(text: str) -> dict[str, str]:
    """Map each `AC-NN` in `## Acceptance criteria` to its plain text, stripping `— verified by: ...`."""
    body = section(normalize(text), "Acceptance criteria") or ""
    pattern = requirement_line("AC")
    result: dict[str, str] = {}
    for line in body.splitlines():
        match = pattern.match(line)
        if match:
            plain = re.sub(r"\s*(?:—|--)\s*verified by:.*$", "", match.group(2), flags=re.IGNORECASE).strip()
            result[match.group(1)] = plain
    return result


def definition(task: dict[str, Any]) -> dict[str, Any]:
    """The part of a task that the approved design defines (what `tasks.yaml` keeps)."""
    return {key: task[key] for key in REQUIRED + OPTIONAL if key in task}


def change_phase(
    *, rejected: bool, has_design: bool, approved: bool, problems: int, task_states: Sequence[str],
) -> ChangePhase:
    """Where a change is. `approved` is for the design as it is now; a design with `problems` cannot be
    approved, so it is still being designed. `task_states` are those of its started or startable tasks."""
    if rejected:
        return "rejected"
    if not has_design or (not approved and problems):
        return "in_design"
    if not approved:
        return "awaiting_approval"
    if task_states and all(state == "done" for state in task_states):
        return "done"
    if any(state not in ("pending", "ready") for state in task_states):
        return "in_development"
    return "approved"
