from pathlib import Path

import pytest
from conftest import TASK, cli, git, load_fixture
from test_claim_launch import BRANCH, orca_calls
from test_finish import ready_to_finish as ready_to_finish  # noqa: F401
from test_integrate import merge, set_git
from test_publish import done as finished  # noqa: F401

from swfactory import orca
from swfactory.output import EXIT_PRECONDITION, EXIT_UNAVAILABLE, EXIT_USAGE, FactoryError


def test_create_workspace(repo, fake_orca):
    workspace = orca.create_workspace("CHG-0012-01", "main", repo.root)
    assert workspace["branch"] == "user/CHG-0012-01"
    assert Path(workspace["path"]).name == "CHG-0012-01"
    assert workspace["id"].endswith("::" + workspace["path"])
    call = fake_orca.calls()[-1]
    assert call[:2] == ["worktree", "create"]
    assert call[call.index("--repo") + 1] == f"path:{repo.root}"
    assert call[call.index("--name") + 1] == "CHG-0012-01"
    assert call[call.index("--base-branch") + 1] == "main"
    assert "--agent" not in call
    assert "--no-parent" in call


def test_create_workspace_failure(repo, fake_orca):
    fake_orca.fail("worktree create", code="worktree_create_failed")
    with pytest.raises(FactoryError) as exc:
        orca.create_workspace("CHG-0012-01", "main", repo.root)
    assert exc.value.exit_code == EXIT_UNAVAILABLE


def test_workspace_exists(repo, fake_orca):
    workspace = orca.create_workspace("CHG-0012-01", "main", repo.root)
    assert orca.workspace_exists(workspace["id"]) is True
    fake_orca.respond_fixture("worktree show", "worktree-show-not-found", exit=1)
    assert orca.workspace_exists(workspace["id"]) is False


def test_workspace_exists_other_errors_propagate(repo, fake_orca):
    fake_orca.fail("worktree show", code="runtime_unavailable")
    with pytest.raises(FactoryError):
        orca.workspace_exists("repo::/x")


def test_open_terminal_sends_exact_arguments(repo, fake_orca):
    handle = orca.open_terminal("id:repo::/w", "12.1 · lead", ["/bin/swfactory", "agent", "run", "--run", "r-1"])
    assert handle == load_fixture("terminal-create")["result"]["terminal"]["handle"]
    command = "exec /bin/swfactory agent run --run r-1" if not orca.system.WINDOWS \
        else "& '/bin/swfactory' 'agent' 'run' '--run' 'r-1'"
    assert fake_orca.calls() == [["terminal", "create", "--worktree", "id:repo::/w", "--command", command,
                                  "--title", "12.1 · lead", "--focus", "--json"]]


def test_command_line_quotes_for_each_shell():
    argv = ["/opt/my tools/swfactory", "agent", "run", "--run", "it's"]
    assert orca.command_line(argv, windows=False) == "exec '/opt/my tools/swfactory' agent run --run 'it'\"'\"'s'"
    assert orca.command_line(argv, windows=True) == \
        "& '/opt/my tools/swfactory' 'agent' 'run' '--run' 'it''s'"


def test_open_terminal_failure_is_reported(repo, fake_orca):
    fake_orca.fail("terminal create", code="runtime_unavailable", message="no window")
    with pytest.raises(orca.OrcaError) as exc:
        orca.open_terminal("path:/x", "t", ["swfactory"])
    assert exc.value.orca_code == "runtime_unavailable" and "no window" in exc.value.message


def test_open_terminal_without_a_handle_is_an_error(repo, fake_orca):
    fake_orca.respond("terminal create", {"id": "x", "ok": True, "result": {}})
    with pytest.raises(orca.OrcaError) as exc:
        orca.open_terminal("path:/x", "t", ["swfactory"])
    assert exc.value.orca_code is None  # nothing is known: the caller must not assume it failed


def test_focus_terminal_switches(repo, fake_orca):
    orca.focus_terminal("term_1")
    assert fake_orca.calls() == [["terminal", "switch", "--terminal", "term_1", "--json"]]


def test_remove_workspace_sends_exact_arguments(repo, fake_orca):
    workspace = orca.create_workspace("CHG-0012-14", "main", repo.root)
    orca.remove_workspace(workspace["id"])
    # The default removal is never forced and never waives a failing archive hook.
    assert fake_orca.calls()[-1] == ["worktree", "rm", "--worktree", f"id:{workspace['id']}", "--run-hooks", "--json"]


def test_remove_workspace_failure_is_reported(repo, fake_orca):
    workspace = orca.create_workspace("CHG-0012-15", "main", repo.root)
    fake_orca.fail("worktree rm", code="worktree_remove_failed", message="cannot remove the worktree")
    with pytest.raises(FactoryError) as exc:
        orca.remove_workspace(workspace["id"])
    assert "worktree rm" in str(exc.value)


HOOK_OUTPUT = "dropdb: connection refused password=hunter2secret"


def removals(fake_orca):
    return orca_calls(fake_orca, "worktree rm")


def workspace_id(finished):  # noqa: F811
    return finished["store"].read_task(TASK)["workspace"]["orca_id"]


def refuse_removal(fake_orca):
    (fake_orca.state / "archive-hook-fails").write_text(HOOK_OUTPUT)


def assert_kept(finished):  # noqa: F811
    assert finished["workspace"].exists()
    assert git("branch", "--list", BRANCH, cwd=finished["repo"].root) != ""
    assert not finished["store"].read_task(TASK).get("cleanup")


def test_cleanup_runs_the_archive_hooks(finished, fake_orca, capsys):  # noqa: F811
    merge(finished, capsys)
    orca_id = workspace_id(finished)
    code, out = cli(capsys, "task", "cleanup", TASK)
    assert code == 0, out
    assert removals(fake_orca) == [["worktree", "rm", "--worktree", f"id:{orca_id}", "--run-hooks", "--json"]]
    assert "archive_hook_failed" not in out["data"]


def test_cleanup_waits_for_a_slow_archive_hook(repo, monkeypatch):
    seen = {}

    def run(args, cwd=None, timeout=None):
        seen["timeout"] = timeout
        return {"removed": True}

    monkeypatch.setattr(orca, "run", run)
    assert orca.remove_workspace("repo::/w") is None
    assert seen["timeout"] >= 300  # Orca gives the hook 120s and Git another 180s


def test_a_failing_hook_keeps_the_workspace(finished, fake_orca, capsys):  # noqa: F811
    merge(finished, capsys)
    refuse_removal(fake_orca)
    code, out = cli(capsys, "task", "cleanup", TASK)
    assert (code, out["error"]["code"]) == (EXIT_PRECONDITION, "archive_hook_failed")
    message = out["error"]["message"]
    assert "--ignore-hook-failure" in message
    assert "dropdb: connection refused" in message
    assert "hunter2secret" not in str(out)
    assert_kept(finished)


def test_other_removal_errors_are_not_reported_as_a_hook_failure(finished, fake_orca, capsys):  # noqa: F811
    merge(finished, capsys)
    fake_orca.fail("worktree rm", code="worktree_remove_failed")
    code, out = cli(capsys, "task", "cleanup", TASK)
    assert (code, out["error"]["code"]) == (EXIT_UNAVAILABLE, "orca_failed")
    assert_kept(finished)


def test_ignore_hook_failure_removes_it_and_warns(finished, fake_orca, capsys):  # noqa: F811
    merge(finished, capsys)
    orca_id = workspace_id(finished)
    refuse_removal(fake_orca)
    code, out = cli(capsys, "task", "cleanup", TASK, "--ignore-hook-failure")
    assert code == 0, out
    assert removals(fake_orca) == [["worktree", "rm", "--worktree", f"id:{orca_id}", "--run-hooks",
                           "--allow-failed-archive-hook", "--json"]]
    assert out["data"]["archive_hook_failed"] is True
    assert any("archive hook" in w and "dropdb" in w for w in out["warnings"])
    assert "hunter2secret" not in str(out)
    assert git("branch", "--list", BRANCH, cwd=finished["repo"].root) == ""
    assert finished["store"].read_task(TASK)["cleanup"] == "done"


def test_ignore_hook_failure_without_a_failure_reports_nothing(finished, fake_orca, capsys):  # noqa: F811
    merge(finished, capsys)
    code, out = cli(capsys, "task", "cleanup", TASK, "--ignore-hook-failure")
    assert code == 0, out
    assert not finished["workspace"].exists()
    assert "archive_hook_failed" not in out["data"]
    assert not any("hook" in w for w in out["warnings"])


def test_keep_with_ignore_hook_failure_is_a_usage_error(finished, fake_orca, capsys):  # noqa: F811
    merge(finished, capsys)
    code, out = cli(capsys, "task", "cleanup", TASK, "--keep", "--ignore-hook-failure")
    assert (code, out["ok"]) == (EXIT_USAGE, False)
    assert removals(fake_orca) == []
    assert_kept(finished)


def test_after_merge_a_failing_hook_keeps_the_workspace(finished, fake_orca, capsys):  # noqa: F811
    set_git(finished["repo"], cleanup="always")
    refuse_removal(fake_orca)
    branch = finished["store"].read_task(TASK)["workspace"]["branch"]
    git("merge", "-q", "--no-ff", "-m", "merge", branch, cwd=finished["repo"].root)
    code, out = cli(capsys, "status")
    assert code == 0, out
    assert any(f"the workspace of {TASK} was kept" in w and "archive hook" in w for w in out["warnings"])
    record = finished["store"].read_task(TASK)
    assert record["state"] == "done" and record["merged_at"]
    assert_kept(finished)
