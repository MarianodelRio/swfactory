"""Requirements, coverage and documentation policy distinguish prose, instructions and executable docs."""


import pytest
from conftest import TASK
from test_review_runs import ctx as ctx  # noqa: F401
from test_review_runs import working as working  # noqa: F401

from swfactory.adapters import git
from swfactory.app import task_context
from swfactory.app.task import finish as task_finish
from swfactory.core import file_policy
from swfactory.core.output import FactoryError
from swfactory.domain import proof
from swfactory.store import config


def test_requirements_include_assigned_acs_and_global_constraints():
    text = "## Acceptance criteria\n- AC-01: first\n- AC-02: other task\n## Constraints\n- C-01: six actions\n"
    assert proof.requirements(text, {"acceptance": {"AC-01": "manual"}}) == {
        "AC-01": "first", "C-01": "six actions"}


@pytest.mark.parametrize("path,allowed,behavior", [
    ("docs/conventions.md", True, False), ("harness/docs/conventions.md", True, False),
    ("harness/docs/example.py", False, True), ("harness/docs/contract.md", True, True),
    ("AGENTS.md", False, True), (".factory/config.toml", False, True),
])
def test_prose_permission_and_check_freshness_are_separate(path, allowed, behavior):
    cfg = {"memory": {"paths": ["docs/*.md", "harness/docs/*.md"],
                      "behavior_paths": ["harness/docs/contract.md"]}}
    assert file_policy.memory(path, cfg) == allowed
    assert file_policy.behavioral(path, cfg) == behavior
    outside = task_finish._outside_scope({"scope": ["src/**"]}, [path], cfg)
    if not path.startswith(".factory/"):
        assert bool(outside) != allowed


def test_nested_prose_keeps_checks_but_invalidates_the_review(ctx, tmp_path, working):
    from review_support import prove
    from test_review_contract import deliver, reserve, status

    cfg = ctx.main_checkout / ".factory/config.toml"
    cfg.write_text(cfg.read_text() + '[memory]\npaths = ["harness/docs/*.md"]\n')
    prove()
    deliver(ctx, tmp_path, reserve(ctx))
    cwd = task_context.workspace_path(ctx.store.read_task(TASK))
    before = git.last_code_commit("main", cwd, task_context.task_config(ctx))
    working.commit("harness/docs/conventions.md", "lesson\n", "record lesson", cwd=cwd)
    assert git.last_code_commit("main", cwd, task_context.task_config(ctx)) == before
    assert status(ctx) == {"review": "stale"}
    working.commit("harness/docs/example.py", "print('changed')\n", "executable documentation", cwd=cwd)
    assert git.last_code_commit("main", cwd, task_context.task_config(ctx)) != before
    assert status(ctx) == {"review": "stale"}


def test_renaming_code_into_memory_still_invalidates_checks(repo):
    repo.commit("src/runtime.py", "print('behavior')", "runtime")
    base = git.run(["rev-parse", "HEAD"], repo.root)
    (repo.root / "docs").mkdir()
    git.run(["mv", "src/runtime.py", "docs/lesson.md"], repo.root)
    git.run(["commit", "-m", "move runtime into prose"], repo.root)
    assert git.last_code_commit(base, repo.root, config.load_config(repo.root / ".factory/config.toml")) != base


@pytest.mark.parametrize("text", ["[memory]\npaths = 'docs/**'", "[memory]\npaths = ['../outside']",
                                  "[review]\nmax_failed_rounds = 0", "memory = 7"])
def test_policy_and_budget_config_are_validated(tmp_path, text):
    path = tmp_path / "config.toml"
    path.write_text(text)
    with pytest.raises(FactoryError):
        config.load_config(path)


def test_new_failure_limit_and_legacy_alias(tmp_path):
    from swfactory.domain.review_policy import limit

    path = tmp_path / "config.toml"
    path.write_text("[review]\nmax_rounds = 3\nmax_failed_rounds = 4\n")
    assert limit(config.load_config(path)) == 4
    path.write_text("[review]\nmax_rounds = 3\n")
    assert limit(config.load_config(path)) == 3


def test_constraints_cannot_disappear_from_a_pass():
    run = {"requirements": {"C-01": "exactly six operations"}, "evidence": ["git:target"],
           "acceptance_evidence": {}}
    with pytest.raises(FactoryError, match="every reserved requirement"):
        proof.validate_coverage({"verdict": "pass", "coverage": {}}, run)
    row = {"status": "satisfied", "note": "inspected the public registry and schema", "evidence": ["git:target"]}
    proof.validate_coverage({"verdict": "pass", "coverage": {"C-01": row}}, run)


def test_duplicate_ac_ids_are_rejected_before_approval():
    from test_design_parse import KNOWN, VALID

    from swfactory.domain.design_parse import parse_design

    text = VALID.replace("## Approach", "- AC-01: a second conflicting definition\n\n## Approach")
    with pytest.raises(FactoryError, match="problem"):
        parse_design(text, "CHG-0012", KNOWN)


def test_requirements_read_the_lines_the_design_check_accepts():
    task = {"acceptance": {"AC-01": "manual", "AC-02": "manual"}}
    text = "## Acceptance criteria\n- AC-01:\n- AC-02: has text\n"
    with pytest.raises(FactoryError) as error:
        proof.requirements(text, task)
    assert "AC-01" in str(error.value.message)  # an empty line is no requirement, not the next line's text


def _coverage_run():
    return {"requirements": {"AC-01": "books weekly", "C-01": "exactly six operations"},
            "evidence": ["evidence/ac.txt", "git:target"], "acceptance_evidence": {"AC-01": "evidence/ac.txt"},
            "acceptance_status": {"AC-01": "verified"}}


def _rows(**constraint):
    return {"AC-01": {"status": "satisfied", "note": "inspected the test", "evidence": ["evidence/ac.txt"]},
            "C-01": {"status": "not_applicable", "note": "the registry is task CHG-1.2's", "evidence": [],
                     **constraint}}


def test_a_pass_accepts_a_constraint_that_does_not_apply():
    proof.validate_coverage({"verdict": "pass", "coverage": _rows()}, _coverage_run())


@pytest.mark.parametrize("note", ["", "  ", None])
def test_a_constraint_that_does_not_apply_needs_its_reason(note):
    with pytest.raises(FactoryError, match="C-01: coverage needs a note"):
        proof.validate_coverage({"verdict": "pass", "coverage": _rows(note=note)}, _coverage_run())


@pytest.mark.parametrize("verdict", ["pass", "fail"])
def test_the_tasks_own_criterion_cannot_be_not_applicable(verdict):
    rows = _rows()
    rows["AC-01"] = {"status": "not_applicable", "note": "not this task's", "evidence": []}
    with pytest.raises(FactoryError, match="AC-01: .*cannot be not_applicable"):
        proof.validate_coverage({"verdict": verdict, "coverage": rows}, _coverage_run())
