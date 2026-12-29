import json
from pathlib import Path

import pytest
from conftest import CHANGE, FOLDER, TASK, build_once, git
from review_support import deliver_review, report_data
from test_claim_launch import orca_calls
from test_verify import DESIGN, configure

from swfactory.app import task_context
from swfactory.app.task import catalog as task_catalog
from swfactory.cli.dispatch import main
from swfactory.store.state import TaskStore


def build_ready_to_finish(repo, tmp_path):
    folder = repo.root / FOLDER
    folder.mkdir(parents=True)
    (folder / "design.md").write_text(DESIGN)
    configure(repo, {"test": 'python -c "print(1)"'})
    assert main(["design", "approve", CHANGE, "--message", "apruebo CHG-0012"]) == 0
    assert main(["task", "claim", TASK]) == 0
    assert main(["task", "launch", TASK, "--agent", "claude"]) == 0
    store = TaskStore(repo.root / ".factory" / "state")
    workspace = Path(store.read_task(TASK)["workspace"]["path"])
    repo.commit("src/bookings/model.py", "RULE = 'weekly'\n", "Add recurrence model", cwd=workspace)
    assert main(["task", "verify", TASK]) == 0
    (tmp_path / "shot.txt").write_text("calendar shows 4 occurrences")
    assert main(["task", "verify", TASK, "--manual", "AC-02", "--evidence", str(tmp_path / "shot.txt")]) == 0
    deliver_review(tmp_path)


@pytest.fixture
def ready_to_finish(repo, fake_orca, monkeypatch, capsys, tmp_path, snapshots):
    """CHG-0012-01 implemented in its workspace, verified (AC-01 by command, AC-02 manual), with
     a passing review on its last commit. The first test builds it; the others copy it."""
    build_once(snapshots, "ready", tmp_path, monkeypatch, repo.root,
               lambda: build_ready_to_finish(repo, tmp_path))
    store = TaskStore(repo.root / ".factory" / "state")
    workspace = Path(store.read_task(TASK)["workspace"]["path"])
    capsys.readouterr()
    return {"repo": repo, "store": store, "workspace": workspace}


def finish(capsys, memory="Added ADR 0003 on recurrence rules"):
    code = main(["task", "finish", TASK, "--memory", memory, "--json"])
    return code, json.loads(capsys.readouterr().out)


def failing_gates(capsys):
    code, out = finish(capsys)
    assert code == 3, out
    assert out["error"]["code"] == "gates_not_met"
    return out["error"]["details"]


def test_finish_happy_path(ready_to_finish, fake_orca, capsys):
    store = ready_to_finish["store"]
    code, out = finish(capsys)
    assert code == 0, out
    record = store.read_task(TASK)
    assert record["state"] == "to_merge"
    assert record["memory"] == "Added ADR 0003 on recurrence rules"
    assert record["scope_warnings"] == []
    assert store.read_claim(TASK) is None
    card = orca_calls(fake_orca, "worktree set")[-1]
    assert card[card.index("--workspace-status") + 1] == "in-review"
    assert card[card.index("--comment") + 1] == "2/2 AC verified · to merge"


@pytest.mark.parametrize("key", ["paths", "behavior_paths"])
@pytest.mark.parametrize("policy_changed", [False, True])
def test_review_and_finish_agree_on_memory_policy_changes(ready_to_finish, tmp_path, key, policy_changed):
    from swfactory.app.review import reviews
    from swfactory.app.review import status as review_status
    from swfactory.app.task import finish as task_finish
    from swfactory.core.output import FactoryError

    repo, store = ready_to_finish["repo"], ready_to_finish["store"]
    ctx = task_context.Context(repo.root, store)
    run = reviews.start(TASK, None, ctx)[0]
    report = tmp_path / "managed-review.json"
    report.write_text(json.dumps(report_data(run["run"])))
    reviews.complete(TASK, run["review_id"], report, ctx)
    task = task_catalog.catalog(ctx)[TASK]
    assert review_status.gates(task, store.read_task(TASK), task_context.task_config(ctx), ctx) == {"review": "passed"}

    if policy_changed:
        config_path = repo.root / ".factory/config.toml"
        config_path.write_text(config_path.read_text() + f'\n[memory]\n{key} = ["harness/docs/*.md"]\n')
        ctx = task_context.Context(repo.root, store)
        assert review_status.gates(
            task, store.read_task(TASK), task_context.task_config(ctx), ctx) == {"review": "stale"}
        with pytest.raises(FactoryError) as error:
            task_finish.finish(TASK, "none", ctx)
        assert error.value.code == "gates_not_met"
        assert "memory/freshness policy changed: verify again" in error.value.details
        assert "the review does not cover the last commit with code or current design" in error.value.details
        assert store.read_task(TASK)["state"] == "in_review"
    else:
        assert task_finish.finish(TASK, "none", ctx)[0]["state"] == "to_merge"


def test_memory_none_is_accepted(ready_to_finish, capsys):
    code, _ = finish(capsys, memory="none")
    assert code == 0
    assert ready_to_finish["store"].read_task(TASK)["memory"] == "none"


def test_memory_is_mandatory(ready_to_finish, capsys):
    code = main(["task", "finish", TASK, "--json"])
    assert code == 2
    capsys.readouterr()
    code, out = finish(capsys, memory="  ")
    assert any("memory" in d for d in out["error"]["details"])


def test_gate_ac_not_verified(ready_to_finish, capsys):
    store = ready_to_finish["store"]
    store.update_task(TASK, lambda s: {**s, "acceptance": {**s["acceptance"],
                                                          "AC-02": {"status": "pending", "evidence": None}}}, "x")
    assert any("AC-02" in d for d in failing_gates(capsys))


def test_manual_observation_must_be_repeated_after_code_changes(ready_to_finish, capsys):
    repo, workspace = ready_to_finish["repo"], ready_to_finish["workspace"]
    repo.commit("src/bookings/model.py", "RULE = 'monthly'\n", "change behavior", cwd=workspace)
    assert main(["task", "verify", TASK]) == 0
    capsys.readouterr()
    assert any("AC-02" in d and "current committed behavior" in d for d in failing_gates(capsys))


def test_manual_evidence_stale_is_named_by_finish(ready_to_finish, capsys):
    repo, workspace = ready_to_finish["repo"], ready_to_finish["workspace"]
    repo.commit("src/bookings/model.py", "RULE = 'monthly'\n", "change behavior", cwd=workspace)
    assert main(["task", "verify", TASK]) == 0
    capsys.readouterr()
    assert any("AC-02" in d and "stale" in d and "--refresh" in d for d in failing_gates(capsys))


def test_gate_checks_failed(ready_to_finish, capsys):
    store = ready_to_finish["store"]
    store.update_task(TASK, lambda s: {**s, "checks": {**s["checks"], "status": "failed"}}, "x")
    assert any("checks" in d for d in failing_gates(capsys))


def test_gate_checks_not_run(ready_to_finish, capsys):
    store = ready_to_finish["store"]
    store.update_task(TASK, lambda s: {**s, "checks": None}, "x")
    assert any("checks" in d for d in failing_gates(capsys))


def test_gate_review_missing(ready_to_finish, capsys):
    store = ready_to_finish["store"]
    store.update_task(TASK, lambda s: {**s, "reviews": []}, "x")
    assert any("review" in d for d in failing_gates(capsys))


def test_gate_review_on_an_older_code_commit(ready_to_finish, capsys):
    repo, workspace = ready_to_finish["repo"], ready_to_finish["workspace"]
    repo.commit("src/bookings/model.py", "RULE = 'monthly'\n", "Change after review", cwd=workspace)
    assert any("review" in d and "last commit" in d for d in failing_gates(capsys))


def test_docs_only_changes_keep_the_checks_but_need_a_new_review(ready_to_finish, capsys):
    repo, workspace = ready_to_finish["repo"], ready_to_finish["workspace"]
    repo.commit("docs/decisions/0003-recurrence.md", "# 0003\n", "ADR", cwd=workspace)
    repo.commit(".factory/notes.md", "x\n", "factory file", cwd=workspace)
    assert failing_gates(capsys) == ["the review does not cover the last commit with code or current design"]
    deliver_review(workspace.parent)
    capsys.readouterr()
    code, out = finish(capsys)
    assert code == 0, out


def test_finish_passes_after_a_verify_that_only_reused(ready_to_finish, capsys):
    repo, workspace = ready_to_finish["repo"], ready_to_finish["workspace"]
    repo.commit("docs/decisions/0003-recurrence.md", "# 0003\n", "ADR", cwd=workspace)
    assert main(["task", "verify", TASK, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["ran"] == []
    deliver_review(workspace.parent)
    capsys.readouterr()
    code, out = finish(capsys)
    assert code == 0, out


def test_gate_review_not_passing(ready_to_finish, capsys):
    store = ready_to_finish["store"]
    store.update_task(TASK, lambda s: {**s, "reviews": [{**s["reviews"][0], "verdict": "fail"}]}, "x")
    assert any("review" in d for d in failing_gates(capsys))


def test_gate_approval_not_valid(ready_to_finish, capsys):
    path = ready_to_finish["repo"].root / FOLDER / "design.md"
    path.write_text(path.read_text() + "\nEdited.\n")
    code, out = finish(capsys)
    assert code == 3
    # the design change blocks the task first; either way it is not done
    assert ready_to_finish["store"].read_task(TASK)["state"] != "done"


def test_scope_warning_is_stored_but_does_not_block(ready_to_finish, capsys):
    repo, workspace = ready_to_finish["repo"], ready_to_finish["workspace"]
    repo.commit("src/payments/hack.py", "x = 1\n", "Out of scope", cwd=workspace)
    store = ready_to_finish["store"]
    assert main(["task", "verify", TASK]) == 0
    evidence = workspace.parent / "manual-again.txt"
    evidence.write_text("calendar still shows the required occurrences after the code change")
    assert main(["task", "verify", TASK, "--manual", "AC-02", "--evidence", str(evidence)]) == 0
    capsys.readouterr()
    deliver_review(workspace.parent)
    capsys.readouterr()
    code, out = finish(capsys)
    assert code == 0, out
    assert store.read_task(TASK)["scope_warnings"] == ["src/payments/hack.py"]
    assert any("src/payments/hack.py" in w for w in out["warnings"])


def test_all_failing_gates_are_reported_together(ready_to_finish, capsys):
    store = ready_to_finish["store"]
    store.update_task(TASK, lambda s: {**s, "reviews": [], "checks": None}, "x")
    assert len(failing_gates(capsys)) >= 2


def test_finish_records_the_branch_commits(ready_to_finish, capsys):
    from conftest import git
    finish(capsys)
    commits = ready_to_finish["store"].read_task(TASK)["commits"]
    assert commits[-1] == git("rev-parse", "HEAD", cwd=ready_to_finish["workspace"])


def test_gate_checks_on_an_older_code_commit(ready_to_finish, capsys, tmp_path):
    repo, workspace = ready_to_finish["repo"], ready_to_finish["workspace"]
    repo.commit("src/bookings/model.py", "RULE = 'daily'\n", "Change after verify", cwd=workspace)
    capsys.readouterr()
    assert any("checks passed on an older commit" in d for d in failing_gates(capsys))


def test_unread_pause_note_stops_finish(ready_to_finish, capsys):
    assert main(["task", "note", TASK, "--text", "wait", "--pause"]) == 0
    capsys.readouterr()
    code, out = finish(capsys)
    assert code == 0
    assert out["data"]["paused"] is True
    assert ready_to_finish["store"].read_task(TASK)["state"] == "blocked"


def test_gate_uncommitted_changes(ready_to_finish, capsys):
    workspace = ready_to_finish["workspace"]
    (workspace / "src/bookings/model.py").write_text("RULE = 'yearly'\n")
    details = failing_gates(capsys)
    assert any("uncommitted changes (src/bookings/model.py)" in d for d in details)


def test_untracked_files_are_a_warning(ready_to_finish, capsys):
    workspace = ready_to_finish["workspace"]
    (workspace / "shot one.png").write_text("evidence\n")
    (workspace / ".factory").mkdir(exist_ok=True)
    (workspace / ".factory/local note.md").write_text("x\n")
    code, out = finish(capsys)
    assert code == 0, out
    untracked = [w for w in out["warnings"] if w.startswith("untracked files")]
    assert len(untracked) == 1 and "shot one.png" in untracked[0] and ".factory" not in untracked[0]


def test_a_staged_rename_is_an_uncommitted_change(ready_to_finish, capsys):
    from conftest import git
    workspace = ready_to_finish["workspace"]
    git("mv", "src/bookings/model.py", "src/bookings/rules.py", cwd=workspace)
    assert any("src/bookings/rules.py" in d for d in failing_gates(capsys))


def test_agent_local_files_do_not_count_as_uncommitted(ready_to_finish, capsys):
    workspace = ready_to_finish["workspace"]
    (workspace / ".claude").mkdir(exist_ok=True)
    (workspace / ".claude/settings.local.json").write_text("{}\n")
    code, out = finish(capsys)
    assert code == 0, out


def test_gate_checks_run_on_a_dirty_workspace(ready_to_finish, capsys):
    store = ready_to_finish["store"]
    store.update_task(TASK, lambda s: {**s, "checks": {**s["checks"], "dirty": True}}, "x")
    assert any("checks ran with uncommitted changes" in d for d in failing_gates(capsys))


def test_gate_missing_evidence(ready_to_finish, capsys):
    store = ready_to_finish["store"]
    record = store.read_task(TASK)
    (store.root / record["acceptance"]["AC-02"]["evidence"]).unlink()
    (store.root / record["checks"]["evidence"]["test"]).unlink()
    details = failing_gates(capsys)
    assert any("evidence of AC-02 is missing" in d for d in details)
    assert any("evidence of the test check is missing" in d for d in details)


def add_categories(repo, toml):
    config_path = repo.root / ".factory/config.toml"
    config_path.write_text(config_path.read_text() + "\n" + toml)


BOOKINGS = """[approvals.categories.bookings]
description = "the booking model"
paths = ["src/bookings/*"]
"""


def approve_category(capsys, category, note="ok by the person"):
    code = main(["task", "approve-category", TASK, category, "--note", note, "--json"])
    return code, json.loads(capsys.readouterr().out)


def test_a_sensitive_category_blocks_finish_until_approved(ready_to_finish, capsys):
    add_categories(ready_to_finish["repo"], BOOKINGS)
    details = failing_gates(capsys)
    assert any("sensitive category 'bookings' (the booking model)" in d for d in details)
    assert any(f"swfactory task approve-category {TASK} bookings" in d for d in details)
    assert ready_to_finish["store"].read_task(TASK)["state"] == "in_review"

    code, out = approve_category(capsys, "bookings", "Mariano approves the recurrence model")
    assert code == 0, out
    assert out["data"]["approval"]["category"] == "bookings"
    approvals = ready_to_finish["store"].read_task(TASK)["category_approvals"]
    assert [(a["category"], a["note"]) for a in approvals] == [("bookings", "Mariano approves the recurrence model")]
    assert approvals[0]["approved_at"].endswith("Z")
    code, out = finish(capsys)
    assert code == 0, out


def test_an_unrelated_category_never_blocks(ready_to_finish, capsys):
    add_categories(ready_to_finish["repo"], """[approvals.categories.migrations]
description = "database migrations"
paths = ["migrations/**", "db/*.sql"]
""")
    code, out = finish(capsys)
    assert code == 0, out


@pytest.mark.parametrize("pattern,blocks", [("RULE\\\\s*=", True), ("DROP TABLE", False)])
def test_content_patterns_narrow_a_path_match(ready_to_finish, capsys, pattern, blocks):
    add_categories(ready_to_finish["repo"], BOOKINGS + f'content_patterns = ["{pattern}"]\n')
    code, out = finish(capsys)
    if blocks:
        assert code == 3, out
        assert any("sensitive category 'bookings'" in d for d in out["error"]["details"])
    else:
        assert code == 0, out


def test_approving_an_unknown_category_is_refused(ready_to_finish, capsys):
    add_categories(ready_to_finish["repo"], BOOKINGS)
    code, out = approve_category(capsys, "bokings")
    assert (code, out["error"]["code"]) == (3, "category_unknown")
    assert "bookings" in out["error"]["message"]
    assert ready_to_finish["store"].read_task(TASK)["category_approvals"] == []


@pytest.mark.allow_unknown_record_keys
def test_a_record_with_a_proof_plan_from_an_earlier_version_still_gates_and_finishes(ready_to_finish, capsys):
    store = ready_to_finish["store"]
    old = {"design_digest": "sha256:old", "plan_digest": "sha256:old", "requirements": {}, "evidence": []}
    store.update_task(TASK, lambda s: {**s, "proof_required": True, "proof_plan": old,
                                       "review_runs": [{**r, "proof_plan": old} for r in s["review_runs"]]}, "old")
    code, out = finish(capsys)
    assert code == 0, out


def change_checks(repo):
    config_path = repo.root / ".factory/config.toml"
    config_path.write_text(config_path.read_text() + 'lint = \'python -c "print(2)"\'\n')


def test_finish_refuses_when_the_checks_changed_after_verify(ready_to_finish, capsys):
    change_checks(ready_to_finish["repo"])
    assert any("verification commands or acceptance bindings changed" in d for d in failing_gates(capsys))
    assert ready_to_finish["store"].read_task(TASK)["state"] != "to_merge"


def test_review_refuses_when_the_checks_changed_after_verify(ready_to_finish, capsys):
    change_checks(ready_to_finish["repo"])
    code = main(["task", "review", TASK, "--json"])
    out = json.loads(capsys.readouterr().out)
    assert code != 0, out
    assert "verification commands or acceptance bindings changed" in json.dumps(out)


def show_sensitive(capsys, *flags):
    assert main(["task", "show", TASK, "--json", *flags]) == 0
    return json.loads(capsys.readouterr().out)["data"]["sensitive"]


def test_a_touched_category_is_announced_before_finish_with_its_files(ready_to_finish, capsys):
    add_categories(ready_to_finish["repo"], BOOKINGS)
    for flags in ([], ["--full"]):
        [found] = show_sensitive(capsys, *flags)
        assert (found["category"], found["files"], found["state"]) == ("bookings", ["src/bookings/model.py"], "needed")
        assert found["description"] == "the booking model" and found["approval"] is None
    details = failing_gates(capsys)
    assert any("in src/bookings/model.py" in d for d in details)


def test_an_unrelated_category_is_not_announced(ready_to_finish, capsys):
    add_categories(ready_to_finish["repo"], '[approvals.categories.migrations]\npaths = ["db/*.sql"]\n')
    assert show_sensitive(capsys) == []


def test_an_approval_keeps_the_commit_and_the_digest_of_the_files_that_triggered_it(ready_to_finish, capsys):
    add_categories(ready_to_finish["repo"], BOOKINGS)
    code, out = approve_category(capsys, "bookings")
    assert code == 0, out
    [entry] = ready_to_finish["store"].read_task(TASK)["category_approvals"]
    assert entry["files"] == ["src/bookings/model.py"] and entry["digest"].startswith("sha256:")
    assert entry["commit"] == git_head(ready_to_finish["workspace"]) and out["data"]["replaced"] is False
    [found] = show_sensitive(capsys)
    assert found["state"] == "approved" and found["approval"]["commit"] == entry["commit"]


def git_head(workspace):
    from swfactory.adapters import git
    return git.head(workspace)


def test_approving_again_replaces_the_entry(ready_to_finish, capsys):
    add_categories(ready_to_finish["repo"], BOOKINGS)
    approve_category(capsys, "bookings", "first")
    code, out = approve_category(capsys, "bookings", "second")
    assert code == 0 and out["data"]["replaced"] is True
    approvals = ready_to_finish["store"].read_task(TASK)["category_approvals"]
    assert [(a["category"], a["note"]) for a in approvals] == [("bookings", "second")]


def test_changing_an_approved_file_asks_for_the_approval_again_but_another_file_does_not(ready_to_finish, capsys):
    repo, workspace = ready_to_finish["repo"], ready_to_finish["workspace"]
    add_categories(repo, BOOKINGS)
    approve_category(capsys, "bookings")
    repo.commit("src/other.py", "X = 1\n", "Another file", cwd=workspace)
    [found] = show_sensitive(capsys)
    assert found["state"] == "approved"
    repo.commit("src/bookings/model.py", "RULE = 'monthly'\n", "Change the approved file", cwd=workspace)
    [found] = show_sensitive(capsys)
    assert (found["state"], found["changed"]) == ("outdated", ["src/bookings/model.py"])
    code, out = finish(capsys)
    assert code == 3
    assert any("approval of the sensitive category 'bookings' is outdated: src/bookings/model.py changed since commit"
               in d for d in out["error"]["details"])
    code, out = approve_category(capsys, "bookings", "again")
    assert code == 0 and show_sensitive(capsys)[0]["state"] == "approved"


def test_an_approval_from_an_earlier_version_stays_valid(ready_to_finish, capsys):
    add_categories(ready_to_finish["repo"], BOOKINGS)
    old = {"category": "bookings", "approved_at": "2026-01-01T00:00:00Z", "note": "old"}
    ready_to_finish["store"].update_task(TASK, lambda s: {**s, "category_approvals": [old]}, "old")
    [found] = show_sensitive(capsys)
    assert (found["state"], found["approval"]["legacy"]) == ("approved", True)
    code, out = finish(capsys)
    assert code == 0, out


def test_approving_a_category_the_task_does_not_touch_is_refused(ready_to_finish, capsys):
    add_categories(ready_to_finish["repo"], BOOKINGS + '\n[approvals.categories.migrations]\npaths = ["db/*.sql"]\n')
    code, out = approve_category(capsys, "migrations")
    assert (code, out["error"]["code"]) == (3, "category_not_touched")
    assert "bookings" in out["error"]["message"]
    assert ready_to_finish["store"].read_task(TASK)["category_approvals"] == []


def test_wait_approval_returns_when_approved_and_pending_on_timeout(ready_to_finish, capsys):
    add_categories(ready_to_finish["repo"], BOOKINGS)
    assert main(["task", "wait", TASK, "--approval", "--timeout", "1", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)["data"]
    assert data["pending"] is True and data["sensitive"][0]["state"] == "needed"
    assert "wait" in data["next_step"] and "--approval" in data["next_step"]
    assert ready_to_finish["store"].read_task(TASK)["approval_wait"] is None
    approve_category(capsys, "bookings")
    assert main(["task", "wait", TASK, "--approval", "--timeout", "5", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)["data"]
    assert data["pending"] is False and data["sensitive"][0]["state"] == "approved"


BLOCKING = {"id": "r.F1", "severity": "major", "kind": "quality", "problem": "weekly rule is off by one", "fix": "fix"}
SCRIPT = {"id": "r.F2", "severity": "minor", "kind": "quality", "file": "src/bookings/model.py", "line": 1,
          "problem": "the restore script\nskips the worker", "fix": "add it"}
NAMING = {"id": "r.F3", "severity": "minor", "kind": "quality", "problem": "name is vague", "fix": "rename"}


def record_findings(store):
    """Three findings in the task's review; a later assessment resolves the major one."""
    def change(state):
        first = {**state["reviews"][0], "findings": [BLOCKING, SCRIPT, NAMING]}
        later = {**state["reviews"][0], "findings": [],
                 "finding_status": {"r.F1": {"status": "resolved", "reason": "fixed"}}}
        return {**state, "reviews": [first, later]}

    store.update_task(TASK, change, "x")


def test_finish_answers_the_open_findings_with_a_warning_each(ready_to_finish, capsys):
    record_findings(ready_to_finish["store"])
    code, out = finish(capsys)
    assert code == 0, out
    assert out["data"]["open_findings"] == [
        {"id": "r.F2", "severity": "minor", "file": "src/bookings/model.py", "line": 1,
         "problem": "the restore script\nskips the worker"},
        {"id": "r.F3", "severity": "minor", "file": None, "line": None, "problem": "name is vague"},
    ]
    found = [w for w in out["warnings"] if w.startswith("open finding")]
    assert found == ["open finding r.F2 (minor, src/bookings/model.py:1): the restore script skips the worker",
                     "open finding r.F3 (minor): name is vague"]


def test_finish_without_findings_answers_an_empty_list(ready_to_finish, capsys):
    code, out = finish(capsys)
    assert code == 0, out
    assert out["data"]["open_findings"] == []
    assert not any("open finding" in w for w in out["warnings"])


def test_finish_warns_when_parallel_last_tasks_had_no_whole_change_review(ready_to_finish, capsys):
    ready_to_finish["store"].update_task("CHG-0012-02", lambda s: {**s, "state": "to_merge"}, "test")
    code, out = finish(capsys)
    assert code == 0, out
    assert "no review covered the whole change" in out["warnings"]


def test_finish_does_not_warn_when_an_integration_review_covered_the_change(ready_to_finish, capsys):
    store = ready_to_finish["store"]
    store.update_task("CHG-0012-02", lambda s: {**s, "state": "done", "merged_at": "2026-01-01T00:00:00Z"}, "test")
    store.update_task(TASK, lambda s: {
        **s, "review_runs": [{**r, "integration": True} for r in s["review_runs"]]}, "test")
    code, out = finish(capsys)
    assert code == 0, out
    assert "no review covered the whole change" not in out["warnings"]


def test_last_task_with_review_false_still_requires_a_review(ready_to_finish, capsys):
    import yaml

    repo, store = ready_to_finish["repo"], ready_to_finish["store"]
    compiled = repo.root / FOLDER / "tasks.yaml"
    data = yaml.safe_load(compiled.read_text(encoding="utf-8"))
    data["tasks"][0]["review"] = False
    compiled.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    store.update_task(TASK, lambda s: {**s, "reviews": [], "review_runs": []}, "test")

    # While CHG-0012-02 is done, CHG-0012-01 is the last task and must be reviewed despite review: false.
    store.update_task("CHG-0012-02", lambda s: {**s, "state": "done", "merged_at": "2026-01-01T00:00:00Z"}, "test")
    details = failing_gates(capsys)
    assert any("review" in d and "missing" in d for d in details)

    # When CHG-0012-02 is not done, review: false does not require a review.
    store.update_task("CHG-0012-02", lambda s: {**s, "state": "in_progress"}, "test")
    code, out = finish(capsys)
    assert code == 0, out


def test_finish_opens_the_pull_request_and_says_who_merges(ready_to_finish, fake_gh, capsys):
    code, out = finish(capsys)
    assert code == 0, out
    data = out["data"]
    assert data["published"]["pull_request"]["number"] == 1
    assert len(fake_gh.prs()) == 1
    assert ready_to_finish["store"].read_task(TASK)["pull_request"]["number"] == 1
    assert data["mode"] == "copilot"
    assert f"swfactory task merge {TASK}" in data["next_step"]


def test_finish_in_autopilot_says_autopilot_merges(ready_to_finish, fake_gh, capsys):
    from swfactory.store import pilot as store_pilot

    store_pilot.update(ready_to_finish["store"].root, lambda s: {**s, "mode": "autopilot"})
    code, out = finish(capsys)
    assert code == 0, out
    assert out["data"]["mode"] == "autopilot"
    assert "Autopilot merges PR #1" in out["data"]["next_step"]


def test_finish_without_a_remote_leaves_the_merge_to_the_person(ready_to_finish, fake_gh, capsys):
    git("remote", "remove", "origin", cwd=ready_to_finish["repo"].root)
    code, out = finish(capsys)
    assert code == 0, out
    assert out["data"]["published"] is None
    assert "no `origin` remote" in out["data"]["next_step"]
    assert fake_gh.prs() == [] and not any("publishing failed" in w for w in out["warnings"])


def test_finish_publish_error_still_finishes(ready_to_finish, monkeypatch, capsys):
    from swfactory.adapters import git as swgit
    from swfactory.core.output import FactoryError

    monkeypatch.setattr(swgit, "push_branch", lambda *a, **kw: (_ for _ in ()).throw(
        FactoryError("push_failed", "push rejected", 1)))
    code, out = finish(capsys)
    assert code == 0, out
    assert out["data"]["state"] == "to_merge"
    assert out["data"]["published"] is None
    assert out["data"]["next_step"] == f"swfactory task publish {TASK}"
    assert any("push rejected" in w for w in out["warnings"])


def test_finish_stores_and_masks_summary(ready_to_finish, capsys):
    secret = "ghp_" + "s" * 36
    code = main(["task", "finish", TASK, "--memory", "none",
                 "--summary", f"Adds weekly recurrence using {secret}", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0, out
    assert secret not in out["data"]["summary"]
    assert "Adds weekly recurrence using" in out["data"]["summary"]
    record = ready_to_finish["store"].read_task(TASK)
    assert record["summary"] == out["data"]["summary"]
    assert secret not in record["summary"]


def test_finish_without_summary_is_optional(ready_to_finish, capsys):
    code, out = finish(capsys, memory="none")
    assert code == 0, out
    assert "summary" not in out["data"]
    assert "summary" not in ready_to_finish["store"].read_task(TASK)


def test_finish_passes_with_workspace_env(ready_to_finish, capsys):
    """#555: verify recorded a digest with `[workspace.env]` that finish never matched."""
    repo, workspace = ready_to_finish["repo"], ready_to_finish["workspace"]
    config_path = repo.root / ".factory/config.toml"
    config_path.write_text(config_path.read_text() + '\n[workspace.env]\nAPP_PORT = "{port}"\n')
    assert main(["task", "verify", TASK, "--json"]) == 0
    capsys.readouterr()
    deliver_review(workspace.parent)
    capsys.readouterr()
    code, out = finish(capsys)
    assert code == 0, out
