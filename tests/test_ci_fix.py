"""#427: one automatic CI fix attempt via `swfactory task rework <task> --ci`."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from conftest import TASK, cli, git, show
from test_finish import ready_to_finish as ready_to_finish  # noqa: F401
from test_integrate import set_git
from test_publish import done as finished  # noqa: F401

from swfactory.adapters import github as swgithub
from swfactory.app.task import recover as task_recover
from swfactory.board import collect, timeline
from swfactory.cli.spec import task_context as make_ctx
from swfactory.core.output import FactoryError
from swfactory.store import config, runs

JOB1_URL = "https://github.com/example/repo/actions/runs/100/job/11111"
JOB2_URL = "https://github.com/example/repo/actions/runs/100/job/22222"
JOB3_URL = "https://github.com/example/repo/actions/runs/100/job/33333"
EXTERNAL_URL = "https://ci.example.com/builds/abc"


def _publish_pr(capsys):
    code, out = cli(capsys, "task", "publish", TASK)
    assert code == 0, out
    return out


def _finish_again(finished_env):
    """Simulate the lead finishing the fix commit on the same branch."""
    store = finished_env["store"]
    ws = finished_env["workspace"]
    (ws / "fix.py").write_text("x = 1\n")
    git("add", "fix.py", cwd=ws)
    git("commit", "-m", "fix ci", cwd=ws)
    new_head = git("rev-parse", "HEAD", cwd=ws).strip()
    store.update_task(
        TASK,
        lambda s: {
            **s,
            "state": "to_merge",
            "commits": [*(s.get("commits") or []), new_head],
            "attempts": [*s["attempts"][:-1], {**s["attempts"][-1], "ended_at": "2026-12-27T12:00:00Z"}],
        },
        "finish",
    )
    store.release_claim(TASK)
    return new_head


def test_ci_fix_config_validation():
    cfg = config.load_config(Path("/nonexistent/config.toml"))
    assert cfg["git"]["ci_fix"] == "once"
    with pytest.raises(FactoryError, match="git.ci_fix"):
        config._validate({**cfg, "git": {**cfg["git"], "ci_fix": "always"}})


def test_rework_ci_writes_masked_log_and_records_ci_fix(finished, fake_gh, capsys):  # noqa: F811
    _publish_pr(capsys)
    fake_gh.set_pr(
        1,
        checks=[
            {"name": "test (ubuntu)", "bucket": "fail", "link": JOB1_URL, "workflow": "CI"},
            {"name": "lint", "bucket": "fail", "link": JOB2_URL, "workflow": "CI"},
            {"name": "extra", "bucket": "fail", "link": JOB3_URL, "workflow": "CI"},
            {"name": "docs", "bucket": "pass", "link": "", "workflow": "CI"},
        ],
    )
    long_lines = "\n".join(f"2026-12-27T12:00:00.000Z \x1b[31mline {i}\x1b[0m" for i in range(100))
    fake_gh.set_job_log("11111", long_lines + "\n2026-12-27T12:00:01.000Z AssertionError: expected 1\n")
    fake_gh.set_job_log("22222", "ruff: E501 line too long\n")
    fake_gh.set_job_log("33333", "should not be included (max 2 jobs)\n")

    code, out = cli(capsys, "task", "rework", TASK, "--ci")
    assert code == 0, out
    data = out["data"]
    assert data["state"] == "in_progress"
    assert data["ci_fix"]["checks"] == ["test (ubuntu)", "lint"]
    assert data["ci_fix"]["round"] == 1
    assert data["ci_fix"]["head"]
    assert Path(data["ci_fix"]["log_path"]).is_absolute()
    assert Path(data["ci_fix"]["log_path"]).is_file()
    assert "swfactory task launch" not in data["next_step"]
    assert "task's lead" in data["next_step"]

    record = finished["store"].read_task(TASK)
    assert record["state"] == "in_progress"
    assert record["ci_fix"]["checks"] == ["test (ubuntu)", "lint"]
    entry = record["rework"][-1]
    assert entry["source"] == "ci"
    assert entry["checks"] == ["test (ubuntu)", "lint"]
    assert "Log:" in entry["feedback"]

    log_path = finished["store"].root / record["ci_fix"]["log"]
    assert log_path.is_file()
    log_text = log_path.read_text(encoding="utf-8")
    assert "untrusted CI output" in log_text
    assert "AssertionError: expected 1" in log_text
    assert "should not be included" not in log_text
    assert "\x1b[" not in log_text

    # task show --json exposes ci_fix
    shown = show(capsys)
    assert shown["ci_fix"]["round"] == 1


def test_rework_ci_redacts_secret_across_cut_line(finished, fake_gh, capsys):  # noqa: F811
    _publish_pr(capsys)
    fake_gh.set_pr(1, checks=[{"name": "test", "bucket": "fail", "link": JOB1_URL, "workflow": "CI"}])
    secret = "ghp_abcdefghijklmnopqrstuvwxyz1234567890"
    # Place secret right around the 4000-char tail cut boundary so masking must happen BEFORE cutting:
    # before masking, 40 + 1 + 3980 = 4021 chars, so cutting first would split `ghp_...` and miss it.
    prefix = "x" * 100
    suffix = "y" * 3980
    fake_gh.set_job_log("11111", f"{prefix}\n{secret}\n{suffix}\n")

    code, out = cli(capsys, "task", "rework", TASK, "--ci")
    assert code == 0, out
    record = finished["store"].read_task(TASK)
    log_text = (finished["store"].root / record["ci_fix"]["log"]).read_text(encoding="utf-8")
    assert "abcdefghijklmnopqrstuvwxyz1234567890" not in log_text
    assert "ghp_" not in log_text
    assert "[redacted]" in log_text
    events_text = (finished["store"].root / f"{TASK}.events.jsonl").read_text(encoding="utf-8")
    assert "abcdefghijklmnopqrstuvwxyz1234567890" not in events_text


def test_second_red_ci_refused_and_person_rework_resets(finished, fake_gh, capsys):  # noqa: F811
    _publish_pr(capsys)
    fake_gh.set_pr(1, checks=[{"name": "test", "bucket": "fail", "link": JOB1_URL, "workflow": "CI"}])
    fake_gh.set_job_log("11111", "AssertionError\n")

    assert cli(capsys, "task", "rework", TASK, "--ci")[0] == 0
    _finish_again(finished)

    # Publish reports ci_fix_used / asks the person
    code, pub = cli(capsys, "task", "publish", TASK, "--wait-ci", "0")
    assert code == 0, pub
    assert pub["data"]["ci_fix"]["round"] == 1

    # Second rework --ci on the new head is refused with ci_fix_used
    code, err = cli(capsys, "task", "rework", TASK, "--ci")
    assert code != 0
    assert err["error"]["code"] == "ci_fix_used"

    # A person's rework --feedback resets ci_fix
    assert cli(capsys, "task", "rework", TASK, "--feedback", "please fix the flaky test")[0] == 0
    assert finished["store"].read_task(TASK).get("ci_fix") is None


@pytest.mark.parametrize(
    "checks,expected_code",
    [
        ([{"name": "test", "bucket": "fail", "link": JOB1_URL}, {"name": "lint", "bucket": "pending", "link": ""}],
         "ci_pending"),
        ([{"name": "test", "bucket": "pass", "link": JOB1_URL}], "ci_not_failed"),
        ([{"name": "test", "bucket": "cancel", "link": JOB1_URL}], "ci_cancelled"),
        ([{"name": "ext", "bucket": "fail", "link": EXTERNAL_URL}], "ci_log_unavailable"),
        ([{"name": "bad-id", "bucket": "fail", "link": "https://github.com/example/repo/actions/runs/100/job/abc"}],
         "ci_log_unavailable"),
        ([{"name": "test", "bucket": "fail", "link": JOB1_URL}], "ci_log_unavailable"),  # no job log set -> unreadable
    ],
)
def test_rework_ci_refuses_without_spending_try(finished, fake_gh, capsys, checks, expected_code):  # noqa: F811
    _publish_pr(capsys)
    fake_gh.set_pr(1, checks=checks)
    code, err = cli(capsys, "task", "rework", TASK, "--ci")
    assert code != 0
    assert err["error"]["code"] == expected_code
    record = finished["store"].read_task(TASK)
    assert record["state"] == "to_merge"
    assert record.get("ci_fix") is None


def test_rework_ci_concurrent_calls_spend_one_try(finished, fake_gh, monkeypatch, capsys):  # noqa: F811
    _publish_pr(capsys)
    fake_gh.set_pr(1, checks=[{"name": "test", "bucket": "fail", "link": JOB1_URL}])
    fake_gh.set_job_log("11111", "AssertionError\n")
    monkeypatch.chdir(finished["repo"].root)
    ctx = make_ctx()

    def attempt_rework():
        try:
            task_recover.rework(TASK, "", ctx, ci=True)
            return "ok"
        except FactoryError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: attempt_rework(), range(2)))
    assert results.count("ok") == 1
    assert set(results) - {"ok"} <= {"ci_fix_used", "invalid_transition", "task_claimed", "publish_running"}
    assert len(finished["store"].read_task(TASK)["rework"]) == 1


def test_rework_ci_preserves_in_session_liveness(finished, fake_gh, monkeypatch, capsys):  # noqa: F811
    _publish_pr(capsys)
    fake_gh.set_pr(1, checks=[{"name": "test", "bucket": "fail", "link": JOB1_URL}])
    fake_gh.set_job_log("11111", "AssertionError\n")

    store = finished["store"]
    run = runs.create(store.root, {"kind": "task", "id": TASK}, "lead", "claude", "fix",
                      str(finished["workspace"]), "Fix CI")
    run_id = run["id"]
    runs.update(store.root, run_id, lambda r: {**r, "status": "running"})
    store.update_task(TASK, lambda s: {**s, "attempts": [*s["attempts"][:-1], {**s["attempts"][-1], "run": run_id}]},
                      "x")
    monkeypatch.setenv("SWFACTORY_RUN", run_id)

    code, out = cli(capsys, "task", "rework", TASK, "--ci")
    assert code == 0, out
    assert "fix the failing checks in this session" in out["data"]["next_step"]
    record = store.read_task(TASK)
    assert record["attempts"][-1]["run"] == run_id


def test_publish_ci_off_points_to_person(finished, fake_gh, capsys):  # noqa: F811
    _publish_pr(capsys)
    set_git(finished["repo"], ci_fix="off")
    fake_gh.set_pr(1, checks=[{"name": "test", "bucket": "fail", "link": JOB1_URL}])
    code, pub = cli(capsys, "task", "publish", TASK, "--wait-ci", "5")
    assert code == 0, pub
    assert "--ci" not in pub["data"]["next_step"]
    code, err = cli(capsys, "task", "rework", TASK, "--ci")
    assert code != 0
    assert err["error"]["code"] == "ci_fix_disabled"


def test_board_row_and_timeline_for_ci_fix(finished, fake_gh, monkeypatch, tmp_path, capsys):  # noqa: F811
    _publish_pr(capsys)
    fake_gh.set_pr(1, checks=[{"name": "test", "bucket": "fail", "link": JOB1_URL}])
    fake_gh.set_job_log("11111", "AssertionError\n")

    assert cli(capsys, "task", "rework", TASK, "--ci")[0] == 0
    tl = timeline.task_timeline(finished["store"].root, TASK)
    rework_steps = [s for r in tl["rounds"] for s in r["steps"] if "automatically" in s["what"]]
    assert rework_steps and "test" in rework_steps[0]["what"]

    _finish_again(finished)
    monkeypatch.chdir(finished["repo"].root)
    row = collect.collect(make_ctx(), tmp_path)["tasks"][0]
    assert row["ci_fix"]  # the automatic fix is used: the next failure stops the card


def test_job_id_regex_only_accepts_digits():
    assert swgithub._gha_job_id(JOB1_URL) == "11111"
    assert swgithub._gha_job_id("https://github.com/example/repo/actions/runs/100/job/abc") is None
    assert swgithub._gha_job_id(EXTERNAL_URL) is None


def test_pilot_ci_fix_waits_for_busy_lead_and_wakes_idle_lead(
    finished, fake_gh, fake_orca, monkeypatch, tmp_path, capsys,  # noqa: F811
):
    import threading

    from launcher_support import FakeLauncher

    from swfactory.app.task import launch as task_launch
    from swfactory.board import cache as board_cache
    from swfactory.board import jobs as board_jobs
    from swfactory.board import pilot as board_pilot
    from swfactory.store import pilot as store_pilot

    _publish_pr(capsys)
    fake_gh.set_pr(1, checks=[{"name": "test", "bucket": "fail", "link": JOB1_URL, "workflow": "CI"}])
    fake_gh.set_job_log("11111", "AssertionError: boom\n")

    ctx = make_ctx()
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "autopilot"})
    run_id = finished["store"].read_task(TASK)["attempts"][-1]["run"]
    runs.update(ctx.store.root, run_id, lambda r: r.update(
        agent_state="working", session_id="sess-1", terminal={"opener": "orca", "ref": "term_busy"}))

    launched: list[str] = []
    monkeypatch.setattr(task_launch, "launch", lambda tid, *_a, **_k: (launched.append(tid) or {"run": "new"}, []))

    home = tmp_path / "home"
    home.mkdir()
    snapshot = board_cache.Snapshot(lambda: collect.collect(make_ctx(), home, fetch_usage=False))
    engine = board_pilot.PilotEngine(finished["repo"].root, ctx.store.root, snapshot,
                                     threading.Lock(), threading.Event(),
                                     board_jobs.Jobs(finished["repo"].root, ctx.store.root))
    with FakeLauncher(ctx.store.root, run_id) as launcher:
        with store_pilot.engine_lock(ctx.store.root):
            engine.tick()
        assert launched == []
        assert launcher.requests == []
        assert runs.liveness_of(ctx.store.root, run_id) == "alive"
        busy_card = collect.collect(make_ctx(), home, fetch_usage=False)["tasks"][0]["card"]
        assert (busy_card["state"], busy_card["notify"]) == ("Working", False)
        assert busy_card["cause"] == "The lead fixes the CI."

        runs.update(ctx.store.root, run_id, lambda r: r.update(agent_state="idle"))
        snapshot.invalidate()
        with store_pilot.engine_lock(ctx.store.root):
            engine.tick()
        snapshot.close()

    assert launched == []
    reply_reqs = [req for req in launcher.requests if req["command"] == "reply"]
    assert len(reply_reqs) == 1
    assert "test" in reply_reqs[0]["prompt"]
    record = finished["store"].read_task(TASK)
    assert record["ci_fix"]["log"] in reply_reqs[0]["prompt"]
    assert not any(req["command"] == "stop" for req in launcher.requests)
    assert runs.liveness_of(ctx.store.root, run_id) == "alive"
    assert not any(c[:4] == ["terminal", "close", "--terminal", "term_busy"] for c in fake_orca.calls())
    assert record["state"] == "in_progress"
    assert record["ci_fix"]["checks"] == ["test"]
    assert record["attempts"][-1]["run"] == run_id

    # Lead finishes with another red CI and is idle: ci_fix already used -> no retry, card is Stopped.
    _finish_again(finished)
    runs.update(ctx.store.root, run_id, lambda r: r.update(agent_state="idle"))
    snapshot2 = board_cache.Snapshot(lambda: collect.collect(make_ctx(), home, fetch_usage=False))
    engine2 = board_pilot.PilotEngine(finished["repo"].root, ctx.store.root, snapshot2,
                                      threading.Lock(), threading.Event(),
                                      board_jobs.Jobs(finished["repo"].root, ctx.store.root))
    with FakeLauncher(ctx.store.root, run_id) as launcher2:
        with store_pilot.engine_lock(ctx.store.root):
            engine2.tick()
        second_card = collect.collect(make_ctx(), home, fetch_usage=False)["tasks"][0]["card"]
        snapshot2.close()
    assert launcher2.requests == []
    assert launched == []
    assert (second_card["state"], second_card["notify"]) == ("Stopped", True)


def test_pilot_ci_fix_relaunches_dead_lead_once(
    finished, fake_gh, monkeypatch, tmp_path, capsys,  # noqa: F811
):
    import threading

    from swfactory.app.task import launch as task_launch
    from swfactory.board import cache as board_cache
    from swfactory.board import jobs as board_jobs
    from swfactory.board import pilot as board_pilot
    from swfactory.store import pilot as store_pilot

    _publish_pr(capsys)
    fake_gh.set_pr(1, checks=[{"name": "test", "bucket": "fail", "link": JOB1_URL, "workflow": "CI"}])
    fake_gh.set_job_log("11111", "AssertionError: boom\n")

    ctx = make_ctx()
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "autopilot"})
    run_id = finished["store"].read_task(TASK)["attempts"][-1]["run"]
    runs.update(ctx.store.root, run_id, lambda r: r.update(status="finished"))

    launched: list[str] = []
    monkeypatch.setattr(task_launch, "launch", lambda tid, *_a, **_k: (launched.append(tid) or {"run": "new"}, []))

    home = tmp_path / "home"
    home.mkdir()
    snapshot = board_cache.Snapshot(lambda: collect.collect(make_ctx(), home, fetch_usage=False))
    engine = board_pilot.PilotEngine(finished["repo"].root, ctx.store.root, snapshot,
                                     threading.Lock(), threading.Event(),
                                     board_jobs.Jobs(finished["repo"].root, ctx.store.root))
    with store_pilot.engine_lock(ctx.store.root):
        engine.tick()
    snapshot.close()

    assert launched == [TASK]
    assert finished["store"].read_task(TASK)["ci_fix"]["checks"] == ["test"]
