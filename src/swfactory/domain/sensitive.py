"""Sensitive approval categories: which categories a change touches and because of which files, and
whether the person's approval of a category still covers them. Pure: it runs no `git`; `task_approvals.py`
reads the files and the blob ids through `adapters/git.py` and passes them in."""
from __future__ import annotations

import fnmatch
import hashlib
import re
from collections.abc import Callable, Mapping
from typing import Any

NEEDED, APPROVED, OUTDATED = "needed", "approved", "outdated"


def touching(files: list[str], categories: dict[str, Any],
             lines_for: Callable[[list[str]], list[str]]) -> dict[str, list[str]]:
    """{category: the changed files that make it apply}: a file matches the category's `paths` and,
    when it has `content_patterns`, an added or removed line of those files matches one of them."""
    found: dict[str, list[str]] = {}
    for name, category in categories.items():
        matched = [path for path in files if any(fnmatch.fnmatch(path, glob) for glob in category["paths"])]
        patterns = category.get("content_patterns") or []
        if matched and patterns:
            lines = lines_for(matched)
            matched = matched if any(re.search(p, line) for p in patterns for line in lines) else []
        if matched:
            found[name] = matched
    return found


def files_digest(blobs: dict[str, str | None]) -> str:
    """A digest of exactly these files' contents (blob ids; None for a deleted file)."""
    text = "".join(f"{path}\0{blobs[path] or ''}\n" for path in sorted(blobs))
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def status(entry: Mapping[str, Any] | None, current_digest: str | None) -> str:
    """`needed` without an approval, `approved` while the digest of the files that trigger the
    category is the one approved (an approval without digest, from an earlier version, always is),
    `outdated` once one of them changed."""
    if not entry:
        return NEEDED
    if not entry.get("digest") or entry["digest"] == current_digest:
        return APPROVED
    return OUTDATED
