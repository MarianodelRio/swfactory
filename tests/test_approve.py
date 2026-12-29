import json
import re
import subprocess

import pytest
import yaml
from conftest import CHANGE, DESIGN, FOLDER, cli, git
from launcher_support import make_run

from swfactory.cli.dispatch import main
from swfactory.store import runs


@pytest.fixture
def project(repo, fake_orca, monkeypatch):
    monkeypatch.chdir(repo.root)
    folder = repo.root / FOLDER
    folder.mkdir(parents=True)
    (folder / "design.md").write_text(DESIGN)
    return repo


def committed_files(repo):
    return git("show", "--name-only", "--format=", "HEAD", cwd=repo.root).splitlines()


def test_approve_on_base_branch_commits_only_the_change(project, capsys):
    project.commit("src/app.py", "x = 1\n", "app")
    (project.root / "src/app.py").write_text("x = 2\n")  # unstaged change
    (project.root / "staged.txt").write_text("staged\n")
    git("add", "staged.txt", cwd=project.root)  # staged change
    head = git("rev-parse", "HEAD", cwd=project.root)

    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "apruebo CHG-0012")
    assert code == 0, out
    assert git("rev-parse", "HEAD~1", cwd=project.root) == head
    assert sorted(committed_files(project)) == [f"{FOLDER}/approval.json", f"{FOLDER}/design.md",
                                                f"{FOLDER}/tasks.yaml"]
    status = subprocess.run(["git", "status", "--porcelain"], cwd=project.root, capture_output=True,
                            text=True).stdout.splitlines()
    assert " M src/app.py" in status
    assert "A  staged.txt" in status

    approval = json.loads((project.root / FOLDER / "approval.json").read_text())
    assert approval["change"] == CHANGE
    assert approval["design_digest"] == out["data"]["digest"]
    assert approval["approved_by"] == "person@example.com"
    assert approval["method"] == "chat"
    assert approval["message"] == "apruebo CHG-0012"
    assert approval["approved_at"].endswith("Z")
    tasks = yaml.safe_load((project.root / FOLDER / "tasks.yaml").read_text())
    assert tasks["change"] == CHANGE
    assert tasks["design_digest"] == approval["design_digest"]
    assert [t["id"] for t in tasks["tasks"]] == ["CHG-0012-01", "CHG-0012-02"]
    assert out["data"]["commit"] == git("rev-parse", "HEAD", cwd=project.root)


def test_approve_refuses_a_design_that_moved_since_it_was_shown(project, capsys):
    head = git("rev-parse", "HEAD", cwd=project.root)
    shown = cli(capsys, "design", "show", CHANGE)[1]["data"]["digest"]
    design_file = project.root / FOLDER / "design.md"
    design_file.write_text(DESIGN + "\nEdited since.\n")

    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "approve CHG-0012", "--digest", shown)
    assert code == 3 and out["error"]["code"] == "design_changed", out
    assert out["error"]["next"] == "read the design again, then approve"
    assert git("rev-parse", "HEAD", cwd=project.root) == head
    assert not (project.root / FOLDER / "approval.json").exists()

    current = cli(capsys, "design", "show", CHANGE)[1]["data"]["digest"]
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "approve CHG-0012", "--digest", current)
    assert code == 0, out


def test_approve_typed_in_a_terminal_refuses_a_design_edited_while_typing(project, capsys, monkeypatch):
    def typed() -> str:
        (project.root / FOLDER / "design.md").write_text(DESIGN + "\nEdited while typing.\n")
        return CHANGE

    monkeypatch.setattr("swfactory.cli.design.stdin_is_terminal", lambda: True)
    monkeypatch.setattr("builtins.input", typed)
    code, out = cli(capsys, "design", "approve", CHANGE)
    assert code == 3 and out["error"]["code"] == "design_changed", out


def test_approve_keeps_the_brief_and_only_warns_when_it_is_missing(project, capsys):
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "apruebo CHG-0012")
    assert code == 0 and not any("brief" in w for w in out["warnings"])
    stored = yaml.safe_load((project.root / FOLDER / "tasks.yaml").read_text())["tasks"]
    assert stored[0]["brief"] == "Add the rule. Read src/bookings/model.py first.\n"

    (project.root / FOLDER / "design.md").write_text(re.sub(r"  brief: .*\n(    .*\n)?", "", DESIGN))
    code, out = cli(capsys, "design", "register", CHANGE)
    assert code == 0 and sum("no brief" in w for w in out["warnings"]) == 2
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "apruebo CHG-0012")
    assert code == 0 and sum("no brief" in w for w in out["warnings"]) == 2
    assert "brief" not in yaml.safe_load((project.root / FOLDER / "tasks.yaml").read_text())["tasks"][0]


def test_approve_pushes_the_approval_commit(project, capsys):
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "approve CHG-0012")
    assert code == 0, out
    assert out["warnings"] == []
    assert git("rev-parse", "origin/main", cwd=project.root) == git("rev-parse", "HEAD", cwd=project.root)


def test_approve_never_pushes_the_persons_own_commits(project, capsys):
    project.commit("src/app.py", "x = 1\n", "unpushed work")
    origin = git("rev-parse", "origin/main", cwd=project.root)
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "approve CHG-0012")
    assert code == 0, out
    assert git("rev-parse", "origin/main", cwd=project.root) == origin
    assert any("other unpushed commits" in w for w in out["warnings"])


def test_approve_on_another_branch_is_refused(project, capsys):
    git("checkout", "-q", "-b", "feature", cwd=project.root)
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "apruebo CHG-0012")
    assert code == 3
    assert out["error"]["code"] == "not_on_base_branch"
    assert "main" in out["error"]["message"]
    assert not (project.root / FOLDER / "approval.json").exists()


def test_base_branch_refusal_from_a_task_worktree_points_to_the_main_checkout(project, capsys, monkeypatch):
    project.commit(f"{FOLDER}/design.md", DESIGN, "design")
    worktree = project.add_worktree("task")
    monkeypatch.chdir(worktree)
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "apruebo CHG-0012")
    assert code == 3
    assert out["error"]["code"] == "not_on_base_branch"
    message = out["error"]["message"]
    assert str(project.root.resolve()) in message
    assert "'main'" in message
    assert "person" in message
    assert f"swfactory design approve {CHANGE}" in message
    assert "git switch" not in message
    assert not (worktree / FOLDER / "approval.json").exists()
    assert not (project.root / FOLDER / "approval.json").exists()


def test_base_branch_refusal_on_the_main_checkout_says_git_switch(project, capsys):
    git("checkout", "-q", "-b", "feature", cwd=project.root)
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "apruebo CHG-0012")
    assert code == 3
    assert "run `git switch main`" in out["error"]["message"]


@pytest.mark.parametrize("message", [
    "apruebo CHG 12", "apruebo CHG-12", "CHG12", "chg-12", "CHG-012", "CHG_12", "apruebo CHG-0012", "Approve CHG-12.",
])
def test_explicit_message_accepts_the_id_written_loosely(project, capsys, message):
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", message)
    assert code == 0, out


@pytest.mark.parametrize("message", [
    "approve CHG-12.1", "approve CHG 12.1", "approve CHG-0012.1", "approve CHG-121", "approve CHG-1",
    "approve CHG - 12", "approve XCHG-12", "approve 12",
])
def test_explicit_message_refuses_other_ids(project, capsys, message):
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", message)
    assert code == 3
    assert out["error"]["code"] == "approval_not_explicit"
    assert not (project.root / FOLDER / "approval.json").exists()


@pytest.mark.parametrize("message", ["vale", "sí", "yes", "apruebo CHG-0013", ""])
def test_message_must_name_the_change(project, capsys, message):
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", message)
    assert code == 3
    assert out["error"]["code"] == "approval_not_explicit"
    assert not (project.root / FOLDER / "approval.json").exists()


def test_failing_pre_commit_hook_leaves_nothing_approved(project, capsys):
    hook = project.root / ".git/hooks/pre-commit"
    hook.write_text("#!/bin/sh\necho 'hook says no' >&2\nexit 1\n")
    hook.chmod(0o755)
    head = git("rev-parse", "HEAD", cwd=project.root)
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "apruebo CHG-0012")
    assert code == 3
    assert out["error"]["code"] == "commit_failed"
    assert "hook says no" in out["error"]["message"]
    assert git("rev-parse", "HEAD", cwd=project.root) == head
    assert not (project.root / FOLDER / "approval.json").exists()
    assert not (project.root / FOLDER / "tasks.yaml").exists()
    assert (project.root / FOLDER / "design.md").read_text() == DESIGN
    assert git("diff", "--cached", "--name-only", cwd=project.root) == ""
    _, shown = cli(capsys, "design", "show", CHANGE)
    assert shown["data"]["state"] == "awaiting_approval"


def test_interactive_approval(project, capsys, monkeypatch):
    monkeypatch.setattr("swfactory.cli.design.stdin_is_terminal", lambda: True)
    monkeypatch.setattr("builtins.input", lambda: "CHG-0012")
    code = main(["design", "approve", CHANGE])
    assert code == 0
    approval = json.loads((project.root / FOLDER / "approval.json").read_text())
    assert approval["method"] == "terminal"
    assert approval["message"] == "CHG-0012"


def test_interactive_wrong_id_is_refused(project, capsys, monkeypatch):
    monkeypatch.setattr("swfactory.cli.design.stdin_is_terminal", lambda: True)
    monkeypatch.setattr("builtins.input", lambda: "CHG-0021")
    assert main(["design", "approve", CHANGE]) == 3
    assert "approval_not_confirmed" in capsys.readouterr().err
    assert not (project.root / FOLDER / "approval.json").exists()


def test_invalid_design_cannot_be_approved(project, capsys):
    (project.root / FOLDER / "design.md").write_text(DESIGN.replace("complexity: normal", "complexity: x"))
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "apruebo CHG-0012")
    assert code == 3
    assert out["error"]["code"] == "design_invalid"


def test_already_approved(project, capsys):
    cli(capsys, "design", "approve", CHANGE, "--message", "apruebo CHG-0012")
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "apruebo CHG-0012")
    assert code == 3
    assert out["error"]["code"] == "already_approved"


def test_orca_unavailable_does_not_block_approval(project, capsys, fake_orca):
    fake_orca.fail("repo show", code="repo_not_found")  # the base branch comes from Git, not from Orca
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "apruebo CHG-0012")
    assert code == 0, out


def test_reject(project, capsys):
    code, out = cli(capsys, "design", "reject", CHANGE, "--reason", "Out of scope this quarter")
    assert code == 0, out
    rejection = json.loads((project.root / FOLDER / "rejection.json").read_text())
    assert rejection["change"] == CHANGE
    assert rejection["reason"] == "Out of scope this quarter"
    assert rejection["method"] == "chat"
    assert rejection["rejected_by"] == "person@example.com"
    assert "message" not in rejection
    assert sorted(committed_files(project)) == [f"{FOLDER}/design.md", f"{FOLDER}/rejection.json"]
    _, shown = cli(capsys, "design", "show", CHANGE)
    assert shown["data"]["state"] == "rejected"
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "apruebo CHG-0012")
    assert out["error"]["code"] == "change_rejected"


def test_reject_needs_base_branch(project, capsys):
    git("checkout", "-q", "-b", "feature", cwd=project.root)
    code, out = cli(capsys, "design", "reject", CHANGE, "--reason", "no")
    assert code == 3
    assert not (project.root / FOLDER / "rejection.json").exists()


def test_reapproval_after_edit_replaces_files(project, capsys):
    cli(capsys, "design", "approve", CHANGE, "--message", "apruebo CHG-0012")
    edited = DESIGN.replace("Weekly recurrence.", "Weekly and monthly recurrence.")
    (project.root / FOLDER / "design.md").write_text(edited)
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "apruebo CHG-0012 otra vez")
    assert code == 0, out
    approval = json.loads((project.root / FOLDER / "approval.json").read_text())
    assert approval["message"] == "apruebo CHG-0012 otra vez"
    assert subprocess.run(["git", "diff", "--quiet", "HEAD"], cwd=project.root).returncode == 0


def test_interactive_needs_a_terminal(project, capsys, monkeypatch):
    monkeypatch.setattr("swfactory.cli.design.stdin_is_terminal", lambda: False)
    code = main(["design", "approve", CHANGE, "--json"])
    assert code == 3
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "approval_not_confirmed"


def test_failed_commit_keeps_what_the_person_had_staged(project, capsys):
    project.commit(f"{FOLDER}/design.md", DESIGN, "draft design")
    staged = DESIGN.replace("Weekly recurrence.", "Weekly recurrence (staged).")
    (project.root / FOLDER / "design.md").write_text(staged)
    git("add", f"{FOLDER}/design.md", cwd=project.root)
    hook = project.root / ".git/hooks/pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "apruebo CHG-0012")
    assert out["error"]["code"] == "commit_failed"
    assert git("diff", "--cached", "--name-only", cwd=project.root) == f"{FOLDER}/design.md"
    assert git("show", f":{FOLDER}/design.md", cwd=project.root) == staged.strip()


def test_a_remote_orca_does_not_block_approval(project, capsys, monkeypatch):
    monkeypatch.setenv("ORCA_PAIRING_CODE", "orca://pair?x")
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "apruebo CHG-0012")
    assert code == 0, out


# --- Commit messages in `[language] artifacts` ---


def set_language(repo, language):
    (repo.root / ".factory" / "config.toml").write_text(f'[language]\nartifacts = "{language}"\n')


def last_subject(repo):
    return git("log", "-1", "--format=%s", cwd=repo.root)


@pytest.mark.parametrize(("language", "subject"), [
    ("en", "Approve CHG-0012"), ("fr", "Approve CHG-0012"), ("es", "Aprueba CHG-0012"),
    ("es-ES", "Aprueba CHG-0012"), ("Spanish", "Aprueba CHG-0012"), ("español", "Aprueba CHG-0012"),
])
def test_the_approval_commit_follows_the_language(project, capsys, language, subject):
    set_language(project, language)
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "apruebo CHG-0012")
    assert code == 0, out
    assert last_subject(project) == subject


@pytest.mark.parametrize(("language", "subject"), [("en", "Reject CHG-0012"), ("es", "Rechaza CHG-0012")])
def test_the_rejection_commit_follows_the_language(project, capsys, language, subject):
    set_language(project, language)
    code, out = cli(capsys, "design", "reject", CHANGE, "--reason", "no")
    assert code == 0, out
    assert last_subject(project) == subject


def start_critique(capsys, verdict=None, *blockers, project=None, too_fast=False):
    assert cli(capsys, "design", "critique", "start", CHANGE)[0] == 0
    if verdict:
        if project is not None and not too_fast:
            from datetime import UTC, datetime, timedelta
            path = project.root / ".factory/state/critiques" / f"{CHANGE}.json"
            stored = json.loads(path.read_text())
            old = datetime.now(UTC) - timedelta(minutes=2)
            stored["rounds"][-1]["started_at"] = old.strftime("%Y-%m-%dT%H:%M:%SZ")
            path.write_text(json.dumps(stored))
        extra = [arg for b in blockers for arg in ("--blocker", b)]
        assert cli(capsys, "design", "critique", "result", CHANGE, "--verdict", verdict, *extra)[0] == 0


def test_nothing_approves_while_the_critique_runs(project, capsys, monkeypatch):
    start_critique(capsys)
    head = git("rev-parse", "HEAD", cwd=project.root)
    for extra in ([], ["--confirm-critique"]):
        code, out = cli(capsys, "design", "approve", CHANGE, "--message", "approve CHG-0012", *extra)
        assert (code, out["error"]["code"]) == (3, "critique_running")
    monkeypatch.setattr("swfactory.cli.design.stdin_is_terminal", lambda: True)
    monkeypatch.setattr("builtins.input", lambda: pytest.fail("asked for the id while the critique runs"))
    code, out = cli(capsys, "design", "approve", CHANGE, "--confirm-critique")
    assert (code, out["error"]["code"]) == (3, "critique_running")
    assert git("rev-parse", "HEAD", cwd=project.root) == head and not (project.root / FOLDER / "approval.json").exists()


def test_a_running_round_counts_even_if_an_older_one_saw_this_version(project, capsys):
    start_critique(capsys, "pass", project=project)
    (project.root / FOLDER / "design.md").write_text(DESIGN + "\nAn edit.\n")
    start_critique(capsys)
    (project.root / FOLDER / "design.md").write_text(DESIGN)  # back to the version the first round passed
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "approve CHG-0012")
    assert (code, out["error"]["code"]) == (3, "critique_running")


def test_a_round_whose_designer_is_gone_does_not_hold_the_approval(project, capsys, monkeypatch):
    run = make_run(project.root / ".factory" / "state", project.root, role="designer")
    monkeypatch.setenv("SWFACTORY_RUN", run["id"])
    start_critique(capsys)
    monkeypatch.delenv("SWFACTORY_RUN")
    runs.update(project.root / ".factory" / "state", run["id"], lambda r: r.update(status="finished"))
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "approve CHG-0012")
    assert code == 0, out


def test_approving_lists_the_open_blockers(project, capsys):
    start_critique(capsys, "blockers", "no rollback path", "AC-02 proves nothing")
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "approve CHG-0012")
    assert (code, out["error"]["code"]) == (3, "critique_unconfirmed")
    details = " | ".join(out["error"]["details"])
    assert "2 blockers" in details and "no rollback path" in details and "AC-02 proves nothing" in details


def test_approving_after_editing_the_reviewed_design_warns(project, capsys):
    start_critique(capsys, "pass")
    (project.root / FOLDER / "design.md").write_text(DESIGN + "\nAn edit.\n")
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "approve CHG-0012")
    assert (code, out["error"]["code"]) == (3, "critique_unconfirmed")
    assert "reviewed version was another" in out["error"]["details"][0]


def test_a_passed_or_missing_critique_approves_as_today(project, capsys):
    start_critique(capsys, "pass", project=project)
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "approve CHG-0012")
    assert code == 0, out
    approval = json.loads((project.root / FOLDER / "approval.json").read_text())
    assert approval["critique"] == {"status": "reviewed", "round": "C1", "verdict": "pass"}
    assert approval["confirmed_over_warning"] is False


def test_approving_a_too_fast_critique_asks_to_confirm(project, capsys):
    start_critique(capsys, "pass", project=project, too_fast=True)
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "approve CHG-0012")
    assert (code, out["error"]["code"]) == (3, "critique_unconfirmed")
    assert "no critic could have read the design in that time" in out["error"]["details"][0]
    code, out = cli(capsys, "design", "approve", CHANGE, "--message", "approve CHG-0012", "--confirm-critique")
    assert code == 0, out
    approval = json.loads((project.root / FOLDER / "approval.json").read_text())
    assert approval["critique"] == {"status": "reviewed", "round": "C1", "verdict": "pass"}
    assert approval["confirmed_over_warning"] is True


def test_terminal_approval_prints_the_warnings_before_asking(project, capsys, monkeypatch):
    start_critique(capsys, "blockers", "no rollback path")
    monkeypatch.setattr("swfactory.cli.design.stdin_is_terminal", lambda: True)
    monkeypatch.setattr("builtins.input", lambda: CHANGE)
    code, out = cli(capsys, "design", "approve", CHANGE)
    assert (code, out["error"]["code"]) == (3, "critique_unconfirmed")
    code = main(["design", "approve", CHANGE, "--confirm-critique", "--json"])
    captured = capsys.readouterr()
    assert code == 0 and "no rollback path" in captured.err and f"Type {CHANGE}" in captured.err
