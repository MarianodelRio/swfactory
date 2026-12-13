import json
import sys

import pytest
from conftest import TASK, cli, git, load_fixture, worktree_paths
from test_claim_launch import BRANCH
from test_finish import ready_to_finish as ready_to_finish  # noqa: F401
from test_integrate import merge, set_git
from test_publish import done as finished  # noqa: F401

from swfactory import orca
from swfactory.output import EXIT_PRECONDITION, EXIT_USAGE


def test_show_external_worktrees_registers_the_repo_once_and_turns_visibility_on(repo, fake_orca):
    fake_orca.respond_fixture("repo show", "repo-show-not-found", exit=1)
    orca.show_external_worktrees(repo.root)
    assert fake_orca.calls() == [
        ["repo", "show", "--repo", f"path:{repo.root}", "--json"],
        ["repo", "add", "--path", str(repo.root), "--json"],
        ["repo", "set", "--repo", f"path:{repo.root}", "--external-worktree-visibility", "show", "--json"]]


def test_a_registered_repo_is_not_added_again(repo, fake_orca):
    orca.show_external_worktrees(repo.root)
    assert [c[:2] for c in fake_orca.calls()] == [["repo", "show"], ["repo", "set"]]


def test_visibility_is_not_set_again_when_it_already_shows(repo, fake_orca):
    shown = load_fixture("repo-show-with-base-ref")
    shown["result"]["repo"]["externalWorktreeVisibility"] = "show"
    fake_orca.respond("repo show", shown)
    orca.show_external_worktrees(repo.root)
    assert [c[:2] for c in fake_orca.calls()] == [["repo", "show"]]


def test_cards_and_pull_requests_use_path_selectors(repo, fake_orca):
    orca.update_card(repo.root, "CHG-0012-01", "T", "in_progress", "next")
    orca.link_pull_request(repo.root, 7)
    assert [c[c.index("--worktree") + 1] for c in fake_orca.calls() if c[:2] == ["worktree", "set"]] == [
        f"path:{repo.root}", f"path:{repo.root}"]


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


HOOK_OUTPUT = "dropdb: connection refused password=hunter2secret"


def archive_hook(tmp_path, repo, code=1):
    """Configure an archive hook that prints `HOOK_OUTPUT` and ends with `code`."""
    file = tmp_path / "archive.py"
    file.write_text(f"import sys\nprint({HOOK_OUTPUT!r})\nopen({str(tmp_path / 'archived')!r}, 'w').write('1')\n"
                    f"sys.exit({code})\n")
    command = f'"{sys.executable}" "{file}"'
    config = repo.root / ".factory/config.toml"
    config.write_text(config.read_text() + f"\n[workspace]\narchive = {json.dumps(command)}\n")


def assert_kept(finished):  # noqa: F811
    assert finished["workspace"].exists()
    assert git("branch", "--list", BRANCH, cwd=finished["repo"].root) != ""
    assert not finished["store"].read_task(TASK).get("cleanup")


def test_cleanup_runs_the_archive_hook_with_the_environment_then_removes(finished, tmp_path, capsys):  # noqa: F811
    merge(finished, capsys)
    archive_hook(tmp_path, finished["repo"], code=0)
    code, out = cli(capsys, "task", "cleanup", TASK)
    assert code == 0, out
    assert (tmp_path / "archived").exists()
    assert not finished["workspace"].exists()
    assert "archive_hook_failed" not in out["data"]
    assert git("branch", "--list", BRANCH, cwd=finished["repo"].root) == ""


def test_cleanup_without_a_hook_just_removes_the_worktree(finished, capsys):  # noqa: F811
    merge(finished, capsys)
    code, out = cli(capsys, "task", "cleanup", TASK)
    assert code == 0, out
    assert not finished["workspace"].exists()
    assert finished["workspace"].resolve() not in worktree_paths(finished["repo"].root)


def test_the_archive_hook_may_come_from_orca_yaml(finished, tmp_path, capsys):  # noqa: F811
    merge(finished, capsys)
    file = tmp_path / "from_yaml.py"
    file.write_text(f"open({str(tmp_path / 'yaml-ran')!r}, 'w').write('1')\n")
    command = f'"{sys.executable}" "{file}"'
    (finished["repo"].root / "orca.yaml").write_text(f"scripts:\n  archive: {json.dumps(command)}\n")
    assert cli(capsys, "task", "cleanup", TASK)[0] == 0
    assert (tmp_path / "yaml-ran").exists()


def test_a_failing_hook_keeps_the_workspace(finished, tmp_path, capsys):  # noqa: F811
    merge(finished, capsys)
    archive_hook(tmp_path, finished["repo"])
    code, out = cli(capsys, "task", "cleanup", TASK)
    assert (code, out["error"]["code"]) == (EXIT_PRECONDITION, "archive_hook_failed")
    message = out["error"]["message"]
    assert "--ignore-hook-failure" in message
    assert "dropdb: connection refused" in message
    assert "hunter2secret" not in str(out)
    assert_kept(finished)


def test_ignore_hook_failure_removes_it_and_warns(finished, tmp_path, capsys):  # noqa: F811
    merge(finished, capsys)
    archive_hook(tmp_path, finished["repo"])
    code, out = cli(capsys, "task", "cleanup", TASK, "--ignore-hook-failure")
    assert code == 0, out
    assert out["data"]["archive_hook_failed"] is True
    assert any("archive hook" in w and "dropdb" in w for w in out["warnings"])
    assert "hunter2secret" not in str(out)
    assert not finished["workspace"].exists()
    assert git("branch", "--list", BRANCH, cwd=finished["repo"].root) == ""
    assert finished["store"].read_task(TASK)["cleanup"] == "done"


def test_ignore_hook_failure_without_a_failure_reports_nothing(finished, capsys):  # noqa: F811
    merge(finished, capsys)
    code, out = cli(capsys, "task", "cleanup", TASK, "--ignore-hook-failure")
    assert code == 0, out
    assert not finished["workspace"].exists()
    assert "archive_hook_failed" not in out["data"]
    assert not any("hook" in w for w in out["warnings"])


def test_a_workspace_with_uncommitted_files_is_not_removed(finished, capsys):  # noqa: F811
    merge(finished, capsys)
    (finished["workspace"] / "scratch.txt").write_text("x")
    code, out = cli(capsys, "task", "cleanup", TASK)
    assert (code, out["error"]["code"]) == (EXIT_PRECONDITION, "workspace_not_clean")
    assert_kept(finished)


def test_keep_with_ignore_hook_failure_is_a_usage_error(finished, capsys):  # noqa: F811
    merge(finished, capsys)
    code, out = cli(capsys, "task", "cleanup", TASK, "--keep", "--ignore-hook-failure")
    assert (code, out["ok"]) == (EXIT_USAGE, False)
    assert_kept(finished)


def test_after_merge_a_failing_hook_keeps_the_workspace(finished, tmp_path, capsys):  # noqa: F811
    set_git(finished["repo"], cleanup="always")
    archive_hook(tmp_path, finished["repo"])
    branch = finished["store"].read_task(TASK)["workspace"]["branch"]
    git("merge", "-q", "--no-ff", "-m", "merge", branch, cwd=finished["repo"].root)
    code, out = cli(capsys, "status")
    assert code == 0, out
    assert any(f"the workspace of {TASK} was kept" in w and "archive hook" in w for w in out["warnings"])
    record = finished["store"].read_task(TASK)
    assert record["state"] == "done" and record["merged_at"]
    assert_kept(finished)
