import os
from pathlib import Path

import pytest
from conftest import TASK, cli, git, load_fixture, worktree_paths

from swfactory.app.design import planning
from swfactory.cli.dispatch import main
from swfactory.store import runs

BRANCH = "chg-0012-01-add-recurrence-model-validation"  # the task and its title


def orca_calls(fake_orca, command):
    return [c for c in fake_orca.calls() if " ".join(c[: len(command.split())]) == command]


def launched_run(store, fake_orca, index=-1):
    """The run record behind the n-th `terminal create`: its command names the run it supervises. Quotes are
    dropped: on Windows the command is in PowerShell form, `& 'prog' 'arg'`."""
    command = orca_calls(fake_orca, "terminal create")[index]
    run_id = command[command.index("--command") + 1].replace("'", "").split(" --run ")[1]
    return runs.read(store.root, run_id)


def test_claim_creates_workspace_state_claim_and_card(project, store, fake_orca, capsys):
    code, out = cli(capsys, "task", "claim", TASK)
    assert code == 0, out
    record = store.read_task(TASK)
    assert record["state"] == "in_progress"
    assert record["workspace"]["branch"] == BRANCH
    assert record["workspace"] == {"path": out["data"]["workspace"], "branch": BRANCH}
    assert Path(out["data"]["path"]).parent == project.root.parent.resolve() / "project-worktrees"
    assert [a["id"] for a in record["attempts"]] == [1]
    assert record["attempts"][0]["agent"] is None
    assert store.read_claim(TASK)["attempt"] == 1
    assert git("rev-parse", BRANCH, cwd=project.root) == git("rev-parse", "origin/main", cwd=project.root)
    assert orca_calls(fake_orca, "repo set") == [["repo", "set", "--repo", f"path:{project.root}",
                                                  "--external-worktree-visibility", "show", "--json"]]
    assert out["data"]["base"] == "origin/main"
    card = orca_calls(fake_orca, "worktree set")[-1]
    assert card[card.index("--worktree") + 1] == f"path:{out['data']['path']}"
    assert card[card.index("--workspace-status") + 1] == "in-progress"
    assert Path(out["data"]["path"]).resolve() in worktree_paths(project.root)


def test_todo_pruned_on_claim(project, store, capsys):
    other = "CHG-0012-02"
    assert cli(capsys, "task", "todo", TASK)[0] == 0
    assert cli(capsys, "task", "todo", other)[0] == 0
    code, out = cli(capsys, "task", "claim", TASK)
    assert code == 0, out
    assert planning.read(store.root)["todo"] == [other]


def test_todo_pruned_on_claim_never_fails_the_claim(project, store, capsys):
    store.root.mkdir(parents=True, exist_ok=True)
    (store.root / "planning.json").write_text("not json")
    code, out = cli(capsys, "task", "claim", TASK)
    assert code == 0, out
    assert store.read_task(TASK)["state"] == "in_progress"
    assert any("to-do list" in warning for warning in out["warnings"])


def test_second_claim_is_a_conflict(project, capsys):
    cli(capsys, "task", "claim", TASK)
    code, out = cli(capsys, "task", "claim", TASK)
    assert code == 4
    assert out["error"]["code"] == "task_claimed"


def test_pending_task_cannot_be_claimed(project, capsys):
    code, out = cli(capsys, "task", "claim", "CHG-0012-02")
    assert code == 3
    assert out["error"]["code"] == "task_not_ready"
    assert "CHG-0012-01" in out["error"]["message"]


def test_approval_must_be_on_the_base_branch(project, capsys):
    git("reset", "-q", "--soft", "HEAD~1", cwd=project.root)  # approval no longer committed
    git("push", "-q", "-f", "origin", "HEAD:main", cwd=project.root)
    code, out = cli(capsys, "task", "claim", TASK)
    assert code == 3
    assert out["error"]["code"] == "approval_not_on_base"


def test_workspace_failure_releases_the_claim(project, store, fake_orca, capsys):
    (project.root.parent / "project-worktrees" / "chg-0012-01-add-recurrence-model-validation").mkdir(parents=True)
    code, out = cli(capsys, "task", "claim", TASK)
    assert code == 3
    assert out["error"]["code"] == "workspace_exists"
    assert store.read_claim(TASK) is None
    assert store.read_task(TASK) is None
    _, listed = cli(capsys, "task", "show", TASK)
    assert listed["data"]["state"] == "ready"


@pytest.mark.parametrize("break_orca", ["closed", "remote"])
def test_claim_does_not_need_orca(project, store, fake_orca, capsys, monkeypatch, break_orca):
    if break_orca == "closed":
        fake_orca.fail("status", code="runtime_unavailable", message="Orca is not running")
    else:
        monkeypatch.setenv("ORCA_PAIRING_CODE", "orca://pair?x")
    code, out = cli(capsys, "task", "claim", TASK)
    assert code == 0, out  # showing the workspace in Orca is best effort
    assert store.read_task(TASK)["state"] == "in_progress"


def test_card_failure_does_not_fail_the_claim(project, store, fake_orca, capsys):
    fake_orca.fail("worktree set", message="card service down")
    code, out = cli(capsys, "task", "claim", TASK)
    assert code == 0
    assert any("card service down" in w for w in out["warnings"])
    assert store.read_task(TASK)["state"] == "in_progress"


def test_orca_not_showing_the_workspaces_is_only_a_warning(project, store, fake_orca, capsys):
    fake_orca.fail("repo set", message="no such flag")
    code, out = cli(capsys, "task", "claim", TASK)
    assert code == 0, out
    assert any("external worktree visibility" in w for w in out["warnings"])


def test_the_card_waits_for_orca_to_discover_the_worktree(project, store, fake_orca, capsys):
    fake_orca.respond_sequence("worktree set", [
        {"exit": 1, "stdout": {"ok": False, "error": {"code": "selector_not_found", "message": "not yet"}}}])
    code, out = cli(capsys, "task", "claim", TASK)
    assert code == 0, out
    assert len(orca_calls(fake_orca, "worktree set")) == 2
    assert not any("card" in w for w in out["warnings"])


def test_launch_records_the_attempt(project, store, fake_orca, capsys):
    cli(capsys, "task", "claim", TASK)
    (project.root / ".factory/config.toml").write_text('[models.codex]\nlead = "gpt-x"\nlead_effort = "high"\n')
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "codex", "--reviewer", "claude")
    assert code == 0, out
    attempt = store.read_task(TASK)["attempts"][0]
    handle = load_fixture("terminal-create")["result"]["terminal"]["handle"]
    assert attempt["agent"] == "codex"
    assert attempt["reviewer"] == "claude"
    assert attempt["model"] == "gpt-x"
    assert "operation_id" not in attempt and "terminal" not in attempt
    run = runs.read(store.root, attempt["run"])
    assert run["terminal"] == {"opener": "orca", "ref": handle}
    assert (run["provider"], run["role"], run["model"], run["effort"]) == ("codex", "lead", "gpt-x", "high")
    assert run["subject"] == {"kind": "task", "id": TASK} and run["attempt"] == 1
    assert run["prompt"].splitlines()[0] == f"/factory-build {TASK} --reviewer claude"
    assert "Write to the person in English" in run["prompt"]
    assert runs.take_prompt(store.root, run["id"]) == run["prompt"]  # the launcher reads the real one
    assert run["cwd"] == str(Path(store.read_task(TASK)["workspace"]["path"]))
    launch = orca_calls(fake_orca, "terminal create")[0]
    assert launch[launch.index("--worktree") + 1] == f"path:{store.read_task(TASK)['workspace']['path']}"
    assert launch[launch.index("--title") + 1] == f"{TASK} · lead" and "--focus" in launch
    assert f"agent run --run {run['id']}" in launch[launch.index("--command") + 1].replace("'", "")
    assert out["data"]["run"] == run["id"] and out["data"]["terminal"] == handle
    assert out["data"]["message"].startswith(f"{TASK} launched")


def test_launch_without_a_configured_reviewer_or_model(project, store, fake_orca, capsys):
    cli(capsys, "task", "claim", TASK)
    cli(capsys, "task", "launch", TASK, "--agent", "claude")
    run = launched_run(store, fake_orca)
    assert run["prompt"].splitlines()[0] == f"/factory-build {TASK} --reviewer claude"  # the lead's provider
    assert "Write to the person in English" in run["prompt"]
    assert run["model"] is None
    assert store.read_task(TASK)["attempts"][0]["model"] is None


def test_launch_twice_is_refused(project, fake_orca, capsys):
    cli(capsys, "task", "claim", TASK)
    cli(capsys, "task", "launch", TASK, "--agent", "claude")
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "claude")
    assert code == 4
    assert out["error"]["code"] == "already_launched"
    assert len(orca_calls(fake_orca, "terminal create")) == 1


def test_launch_before_claim_is_refused(project, capsys):
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "claude")
    assert code == 3
    assert out["error"]["code"] == "invalid_transition"


def test_launch_refused_by_orca_can_be_retried(project, store, fake_orca, capsys):
    cli(capsys, "task", "claim", TASK)
    refused = {"code": "agent_unavailable", "message": "codex is not installed"}
    fake_orca.respond_sequence("terminal create", [{"exit": 1, "stdout": {"id": "x", "ok": False, "error": refused}}])
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "codex")
    assert code == 5
    assert "codex is not installed" in out["error"]["message"]
    assert store.read_task(TASK)["attempts"][0]["agent"] is None
    [failed] = runs.list_runs(store.root)  # the run that never got a terminal ended, with its reason
    assert (failed["status"], failed["end_reason"], failed["error"]) == (
        "finished", "launch_failed", "orca terminal create failed: codex is not installed")
    assert runs.liveness(failed) == "finished"
    assert not (store.root / "runs" / f"{failed['id']}.prompt").exists()
    code, _ = cli(capsys, "task", "launch", TASK, "--agent", "claude")
    assert code == 0


def test_launch_without_an_answer_is_not_repeated(project, store, fake_orca, capsys):
    cli(capsys, "task", "claim", TASK)
    fake_orca.respond_sequence("terminal create", [{"exit": 0, "stdout": "connection reset"}])
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "claude")
    assert code == 5
    assert out["error"]["code"] == "launch_unconfirmed" and "recover" in out["error"]["message"]
    [run] = runs.list_runs(store.root)  # a terminal may have opened: its run stays, unstarted and unfinished
    assert run["status"] == "created" and runs.liveness(run) == "unknown"
    assert store.read_task(TASK)["attempts"][0]["run"] == run["id"]
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "claude")
    assert code == 4
    assert len(orca_calls(fake_orca, "terminal create")) == 1


def test_a_prompt_that_looks_like_a_secret_reaches_the_launcher_unmasked(project, store, fake_orca, capsys):
    cli(capsys, "task", "claim", TASK)
    cli(capsys, "task", "launch", TASK, "--agent", "claude")
    run = launched_run(store, fake_orca)
    assert "password" not in run["prompt"]
    real = "Fix the login: password: hunter2hunter2 is rejected"
    again = runs.create(store.root, run["subject"], "lead", "claude", real, run["cwd"], "t")
    runs.put_prompt(store.root, again["id"], real)
    assert "hunter2" not in again["prompt"]
    path = store.root / "runs" / f"{again['id']}.prompt"
    assert path.read_text() == real
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    assert runs.take_prompt(store.root, again["id"]) == real
    assert not path.exists() and runs.take_prompt(store.root, again["id"]) is None


def _launch(root, results):
    import os
    os.chdir(root)
    results.put(main(["task", "launch", TASK, "--agent", "claude", "--json"]))


def test_concurrent_launches_start_one_agent(project, store, fake_orca, capsys):
    import multiprocessing
    cli(capsys, "task", "claim", TASK)
    spawn = multiprocessing.get_context("spawn")  # as on macOS and Windows; fork with threads may hang
    results = spawn.Queue()
    procs = [spawn.Process(target=_launch, args=(str(project.root), results)) for _ in range(4)]
    for p in procs:
        p.start()
    for p in procs:
        p.join()
    codes = sorted(results.get() for _ in procs)
    assert codes == [0, 4, 4, 4]
    assert len(orca_calls(fake_orca, "terminal create")) == 1


def test_a_repo_with_the_skills_before_the_rename_gets_the_old_brief(project, store, fake_orca, capsys):
    (project.root / ".claude/skills/factory-implement").mkdir(parents=True)
    cli(capsys, "task", "claim", TASK)
    assert cli(capsys, "task", "launch", TASK, "--agent", "claude")[0] == 0
    prompt = launched_run(store, fake_orca)["prompt"]
    assert prompt.splitlines()[0] == f"/factory-implement {TASK} --reviewer claude"
    assert "Write to the person in English" in prompt


def test_launch_records_reviewer_source_and_warns_when_different_from_config(project, store, fake_orca, capsys):
    (project.root / ".factory/config.toml").write_text('[agents]\nreviewer = "antigravity"\n')
    cli(capsys, "task", "claim", TASK)
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "antigravity", "--reviewer", "claude")
    assert code == 0, out
    attempt = store.read_task(TASK)["attempts"][-1]
    assert (attempt["reviewer"], attempt["reviewer_source"]) == ("claude", "chosen")
    assert any("config says Antigravity" in w for w in out["warnings"])

    # Recover and relaunch without --reviewer: keeps previous reviewer with source "previous".
    cli(capsys, "task", "recover", TASK, "--confirm", "--replace")
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "antigravity")
    assert code == 0, out
    attempt = store.read_task(TASK)["attempts"][-1]
    assert (attempt["reviewer"], attempt["reviewer_source"]) == ("claude", "previous")

    # Without config and without --reviewer on a fresh task: falls back to lead.
    (project.root / ".factory/config.toml").write_text("")
    store.update_task("CHG-0012-01", lambda s: {**s, "state": "done"}, "test")
    cli(capsys, "task", "claim", "CHG-0012-02")
    code, out = cli(capsys, "task", "launch", "CHG-0012-02", "--agent", "codex")
    assert code == 0, out
    attempt2 = store.read_task("CHG-0012-02")["attempts"][-1]
    assert (attempt2["reviewer"], attempt2["reviewer_source"]) == ("codex", "lead")


def test_unconfirmed_non_orca_opener_uses_its_label_in_launch_message(project, store, fake_orca, capsys, monkeypatch):
    from swfactory.adapters import terminals
    from swfactory.app import task_context
    from swfactory.core.output import EXIT_UNAVAILABLE, FactoryError

    class CustomOpener(terminals.TerminalOpener):
        name = "custom-term"
        label = "CustomTerm"

        def available(self) -> bool:
            return True

        def open(self, title, cwd, argv, key):
            err = FactoryError("terminal_failed", "connection lost", EXIT_UNAVAILABLE)
            err.unconfirmed = True
            raise err

    monkeypatch.setattr(task_context, "opener", lambda ctx, prefer=None: CustomOpener())
    cli(capsys, "task", "claim", TASK)
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "claude")
    assert code == 5
    assert out["error"]["code"] == "launch_unconfirmed"
    assert out["error"]["message"].startswith("CustomTerm did not confirm the launch (connection lost);")
    [run] = runs.list_runs(store.root)
    assert run["status"] == "created"
    assert store.read_task(TASK)["attempts"][0]["run"] == run["id"]


def test_orphaned_claim_lock_without_task_record_is_recovered_on_claim(project, store, capsys):
    # Simulate a killed `task claim` after create_claim() and before update_task("claim").
    store.create_claim(TASK, 1)
    _, shown = cli(capsys, "task", "show", TASK)
    assert shown["data"]["state"] == "ready"

    code, out = cli(capsys, "task", "claim", TASK)
    assert code == 0, out
    assert store.read_task(TASK)["state"] == "in_progress"
    assert store.read_claim(TASK)["attempt"] == 1


def test_corrupted_orphaned_claim_lock_is_recovered_on_claim(project, store, capsys):
    store.root.mkdir(parents=True, exist_ok=True)
    (store.root / f"{TASK}.lock").write_text("{corrupt", encoding="utf-8")

    code, out = cli(capsys, "task", "claim", TASK)
    assert code == 0, out
    assert store.read_task(TASK)["state"] == "in_progress"


def test_corrupted_claim_lock_with_existing_task_returns_state_corrupted(project, store, capsys):
    cli(capsys, "task", "claim", TASK)
    (store.root / f"{TASK}.lock").write_text("{corrupt", encoding="utf-8")

    code, out = cli(capsys, "task", "claim", TASK)
    assert code != 0
    assert out["error"]["code"] == "state_corrupted"


