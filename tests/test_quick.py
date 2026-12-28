# ruff: noqa: F811  (the imported `project` fixture is used by name as a test argument)
import json
import shlex
import subprocess
import sys
import threading

import pytest
from conftest import cli, git

from swfactory.adapters import git as swgit
from swfactory.app import planning, quick, quick_records, task_context, task_merges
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
    git("switch", "-q", "-c", "quick/fix-typo", cwd=project.root)
    code, out = cli(capsys, "quick", "start", "  Fix   broken\n  link  ")
    assert code == 0, out
    entry = out["data"]
    assert entry["id"] == "Q-1"
    assert entry["what"] == "Fix broken link"
    assert entry["branch"] == "quick/fix-typo"
    assert entry["state"] == "open"
    assert entry["started_at"].endswith("Z")
    assert entry["review"] == "none"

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
    assert [e["state"] for e in quick_records.read(state)["entries"]] == ["dropped", "open"]

    store = state / "quick.json"
    store.write_text(store.read_text(encoding="utf-8").replace('"open"', '"merged"'), encoding="utf-8")
    code, out = cli(capsys, "quick", "drop", "2")
    assert code != 0 and out["error"]["code"] == "quick_merged"


@pytest.mark.parametrize("text", ["", "   \n ", "x" * 201])
def test_start_text_is_validated(project, text):
    with pytest.raises(FactoryError) as caught:
        ctx = task_context.Context(project.root, TaskStore(project.root / ".factory" / "state"))
        quick.start(text, project.root, ctx)
    assert caught.value.code == "usage_error" and caught.value.exit_code == 2


def test_proof_fails_then_passes(project, state, capsys):
    project.commit("app2.py", "VAL = 0\n", "initial buggy app2", cwd=project.root)
    git("switch", "-q", "-c", "quick/bugfix-2", cwd=project.root)
    (project.root / "test_bug2.py").write_text("import app2; assert app2.VAL == 1, 'wrong val'\n", encoding="utf-8")
    _, out2 = cli(capsys, "quick", "start", "Fix bug 2")
    qid2 = out2["data"]["id"]
    cmd2 = py_cmd("import app2; assert app2.VAL == 1, 'wrong val'")
    code, out = cli(capsys, "quick", "proof", qid2, "--fails", cmd2)
    assert code == 0, out
    assert "wrong val" in out["data"]["output"]
    assert out["data"]["proof"]["before"]["status"] == "failed"

    (project.root / "app2.py").write_text("VAL = 1\n", encoding="utf-8")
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
    git("switch", "-q", "-c", "quick/test-changed", cwd=project.root)
    test_file = project.root / "test_changed.py"
    test_file.write_text("assert False, 'fail'\n", encoding="utf-8")
    _, out = cli(capsys, "quick", "start", "Test changed")
    qid = out["data"]["id"]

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
    git("switch", "-q", "-c", "quick/small", cwd=configured.root)
    configured.commit("readme.txt", "hello\n", "small change", cwd=configured.root)
    _, out = cli(capsys, "quick", "start", "Small change")
    qid = out["data"]["id"]

    code, out = cli(capsys, "quick", "check", qid)
    assert code == 0, out
    assert out["data"]["passed"] and quick_records.read(state)["entries"][-1]["checks"]["status"] == "passed"
    assert out["data"]["suggest_review"] == []
    assert main(["quick", "check", qid, "--json"]) == 0  # compact, as the skill runs it
    shown = json.loads(capsys.readouterr().out)["data"]
    assert shown["passed"] and all(set(c) == {"status", "seconds"} for c in shown["checks"].values())

    # Touch sensitive category
    configured.commit("auth/login.py", "def login(): pass\n", "touch auth", cwd=configured.root)
    code, out = cli(capsys, "quick", "check", qid)
    assert code == 0, out
    assert any("auth" in r for r in out["data"]["suggest_review"])

    # Large change (> 8 files)
    for i in range(9):
        (configured.root / f"f{i}.txt").write_text("line\n", encoding="utf-8")
    git("add", ".", cwd=configured.root)
    git("commit", "-q", "-m", "many files", cwd=configured.root)
    code, out = cli(capsys, "quick", "check", qid)
    assert code == 0, out
    assert any("design" in r.lower() for r in out["data"]["suggest_review"])


def test_finish_states_and_warnings(configured, capsys):
    git("switch", "-q", "-c", "quick/pub", cwd=configured.root)
    _, out = cli(capsys, "quick", "start", "Publishable")
    qid = out["data"]["id"]
    (configured.root / "t.py").write_text("assert False\n", encoding="utf-8")
    cli(capsys, "quick", "proof", qid, "--fails", py_cmd("exec(open('t.py', encoding='utf-8').read())"))
    configured.commit("a.txt", "1\n", "work", cwd=configured.root)

    # Finish without check on this commit and without proof --passes -> warns, does not refuse
    git("push", "-q", "-u", "origin", "quick/pub", cwd=configured.root)
    code, out = cli(capsys, "quick", "finish", qid, "--why", "Needed for tests.", "--review", "passed", "--pr", "42")
    assert code == 0, out
    assert len(out["warnings"]) == 2
    assert out["data"]["state"] == "published"
    assert out["data"]["review"] == "passed"
    assert out["data"]["pull_request"]["number"] == 42

    # Finish on main -> merged (after pushing)
    git("switch", "-q", "main", cwd=configured.root)
    _, out2 = cli(capsys, "quick", "start", "Direct on main")
    qid2 = out2["data"]["id"]
    code, out = cli(capsys, "quick", "finish", qid2, "--why", "Tiny typo.")
    assert code != 0 and out["error"]["code"] == "nothing_committed"
    (configured.root / "typo.txt").write_text("fixed\n", encoding="utf-8")
    cli(capsys, "quick", "check", qid2)  # before the commit, as the skill does
    git("add", "typo.txt", cwd=configured.root)
    git("commit", "-q", "-m", "typo", cwd=configured.root)
    git("push", "-q", "origin", "main", cwd=configured.root)
    code, out = cli(capsys, "quick", "finish", qid2, "--why", "Tiny typo.")
    assert code == 0, out
    assert out["warnings"] == []
    assert out["data"]["state"] == "merged"


def test_record_merges_closed_pr_and_no_gh(project, state, capsys, monkeypatch):
    git("switch", "-q", "-c", "quick/pr-closed", cwd=project.root)
    _, out1 = cli(capsys, "quick", "start", "Closed PR")
    project.commit("c.txt", "1\n", "commit", cwd=project.root)
    git("push", "-q", "-u", "origin", "quick/pr-closed", cwd=project.root)
    cli(capsys, "quick", "finish", out1["data"]["id"], "--why", "Test.", "--pr", "10")

    git("switch", "-q", "-c", "quick/pr-merged", cwd=project.root)
    _, out2 = cli(capsys, "quick", "start", "Merged PR")
    project.commit("d.txt", "1\n", "commit 2", cwd=project.root)
    git("push", "-q", "-u", "origin", "quick/pr-merged", cwd=project.root)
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

    monkeypatch.setattr(swgit, "pr_state", fake_pr_state)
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
    git("switch", "-q", "-c", "quick/no-gh", cwd=project.root)
    _, out4 = cli(capsys, "quick", "start", "No gh")
    project.commit("e.txt", "1\n", "commit 3", cwd=project.root)
    git("push", "-q", "-u", "origin", "quick/no-gh", cwd=project.root)
    cli(capsys, "quick", "finish", out4["data"]["id"], "--why", "Test 4.", "--pr", "12")

    def missing_gh(number, cwd):
        raise FactoryError("gh_unavailable", "gh is not installed", 1)

    monkeypatch.setattr(swgit, "pr_state", missing_gh)
    warnings = task_merges.record_merges(ctx)
    assert isinstance(warnings, list)
    assert quick_records.read(state)["entries"][-1]["state"] == "published"


def test_concurrent_commands_at_once(project, state):
    ctx = task_context.Context(project.root, TaskStore(state))
    errors = []

    def worker(i: int) -> None:
        try:
            quick.start(f"Concurrent {i}", project.root, ctx)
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
    quick.start(f"use token {secret} here", project.root, ctx)
    raw = (state / "quick.json").read_text(encoding="utf-8")
    assert secret not in raw
    assert quick_file(state)["future"] == {"a": 1}


def test_finish_warns_when_the_code_changed_after_the_checks(configured, capsys):
    git("switch", "-q", "-c", "quick/late", cwd=configured.root)
    _, out = cli(capsys, "quick", "start", "Late edit")
    (configured.root / "a.txt").write_text("checked\n", encoding="utf-8")
    cli(capsys, "quick", "check", "1")
    configured.commit("a.txt", "edited later\n", "work", cwd=configured.root)
    git("push", "-q", "-u", "origin", "quick/late", cwd=configured.root)
    _, out = cli(capsys, "quick", "finish", "1", "--why", "Because.")
    assert any("checks did not pass" in w for w in out["warnings"])


def test_review_is_suggested_for_uncommitted_work_on_the_base_branch(configured, capsys):
    cfg = configured.root / ".factory" / "config.toml"
    cfg.write_text(cfg.read_text(encoding="utf-8") + '\n[approvals.categories.money]\ndescription = "Money"\n'
                   'paths = ["**"]\ncontent_patterns = ["charge"]\n', encoding="utf-8")
    cli(capsys, "quick", "start", "On main")
    (configured.root / "pay.py").write_text("x = 1\n", encoding="utf-8")
    assert cli(capsys, "quick", "check", "1")[1]["data"]["suggest_review"] == []
    (configured.root / "pay.py").write_text("charge(card)\n", encoding="utf-8")
    assert "money" in cli(capsys, "quick", "check", "1")[1]["data"]["suggest_review"][0]
    (configured.root / "pay.py").write_text("x = 1\n" * 301, encoding="utf-8")
    assert "design" in cli(capsys, "quick", "check", "1")[1]["data"]["suggest_review"][0]


def test_the_base_merged_into_the_branch_is_not_part_of_the_change(configured, capsys):
    git("switch", "-q", "-c", "quick/behind", cwd=configured.root)
    cli(capsys, "quick", "start", "Behind")
    configured.commit("mine.txt", "1\n", "mine", cwd=configured.root)
    git("switch", "-q", "main", cwd=configured.root)
    for i in range(9):
        configured.commit(f"theirs{i}.txt", "1\n", "theirs", cwd=configured.root)
    git("switch", "-q", "quick/behind", cwd=configured.root)
    git("merge", "-q", "--no-edit", "main", cwd=configured.root)
    git("push", "-q", "-u", "origin", "quick/behind", cwd=configured.root)
    assert cli(capsys, "quick", "check", "1")[1]["data"]["suggest_review"] == []
    assert cli(capsys, "quick", "finish", "1", "--why", "Because.")[1]["warnings"] == []


def test_start_with_idea_retires_it_and_drop_returns_its_text(project, state, fake_orca, capsys):
    cli(capsys, "idea", "add", "Small fix on the board")
    cli(capsys, "idea", "add", "Keep this one")
    assert cli(capsys, "idea", "design", "1", "--agent", "codex")[0] == 0

    git("switch", "-q", "-c", "quick/board-fix", cwd=project.root)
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


def test_finish_refuses_unpushed_commits_on_base_and_branch(configured, state, capsys):
    # Commit on local main without pushing -> must not record merged
    _, out1 = cli(capsys, "quick", "start", "Unpushed on main")
    qid1 = out1["data"]["id"]
    configured.commit("local_main.txt", "1\n", "unpushed main", cwd=configured.root)
    code, err1 = cli(capsys, "quick", "finish", qid1, "--why", "Local only.")
    assert code == 3 and err1["error"]["code"] == "not_pushed"
    assert quick_records.read(state)["entries"][0]["state"] == "open"

    # Commit on quick branch without pushing -> must not record published
    git("switch", "-q", "-c", "quick/unpushed", cwd=configured.root)
    _, out2 = cli(capsys, "quick", "start", "Unpushed on branch")
    qid2 = out2["data"]["id"]
    configured.commit("local_branch.txt", "1\n", "unpushed branch", cwd=configured.root)
    code, err2 = cli(capsys, "quick", "finish", qid2, "--why", "Local branch.")
    assert code == 3 and err2["error"]["code"] == "not_pushed"
    assert quick_records.read(state)["entries"][1]["state"] == "open"


def test_record_merges_ignores_local_only_merge_when_origin_exists(project, state, capsys):
    git("switch", "-q", "-c", "quick/local-merge", cwd=project.root)
    _, out = cli(capsys, "quick", "start", "Merged locally only")
    project.commit("m.txt", "1\n", "work", cwd=project.root)
    git("push", "-q", "-u", "origin", "quick/local-merge", cwd=project.root)
    code, finished = cli(capsys, "quick", "finish", out["data"]["id"], "--why", "Ready.")
    assert code == 0, finished
    assert finished["data"]["state"] == "published"

    git("switch", "-q", "main", cwd=project.root)
    git("merge", "-q", "--no-ff", "-m", "local merge", "quick/local-merge", cwd=project.root)
    ctx = task_context.Context(project.root, TaskStore(state))
    task_merges.record_merges(ctx)
    assert quick_records.read(state)["entries"][-1]["state"] == "published"

    git("push", "-q", "origin", "main", cwd=project.root)
    task_merges.record_merges(ctx)
    assert quick_records.read(state)["entries"][-1]["state"] == "merged"
