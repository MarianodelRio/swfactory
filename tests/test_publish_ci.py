"""swfactory reads the PR's CI: `publish` never merges on red or pending checks, and `task show`
reports the CI status of a published task."""

import json

import pytest
from test_claim_launch import TASK
from test_finish import ready_to_finish as ready_to_finish  # noqa: F401
from test_integrate import cli, set_git
from test_publish import done as finished  # noqa: F401

from swfactory import tasks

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
    monkeypatch.setattr(tasks, "time", fake)
    return fake


@pytest.fixture
def opened(finished, fake_gh, capsys):  # noqa: F811
    """A task published in `pr` mode (PR #1 open), then switched to `merge`."""
    code, out = cli(capsys, "task", "publish", TASK)
    assert code == 0, out
    set_git(finished["repo"], integrate="merge")
    return finished


def merges(fake_gh):
    return [c for c in fake_gh.calls() if c[:2] == ["pr", "merge"]]


def publish(capsys, *argv):
    code, out = cli(capsys, "task", "publish", TASK, *argv)
    assert code == 0, out
    return out


def assert_not_merged(out, fake_gh, store):
    assert (out["data"]["merged"], out["data"]["state"]) == (False, "to_merge")
    assert store.read_task(TASK)["state"] == "to_merge"
    assert not merges(fake_gh)


@pytest.mark.parametrize("bucket", ["fail", "cancel"])
def test_publish_ci_failed_is_not_merged(opened, fake_gh, capsys, clock, bucket):
    fake_gh.set_pr(1, checks=[{"name": "test", "bucket": bucket}, *RUNNING[1:]])
    out = publish(capsys, "--wait-ci", "5")
    assert_not_merged(out, fake_gh, opened["store"])
    assert out["data"]["ci"] == {"status": "failed", "failed": ["test"], "pending": []}
    assert any("test" in w and "failed" in w for w in out["warnings"])
    assert "do not merge it by hand" in out["data"]["next_step"]
    assert not clock.slept


@pytest.mark.real_fakes  # gh's exit 8 and its stdout, from a real process
def test_publish_ci_pending_without_wait_is_not_merged(opened, fake_gh, capsys, clock):
    fake_gh.set_pr(1, checks=RUNNING)
    out = publish(capsys)
    assert_not_merged(out, fake_gh, opened["store"])
    assert out["data"]["ci"] == {"status": "pending", "failed": [], "pending": ["test"]}
    assert any("--wait-ci" in w and "publish" in w for w in out["warnings"])
    assert "--wait-ci" in out["data"]["next_step"]
    assert not clock.slept


def test_publish_ci_waits_and_merges_once_green(opened, fake_gh, capsys, clock):
    fake_gh.set_pr(1, checks=[RUNNING, RUNNING, GREEN])
    out = publish(capsys, "--wait-ci", "5")
    assert (out["data"]["merged"], out["data"]["state"]) == (True, "done")
    assert out["data"]["ci"]["status"] == "passed"
    assert clock.slept == [30, 30]


def test_publish_ci_waits_and_stops_when_it_turns_red(opened, fake_gh, capsys, clock):
    fake_gh.set_pr(1, checks=[RUNNING, RED])
    out = publish(capsys, "--wait-ci", "5")
    assert_not_merged(out, fake_gh, opened["store"])
    assert out["data"]["ci"]["failed"] == ["test"]


def test_publish_ci_wait_limit(opened, fake_gh, capsys, clock):
    fake_gh.set_pr(1, checks=RUNNING)
    out = publish(capsys, "--wait-ci", "1")
    assert_not_merged(out, fake_gh, opened["store"])
    assert clock.slept == [30, 30]
    assert any("still running" in w and "--wait-ci" in w for w in out["warnings"])


def test_publish_ci_green_merges(opened, fake_gh, capsys):
    fake_gh.set_pr(1, checks=GREEN)
    out = publish(capsys)
    assert (out["data"]["merged"], out["data"]["state"]) == (True, "done")
    assert out["data"]["ci"] == {"status": "passed", "failed": [], "pending": []}


def test_publish_ci_none_right_after_the_push_is_pending(opened, fake_gh, capsys, clock):
    fake_gh.set_pr(1, checks=[])
    out = publish(capsys)
    assert_not_merged(out, fake_gh, opened["store"])
    assert out["data"]["ci"]["status"] == "pending"


def test_publish_ci_none_after_the_grace_merges(opened, fake_gh, capsys, clock):
    fake_gh.set_pr(1, checks=[])
    out = publish(capsys, "--wait-ci", "5")
    assert (out["data"]["merged"], out["data"]["state"]) == (True, "done")
    assert out["data"]["ci"] == {"status": "none", "failed": [], "pending": []}
    assert sum(clock.slept) >= tasks.CI_GRACE_SECONDS


def test_publish_ci_unreadable_is_not_merged(opened, fake_gh, capsys, clock):
    fake_gh.set_pr(1, checks_error="HTTP 502: Bad Gateway")
    out = publish(capsys)
    assert_not_merged(out, fake_gh, opened["store"])
    assert out["data"]["ci"] is None
    assert any("502" in w for w in out["warnings"])


def test_publish_ci_is_not_read_in_pr_mode(finished, fake_gh, capsys):  # noqa: F811
    out = publish(capsys, "--wait-ci", "5")
    assert out["data"]["ci"] is None
    assert not [c for c in fake_gh.calls() if c[:2] == ["pr", "checks"]]


def test_publish_ci_negative_wait_is_a_usage_error(finished, capsys):  # noqa: F811
    code, out = cli(capsys, "task", "publish", TASK, "--wait-ci", "-1")
    assert code == 2, out


def show(capsys):
    code, out = cli(capsys, "task", "show", TASK)
    assert code == 0, out
    return out["data"]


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
    assert "ci" not in show(capsys)
    assert json.dumps(fake_gh.calls()).count('"checks"') == 0
