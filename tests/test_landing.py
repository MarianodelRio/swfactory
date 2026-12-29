"""Landing a pull request: what is merged is what was tested, on top of the base as it is. Real Git
repositories (a clone of a bare remote) and the fake `gh`; the clock is fake, sleeping only moves it."""

import contextlib
import re

import pytest
from conftest import TASK, cli, git
from test_finish import ready_to_finish as ready_to_finish  # noqa: F401
from test_integrate import publish_merge, set_git
from test_publish import done as finished  # noqa: F401

from swfactory.adapters import git as gitmod
from swfactory.adapters import git as swgit
from swfactory.adapters import github as swgithub
from swfactory.app.task import landing
from swfactory.board import daemon as board_daemon
from swfactory.core.output import FactoryError
from swfactory.store import locks

GREEN = [{"name": "test", "bucket": "pass"}]
RED = [{"name": "test", "bucket": "fail"}]
RUNNING = [{"name": "test", "bucket": "pending"}]


class Clock:
    """Stands for the `time` module of `landing`; `on_sleep` runs at each sleep (the world moving)."""

    def __init__(self):
        self.now = 0.0
        self.slept = []
        self.on_sleep = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds
        if self.on_sleep:
            self.on_sleep.pop(0)()


@pytest.fixture
def clock(monkeypatch):
    fake = Clock()
    monkeypatch.setattr(landing, "time", fake)
    monkeypatch.setattr(landing, "CI_GRACE_SECONDS", 0)
    return fake


class Env:
    def __init__(self, repo, work, state, fake_gh):
        self.repo, self.work, self.state, self.gh = repo, work, state, fake_gh

    def move_base(self, path="base.txt", content="base\n"):
        """Someone else merges a commit into the base on the remote."""
        sha = self.repo.commit(path, content, f"base: {path}")
        git("push", "-q", "origin", "main", cwd=self.repo.root)
        return sha

    def head(self):
        return git("rev-parse", "HEAD", cwd=self.work)

    def remote_branch(self):
        return git("ls-remote", "origin", "refs/heads/feature", cwd=self.repo.root).split()[0]

    def merges(self):
        return [c for c in self.gh.calls() if c[:2] == ["pr", "merge"]]

    def land(self, **over):
        args = {"branch": "feature", "worktree": self.work, "number": 1, "minutes": 0, "base": "main",
                "main_checkout": self.repo.root, "state_root": self.state, "task_id": "CHG-1-01"}
        return landing.land(**{**args, **over})


@pytest.fixture
def env(repo, fake_gh, tmp_path, clock):
    work = repo.add_worktree("feature")
    repo.commit("feature.txt", "feature\n", "feature work", cwd=work)
    git("push", "-q", "-u", "origin", "feature", cwd=work)
    swgithub.pr_create("main", "feature", "title", "body", repo.root)
    fake_gh.set_pr(1, checks=GREEN)
    return Env(repo, work, tmp_path / "state", fake_gh)


def test_not_behind_merges_the_tested_commit_without_touching_the_branch(env):
    head = env.head()
    result = env.land()
    assert (result.merged, result.reason, result.updated) == (True, None, None)
    assert result.ci["status"] == "passed"
    assert env.head() == head and env.remote_branch() == head
    assert env.merges() == [["pr", "merge", "1", "--merge", "--match-head-commit", head]]


def test_behind_merges_the_base_in_pushes_and_waits_for_the_new_commit(env):
    base = env.move_base()
    old = env.head()
    result = env.land()
    new = env.head()
    assert new != old and result.updated == new
    assert git("merge-base", "--is-ancestor", base, new, cwd=env.work) == ""
    assert (env.work / "base.txt").read_text() == "base\n"
    assert env.remote_branch() == new  # pushed, never forced
    assert git("rev-list", "--count", f"{old}..{new}", cwd=env.work) == "2"  # the base's commit and the merge
    assert result.merged and env.merges()[0][-1] == new
    assert env.gh.prs()[0]["merged_sha"] == new


def test_the_green_checks_of_the_old_commit_are_not_trusted(env, clock):
    env.move_base()
    env.gh.set_pr(1, head_sha=env.head())  # GitHub still shows the commit before the update
    result = env.land()
    assert not result.merged and env.merges() == []
    assert result.ci["status"] == "pending" and "pushed commit" in result.ci["pending"][0]
    assert "CI is still running" in result.reason and "--wait-ci" in result.reason
    env.gh.set_pr(1, head_sha=None)  # GitHub catches up: publishing again resumes
    result = env.land()
    assert result.merged and result.updated is None  # nothing left to merge in


def test_waits_until_github_sees_the_pushed_commit(env, clock):
    env.move_base()
    env.gh.set_pr(1, head_sha=env.head())
    clock.on_sleep.append(lambda: env.gh.set_pr(1, head_sha=None))
    result = env.land(minutes=5)
    assert result.merged and clock.slept == [30]


def test_red_after_the_update_is_not_merged(env):
    env.move_base()
    env.gh.set_pr(1, checks=RED)
    result = env.land()
    assert not result.merged and env.merges() == []
    assert result.ci["failed"] == ["test"] and "CI failed" in result.reason
    assert result.updated == env.head() == env.remote_branch()  # the update stays: it is the tested commit


def test_a_conflict_leaves_the_worktree_exactly_as_it_was(env):
    env.repo.commit("shared.txt", "mine\n", "my change", cwd=env.work)
    git("push", "-q", "origin", "feature", cwd=env.work)
    env.move_base("shared.txt", "theirs\n")
    head, remote = env.head(), env.remote_branch()
    result = env.land()
    assert not result.merged and result.conflicts == ["shared.txt"] and result.updated is None
    assert "swfactory task update CHG-1-01" in result.reason and "shared.txt" in result.reason
    assert env.head() == head and env.remote_branch() == remote
    assert git("status", "--porcelain", cwd=env.work) == ""
    assert not swgit.ref_exists("MERGE_HEAD", env.work)
    assert (env.work / "shared.txt").read_text() == "mine\n"
    assert env.merges() == []


def test_no_ci_runs_the_project_checks_after_merging_the_base(env):
    env.move_base()
    env.gh.set_pr(1, checks=[])
    folders = []

    def checks(folder):
        folders.append((folder, (folder / "base.txt").exists()))
        return {"passed": True, "checks": {"test": {"status": "passed"}}}

    result = env.land(checks=checks)
    assert result.merged and folders == [(env.work, True)]  # they ran on the merged result


def test_no_ci_and_failing_checks_are_not_merged(env):
    env.move_base()
    env.gh.set_pr(1, checks=[])

    def checks(folder):
        return {"passed": False, "checks": {"lint": {"status": "passed"}, "test": {"status": "failed"}}}

    result = env.land(checks=checks)
    assert not result.merged and env.merges() == []
    assert "do not pass (test)" in result.reason and "publish again" in result.reason


def test_no_ci_and_nothing_merged_in_behaves_as_before(env):
    env.gh.set_pr(1, checks=[])
    calls = []
    result = env.land(proven=env.head(), checks=lambda folder: calls.append(folder))
    assert result.merged and calls == []


def test_no_ci_a_second_try_does_not_merge_what_failed_the_first_time(env):
    env.move_base()
    env.gh.set_pr(1, checks=[])
    finished_at = env.head()
    results = [False, False, True]

    def checks(folder):
        return {"passed": results[0], "checks": {"test": {"status": "passed" if results.pop(0) else "failed"}}}

    assert not env.land(proven=finished_at, checks=checks).merged  # it merged the base in and pushed
    assert not env.land(proven=finished_at, checks=checks).merged  # nothing left to merge in: still not proven
    assert env.merges() == []
    assert env.land(proven=finished_at, checks=checks).merged and results == []


def test_no_ci_the_checks_run_on_the_commit_that_is_merged(env):
    env.gh.set_pr(1, checks=[])
    (env.work / "feature.txt").write_text("edited\n")
    result = env.land(checks=lambda folder: {"passed": True, "checks": {}})
    assert not result.merged and "uncommitted changes" in result.reason
    git("checkout", "-q", "--", ".", cwd=env.work)
    assert "worktree is missing" in env.land(worktree=None, checks=lambda folder: {}).reason


def test_a_dirty_worktree_is_not_updated(env):
    env.move_base()
    (env.work / "feature.txt").write_text("edited\n")
    head = env.head()
    result = env.land()
    assert not result.merged and env.merges() == []
    assert "uncommitted changes (feature.txt)" in result.reason
    assert env.head() == head and (env.work / "feature.txt").read_text() == "edited\n"


def test_a_worktree_in_the_middle_of_a_merge_gives_a_clear_reason(env):
    env.move_base()
    merge_head = env.work / git("rev-parse", "--git-path", "MERGE_HEAD", cwd=env.work)
    merge_head.write_text(env.head() + "\n")  # as a killed merge leaves it
    result = env.land()
    assert not result.merged and "middle of a merge" in result.reason and env.merges() == []


def test_a_missing_worktree_or_another_branch_is_refused(env):
    env.move_base()
    assert "worktree is missing" in env.land(worktree=env.work / "gone").reason
    assert "worktree is missing" in env.land(worktree=None).reason
    git("checkout", "-q", "-b", "other", cwd=env.work)
    result = env.land()
    assert "is on other, not feature" in result.reason and env.merges() == []


def test_a_running_verify_of_the_task_stops_the_update(env):
    env.move_base()
    with locks.task_verify(env.state, "CHG-1-01"):
        result = env.land()
    assert not result.merged and "verify of CHG-1-01 is already running" in result.reason


def test_the_local_base_ahead_of_origin_is_not_merged_in(env):
    env.repo.commit("private.txt", "mine\n", "unpushed commit on the local main")
    result = env.land()
    assert result.merged and result.updated is None
    assert not (env.work / "private.txt").exists()
    assert swgit.is_ancestor(env.remote_branch(), "origin/main", env.repo.root) is False


def test_the_base_moving_during_the_wait_goes_round_again(env, clock):
    env.gh.set_pr(1, checks=[RUNNING, GREEN, GREEN])
    clock.on_sleep.append(lambda: env.move_base())
    result = env.land(minutes=5)
    assert result.merged and result.updated == env.head() == env.remote_branch()
    assert (env.work / "base.txt").exists()
    assert env.merges() == [["pr", "merge", "1", "--merge", "--match-head-commit", env.head()]]


def test_the_base_moving_after_the_deadline_is_not_merged(env, monkeypatch):
    real = landing._wait_for_ci
    calls = 0

    def moves_after(*args):
        nonlocal calls
        calls += 1
        answer = real(*args)
        if calls == 2:  # after the under-turn wait, not the pre-wait
            env.move_base()
        return answer

    monkeypatch.setattr(landing, "_wait_for_ci", moves_after)
    result = env.land()
    assert not result.merged and env.merges() == []
    assert "origin/main moved meanwhile" in result.reason


def test_the_pr_is_merged_only_if_its_head_is_still_the_tested_commit(env, monkeypatch):
    real = landing._wait_for_ci
    calls = 0

    def pushed_meanwhile(*args):
        nonlocal calls
        calls += 1
        answer = real(*args)
        if calls == 2:  # after the under-turn wait, right before pr_merge
            env.gh.set_pr(1, head_sha="0" * 40)
        return answer

    monkeypatch.setattr(landing, "_wait_for_ci", pushed_meanwhile)
    result = env.land()
    assert not result.merged and "could not be merged" in result.reason and "Head branch was modified" in result.reason
    assert env.merges()[0][-1] == env.head()


def test_the_turn_taken_without_waiting_names_the_holder(env, clock):
    with locks.landing_turn(env.state, "CHG-9-02"):
        result = env.land()
    assert not result.merged and "CHG-9-02" in result.reason and "only one is merged" in result.reason
    assert env.merges() == [] and not clock.slept


def test_the_turn_taken_waits_for_it_up_to_the_minutes(env, clock):
    with contextlib.ExitStack() as stack:
        stack.enter_context(locks.landing_turn(env.state, "CHG-9-02"))
        result = env.land(minutes=1)
    assert not result.merged and "CHG-9-02" in result.reason
    assert clock.slept == [landing.TURN_POLL_SECONDS] * 12


def test_the_turn_is_taken_once_the_holder_ends(env, clock):
    stack = contextlib.ExitStack()
    stack.enter_context(locks.landing_turn(env.state, "CHG-9-02"))
    clock.on_sleep.append(stack.close)
    result = env.land(minutes=1)
    assert result.merged and clock.slept == [landing.TURN_POLL_SECONDS]


def test_the_turn_is_released_when_it_ends(env):
    env.land()
    with locks.landing_turn(env.state, "someone") as (held, _):
        assert held


def test_the_wait_is_one_total_for_the_turn_and_the_ci(env, clock):
    env.move_base()  # behind the base: takes the turn path rather than pre-waiting
    env.gh.set_pr(1, checks=RUNNING)
    stack = contextlib.ExitStack()
    stack.enter_context(locks.landing_turn(env.state, "CHG-9-02"))
    clock.on_sleep.append(stack.close)
    result = env.land(minutes=1)  # 5 s for the turn, 55 s for the CI
    assert not result.merged and sum(clock.slept) == 60 and clock.slept[0] == landing.TURN_POLL_SECONDS


def test_publish_merges_the_base_into_a_task_and_reports_it(finished, fake_gh, capsys, clock):  # noqa: F811
    repo = finished["repo"]
    set_git(repo, cleanup=False)  # keep the workspace to look at what was merged into it
    assert cli(capsys, "task", "publish", TASK)[0] == 0
    fake_gh.set_pr(1, checks=GREEN)
    repo.commit("base.txt", "base\n", "base moved")
    git("push", "-q", "origin", "main", cwd=repo.root)
    code, out = publish_merge()
    assert code == 0, out
    assert (out["data"]["merged"], out["data"]["state"]) == (True, "done")
    assert (finished["workspace"] / "base.txt").exists()
    assert any("base was merged into" in w for w in out["warnings"])


def _status_row(capsys):
    code, out = cli(capsys, "status", "--full")
    assert code == 0, out
    return next(row for row in out["data"]["tasks"] if row["id"] == TASK)


def test_publish_reports_the_conflicting_files_and_leaves_the_task_to_merge(
    finished, fake_gh, fake_orca, capsys, clock, tmp_path, monkeypatch  # noqa: F811
):
    monkeypatch.setattr(board_daemon, "start", lambda *args: {"running": True})
    repo, work = finished["repo"], finished["workspace"]
    shared = git("diff", "--name-only", "main...HEAD", cwd=work).split()[0]
    assert cli(capsys, "task", "publish", TASK)[0] == 0
    fake_gh.set_pr(1, checks=GREEN)
    repo.commit(shared, "theirs\n", "base moved")
    git("push", "-q", "origin", "main", cwd=repo.root)
    code, out = publish_merge()
    assert code == 0, out
    assert (out["data"]["merged"], out["data"]["state"]) == (False, "to_merge")
    assert out["data"]["conflicts"] == [shared]
    assert f"swfactory task update {TASK}" in out["data"]["next_step"]
    assert git("status", "--porcelain", cwd=work) == ""
    row = _status_row(capsys)
    assert row["why"]["code"] == "merge_failed"
    assert (row["card"]["state"], row["card"]["button"], row["card"]["notify"]) == ("Stopped", None, True)
    assert row["card"]["cause"] == f"The merge failed: conflicts in {shared}."
    code, out = cli(capsys, "task", "merge", TASK)  # asking again forgets the failure
    assert code == 0 and out["data"]["merge_requested"] is True, out
    assert _status_row(capsys)["why"]["code"] != "merge_failed"

    code, out = cli(capsys, "task", "update", TASK)  # what it said: resolve, commit and publish again
    assert code == 0 and f"swfactory task publish {TASK}" in out["data"]["next"]
    (work / shared).write_text("both\n", encoding="utf-8")
    git("commit", "-qam", "Merge main", cwd=work)
    code, out = publish_merge()
    assert code == 0 and out["data"]["review_of_incoming"]["started"] is True, out
    _complete_incoming_review(finished, tmp_path, out["data"]["review_of_incoming"]["run"], verdict="pass")
    code, out = publish_merge()
    assert code == 0 and out["data"]["merged"], out


def test_a_commit_added_after_the_review_is_not_merged_automatically(finished, fake_gh, capsys, clock):  # noqa: F811
    repo, work = finished["repo"], finished["workspace"]
    assert cli(capsys, "task", "publish", TASK)[0] == 0
    fake_gh.set_pr(1, checks=GREEN)
    repo.commit("late.txt", "late\n", "one more thing", cwd=work)
    code, out = publish_merge()
    assert code == 0, out
    assert (out["data"]["merged"], out["data"]["state"]) == (False, "to_merge")
    assert "1 commit(s) were added after" in out["data"]["next_step"] and "task rework" in out["data"]["next_step"]


def _published_for_merge(finished, fake_gh, capsys, checks):  # noqa: F811
    assert cli(capsys, "task", "publish", TASK)[0] == 0
    fake_gh.set_pr(1, checks=checks)


def _base_moves(repo, path):
    repo.commit(path, "X = 1\n", f"base: {path}")
    git("push", "-q", "origin", "main", cwd=repo.root)


def _merge_base_by_hand(work):
    git("fetch", "-q", "origin", cwd=work)
    git("merge", "-q", "--no-edit", "origin/main", cwd=work)


def _checks_commit(finished):  # noqa: F811
    return finished["store"].read_task(TASK)["checks"]["commit"]


def _merges(fake_gh):
    return [c for c in fake_gh.calls() if c[:2] == ["pr", "merge"]]


@pytest.mark.parametrize("after_update", ["local", "ci"])
def test_publish_verifies_a_base_merged_by_hand_unless_ci_confirms_it(
    finished, fake_gh, capsys, clock, after_update  # noqa: F811
):
    repo, work = finished["repo"], finished["workspace"]
    _published_for_merge(finished, fake_gh, capsys, GREEN)
    config = repo.root / ".factory" / "config.toml"
    config.write_text(config.read_text() + f'\n[verify]\nafter_update = "{after_update}"\n')
    store = finished["store"]  # `after_update` is about `ci = true` checks
    runs = [{**run, "ci": True} for run in store.read_task(TASK)["verification_runs"]]
    store.update_task(TASK, lambda state: {**state, "verification_runs": runs}, "x")
    before = _checks_commit(finished)
    _base_moves(repo, "src/unrelated.py")
    _merge_base_by_hand(work)
    head = git("rev-parse", "HEAD", cwd=work)
    code, out = publish_merge()
    assert code == 0 and out["data"]["merged"] is True, out
    assert _checks_commit(finished) == (head if after_update == "local" else before)


def test_a_failed_verify_of_a_base_merged_by_hand_stops_the_merge(finished, fake_gh, capsys, clock):  # noqa: F811
    repo, work = finished["repo"], finished["workspace"]
    _published_for_merge(finished, fake_gh, capsys, GREEN)
    _base_moves(repo, "src/broken.py")
    _merge_base_by_hand(work)
    config = repo.root / ".factory" / "config.toml"
    text = config.read_text()
    fails = """'python -c "import os, sys; sys.exit(os.path.exists(\\"src/broken.py\\"))"'"""
    broken = re.sub(r"(?ms)^\[checks\]\n.*?(?=^\[|\Z)", lambda _: f"[checks]\ntest = {fails}\n\n", text)
    assert broken != text
    config.write_text(broken)
    for _ in range(2):  # and the next try says the same, it is not left unable to verify
        code, out = publish_merge()
        assert code == 0 and (out["data"]["merged"], out["data"]["reason"]) == (False, "verify_failed"), out
        assert f"swfactory task rework {TASK}" in out["data"]["next_step"]
    assert _merges(fake_gh) == []
    config.write_text(text)  # once it passes, `task verify` and publish merge it
    assert cli(capsys, "task", "verify", TASK)[0] == 0
    code, out = publish_merge()
    assert code == 0 and out["data"]["merged"] is True, out


def test_publish_does_not_verify_a_worktree_with_uncommitted_changes(finished, fake_gh, capsys, clock):  # noqa: F811
    repo, work = finished["repo"], finished["workspace"]
    _published_for_merge(finished, fake_gh, capsys, GREEN)
    _base_moves(repo, "src/unrelated.py")
    _merge_base_by_hand(work)
    (work / "src" / "unrelated.py").write_text("X = 2\n", encoding="utf-8")
    code, out = publish_merge()
    assert code == 0 and (out["data"]["merged"], out["data"]["reason"]) == (False, "verify_needed"), out
    assert _merges(fake_gh) == []


def test_publish_waits_for_a_verify_that_is_already_running(finished, fake_gh, capsys, clock):  # noqa: F811
    repo, work = finished["repo"], finished["workspace"]
    _published_for_merge(finished, fake_gh, capsys, GREEN)
    _base_moves(repo, "src/unrelated.py")
    _merge_base_by_hand(work)
    with locks.task_verify(finished["store"].root, TASK), pytest.raises(FactoryError) as raised:
        publish_merge()
    assert raised.value.code == "verify_running"
    assert _merges(fake_gh) == []


def test_a_base_merged_by_hand_while_publishing_is_not_merged(
    finished, fake_gh, capsys, clock, monkeypatch  # noqa: F811
):
    repo, work = finished["repo"], finished["workspace"]
    _published_for_merge(finished, fake_gh, capsys, GREEN)
    wait, waited = landing._wait_for_ci, []

    def meanwhile(*args):
        answer = wait(*args)
        if not waited:
            _base_moves(repo, "src/unrelated.py")
            _merge_base_by_hand(work)
            git("push", "-q", cwd=work)
        waited.append(1)
        return answer

    monkeypatch.setattr(landing, "_wait_for_ci", meanwhile)
    code, out = publish_merge()
    assert code == 0 and (out["data"]["merged"], out["data"]["reason"]) == (False, "verify_needed"), out
    assert [c for c in fake_gh.calls() if c[:2] == ["pr", "merge"]] == []


def test_the_base_merged_by_publish_itself_is_left_to_the_ci(finished, fake_gh, capsys, clock):  # noqa: F811
    _published_for_merge(finished, fake_gh, capsys, RUNNING)
    _base_moves(finished["repo"], "src/unrelated.py")
    code, out = publish_merge()  # merges the base in; its CI is still running
    assert code == 0 and out["data"]["reason"] == "ci_pending", out
    fake_gh.set_pr(1, checks=GREEN)
    code, out = publish_merge()
    assert code == 0 and out["data"]["merged"] is True, out


def test_gate_stops_merge_with_tip_after_update_and_ci(env):
    env.move_base()
    seen = []

    def gate(tip):
        seen.append(tip)
        return "review of incoming code required"

    result = env.land(gate=gate)
    assert not result.merged
    assert result.reason == "review of incoming code required"
    assert result.commit == env.head() == seen[0]
    assert result.updated == env.head()
    assert result.ci["status"] == "passed"
    assert env.merges() == []


def _task_also_changed(monkeypatch, *paths):
    """Make `paths` count among the files the task changed, so a base change to them overlaps."""
    real = gitmod.changed_files
    monkeypatch.setattr(gitmod, "changed_files", lambda base, cwd: [*real(base, cwd), *paths])


def _complete_incoming_review(done_env, tmp_path, run_id, verdict="pass", findings=()):
    import json

    from review_support import report_data

    from swfactory.app import task_context
    from swfactory.app.review import reviews

    ctx = task_context.Context(done_env["repo"].root, done_env["store"])
    run = next(r for r in done_env["store"].read_task(TASK)["review_runs"] if r["id"] == run_id)
    path = tmp_path / f"{run_id}.json"
    path.write_text(json.dumps(report_data(run, findings, verdict)))
    reviews.complete(TASK, run_id, path, ctx)


def test_incoming_overlap_stops_merge_and_starts_delta_review_and_republish_merges(
    finished, fake_gh, fake_orca, capsys, clock, tmp_path, monkeypatch  # noqa: F811
):
    _task_also_changed(monkeypatch, "pyproject.toml")
    repo, store = finished["repo"], finished["store"]
    assert cli(capsys, "task", "publish", TASK)[0] == 0
    fake_gh.set_pr(1, checks=GREEN)
    # 1. Commit on main changes a file the task changed -> publish does not merge, starts delta review of incoming
    repo.commit("pyproject.toml", "[project]\nname = 'x'\n", "bump dep")
    git("push", "-q", "origin", "main", cwd=repo.root)
    code, out = publish_merge()
    assert code == 0, out
    data = out["data"]
    assert (data["merged"], data["state"]) == (False, "to_merge")
    roi = data["review_of_incoming"]
    assert roi["incoming"] == ["pyproject.toml"]
    assert roi["started"] is True and roi["run"]
    assert "pyproject.toml" in data["next_step"] and "publish again when it passes" in data["next_step"]
    run = next(r for r in store.read_task(TASK)["review_runs"] if r["id"] == roi["run"])
    assert run["delta"]["incoming"] == ["pyproject.toml"]
    assert [c for c in fake_gh.calls() if c[:2] == ["pr", "merge"]] == []

    # 3. After the review of what came in passes, publishing again merges
    _complete_incoming_review(finished, tmp_path, roi["run"], verdict="pass")
    code, out = publish_merge()
    assert code == 0, out
    assert (out["data"]["merged"], out["data"]["state"]) == (True, "done")
    assert len([c for c in fake_gh.calls() if c[:2] == ["pr", "merge"]]) == 1


def test_incoming_readme_typo_merges_without_review(finished, fake_gh, capsys, clock):  # noqa: F811
    repo = finished["repo"]
    assert cli(capsys, "task", "publish", TASK)[0] == 0
    fake_gh.set_pr(1, checks=GREEN)
    repo.commit("README.md", "fixed typo\n", "docs: typo")
    git("push", "-q", "origin", "main", cwd=repo.root)
    code, out = publish_merge()
    assert code == 0, out
    assert (out["data"]["merged"], out["data"]["state"]) == (True, "done")
    assert "review_of_incoming" not in out["data"]


def test_incoming_unrelated_module_merges_without_review(finished, fake_gh, capsys, clock):  # noqa: F811
    repo = finished["repo"]
    assert cli(capsys, "task", "publish", TASK)[0] == 0
    fake_gh.set_pr(1, checks=GREEN)
    repo.commit("src/unrelated.py", "X = 1\n", "unrelated module")
    git("push", "-q", "origin", "main", cwd=repo.root)
    code, out = publish_merge()
    assert code == 0, out
    assert (out["data"]["merged"], out["data"]["state"]) == (True, "done")
    assert "review_of_incoming" not in out["data"]


def test_second_incoming_change_while_review_open_asks_for_second_review_and_publish_twice_is_idempotent(
    finished, fake_gh, fake_orca, capsys, clock, tmp_path, monkeypatch  # noqa: F811
):
    _task_also_changed(monkeypatch, "pyproject.toml", "config/runtime.ini")
    repo, store = finished["repo"], finished["store"]
    assert cli(capsys, "task", "publish", TASK)[0] == 0
    fake_gh.set_pr(1, checks=GREEN)

    # First incoming change: pyproject.toml
    repo.commit("pyproject.toml", "[project]\nname = 'x'\n", "bump dep")
    git("push", "-q", "origin", "main", cwd=repo.root)
    code, out = publish_merge()
    assert code == 0, out
    first_run_id = out["data"]["review_of_incoming"]["run"]
    assert out["data"]["review_of_incoming"]["incoming"] == ["pyproject.toml"]

    # 4. While that review is open, another commit on main changes config/runtime.ini
    repo.commit("config/runtime.ini", "[app]\ndebug = false\n", "runtime setting")
    git("push", "-q", "origin", "main", cwd=repo.root)

    # First review passes (at the first updated commit)
    _complete_incoming_review(finished, tmp_path, first_run_id, verdict="pass")

    # Publish with CI green does not merge: asks again for a review of ONLY the second change
    code, out = publish_merge()
    assert code == 0, out
    assert (out["data"]["merged"], out["data"]["state"]) == (False, "to_merge")
    roi2 = out["data"]["review_of_incoming"]
    assert roi2["incoming"] == ["config/runtime.ini"]
    assert roi2["run"] != first_run_id
    run2 = next(r for r in store.read_task(TASK)["review_runs"] if r["id"] == roi2["run"])
    assert run2["delta"]["incoming"] == ["config/runtime.ini"]

    # 5. Once second review passes, publishing twice: one merge, second returns already_merged
    _complete_incoming_review(finished, tmp_path, roi2["run"], verdict="pass")
    code, out = publish_merge()
    assert code == 0, out
    assert (out["data"]["merged"], out["data"]["state"]) == (True, "done")
    assert len([c for c in fake_gh.calls() if c[:2] == ["pr", "merge"]]) == 1

    code, out = publish_merge()
    assert code == 0, out
    assert out["data"]["merged"] is True
    assert out["data"]["already_merged"] is True
    assert out["data"]["state"] == "done"
    assert any("PR #1 was already merged" in w for w in out["warnings"])
    assert len([c for c in fake_gh.calls() if c[:2] == ["pr", "merge"]]) == 1


def test_review_off_gets_no_gate(finished, fake_gh, capsys, clock):  # noqa: F811
    repo, store = finished["repo"], finished["store"]
    cfg_path = repo.root / ".factory" / "config.toml"
    cfg_path.write_text(cfg_path.read_text() + '\n[review]\nmode = "never"\n' if cfg_path.exists()
                        else '[review]\nmode = "never"\n')
    store.update_task(TASK, lambda s: {**s, "review_runs": [], "reviews": []}, "clear")
    assert cli(capsys, "task", "publish", TASK)[0] == 0
    fake_gh.set_pr(1, checks=GREEN)
    repo.commit("pyproject.toml", "[project]\nname = 'x'\n", "bump dep")
    git("push", "-q", "origin", "main", cwd=repo.root)
    code, out = publish_merge()
    assert code == 0, out
    assert (out["data"]["merged"], out["data"]["state"]) == (True, "done")


def test_reviews_start_on_to_merge_with_nothing_new_is_refused(finished, capsys):  # noqa: F811
    from swfactory.app import task_context
    from swfactory.app.review import reviews
    from swfactory.core.output import FactoryError

    ctx = task_context.Context(finished["repo"].root, finished["store"])
    with pytest.raises(FactoryError) as exc_info:
        reviews.start(TASK, None, ctx)
    assert exc_info.value.code == "invalid_transition"
    assert "nothing new to review" in exc_info.value.message


def test_pending_ci_on_up_to_date_branch_does_not_hold_turn_and_other_task_merges(env, clock, tmp_path):
    """AC1 & AC2: A waits for pending CI without holding landing_turn; B merges meanwhile; A then
    updates from base, waits for CI on the new commit, and merges only that commit."""
    # Set up task B on its own branch and PR
    work_b = env.repo.add_worktree("feature-b")
    env.repo.commit("b.txt", "b\n", "work b", cwd=work_b)
    git("push", "-q", "-u", "origin", "feature-b", cwd=work_b)
    swgithub.pr_create("main", "feature-b", "B", "body", env.repo.root)

    env.gh.set_pr(1, checks=[RUNNING, GREEN, GREEN])  # A: pending during pre-wait, then green after B merges
    env.gh.set_pr(2, checks=GREEN)

    b_result = {}

    def during_a_wait():
        # While A is waiting for CI, landing_turn is free so B can publish and merge
        b_result["res"] = landing.land(
            branch="feature-b", worktree=work_b, number=2, minutes=0, base="main",
            main_checkout=env.repo.root, state_root=env.state, task_id="CHG-1-02",
        )
        # B's PR merged on GitHub -> base moves forward on origin/main
        env.move_base("b.txt", "b\n")

    clock.on_sleep.append(during_a_wait)
    a_head_before = env.head()
    a_result = env.land(minutes=5)

    assert b_result["res"].merged is True
    assert a_result.merged is True
    assert a_result.updated is not None and a_result.updated != a_head_before
    assert (env.work / "b.txt").exists()
    assert env.merges()[-1] == ["pr", "merge", "1", "--merge", "--match-head-commit", a_result.updated]


def test_red_ci_during_pre_wait_returns_blocker_without_taking_turn(env, monkeypatch):
    """AC3: red CI during pre-wait returns the blocker without ever taking landing.lock."""
    taken = []
    real_turn = locks.landing_turn

    @contextlib.contextmanager
    def spy_turn(state_root, who):
        taken.append(who)
        with real_turn(state_root, who) as res:
            yield res

    monkeypatch.setattr(locks, "landing_turn", spy_turn)
    env.gh.set_pr(1, checks=RED)
    result = env.land(minutes=5)
    assert not result.merged
    assert "CI failed" in result.reason
    assert taken == []


def test_wait_ci_zero_pending_reports_ci_running_even_when_turn_held(env):
    """AC4: with --wait-ci 0, a pending PR reports 'CI is still running' rather than 'another task
    is being merged', while a green PR still reports the turn holder."""
    with locks.landing_turn(env.state, "CHG-9-02"):
        env.gh.set_pr(1, checks=RUNNING)
        pending_res = env.land(minutes=0)
        assert not pending_res.merged
        assert "CI is still running" in pending_res.reason
        assert "CHG-9-02" not in pending_res.reason

        env.gh.set_pr(1, checks=GREEN)
        green_res = env.land(minutes=0)
        assert not green_res.merged
        assert "CHG-9-02" in green_res.reason and "only one is merged" in green_res.reason


def test_verify_of_another_task_runs_while_publish_waits_for_ci(env, clock):
    """AC5: a verify lock of another task can be acquired while publish waits for CI."""
    env.gh.set_pr(1, checks=[RUNNING, GREEN])
    other_verify_acquired = []

    def acquire_other_verify():
        with locks.task_verify(env.state, "CHG-1-02"):
            other_verify_acquired.append(True)

    clock.on_sleep.append(acquire_other_verify)
    result = env.land(minutes=5)
    assert result.merged is True
    assert other_verify_acquired == [True]
