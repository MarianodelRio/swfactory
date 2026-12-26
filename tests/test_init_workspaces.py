"""`swfactory init` also updates the Factory skills of live task workspaces, whose branches started
from an older base: a lead relaunched there (rework, recover) reads its own branch's skills."""

from conftest import TASK, cli, git
from test_finish import ready_to_finish as ready_to_finish  # noqa: F401
from test_init import apply, plan
from test_publish import done as finished  # noqa: F401

from swfactory.core import file_policy

BUILD = ".claude/skills/factory-build/SKILL.md"
RETIRED = ".claude/skills/factory-implement/SKILL.md"


def old_skills(workspace):
    (workspace / BUILD).parent.mkdir(parents=True, exist_ok=True)
    (workspace / BUILD).write_text("old build skill\n")
    (workspace / RETIRED).parent.mkdir(parents=True, exist_ok=True)
    (workspace / RETIRED).write_text("old implement skill\n")
    git("add", "-A", ".claude", cwd=workspace)
    git("commit", "-q", "-m", "old skills", cwd=workspace)


def test_init_updates_and_commits_the_skills_of_a_task_workspace(finished, capsys):  # noqa: F811
    workspace = finished["workspace"]
    old_skills(workspace)
    before = git("rev-parse", "HEAD", cwd=workspace)
    reviews = cli(capsys, "task", "show", TASK)[1]["data"]["review_status"]
    data = plan(capsys)
    [item] = data["workspaces"]
    assert (item["id"], item["task"], item["state"]) == (f"workspace:{TASK}", TASK, "to_merge")
    assert BUILD in item["write"] and item["delete"] == [RETIRED]
    assert git("rev-parse", "HEAD", cwd=workspace) == before  # planning changes nothing
    applied = apply(capsys, data["plan_id"])
    [result] = applied["workspaces"]
    assert result["ok"] and result["task"] == TASK
    assert git("log", "-1", "--format=%s", cwd=workspace).startswith("Update the Factory skills")
    assert git("rev-parse", "HEAD~1", cwd=workspace) == before
    assert (workspace / BUILD).read_text() == (finished["repo"].root / BUILD).read_text()
    assert not (workspace / RETIRED).exists()
    assert git("status", "--porcelain", "--untracked-files=no", cwd=workspace) == ""
    assert plan(capsys)["workspaces"] == []  # up to date now
    assert reviews and cli(capsys, "task", "show", TASK)[1]["data"]["review_status"] == reviews  # still valid


def test_uncommitted_skill_changes_in_a_workspace_are_left_alone(finished, capsys):  # noqa: F811
    workspace = finished["workspace"]
    old_skills(workspace)
    (workspace / BUILD).write_text("the lead is editing this\n")
    data = plan(capsys)
    assert data["workspaces"] == []
    assert any(TASK in w and "uncommitted" in w for w in data["warnings"])


def test_an_excluded_workspace_is_not_touched(finished, capsys):  # noqa: F811
    workspace = finished["workspace"]
    old_skills(workspace)
    before = git("rev-parse", "HEAD", cwd=workspace)
    applied = apply(capsys, plan(capsys)["plan_id"], "--exclude", f"workspace:{TASK}")
    assert applied["workspaces"] == [] and git("rev-parse", "HEAD", cwd=workspace) == before


def test_the_factorys_own_files_never_make_a_review_stale():
    for path in (BUILD, ".agents/skills/factory-status/SKILL.md", ".codex/rules/factory.rules"):
        assert not file_policy.behavioral(path, {})
    assert file_policy.behavioral(".claude/skills/my-own-skill/SKILL.md", {})


def test_the_workspace_commit_is_in_the_language_of_the_artifacts(finished, capsys):  # noqa: F811
    workspace = finished["workspace"]
    old_skills(workspace)
    config = finished["repo"].root / ".factory" / "config.toml"
    config.write_text((config.read_text() if config.exists() else "") + '\n[language]\nartifacts = "es"\n')
    apply(capsys, plan(capsys)["plan_id"])
    assert git("log", "-1", "--format=%s", cwd=workspace).startswith("Actualiza las skills de la Factory")
