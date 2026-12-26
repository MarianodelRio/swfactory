"""One rule for what to repeat when the base branch moved (ADR 0002): what came in from the base after a piece
of evidence (a verify run, the checks, a review) decides whether that evidence still speaks for the branch.

    only Factory records or documentation .. verify keep,   review keep
    code that does not touch the task ....... verify repeat, review keep
    code the task touches, dependencies,
    configuration, migrations ............... verify repeat, review only of what came in

Pure: it runs no `git` itself; the files come through `git.incoming_files`. Verify, review, finish and
(later) landing all ask `decide`; none classifies "docs vs code" on its own: `file_policy.behavioral` is the
building block."""
from __future__ import annotations

import fnmatch
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from swfactory.adapters import git
from swfactory.core import file_policy
from swfactory.core.output import FactoryError

Kind = Literal["none", "records", "code", "overlap"]

# Dependency manifests and lockfiles, by file name.
DEPENDENCY_FILES = ("pyproject.toml", "uv.lock", "poetry.lock", "Pipfile", "Pipfile.lock", "package*.json",
                    "yarn.lock", "pnpm-lock.yaml", "requirements*.txt", "go.mod", "go.sum", "Cargo.*",
                    "Gemfile", "Gemfile.lock", "composer.json", "composer.lock", "build.gradle*", "pom.xml")
# Configuration files, by file name.
CONFIG_FILES = ("*.ini", "*.toml", "*.yaml", "*.yml", "*.cfg", ".env", ".env.*", "*.env")


@dataclass(frozen=True)
class Decision:
    since: str                 # the commit of the evidence being judged
    head: str
    incoming: list[str] = field(default_factory=list)   # files that came from the base after `since`
    kind: Kind = "none"        # none/records: only Factory records or documentation came in
    verify: Literal["keep", "repeat"] = "keep"
    review: Literal["keep", "repeat_incoming"] = "keep"
    reasons: list[str] = field(default_factory=list)    # "pyproject.toml: dependency manifest"

    def as_json(self) -> dict[str, Any]:
        """What `task show` and `task update` print (`head` is the branch, known to the reader), with the
        sentence people read."""
        data = asdict(self)
        del data["head"]
        return {**data, "summary": self.summary()}

    def summary(self) -> str:
        """One sentence for people: what came in and why something is repeated."""
        if not self.incoming:
            return "nothing came in from the base since the evidence"
        files = ", ".join(self.incoming[:5]) + (f" and {len(self.incoming) - 5} more" if len(self.incoming) > 5 else "")
        if self.kind == "records":
            return f"only documentation or Factory records came in from the base ({files}): nothing is repeated"
        why = "; ".join(self.reasons[:5]) if self.reasons else "code came in"
        if self.review == "repeat_incoming":
            return (f"code the task depends on came in from the base ({why}): verify again and review what came in "
                    f"({files})")
        if self.verify == "keep":
            return f"code came in from the base ({files}): {why}; the review still holds"
        return f"code came in from the base ({files}): verify again; the review still holds"


def _risk(path: str, cfg: dict[str, Any]) -> str | None:
    """Why a changed file is risky for any task, or None."""
    name = PurePosixPath(path).name
    if any(fnmatch.fnmatchcase(name, p) for p in DEPENDENCY_FILES):
        return "dependency manifest"
    if "migrations" in PurePosixPath(path).parts[:-1]:
        return "migration"
    if path.startswith(".github/workflows/"):
        return "CI workflow"
    if any(fnmatch.fnmatchcase(name, p) for p in CONFIG_FILES):
        return "configuration file"
    for name_, category in cfg.get("approvals", {}).get("categories", {}).items():
        if any(fnmatch.fnmatch(path, glob) for glob in category.get("paths", [])):
            return f"sensitive category '{name_}'"
    if any(fnmatch.fnmatch(path, glob) for glob in cfg.get("freshness", {}).get("extra_risky_paths", [])):
        return "listed in [freshness] extra_risky_paths"
    return None


def classify(incoming: list[str], *, task_files: list[str], scope: list[str],
             cfg: dict[str, Any]) -> tuple[Kind, list[str]]:
    """The kind of what came in, and the reasons (a file and why) when it needs more than a new verify."""
    code = [p for p in incoming if file_policy.behavioral(p, cfg)]
    if not incoming:
        return "none", []
    if not code:
        return "records", []
    reasons = []
    for path in code:
        if path in task_files:
            reasons.append(f"{path}: also changed by this task")
        elif any(fnmatch.fnmatch(path, glob) for glob in scope):
            reasons.append(f"{path}: inside the task's scope")
        elif (risk := _risk(path, cfg)) is not None:
            reasons.append(f"{path}: {risk}")
    return ("overlap" if reasons else "code"), reasons


def decide(since: str, head: str, *, base: str, task_files: list[str], scope: list[str], cfg: dict[str, Any],
           cwd: Path, ci: bool = False) -> Decision:
    """What the evidence taken at `since` needs now that the branch is at `head`. `base` is the base branch's
    name; `task_files` the files the task changed and `scope` its path globs. With `ci=True`, a passed `ci = true`
    check stays valid across an unrelated `code` base move when `[verify] after_update = "ci"` and the repository
    uses a PR flow."""
    if since == head:
        return Decision(since, head)
    try:
        incoming = git.incoming_files(since, git.base_ref(base, cwd), cwd)
    except FactoryError:  # the evidence's commit cannot be placed: nothing can be said to still hold
        return Decision(since, head, [], "overlap", "repeat", "repeat_incoming",
                        [f"{since[:7]}: the commit of the evidence cannot be found"])
    kind, reasons = classify(incoming, task_files=task_files, scope=scope, cfg=cfg)
    if kind in ("none", "records"):
        return Decision(since, head, incoming, kind)
    if kind == "code":
        if (ci and cfg.get("verify", {}).get("after_update") == "ci"
                and cfg.get("git", {}).get("pr_on_done") != "never"):
            return Decision(since, head, incoming, kind, "keep", "keep", ["the PR's CI confirms"])
        return Decision(since, head, incoming, kind, "repeat", "keep",
                        [f"{p}: code the task does not touch" for p in incoming if file_policy.behavioral(p, cfg)])
    return Decision(since, head, incoming, kind, "repeat", "repeat_incoming", reasons)


def judge(base: str, cwd: Path, cfg: dict[str, Any], scope: list[str]) -> Callable[..., Decision]:
    """`decide` for a task's branch as it is now, remembered per `(since, ci)`: the evidence of a task is judged
    many times (every run, every check) against the same head."""
    head = git.run(["rev-parse", "HEAD"], cwd)
    seen: dict[tuple[str, bool], Decision] = {}
    files: list[list[str]] = []

    def judged(since: str, *, ci: bool = False) -> Decision:
        key = (since, ci)
        if key not in seen:
            if not files:
                files.append(git.changed_files(base, cwd))
            seen[key] = decide(since, head, base=base, task_files=files[0], scope=scope, cfg=cfg, cwd=cwd, ci=ci)
        return seen[key]

    return judged
