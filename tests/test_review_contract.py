"""Coverage, finding continuity and budgets operate on the durable review lifecycle."""

import json

import pytest
from conftest import TASK
from review_support import coverage
from test_review import MAJOR
from test_review_runs import ctx as ctx  # noqa: F401
from test_review_runs import report, reserve
from test_review_runs import working as working  # noqa: F401

from swfactory.adapters import git
from swfactory.app import task_context
from swfactory.app.improve import improve
from swfactory.app.review import reviews
from swfactory.app.review import status as review_status
from swfactory.app.task import blocks as task_blocks
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import status as task_status
from swfactory.app.task import verify as task_verify
from swfactory.board import collect
from swfactory.core.output import FactoryError
from swfactory.domain import proof, task_states


def deliver(ctx, tmp_path, run, verdict="pass", findings=(), **fields):
    path = report(tmp_path, run, verdict, findings)
    data = json.loads(path.read_text())
    data.update(fields)
    path.write_text(json.dumps(data))
    return reviews.complete(TASK, run["review_id"], path, ctx)[0]


def status(ctx):
    return review_status.gates(
        task_catalog.catalog(ctx)[TASK], ctx.store.read_task(TASK), task_context.task_config(ctx), ctx)


def test_a_pass_without_coverage_cannot_complete(ctx, tmp_path):
    run = reserve(ctx)
    with pytest.raises(FactoryError, match="coverage"):
        deliver(ctx, tmp_path, run, coverage={})
    assert status(ctx)["review"] == "running"


@pytest.mark.parametrize("change", ["missing", "unknown", "unverified", "no_note", "wrong_evidence", "no_bound"])
def test_incomplete_or_misbound_conformance_is_rejected(ctx, tmp_path, change):
    run = reserve(ctx)
    rows = coverage(run["run"])
    if change == "missing":
        rows.pop("AC-01")
    elif change == "unknown":
        rows["AC-99"] = rows["AC-01"]
    elif change == "unverified":
        rows["AC-01"]["status"] = "unverified"
    elif change == "no_note":
        rows["AC-01"].pop("note")
    elif change == "wrong_evidence":
        rows["AC-01"]["evidence"] = ["evidence/not-reserved.txt"]
    else:
        rows["AC-01"]["evidence"] = [f"git:{run['run']['commit']}"]
    with pytest.raises(FactoryError):
        deliver(ctx, tmp_path, run, coverage=rows)
    assert not ctx.store.read_task(TASK)["reviews"]


def test_complete_conformance_uses_reserved_sources_and_is_idempotent(ctx, tmp_path):
    run = reserve(ctx)
    snapshot = run["run"]
    assert "Acceptance criteria" in (ctx.store.root / snapshot["design_snapshot"]).read_text(encoding="utf-8")
    assert snapshot["verification_digest"]
    fields = {"coverage": coverage(snapshot)}
    first = deliver(ctx, tmp_path, run, **fields)
    assert deliver(ctx, tmp_path, run, **fields)["review"] == first["review"]
    assert status(ctx)["review"] == "passed"
    evidence = snapshot["acceptance_evidence"]["AC-02"]
    (ctx.store.root / evidence).unlink()
    assert status(ctx)["review"] == "evidence_missing"


def test_new_verification_definition_invalidates_review_context(ctx, tmp_path):
    run = reserve(ctx)
    deliver(ctx, tmp_path, run)
    cfg = ctx.main_checkout / ".factory/config.toml"
    cfg.parent.mkdir(exist_ok=True)
    cfg.write_text('[checks]\ntest = "python --version"\n')
    assert status(task_context.Context(ctx.main_checkout, ctx.store))["review"] == "stale"


def test_compiled_task_cannot_silently_drop_an_approved_obligation(ctx):
    import yaml

    task = task_catalog.catalog(ctx)[TASK]
    path = ctx.main_checkout / task["design"]
    compiled = path.parent / "tasks.yaml"
    data = yaml.safe_load(compiled.read_text())
    data["tasks"][0]["acceptance"].pop("AC-02")
    compiled.write_text(yaml.safe_dump(data))
    with pytest.raises(FactoryError, match="approved design"):
        reserve(ctx)


def test_passes_do_not_spend_failure_allowance(ctx, tmp_path):
    for _ in range(2):
        deliver(ctx, tmp_path, reserve(ctx))
    failed = deliver(ctx, tmp_path, reserve(ctx), "fail", [MAJOR])
    assert failed["state"] == "in_review"
    saved = ctx.store.read_task(TASK)
    assert saved["review_diagnosis"]["failed_rounds"] == 1
    assert saved["review_diagnosis"]["cause"] == "undetermined"


def test_findings_require_explicit_resolution_and_survive_continuation(ctx, tmp_path):
    first = deliver(ctx, tmp_path, reserve(ctx), "fail", [MAJOR])
    finding_id = first["review"]["findings"][0]["id"]
    second = reserve(ctx)
    with pytest.raises(FactoryError, match="assess"):
        deliver(ctx, tmp_path, second)
    partial = {finding_id: {"status": "partial", "reason": "move is fixed but copy retry still duplicates"}}
    failed = deliver(ctx, tmp_path, second, "fail", finding_status=partial,
                     diagnosis={"cause": "incomplete_fix", "explanation": "copy retry is still uncovered",
                                "evidence": ["tests/test_retry.py::test_copy_retry"]})
    assert failed["state"] == "blocked"
    assert ctx.store.read_task(TASK)["review_diagnosis"]["failed_rounds"] == 2
    task_blocks.unblock(TASK, ctx)
    assert ctx.store.read_task(TASK)["review_period"] == 1
    third = reserve(ctx)
    assert third["run"]["previous_findings"][finding_id]["status"] == "partial"
    resolution = {finding_id: {"status": "resolved", "reason": "retry test now checks no duplicate copy"}}
    deliver(ctx, tmp_path, third, finding_status=resolution)
    assert status(ctx)["review"] == "passed"
    assert deliver(ctx, tmp_path, reserve(ctx), "fail", [MAJOR])["state"] == "in_review"


def test_disputed_finding_cannot_pass(ctx, tmp_path):
    first = deliver(ctx, tmp_path, reserve(ctx), "fail", [MAJOR])
    finding_id = first["review"]["findings"][0]["id"]
    with pytest.raises(FactoryError, match="unresolved"):
        deliver(ctx, tmp_path, reserve(ctx), finding_status={
            finding_id: {"status": "disputed", "reason": "the lead disagrees"}})


def test_assessment_cannot_lower_the_severity_of_an_unresolved_finding(ctx, tmp_path):
    first = deliver(ctx, tmp_path, reserve(ctx), "fail", [MAJOR])
    finding_id = first["review"]["findings"][0]["id"]
    with pytest.raises(FactoryError, match="assessment"):
        deliver(ctx, tmp_path, reserve(ctx), "fail", finding_status={
            finding_id: {"status": "partial", "reason": "not fixed", "severity": "minor"}})


def test_late_prior_period_result_cannot_consume_new_allowance(ctx, tmp_path):
    run = reserve(ctx)
    ctx.store.update_task(
        TASK, lambda s: task_states.transition(s, "block", reason=task_states.REVIEW_NOT_CONVERGING), "test")
    task_blocks.unblock(TASK, ctx)
    result = deliver(ctx, tmp_path, run, "fail", [MAJOR])
    assert result["review"]["historical"] and result["state"] == "in_review"
    assert ctx.store.read_task(TASK).get("review_diagnosis") is None


def test_a_failed_review_can_record_unverified_coverage(ctx, tmp_path):
    run = reserve(ctx)
    rows = coverage(run["run"])
    rows["AC-01"]["status"] = "unverified"
    result = deliver(ctx, tmp_path, run, "fail", [MAJOR], coverage=rows)
    assert result["review"]["coverage"]["AC-01"]["status"] == "unverified"
    assert result["state"] == "in_review"


def test_old_findings_are_not_assessed_by_the_one_review(ctx):
    ctx.store.update_task(TASK, lambda s: {**s, "reviews": [
        {"type": "quality", "verdict": "fail", "findings": [MAJOR]}]}, "old-state")
    run = reserve(ctx)
    old = run["run"]["previous_findings"]
    assert old == {}  # findings of the 3.x review types are history


def test_manual_evidence_must_cover_current_behavior(ctx, tmp_path, working):
    old = reserve(ctx)
    reviews.cancel(TASK, old["review_id"], "correct behavior before review", ctx)
    cwd = task_context.workspace_path(ctx.store.read_task(TASK))
    working.commit("src/change.py", "print('changed')", "change after manual observation", cwd=cwd)
    task_verify.verify(TASK, ctx)  # refreshes automatic evidence, not the manual observation
    with pytest.raises(FactoryError, match="stale or missing for AC-02"):
        reserve(ctx)
    stale = {**old["run"], "acceptance_status": {**old["run"]["acceptance_status"], "AC-02": "stale"}}
    with pytest.raises(FactoryError, match="verification did not pass"):
        proof.validate_coverage({"coverage": coverage(stale), "verdict": "pass"}, stale)


@pytest.mark.parametrize("diagnosis", [None, "the retry still duplicates"])
def test_diagnosis_is_optional_free_text(ctx, tmp_path, diagnosis):
    fields = {} if diagnosis is None else {"diagnosis": diagnosis}
    deliver(ctx, tmp_path, reserve(ctx), "fail", [MAJOR], **fields)
    saved = ctx.store.read_task(TASK)["review_diagnosis"]
    assert saved["cause"] == "undetermined"
    assert saved["explanation"] == (diagnosis or "No diagnosis supplied")


def test_a_violated_requirement_or_serious_finding_forces_a_fail(ctx, tmp_path):
    run = reserve(ctx)
    rows = coverage(run["run"])
    rows["AC-01"].update(status="violated", note="the calendar skips a week")
    assert deliver(ctx, tmp_path, run, coverage=rows)["review"]["verdict"] == "fail"


@pytest.mark.allow_unknown_record_keys
def test_old_review_types_are_history_and_do_not_satisfy_the_gate(ctx):
    record = ctx.store.read_task(TASK)
    commit = git.run(["rev-parse", "HEAD"], task_context.workspace_path(record))
    old = {"type": "conformance", "id": "old", "status": "completed", "commit": commit, "agent": "codex",
           "design_text": "x", "report_version": 2}
    report = {"type": "conformance", "run_id": "old", "commit": commit, "verdict": "pass", "findings": [],
              "round": 1, "reviewer": "codex"}
    quality = {"type": "quality", "id": "q", "status": "running", "commit": commit, "agent": "claude-subagent"}
    ctx.store.update_task(TASK, lambda s: {**s, "review_runs": [old, quality], "reviews": [report]}, "legacy")
    assert status(ctx) == {"review": "missing"}
    # history in the views: no gate of theirs, and one review everywhere
    row = next(t for t in collect.collect(ctx, ctx.main_checkout.parent / "home")["tasks"] if t["id"] == TASK)
    assert row["review_status"] == {"review": "missing"}
    assert [r["type"] for r in row["review_details"]] == ["conformance"]
    listed = next(t for t in task_status.status(ctx)[0]["tasks"] if t["id"] == TASK)
    assert listed["review_status"] == {"review": "missing"}
    assert improve._lifecycle(ctx.store.read_task(TASK), ctx.store)["reviews"] == {
        "conformance": {"rounds": 1, "verdicts": ["pass"]}}
    with pytest.raises(FactoryError, match="no review to wait for"):
        reviews.wait(TASK, None, 0, ctx)
    with pytest.raises(FactoryError, match="earlier version"):
        reviews.complete(TASK, "q", _write_report(ctx, {"commit": commit}), ctx)
    run = reserve(ctx)
    assert run["review_id"] != "q" and "delta" not in run["run"]
    deliver(ctx, ctx.main_checkout.parent, run)
    assert status(ctx) == {"review": "passed"}
    assert [r["type"] for r in ctx.store.read_task(TASK)["reviews"]] == ["conformance", "review"]
    assert ctx.store.read_task(TASK)["reviews"][-1]["round"] == 1


def _write_report(ctx, fields):
    path = ctx.main_checkout.parent / "old-report.json"
    path.write_text(json.dumps({"verdict": "pass", "findings": [], **fields}))
    return path


def _size_without_paths(prompt, ctx):
    """The prompt's size with the test's temporary folder written as a short name: that folder is
    much longer on macOS and Windows runners than on Linux, and it is not what makes a prompt heavy."""
    for folder in sorted({str(ctx.main_checkout.parent), str(ctx.main_checkout.parent.resolve())}, key=len,
                         reverse=True):
        prompt = prompt.replace(folder, "/tmp/t")
    return len(prompt.encode())


def test_the_prompt_is_light_and_complete(ctx):
    run = reserve(ctx)
    prompt, stored = run["prompt"], run["run"]
    assert _size_without_paths(prompt, ctx) < 4 * 1024
    assert f"git diff --stat {stored['base_commit']}..{stored['commit']}" in prompt
    assert "src/bookings/model.py " in prompt and " task work" in prompt  # stat and log
    assert f"`git diff {stored['base_commit']}..{stored['commit']} -- <path>`" in prompt
    for key in stored["requirements"]:
        assert f"- {key}: " in prompt
    assert f"[verified, evidence {stored['acceptance_evidence']['AC-01']}]" in prompt
    snapshot = str((ctx.store.root / stored["design_snapshot"]).resolve())  # native separators on Windows
    for needle in (snapshot, "review-complete", '"coverage"', '"finding_status"'):
        assert needle in prompt
    for absent in ("task show", "verification_digest", "policy_digest", "task_definition", "BypassSandbox"):
        assert absent not in prompt


def test_antigravity_prompt_explains_sandbox_and_per_file_diff(ctx):
    run = reserve(ctx, agent="antigravity")
    prompt, stored = run["prompt"], run["run"]
    assert _size_without_paths(prompt, ctx) < 4 * 1024
    assert "BypassSandbox: true" in prompt
    assert f"git diff {stored['base_commit']}..{stored['commit']} -- <path>" in prompt
    assert "one file at a time" in prompt
    assert "cuts long output" in prompt


def test_the_prompt_names_the_repositorys_review_instructions(ctx):
    cfg = ctx.main_checkout / ".factory/config.toml"
    cfg.parent.mkdir(exist_ok=True)
    old = cfg.read_text() if cfg.exists() else ""
    cfg.write_text(old + '\n[review]\ninstructions = ["docs/review.md", "AGENTS.md"]\n')
    prompt = reserve(ctx)["prompt"]
    assert "review instructions" in prompt and "docs/review.md, AGENTS.md" in prompt


def test_the_prompt_has_no_instructions_line_without_them(ctx):
    assert "review instructions" not in reserve(ctx)["prompt"]


def test_the_prompt_says_when_a_constraint_is_not_applicable(ctx):
    prompt = reserve(ctx)["prompt"]
    assert "satisfied|violated|unverified|not_applicable" in prompt
    assert "another task" in prompt
    assert "Whole-change review" not in prompt


def test_integration_prompt_lists_other_tasks_files_and_whole_change_instructions(ctx, tmp_path, working):
    import yaml

    # Record a real commit for CHG-0012-02 on main and mark it done.
    other_sha = working.commit("src/bookings/calendar.py", "SYNC = True\n", "calendar sync")
    ctx.store.update_task("CHG-0012-02", lambda s: {**s, "state": "done", "commits": [other_sha]}, "test")

    run = reserve(ctx)
    prompt = run["prompt"]
    assert run["run"].get("integration") is True
    assert "Whole-change review" in prompt
    assert "CHG-0012-02" in prompt
    assert "Sync recurring bookings with calendar" in prompt
    assert "src/bookings/calendar.py" in prompt
    assert "AC-03" in prompt
    assert "failure path" in prompt
    assert "end-to-end" in prompt
    assert "operational files" in prompt

    # Coverage validation is unchanged: only this task's requirements belong in coverage.
    saved = deliver(ctx, tmp_path, run)
    assert saved["review"]["verdict"] == "pass"

    # When recorded commits are missing/unreachable, fall back to the other task's scope.
    reviews.cancel(TASK, run["review_id"], "recheck scope", ctx)
    compiled = (ctx.main_checkout / task_catalog.catalog(ctx)[TASK]["design"]).parent / "tasks.yaml"
    data = yaml.safe_load(compiled.read_text(encoding="utf-8"))
    data["tasks"][1]["scope"] = ["src/calendar/**"]
    compiled.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    ctx.store.update_task("CHG-0012-02", lambda s: {**s, "state": "done", "commits": ["0" * 40]}, "test")

    fallback = reserve(ctx)
    assert "src/calendar/**" in fallback["prompt"]
