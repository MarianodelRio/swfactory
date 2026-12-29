"""The only module that runs git (and gh): argument lists, never a shell.

Raises FactoryError with these codes:
- git_unavailable (EXIT_UNAVAILABLE): the git executable is not installed or not on PATH.
- not_a_git_repo (EXIT_PRECONDITION): the working directory is not inside a Git repository.
- git_failed (EXIT_ERROR): any other git failure; the message carries the command and stderr.
- commit_failed (EXIT_PRECONDITION): `git commit` was refused (e.g. by a hook); nothing is committed.
- push_rejected (EXIT_UNAVAILABLE): the remote refused the push; the local branch is intact.
- gh_unavailable / gh_failed (EXIT_UNAVAILABLE): `gh` is not installed, or it failed.
- no_remote (EXIT_PRECONDITION): pushing a branch when the repository has no `origin` remote.
- git_timeout / gh_timeout (EXIT_UNAVAILABLE): a `timeout` ran out (network commands have NETWORK_TIMEOUT).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

from swfactory.adapters import git_cache
from swfactory.core import system
from swfactory.core.clock import iso
from swfactory.core.output import EXIT_ERROR, EXIT_PRECONDITION, EXIT_UNAVAILABLE, FactoryError, mask_secrets

reading = git_cache.reading

# Seconds a command that talks to the network (fetch, push, `gh pr ...`) may take before it fails.
NETWORK_TIMEOUT = 120


def run(args: list[str], cwd: Path | None = None, timeout: float | None = None) -> str:
    """Run `git <args>` in `cwd` and return its stripped stdout. With `timeout` (seconds), a git that
    does not answer in time raises git_timeout (EXIT_UNAVAILABLE). Git never waits for input."""
    command = ["git", *args]
    # Untranslated messages so failures can be classified by their text; no optional locks, so read
    # commands such as `status` never rewrite the index; never a credential prompt.
    env = {**os.environ, "LC_ALL": "C", "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}
    try:
        # quotepath=false: file names come back as they are, not C-quoted ("caf\303\251.txt")
        result = subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=cwd, env=env,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise FactoryError("git_timeout", f"git {args[0] if args else ''} did not answer in {timeout}s",
                           EXIT_UNAVAILABLE, next="check the network and the remote's credentials, then retry"
                           ) from error
    except FileNotFoundError as error:
        if cwd is not None and not cwd.is_dir():
            raise FactoryError("git_failed", f"directory does not exist: {cwd}", EXIT_ERROR) from error
        raise FactoryError("git_unavailable", "git is not installed or not on PATH", EXIT_UNAVAILABLE) from error
    if result.returncode != 0:
        stderr = result.stderr.strip()
        where = cwd or Path.cwd()
        lost = _lost_worktree(where)  # git words this case differently in each version
        if lost or "not a git repository" in stderr.lower():
            raise FactoryError("not_a_git_repo", f"not inside a Git repository: {where}", EXIT_PRECONDITION,
                               next="this worktree's repository cannot be seen: in an agent's sandbox, run the command "
                                    "outside it (in Antigravity: BypassSandbox: true); if the repository was moved, "
                                    "run `git worktree repair` in it" if lost else None)
        raise FactoryError("git_failed", f"{' '.join(command)} failed: {stderr}", EXIT_ERROR)
    return result.stdout.strip()


def _lost_worktree(cwd: Path) -> bool:
    """Whether `cwd` is in a worktree whose `.git` file points to a repository that is not there."""
    cwd = cwd.resolve()
    for folder in (cwd, *cwd.parents):
        link = folder / ".git"
        if link.is_dir():
            return False
        if link.is_file():
            try:
                target = link.read_text(encoding="utf-8").partition("gitdir:")[2].strip()
            except (OSError, ValueError):
                return False
            return bool(target) and not (folder / target).exists()
    return False


def version(timeout: float | None = None) -> str:
    """`git --version`'s text, e.g. "git version 2.43.0"."""
    return run(["--version"], None, timeout)


def toplevel(cwd: Path | None = None, timeout: float | None = None) -> Path:
    """Absolute root of the checkout (main or worktree) that contains `cwd`. With `timeout`
    (seconds), a git that does not answer raises git_timeout."""
    return Path(run(["rev-parse", "--show-toplevel"], cwd, timeout)).resolve()


def worktree_paths(cwd: Path | None = None) -> list[Path]:
    """Absolute paths of every worktree of the clone, main checkout first."""
    output = run(["worktree", "list", "--porcelain"], cwd)
    prefix = "worktree "
    return [Path(line[len(prefix) :]).resolve() for line in output.splitlines() if line.startswith(prefix)]


def _parse_worktree_heads(output: str) -> dict[Path, str]:
    """Parse `git worktree list --porcelain` into `{resolved_path: head_sha}`. A `prunable` worktree
    (its folder lost its link to the clone) is left out, so the caller asks that folder itself."""
    heads: dict[Path, str] = {}
    current: Path | None = None
    head: str | None = None
    prunable = False
    for line in [*output.splitlines(), ""]:
        if line.startswith("worktree "):
            current, head, prunable = Path(line[len("worktree ") :]).resolve(), None, False
        elif line.startswith("HEAD "):
            head = line[len("HEAD ") :].strip()
        elif line.startswith("prunable"):
            prunable = True
        elif not line.strip():
            if current is not None and head and not prunable:
                heads[current] = head
            current = None
    return heads


def worktree_heads(cwd: Path | None = None) -> dict[Path, str]:
    """Resolved worktree path -> HEAD commit sha for every worktree of the clone."""
    output = _try(["worktree", "list", "--porcelain"], cwd)
    return _parse_worktree_heads(output) if output else {}


def tracked_files(cwd: Path) -> list[str]:
    """Every file git tracks, relative to `cwd`'s root, with `/` separators."""
    return [path for path in run(["ls-files", "-z"], cwd).split("\0") if path]


def _try(args: list[str], cwd: Path | None) -> str | None:
    """`run`, or None when git answers with a failure (unknown ref, unset key, ...)."""
    try:
        return run(args, cwd)
    except FactoryError as exc:
        if exc.code == "git_failed":
            return None
        raise


def current_branch(cwd: Path | None = None) -> str:
    """The checked-out branch, or "" when HEAD is detached."""
    return _try(["symbolic-ref", "--short", "-q", "HEAD"], cwd) or ""


def config_value(key: str, cwd: Path | None = None) -> str:
    """`git config --get <key>`, or "" when it is not set."""
    return _try(["config", "--get", key], cwd) or ""


def commit_paths(paths: list[str], message: str, cwd: Path) -> str:
    """Commit the working-tree content of `paths` only (`git commit --only`); other staged or
    unstaged changes stay as they are. New files are made known with `git add -N`, which is
    undone if the commit is refused, so the index ends as it was (commit_failed is raised)."""
    untracked = run(["ls-files", "--others", "--exclude-standard", "--", *paths], cwd).splitlines()
    if untracked:
        run(["add", "-N", "--", *untracked], cwd)
    try:
        run(["commit", "-q", "--only", "-m", message, "--", *paths], cwd)
    except FactoryError as exc:
        if untracked:
            try:
                run(["rm", "-q", "--cached", "--", *untracked], cwd)
            except FactoryError:
                pass  # the commit failure below is what the person needs to see
        raise FactoryError("commit_failed", f"the commit was refused: {exc.message}", EXIT_PRECONDITION) from exc
    return run(["rev-parse", "HEAD"], cwd)


def commit_date(ref: str, cwd: Path | None = None) -> str:
    """The committer date of `ref` (ISO 8601)."""
    return run(["show", "-s", "--format=%cI", ref], cwd)


def is_ancestor(commit: str, ref: str, cwd: Path | None = None) -> bool:
    """True if `commit` is already contained in `ref`; False if not, or if either is unknown. A
    commit is its own ancestor, so the same name twice needs no git call."""
    if commit == ref:
        return True
    return git_cache.memo(
        "is_ancestor", (commit, ref), cwd, lambda: _try(["merge-base", "--is-ancestor", commit, ref], cwd) is not None)


def merged_at(tip: str, ref: str, cwd: Path) -> str | None:
    """When `tip` reached `ref`: the committer date (ISO, UTC) of the first commit on `ref`'s
    first-parent history that contains it, or of `tip` itself when `ref` fast-forwarded to it.
    None if `ref` does not contain `tip` or git cannot tell."""
    commit = _try(["rev-parse", "--verify", "-q", f"{tip}^{{commit}}"], cwd)
    if commit is None or not is_ancestor(commit, ref, cwd):
        return None
    containing = _try(["rev-list", "--ancestry-path", f"{commit}..{ref}"], cwd)
    chain = _try(["rev-list", "--first-parent", "--parents", f"{commit}..{ref}"], cwd)
    if containing is None or chain is None:
        return None
    # Two lists: with `--first-parent`, git 2.34's `--ancestry-path` misses a `tip` that arrived
    # through another branch.
    descendants = set(containing.splitlines())
    entries = [line.split() for line in chain.splitlines() if line.split()[0] in descendants]
    # The oldest entry: a commit whose first parent is `tip` means `tip` is on the history itself.
    if entries and entries[-1][1] != commit:
        commit = entries[-1][0]
    seconds = _try(["log", "-1", "--format=%ct", commit], cwd)
    return iso(int(seconds)) if seconds else None


def head(cwd: Path) -> str | None:
    """The commit checked out in `cwd`; None when git cannot tell."""
    return git_cache.memo("head", (), cwd, lambda: _try(["rev-parse", "HEAD"], cwd), per_cwd=True)


def first_version_tag(commit: str, cwd: Path) -> str | None:  # the oldest `v1.2.3` / `1.2.3` tag containing it
    tags = _try(["tag", "--contains", commit, "--sort=version:refname", "--list", "v[0-9]*.*", "[0-9]*.*"], cwd)
    return tags.splitlines()[0] if commit and tags else None


def ref_tips(refs: list[str], cwd: Path) -> str:
    """Each of the full ref names `refs` that exists, with its commit, in one call."""
    return _try(["for-each-ref", "--format=%(refname) %(objectname)", *refs], cwd) or ""


def commit_of(ref: str, cwd: Path | None = None) -> str | None:
    """The commit `ref` names; None when there is no such commit."""
    return git_cache.memo("commit_of", (ref,), cwd,
                          lambda: _try(["rev-parse", "--verify", "-q", f"{ref}^{{commit}}"], cwd))


def ref_exists(ref: str, cwd: Path | None = None) -> bool:
    return commit_of(ref, cwd) is not None


def has_remote(name: str, cwd: Path) -> bool:
    return _try(["remote", "get-url", name], cwd) is not None


def fetch(cwd: Path) -> None:
    """Update the `origin/*` refs (and drop those deleted on the remote); the branches are not touched."""
    run(["fetch", "-q", "--prune", "origin"], cwd, NETWORK_TIMEOUT)


def commits_in(revision_range: str, cwd: Path) -> list[str]:
    """Commits of `old..new`, newest first."""
    return run(["rev-list", revision_range], cwd).splitlines()


def paths_in(revision_range: str, cwd: Path) -> set[str]:
    """Every file changed by the commits of `old..new`."""
    return {line for line in run(["log", "--format=", "--name-only", revision_range], cwd).splitlines() if line}


def commits_files(commits: list[str], cwd: Path) -> list[str]:
    """Files touched by `commits` (each a commit SHA), sorted and deduplicated. Clean merges from the
    base are left out (`--cc`), and commits missing from this repository (e.g. after a squash merge)
    are skipped."""
    files: set[str] = set()
    for sha in commits:
        out = _try(["diff-tree", "--no-commit-id", "--name-only", "-r", "--root", "--cc", sha], cwd)
        if out:
            files.update(line for line in out.splitlines() if line)
    return sorted(files)


def is_clean(cwd: Path) -> bool:
    """No changes to tracked files (untracked files do not count)."""
    return not run(["status", "--porcelain", "--untracked-files=no"], cwd)


# Files an agent's client writes in a workspace that are not part of the work.
LOCAL_FILES = (".claude/settings.local.json",)


def _status(cwd: Path) -> list[tuple[str, list[str]]]:
    """`git status` as (kind, paths): kind is porcelain v2's (`?`, `1`, `2`, `u`) and a rename (`2`)
    has two paths, the new one first."""
    entries = iter(run(["status", "--porcelain=v2", "-z", "--untracked-files=all"], cwd).split("\0"))
    found: list[tuple[str, list[str]]] = []
    for entry in entries:
        kind = entry[:1]
        if kind == "?":
            found.append((kind, [entry[2:]]))
        elif kind in ("1", "2", "u"):
            fields = {"1": 8, "2": 9, "u": 10}[kind]
            paths = [entry.split(" ", fields)[fields]]
            if kind == "2":
                paths.append(next(entries, ""))
            found.append((kind, paths))
    return found


def uncommitted(cwd: Path) -> tuple[list[str], list[str]]:
    """(changed tracked files, untracked files that are not ignored), leaving out the Factory's own
    (`.factory/`) and the agent clients' local settings."""
    status = _status(cwd)

    def work(path: str) -> bool:
        return not path.startswith(".factory/") and path not in LOCAL_FILES

    return ([paths[0] for kind, paths in status if kind != "?" and work(paths[0])],
            [paths[0] for kind, paths in status if kind == "?" and work(paths[0])])


def ignored_paths(cwd: Path) -> list[str]:
    """The files and folders git ignores in a workspace (`.env`, `node_modules/`...): `git status` leaves
    them out, but removing the workspace deletes them. A folder is one entry, with its trailing slash."""
    return [line[3:] for line in run(["status", "--porcelain", "--ignored"], cwd).splitlines()
            if line.startswith("!! ")]


def pending_paths(cwd: Path) -> list[str]:
    """Every path with a change not committed yet: modified, deleted, both sides of a rename and
    untracked files that are not ignored."""
    return sorted({path for _, paths in _status(cwd) for path in paths if path})


def worktree_add(path: Path, branch: str, start_ref: str, cwd: Path) -> None:
    """`git worktree add -b <branch> <path> <start_ref>`: a new checkout on a new branch."""
    run(["worktree", "add", "-q", "-b", branch, str(path), start_ref], cwd)


def worktree_remove(path: Path, cwd: Path, force: bool = False) -> None:
    """Remove a worktree's folder; git refuses one with uncommitted files unless `force`. Then forget
    worktrees whose folder is gone."""
    run(["worktree", "remove", *(["--force"] if force else []), str(path)], cwd)
    run(["worktree", "prune"], cwd)


def remote_head(cwd: Path) -> str:
    """The branch `origin/HEAD` points to (`main`), or "" when the remote has none."""
    return (_try(["symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD"], cwd) or "").removeprefix("origin/")


def delete_branch(branch: str, cwd: Path) -> None:
    """Delete the local `branch`, merged or not."""
    run(["branch", "-q", "-D", branch], cwd)


def base_ref(base: str, cwd: Path) -> str:
    """The ref a task is compared with: `origin/<base>`, unless there is none or the local `<base>`
    already contains it (local ahead, or no remote); then `<base>`."""
    upstream = f"origin/{base}"
    if not ref_exists(upstream, cwd) or is_ancestor(upstream, base, cwd):
        return base
    return upstream


def merge_base(base: str, cwd: Path) -> str:
    """Where the checked-out branch left the base branch (see `base_ref`)."""
    return git_cache.memo("merge_base", (base,), cwd,
                          lambda: run(["merge-base", base_ref(base, cwd), "HEAD"], cwd), per_cwd=True)


def behind(base: str, cwd: Path) -> int:
    """Commits of the base branch (see `base_ref`) that `HEAD` does not contain, as last fetched."""
    return int(run(["rev-list", "--count", f"HEAD..{base_ref(base, cwd)}"], cwd))


def merge(ref: str, cwd: Path) -> list[str]:
    """`git merge --no-edit <ref>`. Returns the conflicting files, with the merge left in progress;
    empty when it merged. Any other failure raises."""
    try:
        run(["merge", "-q", "--no-edit", ref], cwd)
    except FactoryError as exc:
        if exc.code != "git_failed":
            raise
        conflicts = run(["diff", "--name-only", "--diff-filter=U"], cwd).splitlines()
        if not conflicts:
            raise
        return conflicts
    return []


def show_file(ref: str, path: str, cwd: Path | None = None) -> str | None:
    """Content of `path` in `ref`, or None if it is not there."""
    return _try(["show", f"{ref}:{path}"], cwd)


def last_code_commit(base: str, cwd: Path, cfg: dict[str, Any]) -> str:
    """Last behavioral change the task's own branch made under the shared memory policy (including rename
    sources). What only came in by merging the base is not the branch's change: `freshness.decide` judges it."""
    from swfactory.core import file_policy

    start = merge_base(base, cwd)
    # One Git call for the whole range, including rename sources. `--cc` lists, for a merge, only the files
    # it resolved by hand: the clean part of merging the base is not the branch's work (and the base's own
    # commits are not in the range). Needs git 2.31.
    history = run(["log", "--cc", "--format=%x00%H", "--name-only", "--no-renames", f"{start}..HEAD"], cwd)
    for entry in history.split("\0"):
        lines = [line for line in entry.splitlines() if line]
        if lines and any(file_policy.behavioral(p, cfg) for p in lines[1:]):
            return lines[0]
    return start


def changed_by_branch_since(commit: str, base: str, cwd: Path) -> list[str]:
    """Files the branch itself changed after `commit`: its own commits, and what a merge resolved by hand
    (`--cc`). What only came in from the base (commits of `base` and the clean part of merging it) is left out."""
    ref = base_ref(base, cwd)
    return sorted({p for p in run(["log", "--cc", "--format=", "--name-only", "--no-renames",
                                   f"{commit}..HEAD", f"^{ref}"], cwd).splitlines() if p})


def incoming_files(since: str, base_ref: str, cwd: Path) -> list[str]:
    """Files of the commits that reached the checked-out branch from `base_ref` after `since`: reachable
    from both `HEAD` and `base_ref` (what the base has and the branch already merged) but not from
    `since`. A base commit the branch has not merged yet is not incoming."""
    try:
        tip = run(["merge-base", base_ref, "HEAD"], cwd)
    except FactoryError:
        return []
    return sorted({p for p in run(["log", "--diff-merges=first-parent", "--format=", "--name-only", "--no-renames",
                                   f"{since}..{tip}"], cwd).splitlines() if p})


def has_diff(old: str, new: str, cwd: Path) -> bool:
    """True if the trees of `old` and `new` differ."""
    return bool(run(["diff", "--name-only", old, new], cwd))


def has_binary(old: str, new: str, cwd: Path) -> bool:
    return any(line.startswith("-\t") for line in
               run(["diff", "--numstat", "--no-ext-diff", "--no-textconv", old, new], cwd).splitlines())


# Left out of a review's `--stat`: marked generated in git attributes, or a lockfile or build output by name.
GENERATED_PATHS = (":(exclude,attr:linguist-generated)", *(f":(exclude,glob)**/{name}" for name in (
    "*.lock", "package-lock.json", "pnpm-lock.yaml", "go.sum", "*.min.js", "*.min.css", "*.map")))


def diff_stat(old: str, new: str, cwd: Path) -> str:
    return run(["diff", "--stat=100", "--no-ext-diff", "--no-textconv", old, new, "--", ".", *GENERATED_PATHS], cwd)


def changed_files(base: str, cwd: Path) -> list[str]:
    """Files changed on the branch since it left `base`; a renamed file by both names (an overlap either way)."""
    return git_cache.memo("changed_files", (base,), cwd, lambda: run(
        ["diff", "--name-only", "--no-renames", merge_base(base, cwd), "HEAD"], cwd).splitlines(), per_cwd=True)


def blob_ids(commit: str, paths: list[str], cwd: Path) -> dict[str, str | None]:
    """The blob id each of `paths` has in `commit` (None when it does not exist there)."""
    found: dict[str, str | None] = dict.fromkeys(paths)
    if not paths:
        return found
    for line in run(["ls-tree", "-r", "--full-name", commit, "--", *paths], cwd).splitlines():
        meta, _, path = line.partition("\t")
        if path in found:
            found[path] = meta.split()[2]
    return found


def _untracked_lines(paths: list[str] | None, cwd: Path) -> list[str]:
    found = [p for p in uncommitted(cwd)[1] if (paths is None or p in paths) and (cwd / p).is_file()]
    return [line for p in found for line in (cwd / p).read_text(encoding="utf-8", errors="replace").splitlines()]


def changed_lines(base: str, paths: list[str], cwd: Path, worktree: bool = False) -> list[str]:
    """Added and removed lines (no context, no file headers) of `paths` on the branch since it
    left `base`; with `worktree`, also what is not committed yet."""
    start = merge_base(base, cwd)
    diff = run(["diff", "--unified=0", "--no-color", start, *([] if worktree else ["HEAD"]), "--", *paths], cwd)
    return (_untracked_lines(paths, cwd) if worktree else []) + [line[1:] for line in diff.splitlines()
            if line[:1] in ("+", "-") and not line.startswith(("+++ ", "--- "))]


def diff_line_count(base: str, cwd: Path) -> int:
    """Added and removed lines since the branch left `base`, with what is not committed yet."""
    start = merge_base(base, cwd)
    total = len(_untracked_lines(None, cwd))
    for line in run(["diff", "--numstat", start], cwd).splitlines():
        parts = line.split("\t", 2)
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            total += int(parts[0]) + int(parts[1])
    return total


def merge_abort(cwd: Path) -> None:
    """Abandon a merge left in progress by conflicts: the branch and the files are as they were before."""
    run(["merge", "--abort"], cwd)


def push_branch(branch: str, cwd: Path) -> None:
    """Push only `branch` to origin, never forced."""
    if not has_remote("origin", cwd):
        raise FactoryError("no_remote", f"the repository has no `origin` remote to push {branch} to",
                           EXIT_PRECONDITION, next="git remote add origin <url>, then run swfactory task publish again")
    try:
        run(["push", "-q", "-u", "origin", f"refs/heads/{branch}:refs/heads/{branch}"], cwd, NETWORK_TIMEOUT)
    except FactoryError as exc:
        if exc.code != "git_failed":
            raise
        message = f"the push of {branch} was rejected; the branch is intact. {exc.message}"
        raise FactoryError("push_rejected", message, EXIT_UNAVAILABLE) from exc


def delete_remote_branch(branch: str, cwd: Path) -> None:
    """Delete `branch` on origin (after its work was merged)."""
    run(["push", "-q", "origin", "--delete", f"refs/heads/{branch}"], cwd, NETWORK_TIMEOUT)


def _gh_done(args: list[str], cwd: Path, timeout: float | None) -> subprocess.CompletedProcess[str]:
    command = system.tool_command("gh", "SWFACTORY_GH")
    system.check_batch_arguments(command, args)
    try:
        done = subprocess.run([*command, *args], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout,
                              env={**os.environ, "GH_PROMPT_DISABLED": "1"})
    except subprocess.TimeoutExpired as exc:
        raise FactoryError("gh_timeout", f"gh {' '.join(args[:2])} did not answer in {timeout}s",
                           EXIT_UNAVAILABLE, next="check the network and `gh auth status`, then retry") from exc
    except FileNotFoundError as exc:
        raise FactoryError("gh_unavailable", "gh is not installed", EXIT_UNAVAILABLE) from exc
    return done


def _gh_failure(args: list[str], done: subprocess.CompletedProcess[str]) -> FactoryError:
    return FactoryError("gh_failed", f"gh {' '.join(args[:2])} failed: {done.stderr.strip()}", EXIT_UNAVAILABLE)


def _gh(args: list[str], cwd: Path, timeout: float | None = None) -> str:
    done = _gh_done(args, cwd, timeout)
    if done.returncode != 0:
        raise _gh_failure(args, done)
    return done.stdout.strip()


def gh_version(cwd: Path, timeout: float | None = 10.0) -> str:
    return _gh(["--version"], cwd, timeout)


def repo_settings(cwd: Path, timeout: float | None = None) -> dict[str, Any]:
    """Visibility, default branch and merge settings of the checkout's GitHub repository."""
    fields = ("nameWithOwner,visibility,defaultBranchRef,mergeCommitAllowed,squashMergeAllowed,"
              "rebaseMergeAllowed,deleteBranchOnMerge")
    found: dict[str, Any] = json.loads(_gh(["repo", "view", "--json", fields], cwd, timeout))
    return found


def branch_rules(repo: str, branch: str, cwd: Path, timeout: float | None = None) -> list[dict[str, Any]]:
    """The rules active on `branch` (URL-encoded) of `repo` (`owner/name`); readable without admin."""
    path = f"repos/{repo}/rules/branches/{branch}?per_page=100"
    found: list[dict[str, Any]] = json.loads(_gh(["api", path], cwd, timeout))
    return found


def pr_for_branch(branch: str, cwd: Path) -> dict[str, Any] | None:
    """The open pull request whose head is `branch`, if any."""
    found = json.loads(_gh(["pr", "list", "--head", branch, "--json", "number,url"], cwd,
                         NETWORK_TIMEOUT) or "[]")
    return {"number": int(found[0]["number"]), "url": found[0]["url"]} if found else None


def pr_state(number: int, cwd: Path) -> dict[str, Any]:
    """`state` (OPEN, CLOSED or MERGED) and `mergedAt` of a pull request."""
    found: dict[str, Any] = json.loads(_gh(["pr", "view", str(number), "--json", "state,mergedAt"], cwd,
                                  NETWORK_TIMEOUT))
    return found


EVIDENCE_STATUS = "swfactory/evidence"  # the commit status swfactory sets on what it published


def set_evidence_status(commit: str, description: str, cwd: Path) -> None:
    """Mark `commit` (already pushed) on GitHub as proven, with what was proven. Only that commit: one
    pushed later does not have the mark."""
    _gh(["api", f"repos/{{owner}}/{{repo}}/statuses/{commit}", "-f", "state=success",
         "-f", f"context={EVIDENCE_STATUS}", "-f", f"description={description[:140]}"], cwd, NETWORK_TIMEOUT)


_GHA_JOB_RE = re.compile(r"/actions/runs/\d+/job/(\d+)(?:[/?#]|$)")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_TS_PREFIX_RE = re.compile(r"^(?:[^\t\n]*\t[^\t\n]*\t)?\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z\s?", re.MULTILINE)
CI_LOG_MAX_JOBS, CI_LOG_MAX_LINES, CI_LOG_MAX_CHARS = 2, 60, 4000


def _gha_job_id(url: str) -> str | None:
    match = _GHA_JOB_RE.search(url or "")
    return match.group(1) if match and match.group(1).isdigit() else None

def _trim_ci_log(raw: str) -> str:
    cleaned = _TS_PREFIX_RE.sub("", _ANSI_RE.sub("", raw))
    masked = mask_secrets(cleaned)
    tail = "\n".join(masked.splitlines()[-CI_LOG_MAX_LINES:])
    return tail[-CI_LOG_MAX_CHARS:] if len(tail) > CI_LOG_MAX_CHARS else tail

def _pr_checks_raw(number: int, cwd: Path, timeout: float | None = None,
                   fields: str = "name,bucket") -> list[dict[str, Any]]:
    args = ["pr", "checks", str(number), "--json", fields]
    done = _gh_done(args, cwd, timeout)
    # gh also exits non-zero to report the outcome (8: pending), with the answer still on stdout.
    if done.returncode != 0 and not done.stdout.strip():
        if "no checks reported" in done.stderr:
            return []
        raise _gh_failure(args, done)
    return [c for c in json.loads(done.stdout.strip() or "[]") if c["name"] != EVIDENCE_STATUS]


def pr_checks(number: int, cwd: Path, timeout: float | None = None) -> dict[str, Any]:
    """The pull request's CI as {"status": passed|failed|pending|none, "failed": [names],
    "pending": [names]}. A failed check wins over a pending one. swfactory's own mark is not CI."""
    checks = _pr_checks_raw(number, cwd, timeout, "name,bucket")
    failed = [str(c["name"]) for c in checks if c["bucket"] in ("fail", "cancel")]
    # A bucket this code does not know is not proof of success.
    pending = [str(c["name"]) for c in checks if c["bucket"] not in ("pass", "skipping", "fail", "cancel")]
    status = "failed" if failed else "pending" if pending else "passed" if checks else "none"
    return {"status": status, "failed": failed, "pending": pending}


def pr_checks_detail(number: int, cwd: Path, timeout: float | None = None) -> dict[str, Any]:
    """Detailed PR checks including links and `cancelled` separated from `failed`."""
    checks = _pr_checks_raw(number, cwd, timeout, "name,bucket,link,workflow")
    failed = [str(c["name"]) for c in checks if c.get("bucket") == "fail"]
    cancelled = [str(c["name"]) for c in checks if c.get("bucket") == "cancel"]
    pending = [str(c["name"]) for c in checks if c.get("bucket") not in ("pass", "skipping", "fail", "cancel")]
    status = "failed" if (failed or cancelled) else "pending" if pending else "passed" if checks else "none"
    return {"status": status, "failed": failed, "cancelled": cancelled, "pending": pending, "checks": checks}


def failed_job_logs(number: int, cwd: Path, timeout: float | None = None, *,
                    checks: list[dict[str, Any]] | None = None) -> list[dict[str, str]]:
    """Trimmed, secret-masked `--log-failed` tails for up to 2 failing GitHub Actions jobs."""
    items = checks if checks is not None else _pr_checks_raw(number, cwd, timeout, "name,bucket,link,workflow")
    results: list[dict[str, str]] = []
    for check in items:
        if check.get("bucket") != "fail":
            continue
        url = str(check.get("link") or "")
        job_id = _gha_job_id(url)
        if not job_id:
            continue
        done = _gh_done(["run", "view", "--job", job_id, "--log-failed"], cwd, timeout)
        if done.returncode != 0 or not done.stdout.strip():
            continue
        results.append({"name": str(check.get("name") or ""), "url": url, "tail": _trim_ci_log(done.stdout)})
        if len(results) >= CI_LOG_MAX_JOBS:
            break
    return results


CODE_SCANNING_MAX = 20  # alerts kept of a pull request (the count is still the real one)
CODE_SCANNING_ALERTS = "repos/{owner}/{repo}/code-scanning/alerts"
CODE_SCANNING_ANALYSES = "repos/{owner}/{repo}/code-scanning/analyses"


def _scanning_failure(exc: FactoryError) -> str:
    """Why code scanning could not be read, from a failed `gh api`: no_permission, not_enabled or error."""
    text = exc.message.lower()
    if exc.code == "gh_failed":
        if any(w in text for w in ("advanced security", "not enabled", "no analysis found", "404")):
            return "not_enabled"
        if any(w in text for w in ("403", "401", "not authorized", "forbidden", "resource not accessible")):
            return "no_permission"
    return "error"


def _open_alerts(ref: str, cwd: Path, timeout: float | None) -> list[dict[str, Any]]:
    text = _gh(["api", f"{CODE_SCANNING_ALERTS}?ref={ref}&state=open&per_page=100", "--paginate"],
               cwd, timeout).lstrip()
    if not text:
        raise ValueError("empty response")
    decoder = json.JSONDecoder()
    alerts: list[dict[str, Any]] = []
    while text:
        page, pos = decoder.raw_decode(text)
        if not isinstance(page, list):
            raise ValueError("not a list")
        alerts.extend(alert for alert in page if isinstance(alert, dict))
        text = text[pos:].lstrip()
    return alerts


def _alert(raw: dict[str, Any]) -> dict[str, Any]:
    """One alert reduced to what swfactory shows, masked."""
    rule = raw.get("rule") or {}
    instance = raw.get("most_recent_instance") or {}
    where = instance.get("location") or {}
    text = (instance.get("message") or {}).get("text") or rule.get("description") or ""
    return {"number": raw.get("number"), "rule": mask_secrets(str(rule.get("id") or "")),
            "severity": str(rule.get("security_severity_level") or rule.get("severity") or "").lower(),
            "path": mask_secrets(str(where.get("path") or "")), "line": where.get("start_line"),
            "url": str(raw.get("html_url") or ""), "message": mask_secrets(str(text))[:200]}


def _place(alert: dict[str, Any]) -> tuple[Any, ...]:
    return (alert["rule"], alert["path"], alert["line"])


def _scanning_pending(head: str, cwd: Path, timeout: float | None) -> bool:
    """Whether `head` has a CodeQL/Analyze check run whose status is not `completed`."""
    found = json.loads(_gh(["api", f"repos/{{owner}}/{{repo}}/commits/{head}/check-runs?per_page=100"], cwd, timeout))
    runs = found.get("check_runs") if isinstance(found, dict) else None
    if not isinstance(runs, list):
        raise ValueError("not a check_runs list")
    return any(isinstance(r, dict) and r.get("status") != "completed"
               and (str(r.get("name") or "") == "CodeQL" or str(r.get("name") or "").startswith("Analyze"))
               for r in runs)


def _pr_alerts_ref(number: int, cwd: Path, timeout: float | None) -> str:
    """`refs/pull/<N>/head` when it has any code scanning analysis, else `refs/pull/<N>/merge`."""
    head_ref = f"refs/pull/{number}/head"
    found = json.loads(_gh(["api", f"{CODE_SCANNING_ANALYSES}?ref={head_ref}&per_page=1"], cwd, timeout))
    if not isinstance(found, list):
        raise ValueError("not a list")
    return head_ref if found else f"refs/pull/{number}/merge"


def code_scanning_alerts(number: int, base: str, cwd: Path, timeout: float | None = NETWORK_TIMEOUT,
                         head: str | None = None) -> dict[str, Any]:
    """The code scanning alerts a pull request adds: those open on `refs/pull/<number>/head` (when
    that ref has any analysis, else `refs/pull/<number>/merge`) and not open on `base` (the same
    alert number, or the same rule at the same place). When `head` is given, returns `pending` while
    `head` has an incomplete `CodeQL` or `Analyze*` check run. Never raises:
    `{"status": "ok", "new": [alerts, at most CODE_SCANNING_MAX], "count": n}`,
    `{"status": "pending"}`, or
    `{"status": "unavailable", "why": "no_permission" | "not_enabled" | "error"}`."""
    try:
        if head is not None and _scanning_pending(head, cwd, timeout):
            return {"status": "pending"}
        on_pr = _open_alerts(_pr_alerts_ref(number, cwd, timeout), cwd, timeout)
        try:
            on_base = _open_alerts(f"refs/heads/{quote(base, safe='/')}", cwd, timeout)
        except FactoryError as exc:
            if _scanning_failure(exc) != "not_enabled":
                raise
            on_base = []  # the base was never analysed: it has no alerts
    except FactoryError as exc:
        return {"status": "unavailable", "why": _scanning_failure(exc)}
    except ValueError:  # malformed JSON
        return {"status": "unavailable", "why": "error"}
    numbers = {a.get("number") for a in on_base}
    places = {_place(_alert(a)) for a in on_base}
    found = [(a.get("number"), _alert(a)) for a in on_pr]
    new = [alert for n, alert in found if n not in numbers and _place(alert) not in places]
    return {"status": "ok", "new": new[:CODE_SCANNING_MAX], "count": len(new)}


def code_scanning_enabled(cwd: Path, timeout: float | None = NETWORK_TIMEOUT) -> bool | None:
    """Whether the repository uses code scanning (default setup configured, or any analysis uploaded);
    None when it cannot be known (no permission, no gh)."""
    try:
        setup = json.loads(_gh(["api", "repos/{owner}/{repo}/code-scanning/default-setup"], cwd, timeout))
        if isinstance(setup, dict) and setup.get("state") == "configured":
            return True
        analyses = json.loads(_gh(["api", "repos/{owner}/{repo}/code-scanning/analyses?per_page=1"], cwd, timeout))
    except FactoryError as exc:
        return False if _scanning_failure(exc) == "not_enabled" else None
    except ValueError:
        return None
    return bool(analyses) if isinstance(analyses, list) else None


def pr_head(number: int, cwd: Path, timeout: float | None = None) -> str:
    """The commit GitHub has as the head of the pull request."""
    found = json.loads(_gh(["pr", "view", str(number), "--json", "headRefOid"], cwd, timeout))
    return str(found["headRefOid"])


def pr_merge(number: int, cwd: Path, head: str) -> None:
    """Merge a pull request with a merge commit (its commits stay in the base branch's history),
    only if its head is still `head`: what was tested is what is merged."""
    _gh(["pr", "merge", str(number), "--merge", "--match-head-commit", head], cwd, NETWORK_TIMEOUT)


def pr_create(base: str, head: str, title: str, body: str, cwd: Path) -> dict[str, Any]:
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as file:
        file.write(body)
    try:
        output = _gh(["pr", "create", "--base", base, "--head", head, "--title", title, "--body-file", file.name],
                     cwd, NETWORK_TIMEOUT)
    finally:
        os.unlink(file.name)
    try:
        url = output.splitlines()[-1]
        return {"number": int(url.rstrip("/").rsplit("/", 1)[1]), "url": url}
    except (IndexError, ValueError) as exc:
        raise FactoryError("gh_failed", f"gh pr create answered no pull request URL: {output[:200]!r}",
                           EXIT_UNAVAILABLE) from exc


def branch_commits(base: str, cwd: Path) -> list[str]:
    """Commits of the branch since it left `base`, oldest first."""
    start = merge_base(base, cwd)
    return run(["log", "--reverse", "--format=%H", f"{start}..HEAD"], cwd).splitlines()


def gh_state(cwd: Path) -> dict[str, bool]:
    """Whether gh is installed and logged in, from one `gh auth status`."""
    try:
        _gh(["auth", "status"], cwd)
    except FactoryError as exc:
        return {"installed": exc.code != "gh_unavailable", "authenticated": False}
    return {"installed": True, "authenticated": True}


def gh_authenticated(cwd: Path, timeout: float | None = None) -> bool:
    """Whether `gh auth status` succeeds. With `timeout`, a gh that does not answer raises gh_timeout."""
    try:
        _gh(["auth", "status"], cwd, timeout)
    except FactoryError as exc:
        if exc.code == "gh_timeout":
            raise
        return False
    return True
