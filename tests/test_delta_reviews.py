"""A review that is stale only because of a small new change looks at that change."""

import json

import pytest
from conftest import git
from review_support import coverage
from test_claim_launch import TASK
from test_finish import ready_to_finish as ready_to_finish  # noqa: F401
from test_review import MAJOR, cli
from test_review import project as project  # noqa: F401
from test_review import working as working  # noqa: F401
from test_review_runs import amend_design, report
from test_review_runs import ctx as ctx  # noqa: F401

from swfactory import reviews, tasks
from swfactory.cli import main
from swfactory.output import FactoryError


def workspace(ctx):
    return tasks.workspace_path(ctx.store.read_task(TASK))


def change(repo, ctx, lines=5, name="src/fix.py"):
    text = "".join(f"FIX_{n} = {n}\n" for n in range(lines))
    repo.commit(name, text, "small fix", cwd=workspace(ctx))


def review(ctx, tmp_path, kind="quality", verdict="pass", findings=(), full=False):
    run = reviews.start(TASK, kind, None, ctx, full=full)[0]
    reviews.complete(TASK, run["review_id"], report(tmp_path, run, verdict, findings), ctx)
    return run


def gates(ctx):
    return reviews.gates(tasks.catalog(ctx)[TASK], ctx.store.read_task(TASK), tasks._config(ctx), ctx)


def test_delta_review_names_the_change_and_the_previous_findings(ctx, working, tmp_path, capsys):
    first = review(ctx, tmp_path, verdict="fail", findings=[MAJOR])
    assert "delta" not in first["run"] and "delta review" not in first["prompt"]
    change(working, ctx)
    code, out = cli(capsys, "task", "review", TASK, "--type", "quality")
    assert code == 0, out
    data, run = out["data"], out["data"]["run"]
    expected = {"from_run": first["review_id"], "from_commit": first["run"]["commit"], "lines": 5}
    assert data["delta"] == run["delta"] == expected
    assert run["base_commit"] == first["run"]["base_commit"] and run["commit"] != first["run"]["commit"]
    prompt = data["prompt"]
    assert f"This is a delta review. Review {first['review_id']} (verdict fail)" in prompt
    assert f"`git diff {first['run']['commit']} {run['commit']}` (5 lines)" in prompt
    assert f"for context only: `git diff {run['base_commit']} {run['commit']}`" in prompt
    assert "Review exactly commit" not in prompt
    assert "Confirm each previous finding with finding_status" in prompt
    assert f"{first['review_id']}.F1" in prompt and MAJOR["problem"] in prompt
    assert "Coverage must still list" not in prompt
    assert "review-complete" in prompt
    shown = cli(capsys, "task", "show", TASK)[1]["data"]
    assert shown["record"]["review_runs"][-1]["delta"] == expected


def test_delta_review_reused_reservation_keeps_its_prompt(ctx, working, tmp_path):
    review(ctx, tmp_path)
    change(working, ctx)
    first = reviews.start(TASK, "quality", None, ctx)[0]
    second = reviews.start(TASK, "quality", None, ctx)[0]
    assert second["reused"] and second["delta"] == first["delta"] and second["prompt"] == first["prompt"]


def verified(ready, tmp_path, ctx):
    assert main(["task", "verify", TASK]) == 0
    record = ctx.store.read_task(TASK)
    if record["acceptance"]["AC-02"]["commit"] != git("rev-parse", "HEAD", cwd=ready["workspace"]):
        assert main(["task", "verify", TASK, "--manual", "AC-02", "--refresh", "--reason", "unaffected"]) == 0


def conformance_report(tmp_path, run, **overrides):
    path = report(tmp_path, run, overrides.pop("verdict", "pass"))
    data = json.loads(path.read_text())
    data.update(coverage=coverage(run["run"]), deviations=[], **overrides)
    path.write_text(json.dumps(data))
    return path


def finished_context(ready):
    return tasks.Context(ready["repo"].root, ready["store"])


def test_delta_review_conformance_embeds_the_previous_coverage(ready_to_finish, tmp_path):
    ctx = finished_context(ready_to_finish)
    review(ctx, tmp_path)
    first = reviews.start(TASK, "conformance", "claude", ctx)[0]
    previous = conformance_report(tmp_path, first)
    data = json.loads(previous.read_text())
    data["coverage"]["AC-02"].update(status="violated", reason="the calendar skips a week")
    data.update(verdict="fail", diagnosis={"cause": "undetermined", "explanation": "x", "evidence": []})
    previous.write_text(json.dumps(data))
    reviews.complete(TASK, first["review_id"], previous, ctx)

    change(ready_to_finish["repo"], ctx)
    verified(ready_to_finish, tmp_path, ctx)
    assert "delta" in review(ctx, tmp_path)["run"]
    run = reviews.start(TASK, "conformance", "claude", ctx)[0]
    assert run["delta"]["from_run"] == first["review_id"]
    prompt = run["prompt"]
    assert "Coverage must still list every requirement" in prompt
    compact = {key: {"status": row["status"], "reason": row["reason"]} for key, row in data["coverage"].items()}
    assert json.dumps(compact) in prompt

    partial = conformance_report(tmp_path, run)
    cut = json.loads(partial.read_text())
    del cut["coverage"]["AC-02"]
    partial.write_text(json.dumps(cut))
    with pytest.raises(FactoryError, match="every reserved requirement"):
        reviews.complete(TASK, run["review_id"], partial, ctx)
    reviews.complete(TASK, run["review_id"], conformance_report(tmp_path, run), ctx)
    assert gates(ctx)["conformance"] == "passed"


def test_delta_review_full_over_the_line_limit(ctx, working, tmp_path):
    review(ctx, tmp_path)
    change(working, ctx, lines=reviews.DELTA_MAX_LINES)
    run = review(ctx, tmp_path)
    assert run["run"]["delta"]["lines"] == reviews.DELTA_MAX_LINES
    change(working, ctx, lines=reviews.DELTA_MAX_LINES + 1, name="src/big.py")
    run = reviews.start(TASK, "quality", None, ctx)[0]
    assert "delta" not in run and "delta" not in run["run"]
    assert f"Review exactly commit {run['run']['commit']}: git diff " in run["prompt"]


def test_delta_review_full_after_a_binary_change(ctx, working, tmp_path):
    review(ctx, tmp_path)
    (workspace(ctx) / "logo.png").write_bytes(bytes(range(256)))
    git("add", "logo.png", cwd=workspace(ctx))
    git("commit", "-q", "-m", "add a binary file", cwd=workspace(ctx))
    run = reviews.start(TASK, "quality", None, ctx)[0]
    assert "delta" not in run["run"]


def test_delta_review_full_after_a_design_change(ctx, working, tmp_path):
    review(ctx, tmp_path)
    change(working, ctx)
    amend_design(ctx, "More background.")
    assert "delta" not in reviews.start(TASK, "quality", None, ctx)[0]["run"]


def test_delta_review_full_after_merging_the_base(ctx, working, tmp_path):
    first = review(ctx, tmp_path)
    working.commit("src/other.py", "OTHER = 1\n", "work of someone else", cwd=working.root)
    git("merge", "-q", "--no-edit", "main", cwd=workspace(ctx))
    run = reviews.start(TASK, "quality", None, ctx)[0]["run"]
    assert run["base_commit"] != first["run"]["base_commit"] and "delta" not in run


def test_delta_review_full_after_two_deltas_in_a_row(ctx, working, tmp_path):
    kinds = []
    for number in range(5):
        change(working, ctx, name=f"src/fix{number}.py")
        kinds.append("delta" in review(ctx, tmp_path)["run"])
    assert kinds == [False, True, True, False, True]


def test_delta_review_full_without_a_new_commit_or_after_a_rewrite(ctx, working, tmp_path):
    review(ctx, tmp_path)
    assert "delta" not in review(ctx, tmp_path)["run"]
    git("commit", "-q", "--amend", "-m", "rewritten", cwd=workspace(ctx))
    assert "delta" not in reviews.start(TASK, "quality", None, ctx)[0]["run"]


def test_delta_review_full_when_the_previous_result_is_historical(ctx, working, tmp_path):
    first = reviews.start(TASK, "quality", None, ctx)[0]
    change(working, ctx)
    reviews.complete(TASK, first["review_id"], report(tmp_path, first), ctx)  # delivered too late to apply
    assert "delta" not in reviews.start(TASK, "quality", None, ctx)[0]["run"]


def test_delta_review_full_after_an_empty_diff_review(working, capsys, tmp_path):
    assert main(["task", "submit", TASK]) == 0
    ctx = tasks.Context(working.root, tasks.TaskStore(working.root / ".factory/state"))
    run = reviews.start(TASK, "quality", None, ctx, allow_empty_diff=True)[0]
    reviews.complete(TASK, run["review_id"], report(tmp_path, run), ctx)
    change(working, ctx)
    assert "delta" not in reviews.start(TASK, "quality", None, ctx)[0]["run"]


def test_delta_review_full_when_asked(ctx, working, tmp_path, capsys):
    review(ctx, tmp_path)
    change(working, ctx)
    code, out = cli(capsys, "task", "review", TASK, "--type", "quality", "--full")
    assert code == 0, out
    assert "delta" not in out["data"] and "delta" not in out["data"]["run"]
    assert "git diff " + out["data"]["run"]["base_commit"] in out["data"]["prompt"]


def test_delta_review_full_is_not_answered_with_a_reserved_delta(ctx, working, tmp_path):
    review(ctx, tmp_path)
    change(working, ctx)
    reserved = reviews.start(TASK, "quality", None, ctx)[0]
    with pytest.raises(FactoryError) as exc:
        reviews.start(TASK, "quality", None, ctx, full=True)
    assert exc.value.code == "review_in_flight" and reserved["review_id"] in exc.value.message


def test_delta_review_full_flag_is_not_for_recorded_reports(ctx, tmp_path, capsys):
    code, out = cli(capsys, "task", "review", TASK, "--record", str(tmp_path / "r.json"), "--full")
    assert code == 2 and out["error"]["code"] == "usage_error"


def test_delta_review_gates_pass_and_finish(ready_to_finish, tmp_path, capsys):
    ctx = finished_context(ready_to_finish)
    review(ctx, tmp_path)
    change(ready_to_finish["repo"], ctx)
    verified(ready_to_finish, tmp_path, ctx)
    assert gates(ctx)["quality"] == "stale"
    assert "delta" in review(ctx, tmp_path)["run"]
    capsys.readouterr()
    assert cli(capsys, "task", "show", TASK)[1]["data"]["review_status"] == {"quality": "passed"}
    code, out = cli(capsys, "task", "finish", TASK, "--memory", "none")
    assert code == 0, out
