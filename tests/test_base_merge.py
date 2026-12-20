"""Merging the base branch into a task branch: what came in from the base is not the task's own change."""

from conftest import TASK, git
from test_review_contract import deliver, status
from test_review_runs import ctx as ctx  # noqa: F401
from test_review_runs import reserve
from test_review_runs import working as working  # noqa: F401

from swfactory import git as gitmod
from swfactory import tasks


def _reviewed(ctx, tmp_path):
    """The task has a passing review; returns its workspace."""
    deliver(ctx, tmp_path, reserve(ctx))
    assert status(ctx) == {"review": "passed"}
    return tasks.workspace_path(ctx.store.read_task(TASK))


def _evidence_covers(ctx, cwd):
    record, cfg = ctx.store.read_task(TASK), tasks._config(ctx)
    code = gitmod.last_code_commit("main", cwd, cfg)
    judge = tasks._judge(tasks.catalog(ctx)[TASK], record, cfg, ctx)
    return all(tasks.covers_behavior(entry, code, cwd, judge) for entry in record["acceptance"].values())


def _merge_main(cwd):
    git("merge", "-q", "--no-edit", "main", cwd=cwd)


def test_a_base_that_only_brings_docs_and_factory_files_keeps_proof(ctx, tmp_path, working):
    cwd = _reviewed(ctx, tmp_path)
    working.commit(".factory/changes/CHG-0099/design.md", "other design\n", "another design")
    working.commit("docs/lesson.md", "learned\n", "a lesson")
    _merge_main(cwd)
    assert gitmod.last_code_commit("main", cwd, tasks._config(ctx)) != gitmod.merge_base("main", cwd)
    assert status(ctx) == {"review": "passed"}
    assert _evidence_covers(ctx, cwd)


def test_task_update_keeps_the_review_after_such_a_merge(ctx, tmp_path, working):
    _reviewed(ctx, tmp_path)
    working.commit("docs/lesson.md", "learned\n", "a lesson")
    working.commit(".factory/changes/CHG-0099/design.md", "other design\n", "another design")
    tasks.update(TASK, ctx)
    assert status(ctx) == {"review": "passed"}


def test_a_clean_merge_that_brings_unrelated_code_repeats_verify_but_not_the_review(ctx, tmp_path, working):
    cwd = _reviewed(ctx, tmp_path)
    working.commit("src/other.py", "print('from base')\n", "code on the base")
    _merge_main(cwd)
    assert status(ctx) == {"review": "passed"}  # see test_freshness.py for the whole matrix
    assert not _evidence_covers(ctx, cwd)


def test_a_clean_merge_that_brings_a_dependency_asks_for_a_review_again(ctx, tmp_path, working):
    cwd = _reviewed(ctx, tmp_path)
    working.commit("pyproject.toml", "[project]\n", "dependency on the base")
    _merge_main(cwd)
    assert status(ctx) == {"review": "stale"}
    assert not _evidence_covers(ctx, cwd)


def test_a_code_conflict_resolved_by_hand_asks_again(ctx, tmp_path, working):
    cwd = _reviewed(ctx, tmp_path)
    working.commit("src/bookings/model.py", "WEEKLY = 5\n", "base edits the same line")
    assert gitmod.merge("main", cwd) == ["src/bookings/model.py"]
    (cwd / "src/bookings/model.py").write_text("WEEKLY = 6\n")
    git("add", "src/bookings/model.py", cwd=cwd)
    git("commit", "-q", "--no-edit", cwd=cwd)
    assert status(ctx) == {"review": "stale"}
    assert not _evidence_covers(ctx, cwd)


def test_a_memory_document_edited_by_the_branch_after_the_review_is_stale(ctx, tmp_path, working):
    cwd = _reviewed(ctx, tmp_path)
    working.commit("docs/lesson.md", "learned on the branch\n", "lesson", cwd=cwd)
    assert status(ctx) == {"review": "stale"}
    working.commit("docs/other.md", "from base\n", "base lesson")
    _merge_main(cwd)
    assert status(ctx) == {"review": "stale"}


def test_a_memory_conflict_resolved_by_hand_is_stale(ctx, tmp_path, working):
    cwd = tasks.workspace_path(ctx.store.read_task(TASK))
    working.commit("docs/lesson.md", "base two\n", "base writes it")
    working.commit("docs/lesson.md", "branch two\n", "branch writes it", cwd=cwd)
    deliver(ctx, tmp_path, reserve(ctx))
    assert status(ctx) == {"review": "passed"}
    working.commit("docs/lesson.md", "base three\n", "base edits it")
    assert gitmod.merge("main", cwd) == ["docs/lesson.md"]
    (cwd / "docs/lesson.md").write_text("resolved\n")
    git("add", "docs/lesson.md", cwd=cwd)
    git("commit", "-q", "--no-edit", cwd=cwd)
    assert status(ctx) == {"review": "stale"}


def test_a_base_that_moved_but_was_not_merged_changes_nothing(ctx, tmp_path, working):
    _reviewed(ctx, tmp_path)
    working.commit("docs/lesson.md", "learned\n", "a lesson")
    assert status(ctx) == {"review": "passed"}
