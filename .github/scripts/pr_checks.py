"""Checks the CI runs on pull requests and builds. Standard library only.

    python3 .github/scripts/pr_checks.py title "<pull request title>"
    python3 .github/scripts/pr_checks.py marks <base ref>
    python3 .github/scripts/pr_checks.py wheel <dist folder>
"""

from __future__ import annotations

import re
import subprocess
import sys
import zipfile
from pathlib import Path

TYPES = ("feat", "fix", "docs", "test", "refactor", "perf", "build", "ci", "chore", "release")
TITLE = re.compile(rf"^(?:{'|'.join(TYPES)})(?:\([a-z0-9][a-z0-9-]*\))?!?: \S.*$")
MAX_TITLE = 100
TEMPLATES = "src/swfactory/templates"
MARK = re.compile(r"factory-template: \S+@(\d+)")


def check_title(title: str) -> list[str]:
    title = title.strip()
    if title.startswith("Revert "):  # GitHub's own revert pull requests
        return []
    problems = []
    if not TITLE.match(title):
        problems.append(
            "The pull request title should read 'type(area): summary', for example "
            "'fix(board): show the task status once in the drawer'. "
            f"Types: {', '.join(TYPES)}; the area is optional; add '!' before ':' for a breaking change. "
            "Edit the pull request title to fix this; no new commit is needed."
        )
    if len(title) > MAX_TITLE:
        problems.append(f"The title is {len(title)} characters long; keep it under {MAX_TITLE}.")
    return problems


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def _mark(ref: str, path: str) -> int | None:
    try:
        text = _git("show", f"{ref}:{path}")
    except subprocess.CalledProcessError:  # the file does not exist at that ref
        return None
    found = MARK.search(text)
    return int(found.group(1)) if found else None


def _owner(path: str) -> str:
    """The file whose mark covers a template file: a skill's SKILL.md covers its whole folder."""
    parts = path.split("/")
    skills = TEMPLATES.split("/") + ["skills"]
    if parts[: len(skills)] == skills and len(parts) > len(skills) + 1:
        return "/".join(parts[: len(skills) + 1] + ["SKILL.md"])
    return path


def check_marks(base: str) -> list[str]:
    merge_base = _git("merge-base", base, "HEAD").strip()
    changed = [line for line in _git("diff", "--name-only", merge_base, "HEAD", "--", TEMPLATES).splitlines() if line]
    problems = []
    for owner in sorted({_owner(path) for path in changed}):
        before, after = _mark(merge_base, owner), _mark("HEAD", owner)
        if before is None or after is None:  # a new or removed template, or one without a mark
            continue
        if after <= before:
            files = ", ".join(path for path in changed if _owner(path) == owner)
            problems.append(
                f"{owner} is still @{after}: changes to {files} need its factory-template mark bumped to "
                f"@{before + 1}, so installed copies update."
            )
    return problems


def check_wheel(dist: str) -> list[str]:
    wheels = sorted(Path(dist).glob("*.whl"))
    if len(wheels) != 1:
        return [f"Expected one wheel in {dist}, found {len(wheels)}."]
    with zipfile.ZipFile(wheels[0]) as wheel:
        packaged = set(wheel.namelist())
    expected = [line.removeprefix("src/") for line in _git("ls-files", TEMPLATES).splitlines() if line]
    missing = [path for path in expected if path not in packaged]
    return [f"The wheel is missing {path}" for path in missing]


def main(argv: list[str]) -> int:
    checks = {"title": check_title, "marks": check_marks, "wheel": check_wheel}
    if len(argv) != 2 or argv[0] not in checks:
        print(__doc__, file=sys.stderr)
        return 2
    problems = checks[argv[0]](argv[1])
    for problem in problems:
        print(f"::error::{problem}")
    if not problems:
        print(f"{argv[0]}: ok")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
