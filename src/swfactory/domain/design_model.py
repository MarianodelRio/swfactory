"""Pure model of a change: ids, sections, digest, YAML loading and approval state."""

from __future__ import annotations

import functools
import hashlib
import json
import re
from collections.abc import Hashable
from pathlib import Path
from typing import Any

from swfactory.core.output import EXIT_PRECONDITION, FactoryError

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


def read_design(path: Path) -> str:
    """Read a design file as UTF-8, turning encoding errors into a structured FactoryError naming the file."""
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeError as exc:
        raise FactoryError("design_invalid", f"{path} is not valid UTF-8: {exc}", EXIT_PRECONDITION) from exc


def digest(design_md: str) -> str:
    """SHA-256 of `design.md` with line breaks normalized to LF."""
    return "sha256:" + hashlib.sha256(normalize(design_md).encode("utf-8")).hexdigest()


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


def section(text: str, title: str) -> str | None:
    """Body of the `## <title>` section, or None if there is none."""
    match = re.search(rf"^## {re.escape(title)}[ \t]*$(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    return match.group(1) if match else None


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


def is_current(folder: Path) -> bool:
    """Whether the change is approved for the design it has now."""
    approval = approval_of(folder)
    return approval is not None and approval.get("design_digest") == digest(
        (folder / "design.md").read_text(encoding="utf-8"))


def approval_of(folder: Path) -> dict[str, Any] | None:
    return read_json(folder / "approval.json")


def approved_task_ids(folder: Path) -> list[str]:
    """Task ids of the change's `tasks.yaml` (the last approved task list)."""
    path = folder / "tasks.yaml"
    if not path.exists():
        return []
    data = load_yaml(path.read_text(encoding="utf-8")) or {}
    return [str(t["id"]) for t in data.get("tasks", []) if isinstance(t, dict) and "id" in t]


def read_json(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data
