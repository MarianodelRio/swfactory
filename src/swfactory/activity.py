"""What runs in each task workspace: the agents swfactory started (from their run records, which
swfactory's own hooks keep up to date) and the subagents of Claude and Codex. Read-only and best
effort: a source that cannot be read is skipped, never raised. The agents' session folders are
internal formats of those tools, so every field is read defensively. Nothing here asks Orca."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

from swfactory import launcher, orca, system, workspaces
from swfactory import runs as run_records
from swfactory.names import NAMES
from swfactory.output import mask_secrets
from swfactory.state import State, iso

ACTIVE_SECONDS = 30  # a Codex session that wrote less than this ago is "running"
TEXT_LIMIT = 160
CODEX_DAYS = 3  # Codex sessions older than this are not scanned
INDEX_SECONDS = 2.0  # one scan of the Codex sessions serves every task of one board refresh
LIST_SECONDS = 5.0  # how long a folder's listing is reused while its mtime does not change
CACHED_PATHS = 4096  # a cache of folders or files that grows past this starts over
NEEDS_YOU = ("unstarted", "waiting", "asking", "limited", "error", "setup_failed")  # live, and waiting for the person
# by the run's end reason; else "ended"
ENDED_STATES = {"stopped": "stopped", "launch_failed": "launch_failed", "setup_failed": "setup_failed"}
ENDED_LIKE = ("ended", *ENDED_STATES.values())  # a run in one of these states is not live
REVIEW_RUNS = 4  # review runs of past attempts are not listed; the current ones and live ones are


def _text(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = " ".join(mask_secrets(value).split())
    return text if len(text) <= TEXT_LIMIT else text[: TEXT_LIMIT - 1] + "…"


# --- The agents' folders, listed once while they do not change ------------------------------------

_listings: dict[Path, tuple[int, float, list[Path], list[Path]]] = {}
_metas: dict[Path, tuple[int, int, dict[str, Any] | None]] = {}


def listing(folder: Path) -> tuple[list[Path], list[Path]]:
    """(folders, files) in `folder`; empty when it cannot be read."""
    try:
        changed = folder.stat().st_mtime_ns
        cached = _listings.get(folder)
        if cached and cached[0] == changed and time.monotonic() - cached[1] < LIST_SECONDS:
            return cached[2], cached[3]
        folders: list[Path] = []
        files: list[Path] = []
        with os.scandir(folder) as entries:
            for entry in entries:
                (folders if entry.is_dir() else files).append(folder / entry.name)
    except OSError:
        _listings.pop(folder, None)
        return [], []
    if len(_listings) > CACHED_PATHS:
        _listings.clear()
    _listings[folder] = (changed, time.monotonic(), folders, files)
    return folders, files


def codex_rollouts(root: Path) -> list[Path]:
    """Every `<year>/<month>/<day>/rollout-*.jsonl` under a Codex sessions folder."""
    days = [root]
    for _ in range(3):
        days = [child for folder in days for child in listing(folder)[0]]
    return [p for day in days for p in listing(day)[1]
            if p.name.startswith("rollout-") and p.name.endswith(".jsonl")]


def codex_meta(path: Path) -> dict[str, Any] | None:
    """The `payload` of a Codex rollout's first line, read again only when the file changes."""
    try:
        stat = path.stat()
        cached = _metas.get(path)
        if cached and cached[:2] == (stat.st_mtime_ns, stat.st_size):
            return cached[2]
        with path.open(encoding="utf-8", errors="replace") as handle:
            meta = json.loads(handle.readline()).get("payload", {})
    except (OSError, ValueError, AttributeError):
        return None
    if len(_metas) > CACHED_PATHS:
        _metas.clear()
    _metas[path] = (stat.st_mtime_ns, stat.st_size, meta if isinstance(meta, dict) else None)
    return _metas[path][2]


# --- The task and its agents (swfactory's run records) ------------------------------------------


def liveness(record: State, root: Path) -> str:
    """Whether the lead agent of the task's last attempt runs, from its run record (never from the
    terminal); "unknown" for a record from before runs."""
    return run_records.liveness_of(root, record["attempts"][-1].get("run") if record["attempts"] else None)


def workspace_path(record: State) -> Path | None:
    """The folder of the task's workspace (a record from before 4.0 has an Orca id), or None for none."""
    try:
        return workspaces.path_of(record["workspace"]) if record.get("workspace") else None
    except KeyError:
        return None


def workspace_missing(record: State) -> bool:
    """True when the task's workspace folder is gone: a plain look at the disk, no Orca."""
    path = workspace_path(record)
    return path is not None and not workspaces.exists(path)


def run_state(run: run_records.Run) -> str:
    """What the run's agent is doing: the state its hooks last reported while it lives, else how it ended."""
    if run["status"] == "finished" or run_records.liveness(run) == "finished":
        return ENDED_STATES.get(str(run.get("end_reason")), "ended")
    terminal = run.get("terminal")
    if run["status"] == "created" and (terminal.get("opener") if terminal else None) == "manual":
        return "unstarted"  # no terminal was opened: the person has its command
    return str(run.get("agent_state") or "starting")


def task_runs(task_id: str, record: State, state_root: Path,
              index: dict[tuple[str, str], list[run_records.Run]] | None = None) -> list[run_records.Run]:
    """The runs worth showing for a task: its last lead and the reviewers of the current attempt (or still
    alive), the lead first. `index` is `runs.by_subject`, read once for many tasks."""
    mine = (run_records.for_subject(state_root, "task", task_id) if index is None
            else index.get(("task", task_id), []))
    attempt = record["attempts"][-1]["id"] if record.get("attempts") else None
    leads = [r for r in mine if r["role"] == "lead"][-1:]
    reviewers = [r for r in mine if r["role"] == "reviewer"
                 and (r.get("attempt") == attempt or run_records.liveness(r) == "alive")]
    return leads + reviewers[-REVIEW_RUNS:]


def _agent(run: run_records.Run) -> dict[str, Any]:
    state = run_state(run)
    live = state not in ENDED_LIKE
    if state == "waiting":
        detail = run.get("notification")
    elif state == "asking":
        detail = run.get("question") or run.get("last_message")
    elif state in ("limited", "error", "setup_failed"):
        detail = ((run.get("last_message") or run.get("error")) if run.get("error_kind") == "account"
                  else (run.get("error") or run.get("last_message")))
    else:
        detail = run.get("last_message")
    can_reply = _can_reply(run)
    return {"kind": "agent", "run": run["id"], "role": run["role"], "provider": run["provider"],
            "model": run.get("model"), "label": _text(run.get("title")), "state": state, "status": run["status"],
            "task": (run.get("subject") or {}).get("id"),
            "since": run.get("started_at") or run["created_at"], "last_activity": run.get("last_event_at"),
            "detail": _text(detail), "error_kind": run.get("error_kind"), "terminal": run.get("terminal"),
            "active": live, "can_reply": can_reply, "event_at": run.get("last_event_at") if can_reply else None}


def _can_reply(run: run_records.Run) -> bool:
    """Whether a change request can go to this run's designer now (`planning.request_changes`): a designer that
    asks or has ended its turn, or that ended with a known session. Only then is `event_at` given (the `expect`
    of the request), so a busy agent's every event does not change what the page downloads."""
    if not run.get("session_id"):
        return False
    return launcher.reply_refusal(run, None, alive=run_records.liveness(run) == "alive") is None


def task_needing(task_id: str, record: State, state_root: Path,
                 index: dict[tuple[str, str], list[run_records.Run]] | None = None,
                 reviewing: bool = False) -> dict[str, Any] | None:
    """`needing` for the task's runs, without the subagents (cheap enough for `swfactory status`)."""
    found = [_agent(run) for run in task_runs(task_id, record, state_root, index)]
    return needing(wait_for_review(found) if reviewing else found)


def wait_for_review(found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A lead that ended its turn while its review runs waits for the review: it neither finished nor asks."""
    for agent in found:
        if agent["kind"] == "agent" and agent["role"] == "lead" and agent["state"] in ("idle", "asking"):
            agent["state"] = "waiting_review"
    return found


def designer(index: dict[tuple[str, str], list[run_records.Run]], idea_id: str | None,
             change_id: str | None = None) -> dict[str, Any] | None:
    """The agent that designs an idea (its last designer run), or of the change itself, or None."""
    if idea_id:
        mine = [r for r in index.get(("idea", str(idea_id)), []) if r["role"] == "designer"]
        if mine:
            return _agent(mine[-1])
    if change_id:
        mine = [r for r in index.get(("change", str(change_id)), []) if r["role"] == "designer"]
        if mine:
            return _agent(mine[-1])
    return None


def analyst(index: dict[tuple[str, str], list[run_records.Run]]) -> dict[str, Any] | None:
    """The latest analyst run for the repository, or None."""
    mine = [r for r in index.get(("improve", "repo"), []) if r["role"] == "analyst"]
    return _agent(mine[-1]) if mine else None


def needing(found: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The first live agent that waits for the person (a permission, a question), hit a usage limit or
    failed; its `state` and `detail` say which."""
    return next((r for r in found if r["kind"] == "agent" and r["state"] in NEEDS_YOU), None)


def needs_words(agent: dict[str, Any], who: str = "An agent") -> str:
    """What the person is told about an agent that needs them, by its state."""
    if agent["state"] == "unstarted":
        return f"{who} waits for you to start it: run `swfactory agent open {agent['run']}` to see its command"
    if agent["state"] == "waiting":
        return f"{who} is waiting for you in its terminal: open it and answer"
    if agent["state"] == "asking":
        return f"{who} asks you: {agent.get('detail') or 'open its terminal and answer it'}"
    if agent["state"] == "limited":
        return f"{who} stopped at a usage limit"
    if agent["state"] == "error" and agent.get("error_kind") == "account":
        name = NAMES.get(str(agent.get("provider")), who)
        return (f"{name} cannot use your account: {agent.get('detail') or 'account error'}. "
                "Fix the account, or continue with another agent")
    if agent["state"] == "setup_failed":
        return ("The setup hook failed, so its agent never started: fix the cause and run "
                f"swfactory task setup {agent.get('task')}")
    return f"{who} failed: {agent.get('detail') or 'unknown error'}"


# --- Agents' own session folders (internal formats) -----------------------------------------------


_claude_cache: dict[Path, tuple[float, float, dict[str, Any] | None]] = {}


def claude_project_dir(home: Path, workspace: Path) -> Path:
    """Where Claude Code keeps every session run in `workspace`."""
    return home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(workspace))


def claude_roots(home: Path, accounts: dict[str, Any] | None = None) -> list[Path]:
    """Every folder Claude Code may keep transcripts in: the default one, each Orca-managed
    account's and `$CLAUDE_CONFIG_DIR`'s. `accounts` is `orca.accounts()` if already read."""
    listed = (orca.accounts() if accounts is None else accounts).get("claude") or {}
    bases = [home / ".claude", *(Path(a["home"]) for a in listed.get("accounts", []) if a.get("home"))]
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        bases.append(Path(os.environ["CLAUDE_CONFIG_DIR"]))
    deduped: dict[str, Path] = {}
    for base in bases:
        root = base / "projects"
        deduped.setdefault(system.resolved_key(root), root)
    return list(deduped.values())


def claude_project_dirs(roots: list[Path], workspace: Path) -> list[Path]:
    name = claude_project_dir(Path(), workspace).name
    return [root / name for root in roots]


def claude_subagents(home: Path, workspace: Path, roots: list[Path] | None = None) -> list[dict[str, Any]]:
    """Subagents Claude Code recorded for sessions run in `workspace`."""
    projects = claude_project_dirs(claude_roots(home) if roots is None else roots, workspace)
    found = []
    for meta_path in sorted(p for project in projects for session in listing(project)[0]
                            for p in listing(session / "subagents")[1] if p.name.endswith(".meta.json")):
        sub = _claude_subagent(meta_path)
        if sub:
            found.append(sub)
    return found


def _claude_subagent(meta_path: Path) -> dict[str, Any] | None:
    """One subagent from its `.meta.json` and transcript, cached while neither changes."""
    transcript = meta_path.with_name(meta_path.name.removesuffix(".meta.json") + ".jsonl")
    try:
        meta_time = meta_path.stat().st_mtime
        last = transcript.stat().st_mtime if transcript.exists() else meta_time
    except OSError:
        return None
    cached = _claude_cache.get(meta_path)
    if cached and cached[:2] == (meta_time, last):
        return cached[2]
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = None
    sub = None
    if isinstance(meta, dict):
        sub = {"id": meta_path.name.removesuffix(".meta.json").removeprefix("agent-"),
               "provider": "claude", "type": meta.get("agentType"),
               "label": _text(meta.get("description")), "running": not meta.get("finished", False),
               "started": _first_timestamp(transcript), "last_activity": iso(last)}
    if len(_claude_cache) > CACHED_PATHS:
        _claude_cache.clear()
    _claude_cache[meta_path] = (meta_time, last, sub)
    return sub


def _first_timestamp(path: Path) -> str | None:
    try:
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                stamp = json.loads(line).get("timestamp")
                if isinstance(stamp, str):
                    return stamp[:19] + "Z"
    except (OSError, ValueError, AttributeError):
        pass
    return None


_codex_index: dict[Path, tuple[float, dict[str, list[dict[str, Any]]]]] = {}


def codex_sessions(home: Path, workspace: Path) -> list[dict[str, Any]]:
    """Recent Codex sessions run in `workspace`; those whose `source` names a subagent count as
    subagents. Unreadable or unknown files are skipped."""
    root = home / ".codex" / "sessions"
    cached = _codex_index.get(root)
    if cached is None or time.monotonic() - cached[0] > INDEX_SECONDS:
        cached = (time.monotonic(), _scan_codex(root))
        _codex_index[root] = cached
    return cached[1].get(system.path_key(workspace), [])


def _scan_codex(root: Path) -> dict[str, list[dict[str, Any]]]:
    if not root.is_dir():
        return {}
    since = time.time() - CODEX_DAYS * 86400
    by_cwd: dict[str, list[dict[str, Any]]] = {}
    for path in sorted(codex_rollouts(root)):
        try:
            modified = path.stat().st_mtime
        except OSError:
            continue
        if modified < since:
            continue
        meta = codex_meta(path)
        if meta is None or not isinstance(meta.get("cwd"), str):
            continue
        by_cwd.setdefault(system.path_key(meta["cwd"]), []).append({
            "id": meta.get("id") or path.stem, "provider": "codex",
            "subagent": "subagent" in json.dumps(meta.get("source", "")).lower(),
            "label": _text(meta.get("agent_nickname") or meta.get("agent_role")),
            "started": meta.get("timestamp"), "last_activity": iso(modified),
            "running": time.time() - modified < 2 * ACTIVE_SECONDS})
    return by_cwd


# --- Everything that runs in one workspace --------------------------------------------------------


def runs(task_id: str, record: State, home: Path, state_root: Path, roots: list[Path] | None = None,
         index: dict[tuple[str, str], list[run_records.Run]] | None = None) -> list[dict[str, Any]]:
    """The task's agents (from their run records), then its subagents: the ones their hooks reported and
    the ones Claude and Codex keep in their own session folders."""
    selected = task_runs(task_id, record, state_root, index)
    found = [_agent(run) for run in selected]
    workspace = workspace_path(record)
    return found + _subagents(selected, workspace, home, roots)


def _subagents(selected: list[run_records.Run], workspace: Path | None, home: Path,
               roots: list[Path] | None) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for run in selected:
        for sub in run.get("subagents") or []:
            if not isinstance(sub, dict) or not sub.get("id"):
                continue
            ended = bool(sub.get("ended")) or run_state(run) in ENDED_LIKE
            merged[str(sub["id"]).removeprefix("agent-")] = {
                "kind": "subagent", "provider": run["provider"], "type": sub.get("type"), "label": None,
                "state": "done" if ended else "running", "started": sub.get("started"),
                "last_activity": sub.get("ended") or sub.get("started"), "detail": _text(sub.get("last"))}
    if workspace is None:
        return sorted(merged.values(), key=lambda s: s["started"] or "")
    for claude_sub in claude_subagents(home, workspace, roots):
        item = merged.setdefault(claude_sub["id"], {"kind": "subagent", "provider": "claude",
                                                    "type": claude_sub["type"],
                                                    "label": None, "state": "running", "started": None,
                                                    "last_activity": None, "detail": None})
        item["label"] = claude_sub["label"] or item["label"]
        item["started"] = item["started"] or claude_sub["started"]
        item["last_activity"] = item["last_activity"] or claude_sub["last_activity"]
        if not claude_sub["running"]:
            item["state"] = "done"
    for session in codex_sessions(home, workspace):
        if session["subagent"]:
            merged.setdefault(session["id"], {"kind": "subagent", "provider": "codex", "type": None,
                                              "label": session["label"],
                                              "state": "running" if session["running"] else "done",
                                              "started": session["started"],
                                              "last_activity": session["last_activity"], "detail": None})
    return sorted(merged.values(), key=lambda s: s["started"] or "")
