"""Managed reviews retain results independently of terminal and task liveness."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from review_support import commit_work, prove
from test_claim_launch import TASK
from test_review import MAJOR, MINOR, cli
from test_review import project as project  # noqa: F401
from test_review import working as working  # noqa: F401

from swfactory import design, reviews, tasks
from swfactory.cli import build_parser, main
from swfactory.output import EXIT_USAGE, FactoryError
from swfactory.state import TaskStore


@pytest.fixture
def ctx(working, capsys):
    # Reviews of an empty diff are refused, so the task has some work.
    commit_work(working)
    prove()
    capsys.readouterr()
    return tasks.Context(working.root, TaskStore(working.root / ".factory/state"))


def reserve(ctx, kind="quality", agent=None):
    return reviews.start(TASK, kind, agent, ctx)[0]


def report(tmp_path, run, verdict="pass", findings=()):
    path = tmp_path / f"{run['review_id']}.json"
    data = {"type": run["type"], "commit": run["run"]["commit"],
            "verdict": verdict, "findings": list(findings)}
    if verdict == "fail" or any(f["severity"] in ("major", "blocker") for f in findings):
        data["diagnosis"] = {"cause": "undetermined", "explanation": "fixture does not establish causality",
                             "evidence": []}
    path.write_text(json.dumps(data))
    return path


def test_native_reservation_and_direct_delivery(ctx, tmp_path):
    run = reserve(ctx)
    assert not run["launched"]
    assert run["review_id"] in run["prompt"] and "review-complete" in run["prompt"]
    assert "git diff " + run["run"]["base_commit"] in run["prompt"]
    assert reviews.gates(tasks.catalog(ctx)[TASK], ctx.store.read_task(TASK), tasks._config(ctx), ctx) == {
        "quality": "reserved"}
    saved = reviews.complete(TASK, run["review_id"], report(tmp_path, run), ctx)[0]
    assert saved["review"]["verdict"] == "pass" and not saved["review"]["historical"]
    assert reviews.wait(TASK, run["review_id"], 0, ctx)["pending"] is False


def test_same_request_never_launches_another_agent(ctx, fake_orca):
    first = reserve(ctx, agent="codex")
    second = reserve(ctx, agent="codex")
    assert second["reused"] and first["review_id"] == second["review_id"]
    calls = [c for c in fake_orca.calls() if c[:2] == ["agent", "launch"]]
    assert len(calls) == 2  # lead, reviewer
    assert first["run"]["terminal"] and first["run"]["operation_id"]


def test_ambiguous_launch_is_retained_and_not_repeated(ctx, monkeypatch):
    def lost(*args, **kwargs):
        raise FactoryError("orca_unavailable", "lost reply")

    monkeypatch.setattr("swfactory.orca.launch_agent", lost)
    with pytest.raises(FactoryError):
        reserve(ctx, agent="codex")
    run = ctx.store.read_task(TASK)["review_runs"][-1]
    assert run["status"] == "launch_unknown"
    assert reserve(ctx, agent="codex")["reused"]


def test_conformance_waits_for_current_quality_pass(ctx, tmp_path):
    from review_support import manual_evidence

    with pytest.raises(FactoryError, match="quality"):
        reserve(ctx, "conformance")
    quality = reserve(ctx)
    reviews.complete(TASK, quality["review_id"], report(tmp_path, quality), ctx)
    manual_evidence(TASK, tmp_path)
    assert reserve(ctx, "conformance")["launched"]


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


@pytest.mark.parametrize("field,value", [("commit", "0" * 40), ("type", "conformance")])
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
    assert reviews.gates(tasks.catalog(ctx)[TASK], ctx.store.read_task(TASK), tasks._config(ctx), ctx) == {
        "quality": "passed"}
    assert ctx.store.read_task(TASK)["review_runs"][0]["status"] == "cancelled"


def test_changed_code_is_visible_before_finish(ctx, tmp_path, working, capsys):
    run = reserve(ctx)
    reviews.complete(TASK, run["review_id"], report(tmp_path, run), ctx)
    cwd = tasks.workspace_path(ctx.store.read_task(TASK))
    working.commit("src/new.py", "x = 1\n", "change after review", cwd=cwd)
    code, shown = cli(capsys, "task", "show", TASK)
    assert code == 0 and shown["data"]["review_status"] == {"quality": "stale"}
    task = tasks.catalog(ctx)[TASK]
    assert tasks.pending_reviews(task, ctx.store.read_task(TASK), tasks._config(ctx), ctx) == ["quality"]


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
    cwd = tasks.workspace_path(ctx.store.read_task(TASK))
    working.commit("src/new.py", "x = 1\n", "concurrent correction", cwd=cwd)
    saved = reviews.complete(TASK, run["review_id"], report(tmp_path, run), ctx)[0]
    assert saved["review"]["historical"]
    assert reviews.gates(tasks.catalog(ctx)[TASK], ctx.store.read_task(TASK), tasks._config(ctx), ctx) == {
        "quality": "stale"}


def test_launch_prompt_replaces_terminal_scraping(ctx, fake_orca, tmp_path):
    run = reserve(ctx, agent="codex")
    calls = [c for c in fake_orca.calls() if c[:2] == ["agent", "launch"]]
    assert "review-complete" in calls[-1][calls[-1].index("--prompt") + 1]
    reviews.complete(TASK, run["review_id"], report(tmp_path, run), ctx)
    assert not [c for c in fake_orca.calls() if c[:2] == ["terminal", "read"]]


def test_result_delivered_before_launch_reply_keeps_receipt(ctx, tmp_path, monkeypatch):
    def launch(*args, **kwargs):
        run = ctx.store.read_task(TASK)["review_runs"][-1]
        data = {"review_id": run["id"], "type": run["type"], "run": run}
        reviews.complete(TASK, run["id"], report(tmp_path, data), ctx)
        return {"terminal": "term-fast", "operation_id": "op-fast", "kind": "terminal"}

    monkeypatch.setattr("swfactory.orca.launch_agent", launch)
    run = reserve(ctx, agent="codex")["run"]
    assert run["status"] == "completed" and run["terminal"] == "term-fast" and run["operation_id"] == "op-fast"


def test_rework_keeps_agents_and_models_for_reviews(project, tmp_path, capsys):  # noqa: F811
    from review_support import manual_evidence

    assert main(["task", "claim", TASK]) == 0
    (project.root / ".factory/config.toml").write_text('[models.claude]\nreviewer = "sonnet"\n')
    assert main(["task", "launch", TASK, "--agent", "claude", "--reviewer", "codex"]) == 0
    prove()
    ctx = tasks.Context(project.root, TaskStore(project.root / ".factory/state"))
    cwd = tasks.workspace_path(ctx.store.read_task(TASK))
    project.commit("src/new.py", "x = 1\n", "work, so the task does not count as merged", cwd=cwd)
    ctx.store.update_task(TASK, lambda s: {**s, "state": "to_merge"}, "test")
    ctx.store.release_claim(TASK)  # as `task finish` does
    tasks.rework(TASK, "change it", ctx)
    prove()
    capsys.readouterr()
    quality = reserve(ctx)
    assert (quality["run"]["agent"], quality["run"]["model"]) == ("claude-subagent", "sonnet")
    reviews.complete(TASK, quality["review_id"], report(tmp_path, quality), ctx)
    manual_evidence(TASK, tmp_path)
    assert reserve(ctx, "conformance")["run"]["agent"] == "codex"


def test_agent_unknown_subagent_label_is_the_native_quality_review(ctx, capsys):
    code, out = cli(capsys, "task", "review", TASK, "--type", "quality", "--agent", "claude-subagent")
    assert code == 0, out
    assert not out["data"]["launched"] and out["data"]["agent"] == "codex-subagent"  # the task's lead


def test_agent_unknown_subagent_label_cannot_do_conformance(ctx):
    with pytest.raises(FactoryError) as exc:
        reserve(ctx, "conformance", "claude-subagent")
    assert exc.value.code == "review_agent_unknown" and "--agent claude" in exc.value.message
    assert not ctx.store.read_task(TASK).get("review_runs")


@pytest.mark.parametrize("agent", ["foo", "foo-subagent", ""])
def test_agent_unknown_is_refused_before_reserving(ctx, capsys, agent):
    code, out = cli(capsys, "task", "review", TASK, "--type", "quality", "--agent", agent)
    assert code == EXIT_USAGE and out["error"]["code"] == "review_agent_unknown", out
    assert "claude" in out["error"]["message"] and "codex" in out["error"]["message"]
    assert not ctx.store.read_task(TASK).get("review_runs")


@pytest.fixture
def no_diff(working, capsys):
    prove()
    capsys.readouterr()
    return tasks.Context(working.root, TaskStore(working.root / ".factory/state"))


def test_empty_diff_is_refused_without_reserving(no_diff, capsys):
    code, out = cli(capsys, "task", "review", TASK, "--type", "quality")
    assert code == 3 and out["error"]["code"] == "review_empty_diff"
    assert "--allow-empty-diff" in out["error"]["message"]
    assert not no_diff.store.read_task(TASK).get("review_runs")


def test_allow_empty_diff_reserves_and_tells_the_reviewer(no_diff, capsys):
    code, out = cli(capsys, "task", "review", TASK, "--type", "quality", "--allow-empty-diff")
    assert code == 0, out
    assert out["data"]["run"]["empty_diff"] is True
    prompt = out["data"]["prompt"]
    assert "is empty" in prompt and "against the requirements" in prompt and "git diff " not in prompt.split(
        "Reserved review contract")[0].split(f"Review task {TASK}")[1]
    assert no_diff.store.read_task(TASK)["review_runs"][-1]["empty_diff"] is True


def test_allow_empty_diff_flag_does_not_mark_a_real_diff(ctx, capsys):
    code, out = cli(capsys, "task", "review", TASK, "--type", "quality", "--allow-empty-diff")
    assert code == 0, out
    assert "empty_diff" not in out["data"]["run"]
    assert "git diff " + out["data"]["run"]["base_commit"] in out["data"]["prompt"]


@pytest.mark.parametrize("recorded", [True, False])
def test_manual_evidence_stale_refuses_conformance_until_manual_refresh(ctx, working, tmp_path, capsys, recorded):


    evidence = tmp_path / "note.txt"
    evidence.write_text("calendar shows the occurrences")
    manual = ["task", "verify", TASK, "--manual", "AC-02", "--evidence", str(evidence)]
    if recorded:
        assert main(manual) == 0
    workspace = tasks.workspace_path(ctx.store.read_task(TASK))
    working.commit("src/bookings/model.py", "RULE = 'monthly'\n", "change behavior", cwd=workspace)
    prove()
    capsys.readouterr()
    quality = reserve(ctx)
    reviews.complete(TASK, quality["review_id"], report(tmp_path, quality), ctx)
    runs = ctx.store.read_task(TASK)["review_runs"]
    capsys.readouterr()

    code, out = cli(capsys, "task", "review", TASK, "--type", "conformance")
    assert (code, out["error"]["code"]) == (3, "manual_evidence_stale")
    assert out["error"]["details"] == ["AC-02"] and "AC-02" in out["error"]["message"]
    assert ctx.store.read_task(TASK)["review_runs"] == runs

    if not recorded:
        assert main(manual) == 0
    else:
        assert main(["task", "verify", TASK, "--manual", "AC-02", "--refresh",
                     "--reason", "only tests changed"]) == 0
    capsys.readouterr()
    assert reserve(ctx, "conformance")["launched"]


def amend_design(ctx, extra):
    """Add prose to the approved design and approve it again."""
    path = ctx.main_checkout / tasks.catalog(ctx)[TASK]["design"]
    text = f"{path.read_text(encoding='utf-8')}\n## Background\n\n{extra}\n"
    path.write_text(text, encoding="utf-8")
    approval = path.parent / "approval.json"
    data = json.loads(approval.read_text(encoding="utf-8"))
    approval.write_text(json.dumps({**data, "design_digest": design.digest(text)}), encoding="utf-8")
    return text


def test_design_snapshot_replaces_the_design_in_the_run(ctx, capsys):
    text = (ctx.main_checkout / tasks.catalog(ctx)[TASK]["design"]).read_text(encoding="utf-8")
    code, out = cli(capsys, "task", "review", TASK, "--type", "quality")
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
    assert main(["task", "review", TASK, "--type", "quality", "--json"]) == 0
    printed = capsys.readouterr().out
    data = json.loads(printed)["data"]
    snapshot = ctx.store.root.resolve() / data["run"]["design_snapshot"]
    assert snapshot.stat().st_size > 30_000
    assert len(data["prompt"].encode()) < 10 * 1024 and len(printed.encode()) < 15 * 1024
    assert f"read the approved design from {snapshot}" in data["prompt"]
    assert "weekly calendar. A long" not in data["prompt"] and "design_text" not in data["prompt"]
    assert not list(snapshot.parent.glob("review-*.md"))


def test_compact_prompt_moves_a_large_contract_to_a_file(ctx, tmp_path, fake_orca):
    first = reserve(ctx)
    finding = {**MAJOR, "problem": "the retry duplicates the booking. " * 900}
    reviews.complete(TASK, first["review_id"], report(tmp_path, first, "fail", [finding]), ctx)
    run = reserve(ctx, agent="codex")
    full = ctx.store.root.resolve() / "evidence" / TASK / f"review-{run['review_id']}.md"
    assert len(run["prompt"].encode()) < 2 * 1024 and str(full) in run["prompt"]
    contents = full.read_text(encoding="utf-8")
    assert len(contents.encode()) > 24 * 1024
    assert "Reserved review contract" in contents and f"--review {run['review_id']}" in contents
    launch = [c for c in fake_orca.calls() if c[:2] == ["agent", "launch"]][-1]
    assert launch[launch.index("--prompt") + 1] == run["prompt"]


def make_legacy(ctx):
    """Turn the last run into one recorded by a version that embedded the design."""

    def apply(state):
        run = state["review_runs"][-1]
        run.pop("design_snapshot")
        run["design_text"] = "the whole design, as it was embedded"
        return state

    ctx.store.update_task(TASK, apply, "legacy")


def test_legacy_design_text_run_waits_completes_and_gates(ctx, tmp_path):
    run = reserve(ctx)
    make_legacy(ctx)
    assert reviews.wait(TASK, run["review_id"], 0, ctx)["pending"]
    saved = reviews.complete(TASK, run["review_id"], report(tmp_path, run), ctx)[0]
    assert saved["review"]["verdict"] == "pass" and not saved["review"]["historical"]
    assert reviews.wait(TASK, run["review_id"], 0, ctx)["review"]["verdict"] == "pass"
    assert reviews.gates(tasks.catalog(ctx)[TASK], ctx.store.read_task(TASK), tasks._config(ctx), ctx) == {
        "quality": "passed"}


def test_legacy_design_text_run_gets_a_snapshot_when_reused(ctx):
    first = reserve(ctx)
    snapshot = ctx.store.root / first["run"]["design_snapshot"]
    snapshot.unlink()
    make_legacy(ctx)
    second = reserve(ctx)
    assert second["reused"] and second["review_id"] == first["review_id"]
    assert "design_text" not in second["run"] and "the whole design" not in second["prompt"]
    assert str(snapshot.resolve()) in second["prompt"] and snapshot.is_file()
    stored = ctx.store.read_task(TASK)["review_runs"][-1]
    assert stored["design_snapshot"] == first["run"]["design_snapshot"]
    assert stored["design_text"] == "the whole design, as it was embedded"  # existing state is not shrunk


def waited(capsys, *argv):
    assert main(["task", "wait", TASK, "--timeout", "0", *argv]) == 0
    return capsys.readouterr().out


def test_wait_takes_the_newest_unfinished_review_and_answers_compact(ctx, tmp_path, capsys):
    cancelled = reserve(ctx)
    reviews.cancel(TASK, cancelled["review_id"], "gone", ctx)
    run = reserve(ctx)
    assert json.loads(waited(capsys, "--json"))["data"] == {"pending": True}
    assert waited(capsys) == "review pending\n"
    full = json.loads(waited(capsys, "--json", "--full"))["data"]
    assert full["run"]["id"] == run["review_id"] and full["review"] is None

    blocker = {**MAJOR, "severity": "blocker", "problem": "loses data\non retry"}
    reviews.complete(TASK, run["review_id"], report(tmp_path, run, "fail", [blocker, MINOR]), ctx)
    data = json.loads(waited(capsys, "--json"))["data"]  # already delivered: the newest of all
    key = f"{run['review_id']}.F1"
    assert data == {"verdict": "fail", "round": 1, "findings": {"blocker": 1, "major": 0, "minor": 1},
                    "open": [{"id": key, "problem": blocker["problem"], "file": "src/x.py", "line": 4}]}
    assert waited(capsys) == (f"quality fail, round 1: 1 blocker, 0 major, 1 minor; "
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
    assert out["error"]["next"] == f"swfactory task review {TASK} --type quality"


@pytest.mark.parametrize("timeout", ["-1", "601"])
def test_wait_timeout_is_bounded(timeout, capsys):
    code, out = cli(capsys, "task", "wait", TASK, "--timeout", timeout)
    assert (code, out["error"]["code"]) == (EXIT_USAGE, "usage_error")


def test_wait_waits_up_to_600_seconds_and_300_by_default():
    parser = build_parser()
    assert parser.parse_args(["task", "wait", TASK]).timeout == 300
    assert parser.parse_args(["task", "wait", TASK, "--timeout", "600"]).timeout == 600
