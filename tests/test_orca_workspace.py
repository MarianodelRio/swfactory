import json
import sys

import pytest
from conftest import TASK, cli, git, load_fixture, worktree_paths
from test_claim_launch import BRANCH
from test_finish import ready_to_finish as ready_to_finish  # noqa: F401
from test_integrate import merge, publish_merge, set_git
from test_publish import done as finished  # noqa: F401

from swfactory.adapters import orca
from swfactory.core.output import EXIT_PRECONDITION, EXIT_USAGE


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
    set_git(finished["repo"], cleanup=False)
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
    set_git(finished["repo"], cleanup=False)
    merge(finished, capsys)
    file = tmp_path / "from_yaml.py"
    file.write_text(f"open({str(tmp_path / 'yaml-ran')!r}, 'w').write('1')\n")
    command = f'"{sys.executable}" "{file}"'
    (finished["repo"].root / "orca.yaml").write_text(f"scripts:\n  archive: {json.dumps(command)}\n")
    assert cli(capsys, "task", "cleanup", TASK)[0] == 0
    assert (tmp_path / "yaml-ran").exists()


def test_a_failing_hook_keeps_the_workspace(finished, tmp_path, capsys):  # noqa: F811
    set_git(finished["repo"], cleanup=False)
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
    set_git(finished["repo"], cleanup=False)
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
    set_git(finished["repo"], cleanup=False)
    merge(finished, capsys)
    (finished["workspace"] / "scratch.txt").write_text("x")
    code, out = cli(capsys, "task", "cleanup", TASK)
    assert (code, out["error"]["code"]) == (EXIT_PRECONDITION, "workspace_not_clean")
    assert_kept(finished)


def test_keep_with_ignore_hook_failure_is_a_usage_error(finished, capsys):  # noqa: F811
    set_git(finished["repo"], cleanup=False)
    merge(finished, capsys)
    code, out = cli(capsys, "task", "cleanup", TASK, "--keep", "--ignore-hook-failure")
    assert (code, out["ok"]) == (EXIT_USAGE, False)
    assert_kept(finished)


def test_after_merge_a_failing_hook_keeps_the_workspace(finished, tmp_path, capsys):  # noqa: F811
    set_git(finished["repo"], cleanup=True)
    archive_hook(tmp_path, finished["repo"])
    branch = finished["store"].read_task(TASK)["workspace"]["branch"]
    git("merge", "-q", "--no-ff", "-m", "merge", branch, cwd=finished["repo"].root)
    code, out = cli(capsys, "status")
    assert code == 0, out
    assert any(f"the workspace of {TASK} was kept" in w and "archive hook" in w for w in out["warnings"])
    record = finished["store"].read_task(TASK)
    assert record["state"] == "done" and record["merged_at"]
    assert_kept(finished)


# --- golden: Orca call log for claim -> launch -> merge -> cleanup -----------------------------


def _normalize_orca_call(argv, main_root, worktree, run_id):
    """Replace dynamic paths and run id so the call log is a stable cross-platform snapshot."""
    out = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--command" and i + 1 < len(argv):
            cmd = argv[i + 1]
            assert f"--run {run_id}" in cmd.replace("'", "")
            out.extend(["--command", "<launcher>"])
            i += 2
            continue
        arg = arg.replace(str(worktree), "<wt>").replace(str(main_root), "<repo>")
        out.append(arg)
        i += 1
    return out


def test_claim_launch_merge_cleanup_orca_call_log(project, fake_orca, fake_gh, capsys, monkeypatch):
    from review_support import CHECKS, commit_work, prove

    from swfactory.app.task import landing

    monkeypatch.setattr(landing, "CI_GRACE_SECONDS", 0)
    (project.root / ".factory/config.toml").write_text(
        'schema_version = 1\n[review]\nmode = "never"\n[git]\ncleanup = false\n' + CHECKS
    )

    assert cli(capsys, "task", "claim", TASK)[0] == 0
    code, launched = cli(capsys, "task", "launch", TASK, "--agent", "claude")
    assert code == 0, launched
    run_id = launched["data"]["run"]

    commit_work(project)
    prove()
    code, finished_out = cli(capsys, "task", "finish", TASK, "--memory", "none")
    assert code == 0, finished_out
    code, published_out = publish_merge()
    assert code == 0, published_out
    worktree = project.root.parent.resolve() / "project-worktrees" / BRANCH
    import shutil
    shutil.rmtree(worktree / "tests/bookings/__pycache__", ignore_errors=True)
    code, cleaned_out = cli(capsys, "task", "cleanup", TASK)
    assert code == 0, cleaned_out
    snapshot = [_normalize_orca_call(c, project.root, worktree, run_id) for c in fake_orca.calls()]
    title = f"{TASK} · Add recurrence model and validation"
    assert snapshot == [
        ["--version"],
        ["status", "--json"],
        ["agent-context", "--json"],
        ["repo", "show", "--repo", "path:<repo>", "--json"],
        ["repo", "set", "--repo", "path:<repo>", "--external-worktree-visibility", "show", "--json"],
        ["worktree", "set", "--worktree", "path:<wt>", "--display-name", title,
         "--workspace-status", "in-progress",
         "--comment", f"launch the lead agent (swfactory task launch {TASK})", "--json"],
        ["terminal", "create", "--worktree", "path:<wt>", "--command", "<launcher>",
         "--title", f"{TASK} · lead", "--focus", "--json"],
        ["worktree", "set", "--worktree", "path:<wt>", "--display-name", title,
         "--workspace-status", "in-progress", "--comment", "lead agent claude working", "--json"],
        ["worktree", "set", "--worktree", "path:<wt>", "--display-name", title,
         "--workspace-status", "in-review", "--comment", "2/2 AC verified · to merge", "--json"],
        ["worktree", "set", "--worktree", "path:<wt>", "--display-name", title,
         "--workspace-status", "in-review", "--comment", "2/2 AC verified · PR #1 · to merge", "--json"],
        ["worktree", "set", "--worktree", "path:<wt>", "--pr", "1", "--json"],
        ["worktree", "set", "--worktree", "path:<wt>", "--display-name", title,
         "--workspace-status", "in-review", "--comment", "2/2 AC verified · PR #1 · to merge", "--json"],
        ["worktree", "set", "--worktree", "path:<wt>", "--pr", "1", "--json"],
        ["worktree", "set", "--worktree", "path:<wt>", "--display-name", title,
         "--workspace-status", "completed", "--comment", "2/2 AC verified · PR #1 · merged", "--json"],
    ]


# --- golden: doctor & init --plan JSON for Orca and terminal -----------------------------------


def test_doctor_orca_and_terminal_json(project, fake_orca, capsys):
    code, out = cli(capsys, "doctor")
    assert code == 0, out
    data = out["data"]
    assert data["orca"] == {
        "ok": True,
        "installed": True,
        "version": "1.4.244",
        "repo_registered": True,
        "external_worktrees_shown": False,
        "orca_skills_installed": True,
    }
    assert data["terminal"] == {"setting": "auto", "opener": "orca", "label": "Orca"}


def test_doctor_orca_down_with_auto_vs_orca_json(project, fake_orca, capsys):
    fake_orca.fail("status", code="runtime_unavailable", message="Orca is closed")
    code, out = cli(capsys, "doctor")
    assert code == 0, out
    assert out["data"]["orca"] == {
        "ok": False,
        "installed": True,
        "problem": "Orca is not running: orca status failed: Orca is closed. Open Orca.",
    }
    assert out["data"]["terminal"] == {"setting": "auto", "opener": "manual", "label": "your own terminal"}

    (project.root / ".factory/config.toml").write_text('schema_version = 1\n[terminal]\nopen = "orca"\n')
    code, out = cli(capsys, "doctor")
    assert code == 0, out
    assert out["data"]["terminal"]["setting"] == "orca"
    assert out["data"]["terminal"]["opener"] is None
    assert "Orca is closed" in out["data"]["terminal"]["problem"]


def test_init_plan_orca_and_terminal_json(project, fake_orca, capsys):
    fake_orca.respond_fixture("repo show", "repo-show-not-found", exit=1)
    skills = load_fixture("skills-installed")
    skills["result"]["skills"] = [s for s in skills["result"]["skills"] if s["name"] != "orca-cli"]
    fake_orca.respond("skills installed", skills)

    code, out = cli(capsys, "init", "--plan")
    assert code == 0, out
    data = out["data"]
    assert data["terminal"] == {"setting": "auto", "opener": "orca", "label": "Orca"}
    assert data["orca"] == [
        {"id": "repo-add", "command": ["repo", "add", "--path", str(project.root)]},
        {"id": "show-worktrees", "command": [
            "repo", "set", "--repo", f"path:{project.root}", "--external-worktree-visibility", "show"]},
        {"id": "skills-install", "command": ["skills", "install", "--skill", "orca-cli"], "global": True},
    ]


def test_init_plan_manual_terminal_skips_orca_actions(project, fake_orca, capsys):
    (project.root / ".factory/config.toml").write_text('schema_version = 1\n[terminal]\nopen = "manual"\n')
    code, out = cli(capsys, "init", "--plan")
    assert code == 0, out
    assert out["data"]["terminal"] == {"setting": "manual", "opener": "manual", "label": "your own terminal"}
    assert out["data"]["orca"] == []
