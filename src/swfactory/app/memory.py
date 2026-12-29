"""`swfactory memory check`: mechanical checks of the project memory. Read-only."""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from typing import Any

from swfactory.store import config

AGENTS_MAX_LINES = 120
ADR_FILE = re.compile(r"^(\d{4})-.+\.md$")
SUPERSEDED = re.compile(r"^Status:\s*superseded", re.IGNORECASE | re.MULTILINE)
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
DEFAULT_ADR_DIR = "docs/decisions"


def adr_settings(adr: dict[str, str]) -> dict[str, str]:
    """`[docs.adr]` with its defaults filled in; every pattern carries its own flags."""
    return {"dir": adr_dir(adr),
            "filename_regex": adr.get("filename_regex") or ADR_FILE.pattern,
            "superseded_marker": adr.get("superseded_marker") or f"(?im){SUPERSEDED.pattern}"}


def adr_dir(adr: dict[str, str]) -> str:
    """The repo-relative folder of the decision records, without `./` or a trailing slash."""
    return PurePosixPath(adr.get("dir") or DEFAULT_ADR_DIR).as_posix()


def check(root: Path, adr: dict[str, str] | None = None) -> dict[str, Any]:
    """`adr` is the repo's `[docs.adr]` config: where its decisions live (`dir`), which files are
    decisions (`filename_regex`, its first group being the decision number) and how a superseded
    one says so (`superseded_marker`). Each key falls back to `docs/decisions`, `ADR_FILE` and
    `SUPERSEDED`. Configured regexes are compiled as given: a repo that wants case-insensitive or
    per-line matching writes the inline flags itself (`(?im)...`)."""
    adr = adr_settings(adr or {})
    adr_file, superseded_marker = re.compile(adr["filename_regex"]), re.compile(adr["superseded_marker"])
    findings: list[dict[str, str]] = []
    agents = root / "AGENTS.md"
    if agents.exists():
        lines = len(agents.read_text(encoding="utf-8").splitlines())
        if lines > AGENTS_MAX_LINES:
            findings.append(_finding("agents_md_size", agents, root, f"{lines} lines (keep it within 120)"))

    decisions = root / adr["dir"]
    numbers: dict[str, str] = {}
    for path in sorted(decisions.glob("*.md")) if decisions.is_dir() else []:
        match = adr_file.match(path.name)
        if match:
            numbers[path.name] = match.group(1) if match.re.groups else match.group(0)
    adrs = [decisions / name for name in numbers]
    by_number: dict[str, list[str]] = {}
    for name, number in numbers.items():
        by_number.setdefault(number, []).append(name)
    for number, names in by_number.items():
        if len(names) > 1:
            findings.append(_finding("duplicated_adr_number", decisions, root, f"{number}: {', '.join(names)}"))
    superseded = {path.name for path in adrs if superseded_marker.search(path.read_text(encoding="utf-8"))}

    for doc in _documents(root):
        for target in LINK.findall(doc.read_text(encoding="utf-8")):
            if re.match(r"^[a-z]+:", target, re.IGNORECASE) or target.startswith("#"):
                continue
            link = re.split(r"[#?]", target, maxsplit=1)[0]
            base = root if link.startswith("/") else doc.parent  # `/docs/b.md` is relative to the repo
            if not (base / link.lstrip("/")).exists():
                findings.append(_finding("missing_link", doc, root, f"links to {link}, which does not exist"))
            elif Path(link).name in superseded and doc.parent != decisions:
                findings.append(_finding("superseded_cited", doc, root, f"cites superseded decision {Path(link).name}"))
    return {"findings": findings}


def _documents(root: Path) -> list[Path]:
    docs = [root / name for name in ("AGENTS.md", "CLAUDE.md") if (root / name).exists()]
    if (root / "docs").is_dir():
        docs += sorted((root / "docs").rglob("*.md"))
    return docs


def _finding(kind: str, path: Path, root: Path, detail: str) -> dict[str, str]:
    return {"check": kind, "file": path.relative_to(root).as_posix(), "detail": detail}


def check_repo(root: Path) -> dict[str, Any]:
    """Run `check` using the repository's configured `[docs.adr]` settings."""
    return check(root, config.load_config(root / ".factory" / "config.toml")["docs"]["adr"])
