# ruff: noqa: F811  (the imported `project` fixture is used by name as a test argument)
import json
import shlex
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from conftest import cli, git, worktree_paths

from swfactory.adapters import github as swgithub
from swfactory.app import task_context
from swfactory.app.design import planning
from swfactory.app.quick import quick
from swfactory.app.quick import records as quick_records
from swfactory.app.task import merges as task_merges
from swfactory.board import collect
from swfactory.cli.dispatch import main
from swfactory.core.output import FactoryError
from swfactory.store.state import TaskStore


def py_cmd(code: str) -> str:
    """A cross-platform command string with no shell syntax."""
    argv = [sys.executable, "-B", "-c", code]
    return subprocess.list2cmdline(argv) if sys.platform == "win32" else shlex.join(argv)


@pytest.fixture
def state(project):
    return project.root / ".factory" / "state"


@pytest.fixture
def configured(project):
    cfg = project.root / ".factory" / "config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    ok_cmd = py_cmd("print('all good')")
    cfg.write_text(
        f'schema_version = 1\n[checks]\ntest = {json.dumps(ok_cmd)}\n',
        encoding="utf-8",
    )
    return project


def quick_file(state):
    return json.loads((state / "quick.json").read_text(encoding="utf-8"))


def test_missing_file_is_empty_defaults(state):
    data = quick_records.read(state)
    assert data == {"schema_version": 1, "next_id": 1, "entries": []}
    assert not (state / "quick.json").exists()


def test_start_list_and_drop(project, state, capsys):
    code, out = cli(capsys, "quick", "start", "  Fix   broken\n  link  ")
    assert code == 0, out
    entry = out["data"]
    assert entry["id"] == "Q-1"
    assert entry["what"] == "Fix broken link"
    assert entry["branch"] == "quick/fix-broken-link"
    assert Path(entry["path"]).is_dir()
    assert entry["state"] == "open"
    assert entry["started_at"].endswith("Z")
    assert entry["review"] == "none"
    assert git("branch", "--show-current", cwd=project.root) == "main"

    cli(capsys, "quick", "start", "Second change")
    assert main(["quick", "list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert [e["id"] for e in listed["data"]["quick"]] == ["Q-2", "Q-1"]
    assert "proof" not in listed["data"]["quick"][0]

    _, full = cli(capsys, "quick", "list", "--full")
    assert "proof" in full["data"]["quick"][0]
    assert "checks" in full["data"]["quick"][0]

    code, out = cli(capsys, "quick", "drop", "1")
    assert code == 0 and out["data"] == {"dropped": "Q-1"}
    assert not Path(entry["path"]).exists()
    assert [e["state"] for e in quick_records.read(state)["entries"]] == ["dropped", "open"]

    store = state / "quick.json"
    store.write_text(store.read_text(encoding="utf-8").replace('"open"', '"merged"'), encoding="utf-8")
    code, out = cli(capsys, "quick", "drop", "2")
    assert code != 0 and out["error"]["code"] == "quick_merged"


@pytest.mark.parametrize("text", ["", "   \n ", "x" * 201])
def test_start_text_is_validated(project, text):
    with pytest.raises(FactoryError) as caught:
        ctx = task_context.Context(project.root, TaskStore(project.root / ".factory" / "state"))
        quick.start(text, ctx)
    assert caught.value.code == "usage_error" and caught.value.exit_code == 2


def test_proof_fails_then_passes(project, state, capsys):
    project.commit("app2.py", "VAL = 0\n", "initial buggy app2", cwd=project.root)
    git("push", "-q", "origin", "main", cwd=project.root)
    _, out2 = cli(capsys, "quick", "start", "Fix bug 2")
    qid2 = out2["data"]["id"]
    ws = Path(out2["data"]["path"])
    (ws / "test_bug2.py").write_text("import app2; assert app2.VAL == 1, 'wrong val'\n", encoding="utf-8")
    cmd2 = py_cmd("import app2; assert app2.VAL == 1, 'wrong val'")
    code, out = cli(capsys, "quick", "proof", qid2, "--fails", cmd2)
    assert code == 0, out
    assert "wrong val" in out["data"]["output"]
    assert out["data"]["proof"]["before"]["status"] == "failed"

    (ws / "app2.py").write_text("VAL = 1\n", encoding="utf-8")
    code, out = cli(capsys, "quick", "proof", qid2, "--passes")
    assert code == 0, out
    assert out["warnings"] == []
    assert out["data"]["proof"]["after"]["status"] == "passed"


def test_proof_that_does_not_fail(project, capsys):
    _, out = cli(capsys, "quick", "start", "Not failing")
    qid = out["data"]["id"]
    code, out = cli(capsys, "quick", "proof", qid, "--fails", py_cmd("print('ok')"))
    assert code != 0
    assert out["error"]["code"] == "proof_not_failing"
    entry = quick_records.read(project.root / ".factory" / "state")["entries"][0]
    assert entry["proof"] is None


def test_proof_that_cannot_run_or_times_out(project, capsys, monkeypatch):
    _, out = cli(capsys, "quick", "start", "Cannot run")
    qid = out["data"]["id"]
    code, out = cli(capsys, "quick", "proof", qid, "--fails", "echo hi && echo bye")
    assert code != 0
    assert out["error"]["code"] == "proof_not_run"

    # Timed out
    monkeypatch.setattr(quick, "PROOF_TIMEOUT_MINUTES", 0.01)
    code, out = cli(capsys, "quick", "proof", qid, "--fails", py_cmd("import time; time.sleep(5)"))
    assert code != 0
    assert out["error"]["code"] == "proof_timed_out"


def test_proof_whose_test_changed(project, capsys):
    _, out = cli(capsys, "quick", "start", "Test changed")
    qid = out["data"]["id"]
    test_file = Path(out["data"]["path"]) / "test_changed.py"
    test_file.write_text("assert False, 'fail'\n", encoding="utf-8")

    cmd = py_cmd("exec(open('test_changed.py', encoding='utf-8').read())")
    code, out = cli(capsys, "quick", "proof", qid, "--fails", cmd)
    assert code == 0, out

    test_file.write_text("assert True\n", encoding="utf-8")
    code, out = cli(capsys, "quick", "proof", qid, "--passes")
    assert code == 0, out
    assert any("test_changed.py" in w for w in out["warnings"])


def test_check_and_suggest_review(configured, state, capsys):
    cfg = configured.root / ".factory" / "config.toml"
    cfg.write_text(
        cfg.read_text(encoding="utf-8")
        + '\n[approvals.categories.auth]\ndescription = "Auth"\npaths = ["auth/**"]\n',
        encoding="utf-8",
    )
    _, out = cli(capsys, "quick", "start", "Small change")
    qid = out["data"]["id"]
    ws = Path(out["data"]["path"])
    configured.commit("readme.txt", "hello\n", "small change", cwd=ws)

    code, out = cli(capsys, "quick", "check", qid)
    assert code == 0, out
    assert out["data"]["passed"] and quick_records.read(state)["entries"][-1]["checks"]["status"] == "passed"
    assert out["data"]["suggest_review"] == []
    assert main(["quick", "check", qid, "--json"]) == 0  # compact, as the skill runs it
    shown = json.loads(capsys.readouterr().out)["data"]
    assert shown["passed"] and all(set(c) == {"status", "seconds"} for c in shown["checks"].values())

    # Touch sensitive category
    configured.commit("auth/login.py", "def login(): pass\n", "touch auth", cwd=ws)
    code, out = cli(capsys, "quick", "check", qid)
    assert code == 0, out
    assert any("auth" in r for r in out["data"]["suggest_review"])

    # Large change (> 8 files)
    for i in range(9):
        (ws / f"f{i}.txt").write_text("line\n", encoding="utf-8")
    git("add", ".", cwd=ws)
    git("commit", "-q", "-m", "many files", cwd=ws)
    code, out = cli(capsys, "quick", "check", qid)
    assert code == 0, out
    assert any("design" in r.lower() for r in out["data"]["suggest_review"])


def test_finish_states_and_warnings(configured, capsys):
    _, out = cli(capsys, "quick", "start", "Publishable")
    qid = out["data"]["id"]
    ws1 = Path(out["data"]["path"])
    branch1 = out["data"]["branch"]
    (ws1 / "t.py").write_text("assert False\n", encoding="utf-8")
    cli(capsys, "quick", "proof", qid, "--fails", py_cmd("exec(open('t.py', encoding='utf-8').read())"))
    configured.commit("t.py", "assert False\n", "test", cwd=ws1)
    configured.commit("a.txt", "1\n", "work", cwd=ws1)

    # Finish without check on this commit and without proof --passes -> warns, does not refuse
    git("push", "-q", "-u", "origin", branch1, cwd=ws1)
    code, out = cli(capsys, "quick", "finish", qid, "--why", "Needed for tests.", "--review", "passed", "--pr", "42")
    assert code == 0, out
    assert len(out["warnings"]) == 2
    assert out["data"]["state"] == "published"
    assert out["data"]["review"] == "passed"
    assert out["data"]["pull_request"]["number"] == 42
    assert not ws1.exists()

    # Finish once already on origin/main -> merged
    _, out2 = cli(capsys, "quick", "start", "Merged typo")
    qid2 = out2["data"]["id"]
    ws2 = Path(out2["data"]["path"])
    branch2 = out2["data"]["branch"]
    code, out = cli(capsys, "quick", "finish", qid2, "--why", "Tiny typo.")
    assert code != 0 and out["error"]["code"] == "nothing_committed"
    (ws2 / "typo.txt").write_text("fixed\n", encoding="utf-8")
    cli(capsys, "quick", "check", qid2)  # before the commit, as the skill does
    git("add", "typo.txt", cwd=ws2)
    git("commit", "-q", "-m", "typo", cwd=ws2)
    git("merge", "-q", "--no-edit", branch2, cwd=configured.root)
    git("push", "-q", "origin", "main", cwd=configured.root)
    code, out = cli(capsys, "quick", "finish", qid2, "--why", "Tiny typo.")
    assert code == 0, out
    assert out["warnings"] == []
    assert out["data"]["state"] == "merged"
    assert not ws2.exists()


def test_record_merges_closed_pr_and_no_gh(project, state, capsys, monkeypatch):
    _, out1 = cli(capsys, "quick", "start", "Closed PR")
    ws1 = Path(out1["data"]["path"])
    project.commit("c.txt", "1\n", "commit", cwd=ws1)
    git("push", "-q", "-u", "origin", out1["data"]["branch"], cwd=ws1)
    cli(capsys, "quick", "finish", out1["data"]["id"], "--why", "Test.", "--pr", "10")

    _, out2 = cli(capsys, "quick", "start", "Merged PR")
    ws2 = Path(out2["data"]["path"])
    project.commit("d.txt", "1\n", "commit 2", cwd=ws2)
    git("push", "-q", "-u", "origin", out2["data"]["branch"], cwd=ws2)
    cli(capsys, "quick", "finish", out2["data"]["id"], "--why", "Test 2.", "--pr", "11")

    # Already dropped entry should never query gh
    _, out3 = cli(capsys, "quick", "start", "Dropped")
    cli(capsys, "quick", "drop", out3["data"]["id"])

    asked = []

    def fake_pr_state(number, cwd):
        asked.append(number)
        if number == 10:
            return {"state": "CLOSED", "mergedAt": None}
        if number == 11:
            return {"state": "MERGED", "mergedAt": "2026-12-16T12:00:00Z"}
        raise AssertionError(f"unexpected PR {number}")

    monkeypatch.setattr(swgithub, "pr_state", fake_pr_state)
    ctx = task_context.Context(project.root, TaskStore(state))
    warnings = task_merges.record_merges(ctx)
    assert warnings == []
    assert sorted(asked) == [10, 11]

    entries = {e["id"]: e for e in quick_records.read(state)["entries"]}
    assert entries[out1["data"]["id"]]["state"] == "dropped"
    assert entries[out2["data"]["id"]]["state"] == "merged"
    assert entries[out3["data"]["id"]]["state"] == "dropped"

    # Subsequent call should not ask gh again for merged or dropped entries
    asked.clear()
    task_merges.record_merges(ctx)
    assert asked == []

    # No gh available: never fails the caller
    _, out4 = cli(capsys, "quick", "start", "No gh")
    ws4 = Path(out4["data"]["path"])
    project.commit("e.txt", "1\n", "commit 3", cwd=ws4)
    git("push", "-q", "-u", "origin", out4["data"]["branch"], cwd=ws4)
    cli(capsys, "quick", "finish", out4["data"]["id"], "--why", "Test 4.", "--pr", "12")

    def missing_gh(number, cwd):
        raise FactoryError("gh_unavailable", "gh is not installed", 1)

    monkeypatch.setattr(swgithub, "pr_state", missing_gh)
    warnings = task_merges.record_merges(ctx)
    assert isinstance(warnings, list)
    assert quick_records.read(state)["entries"][-1]["state"] == "published"


def test_concurrent_commands_at_once(project, state):
    ctx = task_context.Context(project.root, TaskStore(state))
    errors = []

    def worker(i: int) -> None:
        try:
            quick.start(f"Concurrent {i}", ctx)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    entries = quick_records.read(state)["entries"]
    assert len(entries) == 10
    assert len({e["id"] for e in entries}) == 10


@pytest.mark.allow_unknown_record_keys
def test_corrupted_file_and_unknown_keys_and_secrets(project, state, capsys):
    state.mkdir(parents=True, exist_ok=True)
    (state / "quick.json").write_text("{nope", encoding="utf-8")
    code, out = cli(capsys, "quick", "list")
    assert code == 1 and out["error"]["code"] == "quick_corrupted"

    (state / "quick.json").write_text(json.dumps({"schema_version": 1, "future": {"a": 1}}), encoding="utf-8")
    secret = "ghp_" + "z" * 36
    ctx = task_context.Context(project.root, TaskStore(state))
    quick.start(f"use token {secret} here", ctx)
    raw = (state / "quick.json").read_text(encoding="utf-8")
    assert secret not in raw
    assert quick_file(state)["future"] == {"a": 1}


def test_finish_warns_when_the_code_changed_after_the_checks(configured, capsys):
    _, out = cli(capsys, "quick", "start", "Late edit")
    ws = Path(out["data"]["path"])
    (ws / "a.txt").write_text("checked\n", encoding="utf-8")
    cli(capsys, "quick", "check", "1")
    configured.commit("a.txt", "edited later\n", "work", cwd=ws)
    git("push", "-q", "-u", "origin", out["data"]["branch"], cwd=ws)
    _, out = cli(capsys, "quick", "finish", "1", "--why", "Because.")
    assert any("checks did not pass" in w for w in out["warnings"])


def test_review_is_suggested_for_uncommitted_work_in_the_worktree(configured, capsys):
    cfg = configured.root / ".factory" / "config.toml"
    cfg.write_text(cfg.read_text(encoding="utf-8") + '\n[approvals.categories.money]\ndescription = "Money"\n'
                   'paths = ["**"]\ncontent_patterns = ["charge"]\n', encoding="utf-8")
    _, out = cli(capsys, "quick", "start", "Sensitive edit")
    ws = Path(out["data"]["path"])
    (ws / "pay.py").write_text("x = 1\n", encoding="utf-8")
    assert cli(capsys, "quick", "check", "1")[1]["data"]["suggest_review"] == []
    (ws / "pay.py").write_text("charge(card)\n", encoding="utf-8")
    assert "money" in cli(capsys, "quick", "check", "1")[1]["data"]["suggest_review"][0]
    (ws / "pay.py").write_text("x = 1\n" * 301, encoding="utf-8")
    assert "design" in cli(capsys, "quick", "check", "1")[1]["data"]["suggest_review"][0]


def test_the_base_merged_into_the_branch_is_not_part_of_the_change(configured, capsys):
    _, out = cli(capsys, "quick", "start", "Behind")
    ws = Path(out["data"]["path"])
    branch = out["data"]["branch"]
    configured.commit("mine.txt", "1\n", "mine", cwd=ws)
    for i in range(9):
        configured.commit(f"theirs{i}.txt", "1\n", "theirs", cwd=configured.root)
    git("merge", "-q", "--no-edit", "main", cwd=ws)
    git("push", "-q", "-u", "origin", branch, cwd=ws)
    assert cli(capsys, "quick", "check", "1")[1]["data"]["suggest_review"] == []
    assert cli(capsys, "quick", "finish", "1", "--why", "Because.")[1]["warnings"] == []


def test_start_with_idea_retires_it_and_drop_returns_its_text(project, state, fake_orca, capsys):
    cli(capsys, "idea", "add", "Small fix on the board")
    cli(capsys, "idea", "add", "Keep this one")
    assert cli(capsys, "idea", "design", "1", "--agent", "codex")[0] == 0

    code, out = cli(capsys, "quick", "start", "Small board fix", "--idea", "I-1")
    assert code == 0, out
    assert out["data"]["idea"] == {"id": "I-1", "text": "Small fix on the board"}
    assert [i["id"] for i in planning.read(state)["ideas"]] == ["I-2"]
    assert quick_file(state)["entries"][0]["idea"] == {"id": "I-1", "text": "Small fix on the board"}

    code, dropped = cli(capsys, "quick", "drop", "1")
    assert code == 0, dropped
    assert dropped["data"] == {"dropped": "Q-1", "idea": {"id": "I-1", "text": "Small fix on the board"}}
    assert [i["id"] for i in planning.read(state)["ideas"]] == ["I-2"]
    assert quick_file(state)["entries"][0]["idea"] == {"id": "I-1", "text": "Small fix on the board"}


def test_start_with_unknown_idea_fails_before_writing(project, state, capsys):
    cli(capsys, "idea", "add", "Existing idea")
    before_planning = (state / "planning.json").read_text(encoding="utf-8")

    code, out = cli(capsys, "quick", "start", "Fix something", "--idea", "I-99")
    assert code == 3 and out["error"]["code"] == "idea_not_found"
    assert not (state / "quick.json").exists()
    assert (state / "planning.json").read_text(encoding="utf-8") == before_planning


def test_start_without_idea_has_no_idea_key(project, state, capsys):
    code, out = cli(capsys, "quick", "start", "Plain fix")
    assert code == 0, out
    assert "idea" not in out["data"]
    assert "idea" not in quick_file(state)["entries"][0]
    code, dropped = cli(capsys, "quick", "drop", "1")
    assert code == 0 and dropped["data"] == {"dropped": "Q-1"}


def test_quick_records_monkeypatch_reaches_callers(project, state, monkeypatch):
    ctx = task_context.Context(project.root, TaskStore(state))
    seen: list[str] = []
    monkeypatch.setattr(quick_records, "record_merges", lambda c: seen.append("record_merges") or ["sentinel"])
    warnings = task_merges.record_merges(ctx)
    assert seen == ["record_merges"]
    assert "sentinel" in warnings

    fake_doc = {
        "schema_version": 1,
        "next_id": 2,
        "entries": [{"id": "Q-9", "what": "Patched", "state": "published"}],
    }
    monkeypatch.setattr(quick_records, "read", lambda d: fake_doc)
    listed, _ = quick.list_entries(state)
    assert [e["id"] for e in listed["quick"]] == ["Q-9"]
    assert [e["id"] for e in collect._quick_items(state)] == ["Q-9"]


def test_finish_refuses_unpushed_commits_in_worktree(configured, state, capsys):
    _, out = cli(capsys, "quick", "start", "Unpushed on branch")
    qid = out["data"]["id"]
    ws = Path(out["data"]["path"])
    configured.commit("local_branch.txt", "1\n", "unpushed branch", cwd=ws)
    code, err = cli(capsys, "quick", "finish", qid, "--why", "Local branch.")
    assert code == 3 and err["error"]["code"] == "not_pushed"
    assert quick_records.read(state)["entries"][0]["state"] == "open"
    assert ws.is_dir()


def test_record_merges_ignores_local_only_merge_when_origin_exists(project, state, capsys):
    _, out = cli(capsys, "quick", "start", "Merged locally only")
    ws = Path(out["data"]["path"])
    branch = out["data"]["branch"]
    project.commit("m.txt", "1\n", "work", cwd=ws)
    git("push", "-q", "-u", "origin", branch, cwd=ws)
    code, finished = cli(capsys, "quick", "finish", out["data"]["id"], "--why", "Ready.")
    assert code == 0, finished
    assert finished["data"]["state"] == "published"

    git("merge", "-q", "--no-ff", "-m", "local merge", f"origin/{branch}", cwd=project.root)
    ctx = task_context.Context(project.root, TaskStore(state))
    task_merges.record_merges(ctx)
    assert quick_records.read(state)["entries"][-1]["state"] == "published"

    git("push", "-q", "origin", "main", cwd=project.root)
    task_merges.record_merges(ctx)
    assert quick_records.read(state)["entries"][-1]["state"] == "merged"


def test_start_creates_worktree_from_base_without_touching_main_checkout(configured, capsys):
    cfg = configured.root / ".factory" / "config.toml"
    cfg.write_text(cfg.read_text(encoding="utf-8") + '\n[workspace]\ncopy = [".env"]\n', encoding="utf-8")
    (configured.root / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (configured.root / "dirty.txt").write_text("uncommitted in main\n", encoding="utf-8")

    code, out = cli(capsys, "quick", "start", "Fix login bug")
    assert code == 0, out
    entry = out["data"]
    ws = Path(entry["path"])
    assert ws == configured.root.parent.resolve() / f"{configured.root.name}-worktrees" / "q-1-fix-login-bug"
    assert entry["branch"] == "quick/fix-login-bug"
    assert ws in worktree_paths(configured.root)
    assert git("branch", "--show-current", cwd=ws) == "quick/fix-login-bug"
    assert git("branch", "--show-current", cwd=configured.root) == "main"
    assert (ws / ".env").read_text(encoding="utf-8") == "SECRET=1\n"
    assert not (ws / "dirty.txt").exists()


def test_start_disambiguates_duplicate_quick_branch_names(project, capsys):
    code1, out1 = cli(capsys, "quick", "start", "Fix typo")
    code2, out2 = cli(capsys, "quick", "start", "Fix typo")
    assert code1 == 0 and code2 == 0
    assert out1["data"]["branch"] == "quick/fix-typo"
    assert out2["data"]["branch"] == "quick/q-2-fix-typo"
    assert Path(out1["data"]["path"]) != Path(out2["data"]["path"])


def test_finish_and_drop_remove_worktree_and_refuse_uncommitted_changes(configured, state, capsys, monkeypatch):
    # Finish path: dirty worktree is refused, clean pushed worktree is removed
    _, out1 = cli(capsys, "quick", "start", "Finishable change")
    qid1 = out1["data"]["id"]
    ws1 = Path(out1["data"]["path"])
    branch1 = out1["data"]["branch"]
    configured.commit("a.txt", "1\n", "work", cwd=ws1)
    git("push", "-q", "-u", "origin", branch1, cwd=ws1)
    (ws1 / "leftover.txt").write_text("untracked\n", encoding="utf-8")

    code, err = cli(capsys, "quick", "finish", qid1, "--why", "Done.")
    assert code == 3 and err["error"]["code"] == "workspace_not_clean"
    assert ws1.is_dir()
    assert quick_records.read(state)["entries"][0]["state"] == "open"

    (ws1 / "leftover.txt").unlink()
    monkeypatch.chdir(ws1)  # even when invoked from inside the worktree
    code, fin = cli(capsys, "quick", "finish", qid1, "--why", "Done.")
    assert code == 0, fin
    assert fin["data"]["state"] == "published"
    assert not ws1.exists() and ws1 not in worktree_paths(configured.root)
    assert git("branch", "--list", branch1, cwd=configured.root) == ""
    assert git("branch", "--show-current", cwd=configured.root) == "main"

    # Drop path: dirty worktree is refused, clean worktree is removed
    monkeypatch.chdir(configured.root)
    _, out2 = cli(capsys, "quick", "start", "Droppable change")
    qid2 = out2["data"]["id"]
    ws2 = Path(out2["data"]["path"])
    branch2 = out2["data"]["branch"]
    (ws2 / "wip.txt").write_text("dirty\n", encoding="utf-8")

    code, err2 = cli(capsys, "quick", "drop", qid2)
    assert code == 3 and err2["error"]["code"] == "workspace_not_clean"
    assert ws2.is_dir()
    assert quick_records.read(state)["entries"][1]["state"] == "open"

    (ws2 / "wip.txt").unlink()
    code, dropped = cli(capsys, "quick", "drop", qid2)
    assert code == 0, dropped
    assert dropped["data"] == {"dropped": qid2}
    assert not ws2.exists() and ws2 not in worktree_paths(configured.root)
    assert git("branch", "--list", branch2, cwd=configured.root) == ""
    assert quick_records.read(state)["entries"][1]["state"] == "dropped"


def test_a_finished_quick_change_keeps_its_branch_name_taken(project, capsys):
    _, out = cli(capsys, "quick", "start", "Fix typo")
    ws = Path(out["data"]["path"])
    project.commit("t.txt", "1\n", "work", cwd=ws)
    git("push", "-q", "-u", "origin", out["data"]["branch"], cwd=ws)
    assert cli(capsys, "quick", "finish", "1", "--why", "Done.")[0] == 0
    assert cli(capsys, "quick", "start", "Fix typo")[1]["data"]["branch"] == "quick/q-2-fix-typo"


def test_an_unknown_idea_leaves_no_worktree_or_branch(project, state, capsys):
    before = worktree_paths(project.root)
    code, out = cli(capsys, "quick", "start", "Fix typo", "--idea", "I-9")
    assert code != 0, out
    assert worktree_paths(project.root) == before
    assert git("branch", "--list", "quick/*", cwd=project.root) == ""
    assert quick_records.read(state)["entries"] == []


def _set_setup(repo, code):
    cfg = repo.root / ".factory" / "config.toml"
    command = f'"{Path(sys.executable).as_posix()}" -c "{code}"'
    hook = f"\n[workspace]\nsetup = {json.dumps(command)}\n"
    cfg.write_text(cfg.read_text(encoding="utf-8") + hook, encoding="utf-8")


def test_start_runs_the_setup_hook_in_the_worktree(configured, capsys):
    _set_setup(configured, "import os; open('ready.txt','w').write(os.environ['SWFACTORY_BRANCH'])")
    code, out = cli(capsys, "quick", "start", "Fix typo")
    assert code == 0, out
    assert (Path(out["data"]["path"]) / "ready.txt").read_text() == "quick/fix-typo"


def test_a_failed_setup_fails_start_and_leaves_nothing(configured, state, capsys):
    assert cli(capsys, "idea", "add", "Small fix")[0] == 0
    _set_setup(configured, "raise SystemExit(3)")
    before = worktree_paths(configured.root)
    code, out = cli(capsys, "quick", "start", "Fix typo", "--idea", "I-1")
    assert code == 3 and out["error"]["code"] == "setup_failed", out
    assert worktree_paths(configured.root) == before
    assert git("branch", "--list", "quick/*", cwd=configured.root) == ""
    assert quick_records.read(state)["entries"] == []
    assert [i["id"] for i in planning.read(state)["ideas"]] == ["I-1"]


@pytest.mark.parametrize("command", ["finish", "drop"])
def test_finish_and_drop_run_the_archive_hook_and_a_failure_only_warns(configured, capsys, command):
    code = "import os; open(os.path.join(os.environ['SWFACTORY_ROOT_PATH'],'..','gone'),'w'); raise SystemExit(3)"
    cfg = configured.root / ".factory" / "config.toml"
    command_line = f'"{Path(sys.executable).as_posix()}" -c "{code}"'
    hook = f"\n[workspace]\narchive = {json.dumps(command_line)}\n"
    cfg.write_text(cfg.read_text(encoding="utf-8") + hook, encoding="utf-8")
    _, out = cli(capsys, "quick", "start", "Fix typo")
    ws = Path(out["data"]["path"])
    args = ["quick", command, "1"]
    if command == "finish":
        configured.commit("t.txt", "1\n", "work", cwd=ws)
        git("push", "-q", "-u", "origin", out["data"]["branch"], cwd=ws)
        args += ["--why", "Done."]

    exit_code, done = cli(capsys, *args)
    assert exit_code == 0, done
    assert (configured.root.parent / "gone").exists()
    assert any("archive hook" in w for w in done["warnings"])
    assert not ws.exists()
