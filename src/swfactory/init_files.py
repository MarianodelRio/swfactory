"""Small file helpers of `doctor` and `init`: reading, diffing, hashing and safe repo paths."""

from __future__ import annotations

import difflib
import hashlib
from pathlib import Path

from swfactory.core.output import EXIT_PRECONDITION, FactoryError


def sha(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def diff(path: str, old: str, new: str) -> str:
    return "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), f"a/{path}", f"b/{path}"))


def read(root: Path, path: str) -> str | None:
    file = root / path
    return file.read_text(encoding="utf-8") if file.is_file() else None


def doc_files(root: Path) -> list[str]:
    folder = root / "docs"
    return sorted(p.relative_to(root).as_posix() for p in folder.rglob("*.md")) if folder.is_dir() else []


def safe_path(root: Path, path: str) -> str:
    """`path` as a clean repo-relative path; refused if it leaves the repository or goes through a
    symbolic link."""
    relative = Path(path)
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise FactoryError("unsafe_path", f"{path} is not a path inside the repository", EXIT_PRECONDITION)
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise FactoryError("unsafe_path", f"{path} goes through a symbolic link", EXIT_PRECONDITION)
    return relative.as_posix()


def remove_empty_parents(root: Path, folder: Path) -> None:
    """Remove the folders a deletion left empty (a deleted skill's folder), up to the repository."""
    while folder.parts and (root / folder).is_dir() and not any((root / folder).iterdir()):
        (root / folder).rmdir()
        folder = folder.parent
