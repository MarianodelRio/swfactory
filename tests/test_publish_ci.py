"""swfactory reads the PR's CI: `publish` never merges on red or pending checks, and `task show`
reports the CI status of a published task."""

import json

import pytest
from conftest import TASK, cli, show
from test_finish import ready_to_finish as ready_to_finish  # noqa: F401
from test_integrate import publish_merge
from test_publish import done as finished  # noqa: F401

from swfactory.app.task import landing

GREEN = [{"name": "test", "bucket": "pass"}, {"name": "docs", "bucket": "skipping"}]
RED = [{"name": "test", "bucket": "fail"}, {"name": "lint", "bucket": "pass"}]
RUNNING = [{"name": "test", "bucket": "pending"}, {"name": "lint", "bucket": "pass"}]


class Clock:
    """Stands for the `time` module: sleeping only moves the clock."""

    def __init__(self):
        self.now = 0.0
        self.slept = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    fake = Clock()
    monkeypatch.setattr(landing, "time", fake)
    return fake


@pytest.fixture
def opened(finished, fake_gh, capsys):  # noqa: F811
    """A published task (PR #1 open), to be merged by the engine."""
    code, out = cli(capsys, "task", "publish", TASK)
    assert code == 0, out
    return finished


@pytest.fixture
def pr_opened(finished, fake_gh, capsys):  # noqa: F811
    """A published task (PR #1 open), to be published again with `--wait-ci`."""
    code, out = cli(capsys, "task", "publish", TASK)
    assert code == 0, out
    return finished


def merges(fake_gh):
    return [c for c in fake_gh.calls() if c[:2] == ["pr", "merge"]]


def publish(capsys, *argv):
    code, out = cli(capsys, "task", "publish", TASK, *argv)
    assert code == 0, out
    return out


def merging(wait_ci=0):
    """The engine's merge, as `publish` answers it."""
    return publish_merge(wait_ci)[1]


def assert_not_merged(out, fake_gh, store):
    assert (out["data"]["merged"], out["data"]["state"]) == (False, "to_merge")
    assert store.read_task(TASK)["state"] == "to_merge"
    assert not merges(fake_gh)


@pytest.mark.parametrize("bucket", ["fail", "cancel"])
def test_publish_ci_failed_is_not_merged(opened, fake_gh, capsys, clock, bucket):
    fake_gh.set_pr(1, checks=[{"name": "test", "bucket": bucket}, *RUNNING[1:]])
    out = merging(5)
    assert_not_merged(out, fake_gh, opened["store"])
    assert out["data"]["ci"] == {"status": "failed", "failed": ["test"], "pending": []}
    assert any("test" in w and "failed" in w for w in out["warnings"])
    assert "do not merge it by hand" in out["data"]["next_step"]
    assert not clock.slept


@pytest.mark.real_fakes  # gh's exit 8 and its stdout, from a real process
def test_publish_ci_pending_without_wait_is_not_merged(opened, fake_gh, capsys, clock):
    fake_gh.set_pr(1, checks=RUNNING)
    out = merging()
    assert_not_merged(out, fake_gh, opened["store"])
    assert out["data"]["ci"] == {"status": "pending", "failed": [], "pending": ["test"]}
    assert any("--wait-ci" in w and "publish" in w for w in out["warnings"])
    assert "--wait-ci" in out["data"]["next_step"]
    assert not clock.slept


def test_publish_ci_waits_and_merges_once_green(opened, fake_gh, capsys, clock):
    fake_gh.set_pr(1, checks=[RUNNING, RUNNING, GREEN])
    out = merging(5)
    assert (out["data"]["merged"], out["data"]["state"]) == (True, "done")
    assert out["data"]["ci"]["status"] == "passed"
    assert clock.slept == [30, 30]


def test_publish_ci_waits_and_stops_when_it_turns_red(opened, fake_gh, capsys, clock):
    fake_gh.set_pr(1, checks=[RUNNING, RED])
    out = merging(5)
    assert_not_merged(out, fake_gh, opened["store"])
    assert out["data"]["ci"]["failed"] == ["test"]


def test_publish_ci_wait_limit(opened, fake_gh, capsys, clock):
    fake_gh.set_pr(1, checks=RUNNING)
    out = merging(1)
    assert_not_merged(out, fake_gh, opened["store"])
    assert clock.slept == [30, 30]
    assert any("still running" in w and "--wait-ci" in w for w in out["warnings"])


def test_publish_ci_green_merges(opened, fake_gh, capsys):
    fake_gh.set_pr(1, checks=GREEN)
    out = merging()
    assert (out["data"]["merged"], out["data"]["state"]) == (True, "done")
    assert out["data"]["ci"] == {"status": "passed", "failed": [], "pending": []}


def test_publish_ci_none_right_after_the_push_is_pending(opened, fake_gh, capsys, clock):
    fake_gh.set_pr(1, checks=[])
    out = merging()
    assert_not_merged(out, fake_gh, opened["store"])
    assert out["data"]["ci"]["status"] == "pending"


def test_publish_ci_none_after_the_grace_merges(opened, fake_gh, capsys, clock):
    fake_gh.set_pr(1, checks=[])
    out = merging(5)
    assert (out["data"]["merged"], out["data"]["state"]) == (True, "done")
    assert out["data"]["ci"] == {"status": "none", "failed": [], "pending": []}
    assert sum(clock.slept) >= landing.CI_GRACE_SECONDS


def test_publish_without_ci_merges_on_a_later_try_once_the_grace_passed(opened, fake_gh, capsys, clock):
    """No waiting at all (Autopilot): the grace counts from the first publish, not from this one."""
    fake_gh.set_pr(1, checks=[])
    first = merging()
    assert (first["data"]["merged"], first["data"]["reason"]) == (False, "ci_pending")
    since = opened["store"].read_task(TASK)["ci_since"]
    assert merging()["data"]["reason"] == "ci_pending"  # still within the grace
    assert opened["store"].read_task(TASK)["ci_since"] == since
    opened["store"].update_task(
        TASK, lambda s: {**s, "ci_since": {**s["ci_since"], "at": "2026-01-01T00:00:00Z"}}, "test")
    out = merging()
    assert (out["data"]["merged"], out["data"]["state"]) == (True, "done")
    assert "reason" not in out["data"]


def test_publish_ci_unreadable_is_not_merged(opened, fake_gh, capsys, clock):
    fake_gh.set_pr(1, checks_error="HTTP 502: Bad Gateway")
    out = merging()
    assert_not_merged(out, fake_gh, opened["store"])
    assert out["data"]["ci"] is None
    assert any("502" in w for w in out["warnings"])


def test_publish_ci_is_not_read_without_wait(finished, fake_gh, capsys):  # noqa: F811
    out = publish(capsys)
    assert out["data"]["ci"] is None and "next_step" not in out["data"]
    assert not [c for c in fake_gh.calls() if c[:2] == ["pr", "checks"]]


def published_waiting(capsys, fake_gh, minutes="5"):
    out = publish(capsys, "--wait-ci", minutes)
    assert (out["data"]["merged"], out["data"]["state"]) == (False, "to_merge")
    assert not merges(fake_gh)
    return out


def test_publish_wait_passed(pr_opened, fake_gh, capsys, clock):  # noqa: F811
    fake_gh.set_pr(1, checks=GREEN)
    out = published_waiting(capsys, fake_gh)
    assert out["data"]["ci"] == {"status": "passed", "failed": [], "pending": []}
    assert f"swfactory task merge {TASK}" in out["data"]["next_step"]
    assert pr_opened["store"].read_task(TASK)["state"] == "to_merge"
    assert not clock.slept


def test_publish_wait_failed_is_not_an_error(pr_opened, fake_gh, capsys, clock):  # noqa: F811
    fake_gh.set_pr(1, checks=[RUNNING, RED])
    out = published_waiting(capsys, fake_gh)
    assert out["data"]["ci"]["failed"] == ["test"]
    assert f"swfactory task rework {TASK}" in out["data"]["next_step"] and "test" in out["data"]["next_step"]
    assert any("CI failed" in w for w in out["warnings"])


def test_publish_wait_pending_at_the_end_of_the_time(pr_opened, fake_gh, capsys, clock):  # noqa: F811
    fake_gh.set_pr(1, checks=RUNNING)
    out = published_waiting(capsys, fake_gh, "1")
    assert out["data"]["ci"]["status"] == "pending"
    assert clock.slept == [30, 30]
    assert "--wait-ci" in out["data"]["next_step"] and "still running" in out["data"]["next_step"]


def test_publish_wait_without_ci_returns_after_the_grace(pr_opened, fake_gh, capsys, clock):  # noqa: F811
    fake_gh.set_pr(1, checks=[])
    out = published_waiting(capsys, fake_gh, "30")
    assert out["data"]["ci"] == {"status": "none", "failed": [], "pending": []}
    assert landing.CI_GRACE_SECONDS <= sum(clock.slept) < 5 * 60
    assert "swfactory task merge" in out["data"]["next_step"]


def test_publish_wait_unreadable_ci_is_a_warning(pr_opened, fake_gh, capsys, clock):  # noqa: F811
    fake_gh.set_pr(1, checks_error="HTTP 502: Bad Gateway")
    out = published_waiting(capsys, fake_gh, "1")
    assert out["data"]["ci"] is None
    assert any("502" in w for w in out["warnings"]) and "502" in out["data"]["next_step"]


def test_publish_wait_notices_a_merge_by_the_person(pr_opened, fake_gh, capsys, clock, monkeypatch):  # noqa: F811
    fake_gh.set_pr(1, checks=RUNNING)
    sleep = clock.sleep

    def merged_meanwhile(seconds):
        sleep(seconds)
        fake_gh.set_pr(1, state="MERGED", mergedAt="2026-10-20T10:00:00Z")
        fake_gh.set_pr(1, checks=GREEN)

    monkeypatch.setattr(clock, "sleep", merged_meanwhile)
    out = publish(capsys, "--wait-ci", "5")
    assert (out["data"]["merged"], out["data"]["state"]) == (True, "done")
    assert pr_opened["store"].read_task(TASK)["state"] == "done"
    assert not merges(fake_gh)


def test_publish_wait_without_gh_is_as_before(finished, capsys, clock, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("SWFACTORY_GH", str(tmp_path / "no-such-gh"))
    out = publish(capsys, "--wait-ci", "5")
    assert out["data"]["pull_request"] is None and out["data"]["ci"] is None
    assert not clock.slept


def test_publish_ci_negative_wait_is_a_usage_error(finished, capsys):  # noqa: F811
    code, out = cli(capsys, "task", "publish", TASK, "--wait-ci", "-1")
    assert code == 2, out


def test_ci_status_in_task_show(opened, fake_gh, capsys):
    fake_gh.set_pr(1, checks=RED)
    assert show(capsys)["ci"] == {"status": "failed", "failed": ["test"], "pending": []}
    fake_gh.set_pr(1, checks=RUNNING)
    assert show(capsys)["ci"]["status"] == "pending"


def test_ci_status_is_null_without_gh(opened, capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("SWFACTORY_GH", str(tmp_path / "no-such-gh"))
    data = show(capsys)
    assert "ci" in data and data["ci"] is None


def test_ci_status_is_null_when_published_without_a_pr(finished, capsys, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("SWFACTORY_GH", str(tmp_path / "no-such-gh"))
    publish(capsys)
    data = show(capsys)
    assert "ci" in data and data["ci"] is None


def test_ci_status_is_absent_before_publishing(finished, fake_gh, capsys):  # noqa: F811
    finished["store"].update_task(  # as if publishing at finish had failed
        TASK, lambda s: {k: v for k, v in s.items() if k not in ("pull_request", "published_at", "ci_since")}, "x")
    assert "ci" not in show(capsys)
    assert json.dumps(fake_gh.calls()).count('"checks"') == 0
