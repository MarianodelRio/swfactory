"""The commit status swfactory sets on what it publishes."""

import json
from pathlib import Path

from conftest import TASK, cli, git
from test_finish import ready_to_finish as ready_to_finish  # noqa: F401
from test_integrate import publish_merge
from test_publish import done as finished  # noqa: F401

from swfactory.adapters import github as swgithub
from swfactory.app.task import landing

MARK = {"name": "swfactory/evidence", "bucket": "pass"}


def statuses(fake_gh):
    path = fake_gh.state / "statuses.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_publishing_marks_the_commit_the_task_was_finished_on(finished, fake_gh, capsys):  # noqa: F811
    code, out = cli(capsys, "task", "publish", TASK)
    assert code == 0, out
    [mark] = statuses(fake_gh)
    assert mark["sha"] == git("rev-parse", "HEAD", cwd=finished["workspace"])
    assert (mark["state"], mark["context"]) == ("success", "swfactory/evidence")
    assert mark["description"] == "2/2 criteria, checks passed, reviewed"


def test_a_later_commit_is_not_marked(finished, fake_gh, capsys):  # noqa: F811
    finished["repo"].commit("late.txt", "x\n", "after finishing", cwd=finished["workspace"])
    assert cli(capsys, "task", "publish", TASK)[0] == 0
    assert statuses(fake_gh) == []


def test_a_mark_that_cannot_be_set_is_only_a_warning(finished, fake_gh, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setattr(swgithub, "set_evidence_status",
                        lambda *a: (_ for _ in ()).throw(swgithub.FactoryError("gh_failed", "HTTP 403", 1)))
    code, out = cli(capsys, "task", "publish", TASK)
    assert code == 0 and out["data"]["pull_request"]["number"] == 1
    assert any("HTTP 403" in w for w in out["warnings"])


def test_the_mark_is_not_taken_for_ci(finished, fake_gh, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setattr(landing, "CI_GRACE_SECONDS", 0)
    cli(capsys, "task", "publish", TASK)
    fake_gh.set_pr(1, checks=[MARK])
    assert swgithub.pr_checks(1, finished["repo"].root)["status"] == "none"
    finished["repo"].commit("late.txt", "x\n", "base moved")  # merged into the branch: a commit never tested
    git("push", "-q", "origin", "main", cwd=finished["repo"].root)
    monkeypatch.setattr("swfactory.app.task.execution.run_checks", lambda cwd, ctx: (
        {"passed": False, "checks": {"test": {"status": "failed"}}, "skipped": []}, []))
    _, out = publish_merge()
    assert not out["data"]["merged"] and "project checks do not pass" in out["data"]["next_step"]


def test_a_quick_change_is_marked_only_when_its_checks_hold(project, fake_gh, capsys, monkeypatch):
    monkeypatch.setattr("swfactory.app.task.execution.run_checks", lambda cwd, ctx: (
        {"passed": True, "checks": {"test": {"status": "passed"}}, "skipped": []}, []))

    def quick_change(number, name, checked):
        _, out = cli(capsys, "quick", "start", name)
        ws = Path(out["data"]["path"])
        sha = project.commit(f"{name}.txt", "1\n", name, cwd=ws)
        git("push", "-q", "-u", "origin", out["data"]["branch"], cwd=ws)
        if checked:
            cli(capsys, "quick", "check", number)
        cli(capsys, "quick", "finish", number, "--why", "Because.", "--pr", "7", "--review", "passed")
        return sha

    quick_change("1", "a", checked=False)
    assert statuses(fake_gh) == []  # never checked
    sha = quick_change("2", "b", checked=True)
    [mark] = statuses(fake_gh)
    assert (mark["sha"], mark["description"]) == (sha, "checks passed, reviewed")


def test_publishing_twice_marks_the_same_commit_once(finished, fake_gh, capsys):  # noqa: F811
    assert cli(capsys, "task", "publish", TASK)[0] == 0
    assert cli(capsys, "task", "publish", TASK)[0] == 0
    assert len(statuses(fake_gh)) == 1

