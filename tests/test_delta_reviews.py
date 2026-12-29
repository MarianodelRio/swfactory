"""A review that is stale only because of a small new change looks at that change."""

import json

import pytest
from conftest import TASK, cli, git
from review_support import prove
from test_finish import ready_to_finish as ready_to_finish  # noqa: F401
from test_review import MAJOR
from test_review import working as working  # noqa: F401
from test_review_runs import amend_design, report
from test_review_runs import ctx as ctx  # noqa: F401

from swfactory.app import task_context
from swfactory.app.review import reviews
from swfactory.app.review import status as review_status
from swfactory.app.task import catalog as task_catalog
from swfactory.core.output import FactoryError
from swfactory.store.state import TaskStore


def workspace(ctx):
    return task_context.workspace_path(ctx.store.read_task(TASK))


def change(repo, ctx, lines=5, name="src/fix.py"):
    text = "".join(f"FIX_{n} = {n}\n" for n in range(lines))
    repo.commit(name, text, "small fix", cwd=workspace(ctx))
    prove()


def review(ctx, tmp_path, verdict="pass", findings=(), whole=False):
    run = reviews.start(TASK, None, ctx, whole=whole)[0]
    reviews.complete(TASK, run["review_id"], report(tmp_path, run, verdict, findings), ctx)
    return run


def gates(ctx):
    return review_status.gates(
        task_catalog.catalog(ctx)[TASK], ctx.store.read_task(TASK), task_context.task_config(ctx), ctx)


def test_delta_review_names_the_change_and_the_previous_findings(ctx, working, tmp_path, capsys):
    first = review(ctx, tmp_path, verdict="fail", findings=[MAJOR])
    assert "delta" not in first["run"] and "delta review" not in first["prompt"]
    change(working, ctx)
    code, out = cli(capsys, "task", "review", TASK, "--full")
    assert code == 0, out
    data, run = out["data"], out["data"]["run"]
    expected = {"from_run": first["review_id"], "from_commit": first["run"]["commit"]}
    assert data["delta"] == run["delta"] == expected
    assert run["base_commit"] == first["run"]["base_commit"] and run["commit"] != first["run"]["commit"]
    prompt = data["prompt"]
    assert f"This is a delta review: review {first['review_id']} (verdict fail)" in prompt
    assert f"git diff --stat {first['run']['commit']}..{run['commit']}" in prompt
    assert f"for context only: `git diff {run['base_commit']}..{run['commit']} -- <path>`" in prompt
    assert " small fix" in prompt and " task work" not in prompt  # only the new commits
    assert f"{first['review_id']}.F1" in prompt and MAJOR["problem"] in prompt
    shown = cli(capsys, "task", "show", TASK)[1]["data"]
    assert shown["record"]["review_runs"][-1]["delta"] == expected


def test_delta_review_reused_reservation_keeps_its_prompt(ctx, working, tmp_path):
    review(ctx, tmp_path)
    change(working, ctx)
    first = reviews.start(TASK, None, ctx)[0]
    second = reviews.start(TASK, None, ctx)[0]
    assert second["reused"] and second["delta"] == first["delta"] and second["prompt"] == first["prompt"]


def verified(ready, tmp_path, ctx):
    prove()


def finished_context(ready):
    return task_context.Context(ready["repo"].root, ready["store"])


def test_delta_review_has_no_line_limit(ctx, working, tmp_path):
    review(ctx, tmp_path)
    change(working, ctx, lines=2000)
    assert "delta" in review(ctx, tmp_path)["run"]


def test_delta_review_full_after_a_binary_change(ctx, working, tmp_path):
    review(ctx, tmp_path)
    (workspace(ctx) / "logo.png").write_bytes(bytes(range(256)))
    git("add", "logo.png", cwd=workspace(ctx))
    git("commit", "-q", "-m", "add a binary file", cwd=workspace(ctx))
    prove()
    run = reviews.start(TASK, None, ctx)[0]
    assert "delta" not in run["run"]


def test_delta_review_full_after_a_design_change(ctx, working, tmp_path):
    review(ctx, tmp_path)
    change(working, ctx)
    amend_design(ctx, "More background.")
    assert "delta" not in reviews.start(TASK, None, ctx)[0]["run"]


def test_delta_review_full_after_merging_the_base(ctx, working, tmp_path):
    first = review(ctx, tmp_path)
    working.commit("src/other.py", "OTHER = 1\n", "work of someone else", cwd=working.root)
    git("merge", "-q", "--no-edit", "main", cwd=workspace(ctx))
    prove()
    run = reviews.start(TASK, None, ctx)[0]["run"]
    assert run["base_commit"] != first["run"]["base_commit"] and "delta" not in run


def test_delta_review_full_after_three_deltas_in_a_row(ctx, working, tmp_path):
    first = review(ctx, tmp_path)
    assert "delta" not in first["run"]

    def seed_two_deltas(state):
        base_run = state["review_runs"][-1]
        base_report = state["reviews"][-1]
        d1 = {**base_run, "id": "seed-d1", "delta": {"from_run": base_run["id"], "from_commit": base_run["commit"]}}
        d2 = {**base_run, "id": "seed-d2", "delta": {"from_run": "seed-d1", "from_commit": base_run["commit"]}}
        r1 = {**base_report, "run_id": "seed-d1", "round": base_report["round"] + 1}
        r2 = {**base_report, "run_id": "seed-d2", "round": base_report["round"] + 2}
        return {**state, "review_runs": [*state["review_runs"], d1, d2], "reviews": [*state["reviews"], r1, r2]}

    ctx.store.update_task(TASK, seed_two_deltas, "seed two delta reviews")

    change(working, ctx, name="src/fix1.py")
    assert "delta" in review(ctx, tmp_path)["run"]

    change(working, ctx, name="src/fix2.py")
    assert "delta" not in review(ctx, tmp_path)["run"]

    change(working, ctx, name="src/fix3.py")
    assert "delta" in reviews.start(TASK, None, ctx)[0]["run"]


def test_delta_review_full_without_a_new_commit_or_after_a_rewrite(ctx, working, tmp_path):
    review(ctx, tmp_path)
    assert "delta" not in review(ctx, tmp_path)["run"]
    git("commit", "-q", "--amend", "-m", "rewritten", cwd=workspace(ctx))
    prove()
    assert "delta" not in reviews.start(TASK, None, ctx)[0]["run"]


def test_delta_review_full_when_the_previous_result_is_historical(ctx, working, tmp_path):
    first = reviews.start(TASK, None, ctx)[0]
    change(working, ctx)
    reviews.complete(TASK, first["review_id"], report(tmp_path, first), ctx)  # delivered too late to apply
    assert "delta" not in reviews.start(TASK, None, ctx)[0]["run"]


def test_delta_review_full_after_an_empty_diff_review(working, capsys, tmp_path):
    prove()
    ctx = task_context.Context(working.root, TaskStore(working.root / ".factory/state"))
    run = reviews.start(TASK, None, ctx, allow_empty_diff=True)[0]
    path = report(tmp_path, run, "fail")
    data = json.loads(path.read_text())
    for row in data["coverage"].values():
        row["status"] = "unverified"
    path.write_text(json.dumps(data))
    reviews.complete(TASK, run["review_id"], path, ctx)
    change(working, ctx)
    assert "delta" not in reviews.start(TASK, None, ctx)[0]["run"]


def test_delta_review_whole_diff_when_asked(ctx, working, tmp_path, capsys):
    review(ctx, tmp_path)
    change(working, ctx)
    code, out = cli(capsys, "task", "review", TASK, "--whole", "--full")
    assert code == 0, out
    assert "delta" not in out["data"] and "delta" not in out["data"]["run"]
    assert f"git diff {out['data']['run']['base_commit']}.." in out["data"]["prompt"]


def test_delta_review_full_is_not_answered_with_a_reserved_delta(ctx, working, tmp_path):
    review(ctx, tmp_path)
    change(working, ctx)
    reserved = reviews.start(TASK, None, ctx)[0]
    with pytest.raises(FactoryError) as exc:
        reviews.start(TASK, None, ctx, whole=True)
    assert exc.value.code == "review_in_flight" and reserved["review_id"] in exc.value.message


def test_delta_review_gates_pass_and_finish(ready_to_finish, tmp_path, capsys):
    ctx = finished_context(ready_to_finish)
    review(ctx, tmp_path)
    change(ready_to_finish["repo"], ctx)
    verified(ready_to_finish, tmp_path, ctx)
    assert gates(ctx)["review"] == "stale"
    assert "delta" in review(ctx, tmp_path)["run"]
    capsys.readouterr()
    assert cli(capsys, "task", "show", TASK)[1]["data"]["review_status"] == {"review": "passed"}
    code, out = cli(capsys, "task", "finish", TASK, "--memory", "none")
    assert code == 0, out
