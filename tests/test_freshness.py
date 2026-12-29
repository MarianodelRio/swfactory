"""One rule for what to repeat when the base moves (ADR 0002): `freshness.decide` on real git repositories, and
verify, checks and review asking it."""

import json
import subprocess
from pathlib import Path

import pytest
from conftest import TASK, cli, git
from review_support import prove
from review_support import reviewed as _reviewed
from test_integrate import publish_merge
from test_review_contract import deliver, status
from test_review_runs import ctx as ctx  # noqa: F401
from test_review_runs import working as working  # noqa: F401
from test_shared_verification import command

from swfactory.adapters import git as gitmod
from swfactory.app import task_context
from swfactory.app.review import reviews
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import evidence as task_evidence
from swfactory.app.task import finish as task_finish
from swfactory.app.task import freshness, landing
from swfactory.app.task import show as task_show
from swfactory.store import config

KEEP = ("keep", "keep")
CODE = ("repeat", "keep")
OVERLAP = ("repeat", "repeat_incoming")


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.com"],
                 ["config", "user.name", "t"], ["config", "commit.gpgsign", "false"]):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    return root


def _commit(root: Path, files: dict[str, str]) -> str:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
        git("add", name, cwd=root)
    git("commit", "-q", "-m", "change", cwd=root)
    return git("rev-parse", "HEAD", cwd=root)


def _moved_base(tmp_path: Path, incoming: dict[str, str], merge: bool = True) -> tuple[Path, str]:
    """A task branch with one commit of its own (`since`), whose base then got `incoming` (merged into it)."""
    root = _repo(tmp_path)
    _commit(root, {"README.md": "x\n", "src/a.py": "a = 1\n"})
    git("checkout", "-q", "-b", "task", cwd=root)
    since = _commit(root, {"src/task.py": "t = 1\n"})
    git("checkout", "-q", "main", cwd=root)
    _commit(root, incoming)
    git("checkout", "-q", "task", cwd=root)
    if merge:
        git("merge", "-q", "--no-edit", "main", cwd=root)
    return root, since


def _decide(root: Path, since: str, task_files=(), **cfg):
    config_ = config.load_config(root / ".factory/config.toml")
    config_.update(cfg)
    head = git("rev-parse", "HEAD", cwd=root)
    return freshness.decide(since, head, base="main", task_files=list(task_files), cfg=config_, cwd=root)


UNTOUCHED = "code the task does not touch"
ROWS = [
    # (what the base brought, task files, extra config, kind, (verify, review), a reason it must give)
    ({"docs/guide.md": "d\n"}, [], {}, "records", KEEP, None),
    ({".factory/changes/CHG-0099/design.md": "d\n"}, [], {}, "records", KEEP, None),
    ({".factory/state/tasks/x.json": "{}\n"}, [], {}, "records", KEEP, None),
    ({"src/other.py": "o = 1\n"}, [], {}, "code", CODE, f"src/other.py: {UNTOUCHED}"),
    ({"src/a.py": "a = 2\n"}, ["src/a.py"], {}, "overlap", OVERLAP, "src/a.py: also changed by this task"),
    ({"pyproject.toml": "[project]\n"}, ["pyproject.toml"], {}, "overlap", OVERLAP,
     "pyproject.toml: also changed by this task"),
    # Dependencies, configuration, migrations, CI and sensitive paths the task did not change: verify only.
    ({"pyproject.toml": "[project]\n"}, [], {}, "code", CODE, UNTOUCHED),
    ({"config/app.yaml": "a: 1\n"}, [], {}, "code", CODE, UNTOUCHED),
    ({"db/migrations/001_init.sql": "select 1;\n"}, [], {}, "code", CODE, UNTOUCHED),
    ({".github/workflows/ci.yml": "on: push\n"}, [], {}, "code", CODE, UNTOUCHED),
    ({"src/auth/keys.py": "k = 1\n"}, [], {"approvals": {"categories": {"auth": {"paths": ["src/auth/*"]}}}},
     "code", CODE, UNTOUCHED),
    ({"src/other.py": "o = 1\n", "docs/guide.md": "d\n"}, [], {}, "code", CODE, "src/other.py"),
]


@pytest.mark.integration
@pytest.mark.parametrize("incoming,task_files,cfg,kind,matrix,reason", ROWS)
def test_the_matrix_on_a_real_branch(tmp_path, incoming, task_files, cfg, kind, matrix, reason):
    root, since = _moved_base(tmp_path, incoming)
    decision = _decide(root, since, task_files, **cfg)
    assert (decision.kind, (decision.verify, decision.review)) == (kind, matrix)
    assert sorted(decision.incoming) == sorted(incoming)
    if reason:
        assert any(reason in r for r in decision.reasons)
    shown = decision.as_json()
    assert set(shown) >= {"since", "incoming", "kind", "verify", "review", "reasons"} and "head" not in shown


@pytest.mark.integration
def test_nothing_incoming_and_a_base_that_was_not_merged_keep_everything(tmp_path):
    root, since = _moved_base(tmp_path, {"src/other.py": "o = 1\n"}, merge=False)
    decision = _decide(root, since)  # the branch does not have it yet: it is not incoming
    assert (decision.kind, decision.incoming, decision.verify, decision.review) == ("none", [], "keep", "keep")
    assert _decide(root, git("rev-parse", "HEAD", cwd=root)).kind == "none"


@pytest.mark.integration
def test_what_the_evidence_already_contained_is_not_incoming(tmp_path):
    root, _ = _moved_base(tmp_path, {"pyproject.toml": "[project]\n"})
    after_merge = git("rev-parse", "HEAD", cwd=root)
    _commit(root, {"src/task2.py": "t = 2\n"})
    assert _decide(root, after_merge).kind == "none"


@pytest.mark.integration
def test_a_commit_that_cannot_be_found_repeats_everything(tmp_path):
    root, _ = _moved_base(tmp_path, {"docs/guide.md": "d\n"})
    decision = _decide(root, "0" * 40)
    assert (decision.verify, decision.review) == OVERLAP and "cannot be found" in decision.reasons[0]


@pytest.mark.integration
def test_incoming_files_are_what_the_base_brought_after_since(tmp_path):
    root, since = _moved_base(tmp_path, {"a/b.txt": "b\n", "c.txt": "c\n"})
    assert gitmod.incoming_files(since, upstream_ref="main", cwd=root) == ["a/b.txt", "c.txt"]
    assert gitmod.incoming_files(git("rev-parse", "HEAD", cwd=root), "main", root) == []


@pytest.mark.integration
def test_the_branchs_own_change_after_a_merge_still_counts_as_its_own(tmp_path):
    root, since = _moved_base(tmp_path, {"src/other.py": "o = 1\n"})
    cfg = config.load_config(root / ".factory/config.toml")
    assert gitmod.last_code_commit("main", root, cfg) == since  # the merge is not its own change
    own = _commit(root, {"src/b.py": "b = 1\n"})
    assert gitmod.last_code_commit("main", root, cfg) == own


# --- verify, checks and review asking the rule ---------------------------------------------------------


def _shared(top: int = 1, bottom: int = 1) -> str:
    """Comments far enough apart that a change at each end merges cleanly in any language."""
    return f"# top {top}\n" + "#\n" * 8 + f"# bottom {bottom}\n"


def _task_changes_too(working, cwd, path):
    """The task changes `path`, which the base has: a later `_base_changes` of it overlaps."""
    working.commit(path, _shared(), "shared file on the base")
    _merge_main(cwd)
    working.commit(path, _shared(top=2), "the task's change", cwd=cwd)
    prove()


def _base_changes(working, path):
    working.commit(path, _shared(bottom=2), "a change on the base")



def _proof(ctx, cwd):
    """(the checks are current, every AC evidence is current, the review gate): what is still proven."""
    task, record, cfg = task_catalog.catalog(ctx)[TASK], ctx.store.read_task(TASK), task_context.task_config(ctx)
    code = gitmod.last_code_commit("main", cwd, cfg)
    judge = task_context.freshness_judge(record, cfg, ctx)
    checks = not task_evidence.check_problems(task, record, code, cwd, cfg, ctx)
    covers = all(task_evidence.covers_behavior(e, code, cwd, judge) for e in record["acceptance"].values())
    return checks, covers, status(ctx)["review"], task_show.brief_checks(task, record, cfg, ctx, True)


def _merge_main(cwd):
    git("merge", "-q", "--no-edit", "main", cwd=cwd)


def test_documentation_from_the_base_keeps_verify_checks_and_review(ctx, tmp_path, working):
    cwd = _reviewed(ctx, tmp_path)
    working.commit("docs/guide.md", "g\n", "docs on the base")
    working.commit(".factory/changes/CHG-0099/design.md", "other\n", "a design on the base")
    _merge_main(cwd)
    assert _proof(ctx, cwd) == (True, True, "passed", "pass")


def test_unrelated_code_from_the_base_repeats_verify_but_keeps_the_review(ctx, tmp_path, working):
    cwd = _reviewed(ctx, tmp_path)
    working.commit("src/other.py", "print('from base')\n", "code on the base")
    _merge_main(cwd)
    assert _proof(ctx, cwd) == (False, False, "passed", "stale")
    prove()  # verify again: the review still holds
    assert _proof(ctx, cwd) == (True, True, "passed", "pass")


@pytest.mark.parametrize("path", ["pyproject.toml", "config/app.yaml", "src/shared.py"])
def test_a_file_the_task_changed_repeats_verify_and_reviews_what_came_in(ctx, tmp_path, working, path):
    cwd = task_context.workspace_path(ctx.store.read_task(TASK))
    _task_changes_too(working, cwd, path)
    _reviewed(ctx, tmp_path)
    first = ctx.store.read_task(TASK)["review_runs"][-1]
    _base_changes(working, path)
    _merge_main(cwd)
    assert _proof(ctx, cwd) == (False, False, "stale", "stale")
    prove()
    assert _proof(ctx, cwd)[:3] == (True, True, "stale")  # verified again, still to be reviewed
    started = reviews.start(TASK, None, ctx)[0]
    delta = started["run"]["delta"]
    assert delta == {"from_run": first["id"], "from_commit": first["commit"], "incoming": [path]}
    assert started["delta"] == delta
    assert f"brought in changes to files this task changed: {path}" in started["prompt"]
    assert f"git diff --stat {first['commit']}..{started['run']['commit']}" in started["prompt"]
    deliver(ctx, tmp_path, started)
    assert status(ctx) == {"review": "passed"}
    assert _proof(ctx, cwd) == (True, True, "passed", "pass")


@pytest.mark.parametrize("path", ["pyproject.toml", "db/migrations/001_init.sql"])
def test_dependencies_and_migrations_the_task_did_not_change_keep_the_review(ctx, tmp_path, working, path):
    cwd = _reviewed(ctx, tmp_path)
    working.commit(path, "# from the base\n", "on the base")
    _merge_main(cwd)
    assert _proof(ctx, cwd) == (False, False, "passed", "stale")
    prove()
    assert _proof(ctx, cwd) == (True, True, "passed", "pass")


def test_a_base_that_moved_with_unrelated_code_does_not_make_a_delta_over_the_base(ctx, tmp_path, working):
    cwd = _reviewed(ctx, tmp_path)
    working.commit("src/other.py", "o = 1\n", "unrelated code")
    _merge_main(cwd)
    working.commit("src/b.py", "b = 1\n", "own change", cwd=cwd)
    prove()
    assert "delta" not in reviews.start(TASK, None, ctx)[0]["run"]  # the whole diff, as before


def test_task_show_and_update_say_what_came_in_and_why(ctx, tmp_path, working, capsys):
    cwd = task_context.workspace_path(ctx.store.read_task(TASK))
    _task_changes_too(working, cwd, "pyproject.toml")
    _reviewed(ctx, tmp_path)
    _base_changes(working, "pyproject.toml")
    code, out = cli(capsys, "task", "update", TASK)
    assert code == 0, out
    fresh = out["data"]["freshness"]
    assert set(fresh) >= {"since", "incoming", "kind", "verify", "review", "reasons"}
    assert (fresh["incoming"], fresh["kind"], fresh["verify"], fresh["review"]) == (
        ["pyproject.toml"], "overlap", "repeat", "repeat_incoming")
    assert fresh["reasons"] == ["pyproject.toml: also changed by this task"]
    assert any("pyproject.toml" in w for w in out["warnings"])
    full = cli(capsys, "task", "show", TASK)[1]["data"]
    assert full["freshness"]["review"] == "repeat_incoming"
    assert full["freshness"]["incoming"] == ["pyproject.toml"]


def test_the_brief_task_show_has_freshness_too(ctx, tmp_path, working):
    cwd = _reviewed(ctx, tmp_path)
    working.commit("docs/guide.md", "g\n", "docs on the base")
    _merge_main(cwd)
    brief = task_show.brief_task(TASK, ctx)
    assert brief["freshness"]["kind"] == "records" and brief["freshness"]["verify"] == "keep"


def test_finish_names_what_came_in_when_the_review_must_be_repeated(ctx, tmp_path, working):
    cwd = task_context.workspace_path(ctx.store.read_task(TASK))
    _task_changes_too(working, cwd, "pyproject.toml")
    _reviewed(ctx, tmp_path)
    _base_changes(working, "pyproject.toml")
    _merge_main(cwd)
    prove()
    with pytest.raises(Exception) as caught:
        task_finish.finish(TASK, "none", ctx)
    assert any("what came in from the base (pyproject.toml: also changed by this task)" in d
               for d in caught.value.details)


def test_to_merge_task_can_verify_after_base_moves_with_code(ctx, tmp_path, working, capsys):
    cwd = _reviewed(ctx, tmp_path)
    finished, _ = task_finish.finish(TASK, "none", ctx)
    assert finished["state"] == "to_merge"
    working.commit("src/other.py", "o = 1\n", "code on the base")
    code, updated = cli(capsys, "task", "update", TASK)
    assert code == 0, updated
    assert updated["data"]["freshness"]["verify"] == "repeat"
    assert any("verify again" in w for w in updated["warnings"])

    code, verified = cli(capsys, "task", "verify", TASK)
    assert code == 0, verified
    assert verified["data"]["status"] == "pass"
    head = git("rev-parse", "HEAD", cwd=cwd)
    record = ctx.store.read_task(TASK)
    assert record["state"] == "to_merge"
    assert record["checks"]["commit"] == head
    assert record["acceptance"]["AC-01"]["commit"] == head


def test_to_merge_task_refuses_verify_when_freshness_keeps_evidence(ctx, tmp_path, working, capsys):
    _reviewed(ctx, tmp_path)
    finished, _ = task_finish.finish(TASK, "none", ctx)
    assert finished["state"] == "to_merge"
    working.commit("docs/guide.md", "g\n", "docs on the base")
    code, updated = cli(capsys, "task", "update", TASK)
    assert code == 0, updated
    assert updated["data"]["freshness"]["verify"] == "keep"

    code, refused = cli(capsys, "task", "verify", TASK)
    assert code != 0
    assert refused["error"]["code"] == "invalid_transition"


@pytest.mark.integration
@pytest.mark.parametrize("incoming,task_files,extra_cfg,after_update,ci,expected_verify", [
    ({"docs/guide.md": "d\n"}, [], {}, "local", False, "keep"),
    ({"docs/guide.md": "d\n"}, [], {}, "ci", True, "keep"),
    ({"src/other.py": "o = 1\n"}, [], {}, "local", False, "repeat"),
    ({"src/other.py": "o = 1\n"}, [], {}, "local", True, "repeat"),
    ({"src/other.py": "o = 1\n"}, [], {}, "ci", False, "repeat"),
    ({"src/other.py": "o = 1\n"}, [], {}, "ci", True, "keep"),
    ({"src/a.py": "a = 2\n"}, ["src/a.py"], {}, "ci", True, "repeat"),
    ({"pyproject.toml": "[project]\n"}, ["pyproject.toml"], {}, "ci", True, "repeat"),
    ({"pyproject.toml": "[project]\n"}, [], {}, "local", True, "repeat"),
    ({"pyproject.toml": "[project]\n"}, [], {}, "ci", True, "keep"),
])
def test_after_update_ci_matrix(tmp_path, incoming, task_files, extra_cfg, after_update, ci,
                                expected_verify):
    root, since = _moved_base(tmp_path, incoming)
    cfg = config.load_config(root / ".factory/config.toml")
    cfg.update(extra_cfg)
    cfg["verify"]["after_update"] = after_update
    head = git("rev-parse", "HEAD", cwd=root)
    decision = freshness.decide(since, head, base="main", task_files=task_files, cfg=cfg, cwd=root, ci=ci)
    assert decision.verify == expected_verify
    if expected_verify == "keep" and decision.kind == "code":
        assert decision.reasons == ["the PR's CI confirms"]
        assert "the PR's CI confirms" in decision.summary()
    else:
        assert "the PR's CI confirms" not in decision.reasons


def test_after_update_ci_keeps_passed_ci_check_and_tells_show_finish_and_publish(
        ctx, tmp_path, working, capsys, fake_gh, monkeypatch):
    monkeypatch.setattr(landing, "CI_GRACE_SECONDS", 0)
    counter = tmp_path / "count"
    cfg_path = ctx.main_checkout / ".factory" / "config.toml"
    cfg_path.write_text(
        'schema_version = 1\n'
        '[checks]\n'
        'lint = "python -c \\"print(1)\\""\n'
        f'test-full = {{ command = {json.dumps(command(counter))}, ci = true }}\n'
        '[verify]\n'
        'ci_checks = "local"\n'
        'after_update = "ci"\n',
        encoding="utf-8",
    )
    prove()
    _reviewed(ctx, tmp_path)
    assert counter.read_text() == "1"

    working.commit("src/other.py", "o = 1\n", "unrelated code on base")
    code, updated = cli(capsys, "task", "update", TASK)
    assert code == 0, updated
    assert updated["data"]["freshness"]["kind"] == "code"

    # Non-ci check (lint) and ac:AC-01 must still re-run, while ci=true check (test-full) is reused!
    code, verified = cli(capsys, "task", "verify", TASK)
    assert code == 0, verified
    assert verified["data"]["ran"] == ["check:lint", "ac:AC-01"]
    assert verified["data"]["reused"] == ["check:test-full"]
    assert counter.read_text() == "1"

    full = cli(capsys, "task", "show", TASK, "--full")[1]["data"]
    assert "test-full" in full["ci_owed"]["checks"]

    assert cli(capsys, "task", "verify", TASK, "--manual", "AC-02", "--refresh", "--reason", "unrelated")[0] == 0
    code, finished = cli(capsys, "task", "finish", TASK, "--memory", "none")
    assert code == 0, finished
    assert any("PR's CI" in w and "test-full" in w for w in finished["warnings"])

    code, published = cli(capsys, "task", "publish", TASK)
    assert code == 0, published
    body = json.loads((fake_gh.state / "prs.json").read_text())[0]["body"]
    assert "test-full" in body and "CI" in body

    # A merge does not go ahead without CI checks when CI owes test-full.
    fake_gh.set_pr(1, checks=[])
    code, merged = publish_merge()
    assert code == 0, merged
    assert merged["data"]["merged"] is False
    assert any("no CI checks" in w and "test-full" in w for w in merged["warnings"])
    assert not [c for c in fake_gh.calls() if c[:2] == ["pr", "merge"]]


def test_after_update_ci_never_keeps_ci_check_on_overlap(ctx, tmp_path, working, capsys):
    counter = tmp_path / "count"
    cfg_path = ctx.main_checkout / ".factory" / "config.toml"
    cfg_path.write_text(
        'schema_version = 1\n'
        '[checks]\n'
        f'test-full = {{ command = {json.dumps(command(counter))}, ci = true }}\n'
        '[verify]\n'
        'ci_checks = "local"\n'
        'after_update = "ci"\n',
        encoding="utf-8",
    )
    cwd = task_context.workspace_path(ctx.store.read_task(TASK))
    _task_changes_too(working, cwd, "src/shared.py")
    _reviewed(ctx, tmp_path)
    assert counter.read_text() == "1"

    _base_changes(working, "src/shared.py")
    assert cli(capsys, "task", "update", TASK)[0] == 0
    code, verified = cli(capsys, "task", "verify", TASK)
    assert code == 0, verified
    assert verified["data"]["ran"] == ["check:test-full", "ac:AC-01"]
    assert counter.read_text() == "2"



@pytest.mark.integration
def test_incoming_files_hide_only_a_git_failure(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    git("init", "-q", cwd=root)
    assert gitmod.incoming_files("HEAD", "nothing-here", root) == []  # git_failed: no such ref

    def unavailable(*args, **kwargs):
        raise gitmod.FactoryError("git_unavailable", "no git", 1)

    monkeypatch.setattr(gitmod, "run", unavailable)
    with pytest.raises(gitmod.FactoryError) as caught:
        gitmod.incoming_files("HEAD", "main", root)
    assert caught.value.code == "git_unavailable"
