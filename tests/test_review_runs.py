"""Managed reviews retain results independently of terminal and task liveness."""

import json
import os
from concurrent.futures import ThreadPoolExecutor

import pytest
from conftest import TASK, build_once, cli
from review_support import commit_work, prove, record_manual, report_data
from test_review import MAJOR, MINOR
from test_review import working as working  # noqa: F401

from swfactory.adapters.orca import OrcaError
from swfactory.app import task_context
from swfactory.app.review import reviews
from swfactory.app.review import status as review_status
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import recover as task_recover
from swfactory.cli.dispatch import build_parser, main
from swfactory.core.output import EXIT_USAGE, FactoryError
from swfactory.domain import design_model
from swfactory.store import runs
from swfactory.store.state import TaskStore


@pytest.fixture
def ctx(working, capsys, tmp_path, snapshots, monkeypatch):
    # Reviews of an empty diff are refused, so the task has some work.
    def build():
        commit_work(working)
        prove()

    build_once(snapshots, "ctx-review", tmp_path, monkeypatch, working.root, build)
    capsys.readouterr()
    return task_context.Context(working.root, TaskStore(working.root / ".factory/state"))


def reserve(ctx, agent=None):
    return reviews.start(TASK, agent, ctx)[0]


def report(tmp_path, run, verdict="pass", findings=()):
    path = tmp_path / f"{run['review_id']}.json"
    path.write_text(json.dumps(report_data(run["run"], findings, verdict)))
    return path


def test_reservation_launch_and_direct_delivery(ctx, tmp_path):
    run = reserve(ctx)
    assert run["launched"] and run["agent"] == "claude"
    assert run["review_id"] in run["prompt"] and "review-complete" in run["prompt"]
    assert "git diff " in run["prompt"]
    assert review_status.gates(
        task_catalog.catalog(ctx)[TASK], ctx.store.read_task(TASK), task_context.task_config(ctx), ctx) == {
        "review": "running"}
    saved = reviews.complete(TASK, run["review_id"], report(tmp_path, run), ctx)[0]
    assert saved["review"]["verdict"] == "pass" and not saved["review"]["historical"]
    assert reviews.wait(TASK, run["review_id"], 0, ctx)["pending"] is False


def test_same_request_never_launches_another_agent(ctx, fake_orca):
    first = reserve(ctx, agent="codex")
    second = reserve(ctx, agent="codex")
    assert second["reused"] and first["review_id"] == second["review_id"]
    calls = [c for c in fake_orca.calls() if c[:2] == ["terminal", "create"]]
    assert len(calls) == 2  # lead, reviewer
    assert first["run"]["agent_run"] and first["terminal"]


def test_ambiguous_launch_is_retained_and_not_repeated(ctx, monkeypatch):
    def lost(*args, **kwargs):
        raise OrcaError("lost reply")

    monkeypatch.setattr("swfactory.adapters.orca.open_terminal", lost)
    with pytest.raises(FactoryError):
        reserve(ctx, agent="codex")
    run = ctx.store.read_task(TASK)["review_runs"][-1]
    assert run["status"] == "launch_unknown"
    assert reserve(ctx, agent="codex")["reused"]


def test_unconfirmed_non_orca_opener_marks_review_launch_unknown(ctx, monkeypatch):
    from swfactory.adapters import terminals
    from swfactory.core.output import EXIT_UNAVAILABLE

    class CustomOpener(terminals.TerminalOpener):
        name = "custom-term"
        label = "CustomTerm"

        def available(self) -> bool:
            return True

        def open(self, title, cwd, argv, key):
            err = FactoryError("terminal_failed", "lost reply", EXIT_UNAVAILABLE)
            err.unconfirmed = True
            raise err

    monkeypatch.setattr(task_context, "opener", lambda _ctx, prefer=None: CustomOpener())
    with pytest.raises(FactoryError):
        reserve(ctx, agent="codex")
    run = ctx.store.read_task(TASK)["review_runs"][-1]
    assert run["status"] == "launch_unknown"


def test_delivery_retries_are_idempotent_under_concurrency(ctx, tmp_path):
    run = reserve(ctx)
    path = report(tmp_path, run)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: reviews.complete(TASK, run["review_id"], path, ctx)[0], range(2)))
    assert results[0]["review"] == results[1]["review"]
    assert len(ctx.store.read_task(TASK)["reviews"]) == 1
    report(tmp_path, run, "fail")
    with pytest.raises(FactoryError) as exc:
        reviews.complete(TASK, run["review_id"], path, ctx)
    assert exc.value.code == "review_conflict"


@pytest.mark.parametrize("field,value", [("commit", "0" * 40)])
def test_delivery_must_match_reserved_target(ctx, tmp_path, field, value):
    run = reserve(ctx)
    path = report(tmp_path, run)
    data = json.loads(path.read_text())
    data[field] = value
    path.write_text(json.dumps(data))
    with pytest.raises(FactoryError) as exc:
        reviews.complete(TASK, run["review_id"], path, ctx)
    assert exc.value.code == "review_invalid"


@pytest.mark.parametrize("state", ["blocked", "done", "to_merge"])
def test_late_failure_is_retained_without_changing_state(ctx, tmp_path, state):
    run = reserve(ctx)
    ctx.store.update_task(TASK, lambda s: {**s, "state": state}, "test")
    result = reviews.complete(TASK, run["review_id"], report(tmp_path, run, "fail", [MAJOR]), ctx)[0]
    assert result["state"] == state and result["review"]["historical"]


def test_old_cancelled_delivery_cannot_replace_new_pass(ctx, tmp_path):
    old = reserve(ctx)
    reviews.cancel(TASK, old["review_id"], "abandoned", ctx)
    new = reserve(ctx)
    reviews.complete(TASK, new["review_id"], report(tmp_path, new), ctx)
    reviews.complete(TASK, old["review_id"], report(tmp_path, old, "fail"), ctx)
    assert review_status.gates(
        task_catalog.catalog(ctx)[TASK], ctx.store.read_task(TASK), task_context.task_config(ctx), ctx) == {
        "review": "passed"}
    assert ctx.store.read_task(TASK)["review_runs"][0]["status"] == "cancelled"


def test_changed_code_is_visible_before_finish(ctx, tmp_path, working, capsys):
    run = reserve(ctx)
    reviews.complete(TASK, run["review_id"], report(tmp_path, run), ctx)
    cwd = task_context.workspace_path(ctx.store.read_task(TASK))
    working.commit("src/new.py", "x = 1\n", "change after review", cwd=cwd)
    code, shown = cli(capsys, "task", "show", TASK)
    assert code == 0 and shown["data"]["review_status"] == {"review": "stale"}
    task = task_catalog.catalog(ctx)[TASK]
    assert review_status.gates(
        task, ctx.store.read_task(TASK), task_context.task_config(ctx), ctx) == {"review": "stale"}


def test_wait_timeout_and_cancel(ctx):
    run = reserve(ctx)
    assert reviews.wait(TASK, run["review_id"], 0, ctx)["pending"]
    reviews.cancel(TASK, run["review_id"], "agent exited", ctx)
    assert not reviews.wait(TASK, run["review_id"], 0, ctx)["pending"]


def test_complete_cli_stdin_masks_secrets(ctx, tmp_path, monkeypatch, capsys):
    import io

    run = reserve(ctx)
    path = report(tmp_path, run, findings=[{**MAJOR, "problem": "password=do-not-store"}])
    monkeypatch.setattr("sys.stdin", io.StringIO(path.read_text()))
    assert main(["task", "review-complete", TASK, "--review", run["review_id"], "--file", "-", "--json"]) == 0
    assert "do-not-store" not in capsys.readouterr().out
    assert "do-not-store" not in (ctx.store.root / f"{TASK}.json").read_text()


def test_no_agent_edit_during_review_can_claim_a_current_pass(ctx, tmp_path, working):
    run = reserve(ctx)
    cwd = task_context.workspace_path(ctx.store.read_task(TASK))
    working.commit("src/new.py", "x = 1\n", "concurrent correction", cwd=cwd)
    saved = reviews.complete(TASK, run["review_id"], report(tmp_path, run), ctx)[0]
    assert saved["review"]["historical"]
    assert review_status.gates(
        task_catalog.catalog(ctx)[TASK], ctx.store.read_task(TASK), task_context.task_config(ctx), ctx) == {
        "review": "stale"}


def test_launch_prompt_replaces_terminal_scraping(ctx, fake_orca, tmp_path):
    run = reserve(ctx, agent="codex")
    run_id = ctx.store.read_task(TASK)["review_runs"][-1]["agent_run"]
    assert "review-complete" in runs.read(ctx.store.root, run_id)["prompt"]
    reviews.complete(TASK, run["review_id"], report(tmp_path, run), ctx)
    assert not [c for c in fake_orca.calls() if c[:2] == ["terminal", "read"]]


def test_result_delivered_before_launch_reply_keeps_receipt(ctx, tmp_path, monkeypatch):
    def launch(*args, **kwargs):
        run = ctx.store.read_task(TASK)["review_runs"][-1]
        data = {"review_id": run["id"], "run": run}
        reviews.complete(TASK, run["id"], report(tmp_path, data), ctx)
        return "term-fast"

    monkeypatch.setattr("swfactory.adapters.orca.open_terminal", launch)
    run = reserve(ctx, agent="codex")["run"]
    assert run["status"] == "completed" and run["agent_run"]
    assert runs.terminal_ref(ctx.store.root, run["agent_run"]) == "term-fast"


def test_rework_keeps_agents_and_models_for_reviews(project, tmp_path, capsys):  # noqa: F811
    assert main(["task", "claim", TASK]) == 0
    (project.root / ".factory/config.toml").write_text('[models.codex]\nreviewer = "gpt-6.1-sol"\n')
    assert main(["task", "launch", TASK, "--agent", "claude", "--reviewer", "codex"]) == 0
    prove()
    ctx = task_context.Context(project.root, TaskStore(project.root / ".factory/state"))
    cwd = task_context.workspace_path(ctx.store.read_task(TASK))
    project.commit("src/new.py", "x = 1\n", "work, so the task does not count as merged", cwd=cwd)
    ctx.store.update_task(TASK, lambda s: {**s, "state": "to_merge"}, "test")
    ctx.store.release_claim(TASK)  # as `task finish` does
    task_recover.rework(TASK, "change it", ctx)
    prove()
    capsys.readouterr()
    run = reserve(ctx)["run"]
    assert (run["agent"], run["model"]) == ("codex", "gpt-6.1-sol")


@pytest.mark.parametrize("agent", ["foo", "claude-subagent", ""])
def test_agent_unknown_is_refused_before_reserving(ctx, capsys, agent):
    code, out = cli(capsys, "task", "review", TASK, "--agent", agent)
    assert code == EXIT_USAGE and out["error"]["code"] == "usage_error", out
    assert "claude" in out["error"]["message"] and "codex" in out["error"]["message"]
    assert not ctx.store.read_task(TASK).get("review_runs")


@pytest.fixture
def no_diff(working, capsys):
    prove()
    capsys.readouterr()
    return task_context.Context(working.root, TaskStore(working.root / ".factory/state"))


def test_empty_diff_is_refused_without_reserving(no_diff, capsys):
    code, out = cli(capsys, "task", "review", TASK)
    assert code == 3 and out["error"]["code"] == "review_empty_diff"
    assert "--allow-empty-diff" in out["error"]["message"]
    assert not no_diff.store.read_task(TASK).get("review_runs")


def test_allow_empty_diff_reserves_and_tells_the_reviewer(no_diff, capsys):
    code, out = cli(capsys, "task", "review", TASK, "--allow-empty-diff", "--full")
    assert code == 0, out
    assert out["data"]["run"]["empty_diff"] is True
    prompt = out["data"]["prompt"]
    assert "is empty" in prompt and "against the requirements" in prompt and "git diff " not in prompt
    assert no_diff.store.read_task(TASK)["review_runs"][-1]["empty_diff"] is True


def test_allow_empty_diff_flag_does_not_mark_a_real_diff(ctx, capsys):
    code, out = cli(capsys, "task", "review", TASK, "--allow-empty-diff", "--full")
    assert code == 0, out
    assert "empty_diff" not in out["data"]["run"]
    assert "git diff " + out["data"]["run"]["base_commit"] + ".." in out["data"]["prompt"]


@pytest.mark.parametrize("recorded", [True, False])
def test_manual_evidence_stale_refuses_the_review_until_manual_refresh(ctx, working, tmp_path, capsys, recorded):
    workspace = task_context.workspace_path(ctx.store.read_task(TASK))
    if not recorded:
        ctx.store.update_task(TASK, lambda s: {**s, "acceptance": {
            k: v for k, v in s["acceptance"].items() if k != "AC-02"}}, "test")
    working.commit("src/bookings/model.py", "RULE = 'monthly'\n", "change behavior", cwd=workspace)
    prove(manual=False)
    capsys.readouterr()

    code, out = cli(capsys, "task", "review", TASK, "--full")
    assert (code, out["error"]["code"]) == (3, "manual_evidence_stale")
    assert out["error"]["details"] == ["AC-02"] and "AC-02" in out["error"]["message"]
    assert not ctx.store.read_task(TASK).get("review_runs")

    if not recorded:
        record_manual(TASK)
    else:
        assert main(["task", "verify", TASK, "--manual", "AC-02", "--refresh",
                     "--reason", "only tests changed"]) == 0
    capsys.readouterr()
    assert reserve(ctx)["launched"]


def amend_design(ctx, extra):
    """Add prose to the approved design and approve it again."""
    path = ctx.main_checkout / task_catalog.catalog(ctx)[TASK]["design"]
    text = f"{path.read_text(encoding='utf-8')}\n## Background\n\n{extra}\n"
    path.write_text(text, encoding="utf-8")
    approval = path.parent / "approval.json"
    data = json.loads(approval.read_text(encoding="utf-8"))
    approval.write_text(json.dumps({**data, "design_digest": design_model.digest(text)}), encoding="utf-8")
    return text


def test_design_snapshot_replaces_the_design_in_the_run(ctx, capsys):
    text = (ctx.main_checkout / task_catalog.catalog(ctx)[TASK]["design"]).read_text(encoding="utf-8")
    code, out = cli(capsys, "task", "review", TASK, "--full")
    assert code == 0, out
    run = out["data"]["run"]
    assert "design_text" not in run
    assert run["design_snapshot"] == f"evidence/{TASK}/design-{run['design_digest'].split(':')[1][:12]}.md"
    snapshot = ctx.store.root / run["design_snapshot"]
    assert snapshot.read_text(encoding="utf-8") == text
    stored = ctx.store.read_task(TASK)["review_runs"][-1]
    assert "design_text" not in stored and stored["design_snapshot"] == run["design_snapshot"]

    snapshot.write_text("written once", encoding="utf-8")
    reviews.cancel(TASK, run["id"], "again", ctx)
    second = reserve(ctx)
    assert second["review_id"] != run["id"] and second["run"]["design_snapshot"] == run["design_snapshot"]
    assert snapshot.read_text(encoding="utf-8") == "written once"
    assert [p.name for p in snapshot.parent.glob("*design-*")] == [snapshot.name]


def test_design_snapshot_masks_secrets(ctx):
    amend_design(ctx, "Connect with password=do-not-store")
    run = reserve(ctx)
    written = (ctx.store.root / run["run"]["design_snapshot"]).read_text(encoding="utf-8")
    assert "do-not-store" not in written and "## Background" in written


def test_compact_prompt_names_the_snapshot_instead_of_the_design(ctx, capsys):
    amend_design(ctx, "A long explanation of the weekly calendar. " * 700)  # about 30 KB
    assert main(["task", "review", TASK, "--json", "--full"]) == 0
    printed = capsys.readouterr().out
    data = json.loads(printed)["data"]
    snapshot = ctx.store.root.resolve() / data["run"]["design_snapshot"]
    assert snapshot.stat().st_size > 30_000
    assert len(data["prompt"].encode()) < 5 * 1024 and len(printed.encode()) < 10 * 1024
    assert f"Approved design: {snapshot}" in data["prompt"]
    assert "weekly calendar. A long" not in data["prompt"] and "design_text" not in data["prompt"]
    assert not list(snapshot.parent.glob("review-*.md"))


def test_compact_prompt_returns_the_full_prompt_even_over_limit(ctx, tmp_path, fake_orca):
    first = reserve(ctx)
    finding = {**MAJOR, "problem": "the retry duplicates the booking. " * 900}
    reviews.complete(TASK, first["review_id"], report(tmp_path, first, "fail", [finding]), ctx)
    run = reserve(ctx, agent="codex")
    assert len(run["prompt"].encode()) > 24 * 1024
    assert "Open findings" in run["prompt"] and f"--review {run['review_id']}" in run["prompt"]
    assert not list((ctx.store.root / "evidence" / TASK).glob("review-*.md"))
    started = runs.read(ctx.store.root, ctx.store.read_task(TASK)["review_runs"][-1]["agent_run"])
    assert started["prompt"] == run["prompt"]


def waited(capsys, *argv):
    assert main(["task", "wait", TASK, "--timeout", "0", *argv]) == 0
    return capsys.readouterr().out


def test_wait_takes_the_newest_unfinished_review_and_answers_compact(ctx, tmp_path, capsys):
    cancelled = reserve(ctx)
    reviews.cancel(TASK, cancelled["review_id"], "gone", ctx)
    run = reserve(ctx)
    again = f"swfactory task wait {TASK} --review {run['review_id']} --timeout 1800 --json"
    assert json.loads(waited(capsys, "--json"))["data"] == {"pending": True, "next_step": again}
    assert waited(capsys) == "review pending\n"
    full = json.loads(waited(capsys, "--json", "--full"))["data"]
    assert full["run"]["id"] == run["review_id"] and full["review"] is None

    blocker = {**MAJOR, "severity": "blocker", "problem": "loses data\non retry"}
    reviews.complete(TASK, run["review_id"], report(tmp_path, run, "fail", [blocker, MINOR]), ctx)
    data = json.loads(waited(capsys, "--json"))["data"]  # already delivered: the newest of all
    key = f"{run['review_id']}.F1"
    assert data == {"verdict": "fail", "round": 1, "findings": {"blocker": 1, "major": 0, "minor": 1},
                    "open": [{"id": key, "problem": blocker["problem"], "file": "src/x.py", "line": 4}]}
    assert waited(capsys) == (f"review fail, round 1: 1 blocker, 0 major, 1 minor; "
                              f"open {key} src/x.py:4: loses data on retry\n")
    assert "review:" in waited(capsys, "--full")


def test_wait_names_a_cancelled_review(ctx, capsys):
    run = reserve(ctx)
    reviews.cancel(TASK, run["review_id"], "gone", ctx)
    answer = json.loads(waited(capsys, "--json", "--review", run["review_id"]))
    assert answer["data"] == {"pending": False, "status": "cancelled"}


def test_wait_without_a_review_says_what_to_do(ctx, capsys):
    code, out = cli(capsys, "task", "wait", TASK)
    assert (code, out["error"]["code"]) == (3, "review_not_found")
    assert out["error"]["next"] == f"swfactory task review {TASK}"


@pytest.mark.parametrize("timeout", ["-1", "3601"])
def test_wait_timeout_is_bounded(timeout, capsys):
    code, out = cli(capsys, "task", "wait", TASK, "--timeout", timeout)
    assert (code, out["error"]["code"]) == (EXIT_USAGE, "usage_error")


def test_wait_waits_up_to_3600_seconds_and_300_by_default():
    parser = build_parser()
    assert parser.parse_args(["task", "wait", TASK]).timeout == 300
    assert parser.parse_args(["task", "wait", TASK, "--timeout", "3600"]).timeout == 3600


def test_a_started_review_says_how_to_wait_for_it(ctx):
    run = reserve(ctx)
    assert run["next_step"] == f"swfactory task wait {TASK} --review {run['review_id']} --timeout 1800 --json"


def test_review_run_records_agent_source_and_after_recover_falls_back_to_config(ctx, working, capsys):
    # Override at review time wins over attempt reviewer.
    cfg_path = working.root / ".factory/config.toml"
    cfg_path.write_text(cfg_path.read_text() + '\n[agents]\nreviewer = "antigravity"\n')
    run = reserve(ctx, agent="codex")
    assert (run["agent"], run["run"]["agent_source"]) == ("codex", "chosen")
    reviews.cancel(TASK, run["review_id"], "switching", ctx)

    # After recover without launch (manual takeover), attempt has no reviewer and falls back to config.
    cli(capsys, "task", "recover", TASK, "--confirm", "--replace")
    fallback = reserve(ctx)
    assert (fallback["agent"], fallback["run"]["agent_source"]) == ("antigravity", "config")


def _mark_other_task(ctx, state, commits=()):
    extra = {"merged_at": "2026-01-01T00:00:00Z"} if state == "done" else {}
    ctx.store.update_task("CHG-0012-02", lambda s: {**s, "state": state, "commits": list(commits), **extra}, "test")


def test_last_task_review_records_integration_and_is_not_a_delta_from_a_normal_review(ctx, tmp_path, working, capsys):
    # While the other task is not done, this review is ordinary.
    first = reserve(ctx)
    assert "integration" not in first["run"]
    reviews.complete(TASK, first["review_id"], report(tmp_path, first), ctx)

    # New commit + re-verify, and now the other task is done: this task is last.
    cwd = task_context.workspace_path(ctx.store.read_task(TASK))
    working.commit("src/bookings/extra.py", "EXTRA = 1\n", "more work", cwd=cwd)
    prove()
    _mark_other_task(ctx, "done")

    # First integration review is always whole (no delta from the earlier non-integration review).
    whole = reserve(ctx)
    assert whole["run"].get("integration") is True
    assert "delta" not in whole["run"]
    assert main(["task", "show", TASK, "--full", "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)["data"]
    assert shown["review_integration"] is True

    # A later re-review of the integration review may be a delta and keeps integration: true.
    reviews.complete(TASK, whole["review_id"], report(tmp_path, whole, "fail", [MAJOR]), ctx)
    working.commit("src/bookings/extra.py", "EXTRA = 2\n", "fix finding", cwd=cwd)
    prove()
    delta = reserve(ctx)
    assert delta["run"].get("integration") is True
    assert delta["run"].get("delta", {}).get("from_run") == whole["review_id"]


def test_parallel_last_task_with_other_to_merge_is_not_integration(ctx, capsys):
    _mark_other_task(ctx, "to_merge")
    run = reserve(ctx)
    assert "integration" not in run["run"]
    assert main(["task", "show", TASK, "--full", "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)["data"]
    assert shown["review_integration"] is False


def test_single_task_change_is_not_an_integration_review(ctx, capsys):
    import yaml

    task = task_catalog.catalog(ctx)[TASK]
    compiled = (ctx.main_checkout / task["design"]).parent / "tasks.yaml"
    data = yaml.safe_load(compiled.read_text(encoding="utf-8"))
    data["tasks"] = [t for t in data["tasks"] if t["id"] == TASK]
    compiled.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    run = reserve(ctx)
    assert "integration" not in run["run"]
    assert main(["task", "show", TASK, "--full", "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)["data"]
    assert shown["review_integration"] is False


@pytest.mark.skipif(os.name == "nt", reason="POSIX flock probe")
def test_reviewer_condition_not_stalled_when_alive_lock_is_held_and_pid_invisible(tmp_path, monkeypatch):
    from swfactory.core import system

    run = runs.create(tmp_path, {"kind": "task", "id": TASK}, "reviewer", "claude", "p", str(tmp_path), "t")
    runs.update(tmp_path, run["id"], lambda r: r.update(
        status="running",
        agent_state="working",
        last_event_at="2020-01-01T00:00:00Z",
        wrapper={"pid": 999999, "start": "1", "alive": str(runs.alive_path(tmp_path, run["id"]))},
    ))
    monkeypatch.setattr(system, "process_start", lambda pid: None)
    review_run = {"id": "rev-1", "agent_run": run["id"]}
    with system.try_lock(runs.alive_path(tmp_path, run["id"])) as acquired:
        assert acquired is True
        assert os.path.exists(runs.alive_path(tmp_path, run["id"]))
        assert review_status.reviewer_condition(tmp_path, review_run) is None

