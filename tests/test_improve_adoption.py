"""`improve extract` over a window: tasks and main-checkout sessions, roles, continued sessions,
swfactory errors and verifies."""

import json
import os
from datetime import UTC, datetime

import pytest
from conftest import git, set_home
from test_improve_extract import (
    TASK,
    claude_message,
    claude_project_dir,
    cost_state,
    seed,
    tool_result_user,
    tool_use_assistant,
    write,
)

from swfactory.adapters.agents import sessions
from swfactory.app.improve import improve
from swfactory.cli.dispatch import main
from swfactory.cli.registry import COMMANDS
from swfactory.core.output import FactoryError, compact
from swfactory.store.state import TaskStore

SINCE = datetime(2026, 12, 1, tzinfo=UTC)
UNTIL = datetime(2026, 12, 8, tzinfo=UTC)


def at(day, hour=10):
    return f"2026-12-{day:02d}T{hour:02d}:00:00.000Z"


def user(text, stamp, uuid="u1"):
    return claude_message("user", message={"content": text}, timestamp=stamp, uuid=uuid)


def edit(tool_id, path, stamp):
    block = {"type": "tool_use", "id": tool_id, "name": "Edit", "input": {"file_path": str(path)}}
    return claude_message("assistant", message={"content": [block]}, timestamp=stamp, uuid=f"a-{tool_id}")


def skill(tool_id, name, stamp):
    block = {"type": "tool_use", "id": tool_id, "name": "Skill", "input": {"skill": name}}
    return claude_message("assistant", message={"content": [block]}, timestamp=stamp, uuid=f"s-{tool_id}")


def session(home, workspace, name, *lines):
    return write(claude_project_dir(home, workspace) / f"{name}.jsonl", "\n".join(lines))


def attempt_at(store, task_id, started, ended=None, reviews=()):
    def build(state):
        state["attempts"][0].update(started_at=started, ended_at=ended)
        state["review_runs"] = list(reviews)
        return state

    store.update_task(task_id, build, "seed")


def test_window_takes_dates_and_commits(repo):
    since, until = improve.window("2026-12-01", "2026-12-07", repo.root)
    assert since == SINCE
    assert until == datetime(2026, 12, 8, tzinfo=UTC)  # a date as --until includes that day
    head = git("rev-parse", "HEAD", cwd=repo.root).strip()
    commit_since, _ = improve.window(head, None, repo.root)
    assert commit_since is not None and commit_since.tzinfo is not None
    for bad in ("not-a-date", "--exec"):
        with pytest.raises(FactoryError) as error:
            improve.window(bad, None, repo.root)
        assert error.value.code == "window_invalid"


def test_since_selects_tasks_by_their_first_attempt_and_event(tmp_path):
    store = TaskStore(tmp_path / "state")
    inside, outside, listed = "CHG-0020-01", "CHG-0020-02", "CHG-0020-03"
    for task in (inside, outside, listed):
        seed(store, task, tmp_path / "work" / task)
    attempt_at(store, inside, at(3))
    attempt_at(store, outside, at(20))
    attempt_at(store, listed, at(20))
    # the event history starts when the task was seeded (now), so a window around now selects them all
    result = improve.extract([listed], store, tmp_path / "home", since=SINCE, until=UNTIL)
    assert [t["task"] for t in result["tasks"]] == [listed, inside]  # --tasks stay, the window adds
    assert result["coverage_summary"]["requested"] == 2


def test_since_adds_the_repo_block_only_with_a_window(tmp_path):
    store = TaskStore(tmp_path / "state")
    home = tmp_path / "home"
    assert "repo" not in improve.extract([], store, home)
    result = improve.extract([], store, home, since=SINCE, main=tmp_path / "main")
    assert result["repo"] == {"path": str(tmp_path / "main"), "sessions": [], "cost_usd": None, "coverage_gaps": []}


def test_cli_needs_tasks_or_since(tmp_path, monkeypatch, repo, capsys):
    set_home(monkeypatch, tmp_path / "home")
    monkeypatch.chdir(repo.root)
    assert main(["improve", "extract", "--json"]) == 2
    assert "needs --tasks, --since or --all" in capsys.readouterr().out
    assert main(["improve", "extract", "--until", "2026-12-01", "--json"]) == 2
    capsys.readouterr()
    assert main(["improve", "extract", "--since", "2020-01-01", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)["data"]
    assert data["repo"]["path"] == str(repo.root) and data["repo"]["sessions"] == []


def test_repo_block_lists_main_checkout_sessions(tmp_path):
    store = TaskStore(tmp_path / "state")
    home, main_checkout = tmp_path / "home", tmp_path / "main"
    session(home, main_checkout, "init-1",
            user("set up the factory, token=sk-abcdefghijklmnopqrstuvwxyz " + "x" * 300, at(2)),
            skill("t1", "factory-init", at(2, 11)),
            edit("t2", main_checkout / ".claude/skills/factory-build/SKILL.md", at(2, 12)),
            edit("t3", main_checkout / "AGENTS.md", at(2, 12)),
            edit("t4", main_checkout / "src/app.py", at(2, 12)),
            tool_use_assistant("t5", "Bash", "swfactory doctor"), tool_result_user("t5", is_error=True),
            cost_state(0.5))
    session(home, main_checkout, "too-early", user("old", at(25).replace("-12-25", "-11-25")))
    session(home, main_checkout, "other-project", user("hi", at(3)))  # moved below: not the main checkout
    (claude_project_dir(home, main_checkout) / "other-project.jsonl").unlink()
    write(home / ".codex/sessions/2026/12/03/rollout-c1.jsonl", "\n".join([
        json.dumps({"payload": {"id": "c1", "cwd": str(main_checkout), "source": "cli", "timestamp": at(3)}}),
        json.dumps({"timestamp": at(3, 11), "payload": {"type": "user_message", "message": "fix the skills"}}),
        json.dumps({"timestamp": at(3, 12), "payload": {
            "type": "custom_tool_call", "name": "apply_patch", "call_id": "p1",
            "input": "*** Begin Patch\n*** Update File: docs/conventions.md\n*** Update File: src/x.py\n"
                     "*** End Patch"}}),
    ]))

    repo = improve.extract([], store, home, since=SINCE, until=UNTIL, main=main_checkout)["repo"]

    claude, codex = repo["sessions"]
    assert claude["id"] == "init-1" and claude["provider"] == "claude"
    assert claude["first_prompt"].startswith("set up the factory") and len(claude["first_prompt"]) <= 200
    assert "sk-abcdefghijklmnopqrstuvwxyz" not in json.dumps(repo)
    assert claude["skills"] == ["factory-init"]
    assert claude["factory_files_edited"] == [".claude/skills/factory-build/SKILL.md", "AGENTS.md"]
    assert claude["cost_usd"] == 0.5 and repo["cost_usd"] == 0.5
    assert claude["tool_calls"]["Bash"] == 1 and claude["failures"] == 1
    assert claude["start"] == at(2) and claude["end"] == at(2, 12) and claude["seconds"] == 7200
    assert codex["provider"] == "codex" and codex["first_prompt"] == "fix the skills"
    assert codex["factory_files_edited"] == ["docs/conventions.md"]
    assert codex["cost_usd"] is None  # not recorded is a gap, never 0


def test_a_session_without_timestamps_is_a_gap_not_a_zero(tmp_path):
    store = TaskStore(tmp_path / "state")
    home, main_checkout = tmp_path / "home", tmp_path / "main"
    session(home, main_checkout, "bare", claude_message("user", message={"content": "hi"}))
    repo = improve.extract([], store, home, since=SINCE, main=main_checkout)["repo"]
    assert repo["sessions"] == []
    assert any("bare has no timestamps" in gap for gap in repo["coverage_gaps"])


def test_roles_registered_or_by_time_window(tmp_path):
    store = TaskStore(tmp_path / "state")
    home, workspace = tmp_path / "home", tmp_path / "work" / "repo"
    seed(store, TASK, workspace)
    review = {"id": "r1", "requested_at": at(3, 15), "completed_at": at(3, 16)}
    attempt_at(store, TASK, at(3, 9), at(3, 20), [review])

    def register(state):
        state["sessions"] = [{"provider": "claude", "id": "validator", "role": "validation", "parent": None}]
        return state

    store.update_task(TASK, register, "seed")
    session(home, workspace, "lead-1", user("build", at(3, 10)), cost_state(1))
    session(home, workspace, "review-1", user("review", at(3, 15)), cost_state(1))
    session(home, workspace, "validator", user("validate", at(3, 17)), cost_state(1))
    session(home, workspace, "stray", user("who", at(9)), cost_state(1))

    [task] = improve.extract([TASK], store, home)["tasks"]
    roles = {s["id"]: (s["role"], s["attribution"]) for s in task["evidence"]["claude"]["sources"]}
    assert roles == {"lead-1": ("lead", "time_window"), "review-1": ("review", "time_window"),
                     "validator": ("validation", "registered"), "stray": ("unknown", "unknown")}
    assert task["lifecycle"]["durations"] == {"attempts": [39600], "review_runs": [3600]}


def test_a_continued_session_is_marked_and_counted_once(tmp_path):
    store = TaskStore(tmp_path / "state")
    home, workspace = tmp_path / "home", tmp_path / "work" / "repo"
    seed(store, TASK, workspace)
    start = [user("build", at(3, 10), "m1"), tool_use_assistant("t1", "Bash", "pytest"), tool_result_user("t1")]
    start[1] = claude_message("assistant", uuid="m2", timestamp=at(3, 10),
                              message=json.loads(start[1])["message"])
    start[2] = claude_message("user", uuid="m3", timestamp=at(3, 10), message=json.loads(start[2])["message"])
    session(home, workspace, "first", *start, cost_state(1.0))
    session(home, workspace, "second", *start, user("more", at(4, 10), "m4"), cost_state(1.5))  # 1.5 includes the 1.0

    [task] = improve.extract([TASK], store, home)["tasks"]
    claude = task["evidence"]["claude"]
    sources = {s["id"]: s for s in claude["sources"]}
    assert sources["second"]["continues"] == "first" and "continues" not in sources["first"]
    assert claude["tokens"]["cost_usd"] == 1.5
    assert claude["tool_calls"] == {"Bash": 1}  # the copied call is one call


def test_swfactory_errors_are_counted_per_command(tmp_path):
    store = TaskStore(tmp_path / "state")
    home, workspace = tmp_path / "home", tmp_path / "work" / "repo"
    seed(store, TASK, workspace)

    def result(tool_id, text):
        message = {"content": [{"type": "tool_result", "tool_use_id": tool_id, "is_error": True, "content": text}]}
        return claude_message("user", message=message)

    session(home, workspace, "s1",
            tool_use_assistant("a", "Bash", "swfactory task verify CHG-0020-01 --json"),
            result("a", '{"ok": false, "error": {"code": "verification_invalid", "message": "x"}}'),
            tool_use_assistant("b", "Bash", "swfactory task verify CHG-0020-01"),
            result("b", "error (verification_invalid): x"),
            tool_use_assistant("c", "Bash", "swfactory status"),
            result("c", "error (not_a_git_repo): y"),
            tool_use_assistant("d", "Bash", "ls"), result("d", "error (verification_invalid)"),
            cost_state())

    [task] = improve.extract([TASK], store, home)["tasks"]
    assert task["swfactory_errors"] == {"task verify": {"verification_invalid": 2}, "status": {"not_a_git_repo": 1}}


def test_errors_are_unknown_when_no_claude_session_exists(tmp_path):
    store = TaskStore(tmp_path / "state")
    seed(store, TASK, tmp_path / "work" / "repo")
    [task] = improve.extract([TASK], store, tmp_path / "home")["tasks"]
    assert task["swfactory_errors"] is None


def test_verifies_come_from_the_verify_events(tmp_path):
    store = TaskStore(tmp_path / "state")
    seed(store, TASK, tmp_path / "work" / "repo")

    def verify(runs, commit):
        def apply(state):
            state["checks"] = {"commit": commit}
            state["verification_runs"] = runs
            return state

        store.update_task(TASK, apply, "verify")

    old = {"id": "check:unit", "status": "passed", "commit": "c1", "evidence": "e/1.txt"}
    verify([old], "c1")
    new = {"id": "check:unit", "status": "failed", "commit": "c2", "evidence": "e/1.txt", "seconds": 4.2,
           "exit_code": 1, "timed_out": False}
    slow = {"id": "ac:AC1", "status": "failed", "commit": "c2", "evidence": "e/2.txt", "seconds": 600.0,
            "exit_code": None, "timed_out": True}
    verify([new, slow], "c2")
    verify([new, slow], "c2")  # nothing ran again: carried over results are not repeated

    [task] = improve.extract([TASK], store, tmp_path / "home")["tasks"]
    first, second, third = task["verifies"]
    assert first["commit"] == "c1" and first["at"]
    assert first["executions"] == [{"id": "check:unit", "status": "passed", "commit": "c1", "seconds": None,
                                    "exit_code": None, "timed_out": None}]  # an old event: unknown, not zero
    assert second["executions"][0] == {"id": "check:unit", "status": "failed", "commit": "c2", "seconds": 4.2,
                                       "exit_code": 1, "timed_out": False}
    assert second["executions"][1]["timed_out"] is True and second["executions"][1]["seconds"] == 600.0
    assert third["executions"] == [] and third["reused"] == ["check:unit", "ac:AC1"]
    assert second["reused"] == [] and second["status"] is None


def test_compact_extract_keeps_the_summary_without_paths_or_raw_counts(tmp_path):
    store = TaskStore(tmp_path / "state")
    home, workspace = tmp_path / "home", tmp_path / "work" / "repo"
    seed(store, TASK, workspace)
    session(home, workspace, "lead-1", user("build", at(3, 10)), tool_use_assistant("t", "Bash", "pytest"),
            cost_state(1))
    data = improve.extract([TASK], store, home, since=SINCE, until=UNTIL, main=tmp_path / "main")
    short = compact(COMMANDS["improve extract"].compact, data)
    text = json.dumps(short)
    assert str(tmp_path) not in text.replace(str(tmp_path / "main"), "")  # no transcript paths
    for dropped in ("raw_tool_calls", "modelUsage", "sources\": [{\"path", "usage_by_session"):
        assert dropped not in text
    [task] = short["tasks"]
    assert task["evidence"]["claude"]["tool_calls"] == {"Bash": 1}
    assert task["evidence"]["claude"]["sources"][0]["id"] == "lead-1"
    assert task["evidence"]["claude"]["tokens"]["cost_usd"] == 1
    assert short["repo"]["sessions"] == [] and short["coverage_summary"]["requested"] == 1


def test_a_continuation_without_a_valid_cost_state_keeps_the_last_valid_one(tmp_path):
    store = TaskStore(tmp_path / "state")
    home, workspace = tmp_path / "home", tmp_path / "work" / "repo"
    seed(store, TASK, workspace)
    start = [user("build", at(3), f"m{n}") for n in range(1, 4)]  # the leading messages a resume repeats
    session(home, workspace, "aaa", *start, cost_state(1.0))
    session(home, workspace, "bbb", *start, user("more", at(4), "m4"))  # no cost state at all
    session(home, workspace, "ccc", *start, user("more", at(4), "m4"), user("again", at(5), "m5"), cost_state(2.0))

    [task] = improve.extract([TASK], store, home)["tasks"]
    assert task["evidence"]["claude"]["tokens"]["cost_usd"] == 2.0  # the last valid one, not 3.0 and not 0

    (claude_project_dir(home, workspace) / "ccc.jsonl").unlink()
    [task] = improve.extract([TASK], store, home)["tasks"]
    assert task["evidence"]["claude"]["tokens"]["cost_usd"] == 1.0


def test_resumed_sessions_of_the_repo_block_are_not_counted_twice(tmp_path):
    store = TaskStore(tmp_path / "state")
    home, main_checkout = tmp_path / "home", tmp_path / "main"
    start = [claude_message("user", message={"content": "go"}, timestamp=at(3), uuid="m1"),
             claude_message("assistant", uuid="m2", timestamp=at(3), message=json.loads(
                 tool_use_assistant("t1", "Bash", "pytest", {"input_tokens": 10, "output_tokens": 5})
             )["message"] | {"id": "msg-1"}),
             claude_message("user", uuid="m3", timestamp=at(3), message=json.loads(
                 tool_result_user("t1", is_error=True))["message"])]
    session(home, main_checkout, "first", *start, cost_state(1.0))
    session(home, main_checkout, "second", *start, user("more", at(4), "m4"), cost_state(1.5))

    repo = improve.extract([], store, home, since=SINCE, main=main_checkout)["repo"]

    assert sum(item["tool_calls"].get("Bash", 0) for item in repo["sessions"]) == 1
    assert sum(item["failures"] for item in repo["sessions"]) == 1
    assert repo["cost_usd"] == 1.5


def test_a_codex_subagent_follows_its_parents_attribution():
    sources = [{"id": "root", "start": at(3, 10)},
               {"id": "child", "parent": "root", "attribution": "descendant"}]
    record = {"attempts": [{"started_at": at(3, 9), "ended_at": at(3, 20)}]}
    improve._label_sources(sources, "codex", record)
    assert [(s["role"], s["attribution"]) for s in sources] == [("lead", "time_window"), ("subagent", "time_window")]


def test_a_transcript_older_than_since_is_not_read(tmp_path, monkeypatch):
    store = TaskStore(tmp_path / "state")
    home, main_checkout = tmp_path / "home", tmp_path / "main"
    old = session(home, main_checkout, "old", user("hi", at(3)))
    session(home, main_checkout, "new", user("hi", at(3)))
    os.utime(old, (1.0, 1.0))  # last written long before the window
    read = []
    original = sessions.claude_facts

    def spy(path, root=None):
        read.append(path.stem)
        return original(path, root)

    monkeypatch.setattr(sessions, "claude_facts", spy)

    repo = improve.extract([], store, home, since=SINCE, main=main_checkout)["repo"]

    assert read == ["new"] and [item["id"] for item in repo["sessions"]] == ["new"]


def test_continuation_with_zero_or_lower_cost_does_not_drop_predecessor(tmp_path):
    store = TaskStore(tmp_path / "state")
    home, main_checkout = tmp_path / "home", tmp_path / "main"
    work = tmp_path / "work" / TASK
    seed(store, TASK, work)

    # Task evidence: $4.98 -> $0.00 keeps $4.98; $5.00 -> $1.00 keeps $5.00 + gap
    lead_a = (user("start", at(2, 10), uuid="u-a1"), user("m2", at(2, 10), uuid="u-a2"),
              user("m3", at(2, 10), uuid="u-a3"))
    session(home, work, "c1", *lead_a, cost_state(4.98))
    session(home, work, "c2", *lead_a, user("resume", at(2, 11), uuid="u-a4"), cost_state(0.0))
    [task] = improve.extract([TASK], store, home)["tasks"]
    assert task["evidence"]["claude"]["tokens"]["cost_usd"] == pytest.approx(4.98)

    task2 = "CHG-0020-02"
    work2 = tmp_path / "work" / task2
    seed(store, task2, work2)
    lead_b = (user("start", at(2, 10), uuid="u-b1"), user("m2", at(2, 10), uuid="u-b2"),
              user("m3", at(2, 10), uuid="u-b3"))
    session(home, work2, "d1", *lead_b, cost_state(5.00))
    session(home, work2, "d2", *lead_b, user("resume", at(2, 11), uuid="u-b4"), cost_state(1.00))
    [t2] = improve.extract([task2], store, home)["tasks"]
    assert t2["evidence"]["claude"]["tokens"]["cost_usd"] == pytest.approx(5.00)
    assert any("lower cost" in g for g in t2["coverage_gaps"])

    # Repo sessions: $5.71 -> missing cost or outside --until keeps $5.71
    lead_r = (user("start", at(3, 10), uuid="u-r1"), user("m2", at(3, 10), uuid="u-r2"),
              user("m3", at(3, 10), uuid="u-r3"))
    session(home, main_checkout, "r1", *lead_r, cost_state(5.71))
    session(home, main_checkout, "r2", *lead_r, user("resume", at(3, 11), uuid="u-r4"))  # no cost_state
    session(home, main_checkout, "r3", *lead_r, user("outside", at(9, 10), uuid="u-r5"), cost_state(1.23))
    repo = improve.extract([], store, home, since=SINCE, until=UNTIL, main=main_checkout)["repo"]
    assert repo["cost_usd"] == pytest.approx(5.71)


def test_symlinked_claude_root_not_double_counted(tmp_path):
    from swfactory.adapters.agents import claude

    store = TaskStore(tmp_path / "state")
    home, main_checkout = tmp_path / "home", tmp_path / "main"
    work = tmp_path / "work" / TASK
    seed(store, TASK, work)
    session(home, work, "s1", user("hi", at(2, 10)),
            tool_use_assistant("t1", "Bash", "pytest"), tool_result_user("t1"), cost_state(2.5))
    session(home, main_checkout, "m1", user("hi", at(3, 10)),
            tool_use_assistant("t2", "Bash", "git status"), tool_result_user("t2"), cost_state(1.25))

    acct_projects = tmp_path / "acct" / "projects"
    acct_projects.parent.mkdir()
    try:
        acct_projects.symlink_to(home / ".claude" / "projects", target_is_directory=True)
    except OSError:
        pytest.skip("symlinks not supported on this platform")

    folders = [home / ".claude" / "projects", acct_projects]
    gaps: list[str] = []
    roots, _ = claude.Claude().session_files(home, work, [], gaps, folders=folders)
    assert len(roots) == 1

    repo = improve._repo_sessions(main_checkout, home, [], folders, SINCE, UNTIL)
    assert len(repo["sessions"]) == 1 and repo["cost_usd"] == pytest.approx(1.25)


def test_window_echoed_and_all_flag(tmp_path, monkeypatch, repo, capsys):
    set_home(monkeypatch, tmp_path / "home")
    monkeypatch.chdir(repo.root)
    store = TaskStore(repo.root / ".factory" / "state")
    for tid in ("CHG-0020-01", "CHG-0020-02"):
        seed(store, tid, tmp_path / "work" / tid)

    assert main(["improve", "extract", "--since", "2026-12-01T10:00:00+02:00", "--until", "2026-12-07", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)["data"]
    assert data["window"] == {"since": "2026-12-01T08:00:00Z", "until": "2026-12-08T00:00:00Z"}

    assert main(["improve", "extract", "--all", "--since", "2026-12-01", "--json"]) == 2
    capsys.readouterr()
    assert main(["improve", "extract", "--all", "--tasks", "CHG-0020-01", "--json"]) == 2
    capsys.readouterr()

    assert main(["improve", "extract", "--all", "--json"]) == 0
    all_data = json.loads(capsys.readouterr().out)["data"]
    assert [t["task"] for t in all_data["tasks"]] == ["CHG-0020-01", "CHG-0020-02"]
    assert "repo" in all_data


def test_repo_includes_antigravity_main_checkout_runs(tmp_path):
    from swfactory.store import runs

    store = TaskStore(tmp_path / "state")
    home, main_checkout = tmp_path / "home", tmp_path / "main"
    logs = tmp_path / "logs"
    logs.mkdir()
    transcript = logs / "transcript_full.jsonl"
    transcript.write_text("\n".join([
        json.dumps({"type": "USER_INPUT", "created_at": at(3, 10), "content": "design the feature"}),
        json.dumps({"type": "PLANNER_RESPONSE", "created_at": at(3, 11), "model": "gemini-test",
                    "input_tokens": 100, "cache_read_tokens": 50, "output_tokens": 20,
                    "tool_calls": [{"name": "read_file", "args": {"Path": "a.py"}}]}),
    ]) + "\n", encoding="utf-8")
    run = runs.create(store.root, {"kind": "idea", "id": "I-1"}, "designer", "antigravity", "p",
                      str(main_checkout), "design")
    runs.update(store.root, run["id"], lambda r: r.update(transcript_path=str(transcript), session_id="agy-design-1"))

    repo = improve.extract([], store, home, since=SINCE, until=UNTIL, main=main_checkout)["repo"]
    assert len(repo["sessions"]) == 1
    item = repo["sessions"][0]
    assert item["provider"] == "antigravity" and item["id"] == "agy-design-1"
    assert item["first_prompt"] == "design the feature" and item["tool_calls"] == {"read_file": 1}
    assert item["swfactory_errors"] == {}


def test_all_flag_ignores_non_task_json_files(tmp_path):
    store = TaskStore(tmp_path / "state")
    seed(store, "CHG-0020-01", tmp_path / "work" / "CHG-0020-01")
    write(store.root / "board.json", json.dumps({"pid": 1234, "port": 8080}))
    write(store.root / "quick.json", json.dumps([{"id": "Q-1"}]))
    write(store.root / "planning.json", json.dumps({"active": True}))

    data = improve.extract([], store, tmp_path / "home", all_tasks=True)
    assert [t["task"] for t in data["tasks"]] == ["CHG-0020-01"]


def test_resolved_key_handles_symlink_loop(tmp_path):
    from swfactory.core import system

    a, b = tmp_path / "loop_a", tmp_path / "loop_b"
    try:
        a.symlink_to(b)
        b.symlink_to(a)
    except OSError:
        pytest.skip("symlinks not supported on this platform")
    assert system.resolved_key(a) == system.path_key(a)


def test_repo_antigravity_dedupes_shared_transcript(tmp_path):
    from swfactory.store import runs

    store = TaskStore(tmp_path / "state")
    home, main_checkout = tmp_path / "home", tmp_path / "main"
    logs = tmp_path / "logs"
    logs.mkdir()
    transcript = logs / "transcript_full.jsonl"
    transcript.write_text("\n".join([
        json.dumps({"type": "USER_INPUT", "created_at": at(3, 10), "content": "design the feature"}),
        json.dumps({"type": "PLANNER_RESPONSE", "created_at": at(3, 11), "model": "gemini-test",
                    "input_tokens": 100, "output_tokens": 20}),
    ]) + "\n", encoding="utf-8")
    for sid in ("agy-design-1", "agy-design-1-resumed"):
        run = runs.create(store.root, {"kind": "idea", "id": "I-1"}, "designer", "antigravity", "p",
                          str(main_checkout), "design")
        runs.update(store.root, run["id"], lambda r, s=sid: r.update(transcript_path=str(transcript), session_id=s))

    repo = improve.extract([], store, home, since=SINCE, until=UNTIL, main=main_checkout)["repo"]
    assert len(repo["sessions"]) == 1
    assert repo["sessions"][0]["swfactory_errors"] == {}


def test_antigravity_integer_tokens_stay_ints(tmp_path):
    from swfactory.store import runs

    store = TaskStore(tmp_path / "state")
    home, work = tmp_path / "home", tmp_path / "work" / TASK
    seed(store, TASK, work)
    logs = tmp_path / "logs"
    logs.mkdir()
    transcript = logs / "transcript_full.jsonl"
    transcript.write_text(json.dumps({
        "type": "PLANNER_RESPONSE", "created_at": at(3, 11), "model": "gemini-test",
        "input_tokens": 6000, "cache_read_tokens": 1000, "output_tokens": 500,
    }) + "\n", encoding="utf-8")
    run = runs.create(store.root, {"kind": "task", "id": TASK}, "lead", "antigravity", "p", str(work), "build")
    runs.update(store.root, run["id"], lambda r: r.update(transcript_path=str(transcript)))

    [task] = improve.extract([TASK], store, home)["tasks"]
    toks = task["evidence"]["antigravity"]["tokens"]
    assert type(toks["input_tokens"]) is int and toks["input_tokens"] == 6000
    assert type(toks["cache_read_tokens"]) is int and toks["cache_read_tokens"] == 1000
    assert type(toks["output_tokens"]) is int and toks["output_tokens"] == 500


def test_max_chain_costs_only_compares_against_final_winner(tmp_path):
    store = TaskStore(tmp_path / "state")
    home, main_checkout = tmp_path / "home", tmp_path / "main"
    lead = (user("start", at(3, 10), uuid="u-1"), user("m2", at(3, 10), uuid="u-2"),
            user("m3", at(3, 10), uuid="u-3"))
    session(home, main_checkout, "chain-a", *lead, cost_state(5.0))
    session(home, main_checkout, "chain-b", *lead, user("mid", at(3, 11), uuid="u-4"), cost_state(1.0))
    session(home, main_checkout, "chain-c", *lead, user("mid", at(3, 11), uuid="u-4"),
            user("end", at(3, 12), uuid="u-5"), cost_state(6.0))

    repo = improve.extract([], store, home, since=SINCE, until=UNTIL, main=main_checkout)["repo"]
    assert repo["cost_usd"] == pytest.approx(6.0)
    assert not any("lower cost" in g for g in repo["coverage_gaps"])

