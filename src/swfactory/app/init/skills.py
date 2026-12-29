"""The skill files this CLI ships, and how those installed in a repository compare with them."""

from __future__ import annotations

import functools
import re
from collections.abc import Mapping
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from swfactory.app.init import files as init_files

SKILL_BASES = (".claude/skills", ".agents/skills")
# Roles each skill reads; a managed review carries the reviewer's role in its launch prompt.
SKILL_ROLES = {"factory-design": ("designer", "design_critic"),
               "factory-build": ("lead", "planner"),
               "factory-quick": ("reviewer",)}
MARK = re.compile(r"<!-- factory-template: ([\w./-]+)@(\d+) -->")


def read_template(path: str) -> str:
    return resources.files("swfactory").joinpath(f"templates/{path}").read_text(encoding="utf-8")


@dataclass(frozen=True)
class SkillFile:
    """One shipped skill file in one skills folder of a repository, against this CLI's template."""

    path: str
    shipped: int
    installed: int | None = None  # its mark; None if it is missing, unreadable or has none
    missing: bool = False
    unreadable: bool = False
    customized: bool = False  # edited by hand: `init` keeps it (the same rule as `build_plan`)


def skill_files_status(root: Path, recorded: Mapping[str, str] | None = None) -> list[SkillFile]:
    """Every marked skill file this CLI ships, in each of `SKILL_BASES`, as it is in the repository.
    `recorded` is `[templates]` from the config: the hashes `init` installed."""
    recorded = recorded or {}
    found = []
    for rel, template in skill_files().items():
        mark = MARK.search(template)
        if not mark:
            continue
        shipped = int(mark.group(2))
        for base in SKILL_BASES:
            path = f"{base}/{rel}"
            file = root / path
            try:
                if not file.is_file():
                    found.append(SkillFile(path, shipped, missing=True))
                    continue
                text = file.read_text(encoding="utf-8", errors="ignore")
            except (OSError, ValueError):
                found.append(SkillFile(path, shipped, unreadable=True))
                continue
            customized = text != template and recorded.get(path) != init_files.sha(text)
            installed = MARK.search(text)
            found.append(SkillFile(path, shipped, int(installed.group(2)) if installed else None,
                                   customized=customized))
    return found


@functools.cache
def skill_files() -> dict[str, str]:
    """Relative path inside a skills folder -> content, for the skills and what they reference.
    Read once per process: the templates do not change while it runs, and callers do not modify it."""
    files: dict[str, str] = {}
    base = resources.files("swfactory").joinpath("templates/skills")
    for skill in sorted(p.name for p in base.iterdir() if p.is_dir()):
        stack = [(base.joinpath(skill), skill)]
        while stack:
            folder, rel = stack.pop()
            for entry in folder.iterdir():
                if entry.is_dir():
                    stack.append((entry, f"{rel}/{entry.name}"))
                elif entry.name.endswith(".md"):
                    files[f"{rel}/{entry.name}"] = entry.read_text(encoding="utf-8")
    for skill, roles in SKILL_ROLES.items():
        for role in roles:
            files[f"{skill}/references/roles/{role}.md"] = read_template(f"roles/{role}.md")
    files["factory-design/references/design-template.md"] = read_template("design/design.md")
    files["factory-build/references/adr-template.md"] = read_template("docs/decisions/adr.md")
    return dict(sorted(files.items()))
