import json

import pytest
from conftest import TASK, build_once, git
from test_claim_launch import BRANCH, orca_calls
from test_finish import ready_to_finish as ready_to_finish  # noqa: F401

from swfactory.cli.dispatch import main

MINOR = {"severity": "minor", "kind": "quality", "file": "src/bookings/model.py", "line": 1, "problem": "name is vague",
         "fix": "rename RULE"}


@pytest.fixture
def done(ready_to_finish, capsys, tmp_path, snapshots, monkeypatch):  # noqa: F811
    """`ready_to_finish`, finished with a minor finding in its review; built once per run."""

    def build() -> None:
        store = ready_to_finish["store"]
        store.update_task(TASK, lambda s: {**s, "reviews": [{**s["reviews"][0], "findings": [MINOR]}]}, "x")
        assert main(["task", "finish", TASK, "--memory", "Added ADR 0003"]) == 0

    build_once(snapshots, "done", tmp_path, monkeypatch, ready_to_finish["repo"].root, build)
    capsys.readouterr()
    return ready_to_finish


def publish(capsys):
    code = main(["task", "publish", TASK, "--json"])
    return code, json.loads(capsys.readouterr().out)


def remote_branches(repo):
    return sorted(line.split("refs/heads/")[1] for line in
                  git("ls-remote", "--heads", "origin", cwd=repo.root).splitlines())


def test_publish_pushes_only_the_branch_and_opens_a_pr(done, fake_gh, fake_orca, capsys):
    repo, store = done["repo"], done["store"]
    main_before = git("rev-parse", "origin/main", cwd=repo.root)
    code, out = publish(capsys)
    assert code == 0, out
    assert remote_branches(repo) == sorted(["main", BRANCH])
    assert git("ls-remote", "origin", f"refs/heads/{BRANCH}", cwd=repo.root).split()[0] == \
        git("rev-parse", "HEAD", cwd=done["workspace"])
    assert git("rev-parse", "origin/main", cwd=repo.root) == main_before
    prs = fake_gh.prs()
    assert len(prs) == 1
    assert (prs[0]["head"], prs[0]["base"]) == (BRANCH, "main")
    assert prs[0]["title"] == f"{TASK}: Add recurrence model and validation"
    assert store.read_task(TASK)["pull_request"] == {"number": 1, "url": prs[0]["url"]}
    card = [c for c in orca_calls(fake_orca, "worktree set") if "--comment" in c][-1]
    assert card[card.index("--comment") + 1] == "2/2 AC verified · PR #1 · to merge"


def test_pr_body_has_every_section(done, fake_gh, capsys):
    publish(capsys)
    body = fake_gh.prs()[0]["body"]
    assert body.startswith("Weekly recurrence.")
    assert body.index("Weekly recurrence.") < body.index("CHG-0012")
    for text in ("CHG-0012", "## Acceptance criteria", "| Criterion | How it was proved | Result | Commit |",
                 "AC-01", "Given a weekly booking", "verified",
                 "AC-02", "Given the calendar", "manual", "Local checks: passed.",
                 "## Reviews", "Reviewed by claude", "pass", "## Memory", "Added ADR 0003"):
        assert text in body, text
    for unwanted in ("## Pending", "## Changed outside the planned files", "shot.txt", "history-review-1.F1"):
        assert unwanted not in body, unwanted


def test_pr_body_starts_with_the_open_findings(done, fake_gh, capsys):
    publish(capsys)
    body = fake_gh.prs()[0]["body"]
    heading = "## Open findings (not confirmed as fixed)"
    assert body.index(heading) < body.index("## Acceptance criteria")
    section = body[body.index(heading):body.index("## Acceptance criteria")]
    assert "- **minor**: name is vague (`src/bookings/model.py:1`)" in section
    assert "history-review-1.F1" not in section


def test_pr_body_has_no_open_findings_section_when_all_are_resolved(done, fake_gh, capsys):
    resolved = {"history-review-1.F1": {"status": "resolved", "reason": "renamed"}}
    done["store"].update_task(TASK, lambda s: {**s, "reviews": [
        *s["reviews"], {**s["reviews"][0], "round": 2, "findings": [], "finding_status": resolved}]}, "x")
    publish(capsys)
    body = fake_gh.prs()[0]["body"]
    assert "## Open findings" not in body
    assert "Reviewed by claude (2 rounds): pass" in body
    assert "<details>" in body and "name is vague" in body


def test_pr_body_uses_finish_summary_and_omits_empty_memory_and_folds_scope(done, fake_gh, capsys):
    done["store"].update_task(TASK, lambda s: {
        **s,
        "summary": "Custom PM summary for weekly bookings.",
        "memory": "none",
        "scope_warnings": ["a.py", "b.py", "c.py", "d.py"],
    }, "x")
    publish(capsys)
    body = fake_gh.prs()[0]["body"]
    assert body.startswith("Custom PM summary for weekly bookings.")
    assert "Weekly recurrence." not in body
    assert "## Memory" not in body
    assert "## Changed outside the planned files" in body
    assert "<details>" in body and "`a.py`" in body and "`d.py`" in body


def test_pr_body_small_out_of_scope_is_not_folded(done, fake_gh, capsys):
    done["store"].update_task(TASK, lambda s: {**s, "scope_warnings": ["a.py", "b.py"]}, "x")
    publish(capsys)
    body = fake_gh.prs()[0]["body"]
    assert "## Changed outside the planned files" in body
    assert "- `a.py`" in body and "- `b.py`" in body
    assert "<details>" not in body


def test_republish_pushes_again_to_the_same_pr(done, fake_gh, capsys):
    publish(capsys)
    done["repo"].commit("docs/notes.md", "more\n", "Docs after publish", cwd=done["workspace"])
    code, out = publish(capsys)
    assert code == 0, out
    assert len(fake_gh.prs()) == 1
    assert git("ls-remote", "origin", f"refs/heads/{BRANCH}", cwd=done["repo"].root).split()[0] == \
        git("rev-parse", "HEAD", cwd=done["workspace"])
    assert out["data"]["pull_request"]["number"] == 1


def test_push_never_forces(done, fake_gh, capsys):
    repo = done["repo"]
    publish(capsys)
    # someone rewrites the remote branch: a normal push is rejected and nothing is forced
    other = repo.root.parent / "other-clone"
    git("clone", "-q", str(repo.remote), str(other), cwd=repo.root)
    git("checkout", "-q", BRANCH, cwd=other)
    repo.commit("x.txt", "x\n", "remote change", cwd=other)
    git("push", "-q", "origin", BRANCH, cwd=other)
    repo.commit("src/bookings/y.py", "y = 1\n", "local change", cwd=done["workspace"])
    code, out = publish(capsys)
    assert code == 5
    assert out["error"]["code"] == "push_rejected"
    assert git("log", "-1", "--format=%s", BRANCH, cwd=repo.root) == "local change"


def test_without_gh_the_branch_is_pushed_and_the_pr_left_to_the_person(done, capsys, tmp_path,
                                                                        monkeypatch, fake_orca):
    monkeypatch.setenv("SWFACTORY_GH", str(tmp_path / "no-such-gh"))
    code, out = publish(capsys)
    assert code == 0, out
    assert remote_branches(done["repo"]) == sorted(["main", BRANCH])
    assert out["data"]["pull_request"] is None
    assert any("gh" in w for w in out["warnings"])


def test_gh_not_usable(done, fake_gh, capsys):
    fake_gh.fail("gh: not logged in")
    code, out = publish(capsys)
    assert code == 0
    assert out["data"]["pull_request"] is None
    assert any("not logged in" in w for w in out["warnings"])


def test_publish_requires_done(ready_to_finish, fake_gh, capsys):  # noqa: F811
    code, out = publish(capsys)
    assert (code, out["error"]["code"]) == (3, "invalid_transition")


def test_pr_body_is_masked(done, fake_gh, capsys):
    store = done["store"]
    secret = "ghp_" + "q" * 36
    store.update_task(TASK, lambda s: {**s, "memory": f"rotated {secret}", "summary": f"uses {secret}"}, "x")
    publish(capsys)
    body = fake_gh.prs()[0]["body"]
    assert secret not in body
    assert "uses " in body


def test_publish_runs_once_at_a_time(done, fake_gh, capsys):
    from swfactory.core import system

    with system.try_lock(done["store"].root / "locks" / f"publish-{TASK}.lock") as free:
        assert free
        code, out = publish(capsys)
    assert code == 3 and out["error"]["code"] == "publish_running"
    assert fake_gh.prs() == []


def test_publish_without_origin_says_no_remote(done, fake_gh, capsys):
    git("remote", "rename", "origin", "upstream", cwd=done["repo"].root)
    code, out = publish(capsys)
    assert code == 3 and out["error"]["code"] == "no_remote"
    assert "git remote add origin" in out["error"]["next"]


def test_publish_with_a_gh_that_prints_no_pr_url_leaves_the_pr_to_the_person(done, monkeypatch, capsys):
    from swfactory.adapters import github as swgithub

    monkeypatch.setattr(swgithub, "_gh", lambda args, cwd, timeout=None: "")
    code, out = publish(capsys)
    assert code == 0, out
    assert any("open the PR" in w for w in out["warnings"])


def test_pr_body_is_in_spanish_when_artifacts_are_in_spanish(done, fake_gh, capsys):
    config = done["repo"].root / ".factory" / "config.toml"
    config.write_text(config.read_text() + '\n[language]\nartifacts = "es"\n' if config.exists()
                      else '[language]\nartifacts = "es"\n')
    done["store"].update_task(TASK, lambda s: {**s, "scope_warnings": ["extra.py"]}, "x")
    publish(capsys)
    body = fake_gh.prs()[0]["body"]
    for text in ("Tarea ", "Diseño:", "## Criterios de aceptación", "AC-01", "verificado",
                 "Comprobaciones locales:", "## Revisiones", "Revisado por claude",
                 "## Memoria", "Added ADR 0003", "## Cambios fuera de los archivos previstos", "`extra.py`",
                 "## Hallazgos abiertos (sin confirmar como corregidos)"):
        assert text in body, text
    assert "## Acceptance criteria" not in body and "## Reviews" not in body and "## Open findings" not in body


def test_pr_body_stays_in_english_for_other_languages(done, fake_gh, capsys):
    config = done["repo"].root / ".factory" / "config.toml"
    config.write_text(config.read_text() + '\n[language]\nartifacts = "fr"\n' if config.exists()
                      else '[language]\nartifacts = "fr"\n')
    publish(capsys)
    body = fake_gh.prs()[0]["body"]
    assert "## Acceptance criteria" in body and "## Pending" not in body


def test_unpublished_flag_in_show_status_and_board_rows(done, fake_gh, capsys):
    for cmd in (["task", "show", TASK, "--json"], ["task", "show", TASK, "--full", "--json"]):
        assert main(cmd) == 0
        assert json.loads(capsys.readouterr().out)["data"]["unpublished"] is True
    assert main(["status", "--json"]) == 0
    row = next(t for t in json.loads(capsys.readouterr().out)["data"]["tasks"] if t["id"] == TASK)
    assert row["unpublished"] is True

    publish(capsys)
    assert main(["task", "show", TASK, "--json"]) == 0
    assert not json.loads(capsys.readouterr().out)["data"].get("unpublished")
    assert main(["task", "show", TASK, "--full", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["unpublished"] is False
    assert main(["status", "--json"]) == 0
    row = next(t for t in json.loads(capsys.readouterr().out)["data"]["tasks"] if t["id"] == TASK)
    assert not row.get("unpublished")


def test_publish_with_merge_true_merges_pr_mode_task(done, fake_gh, capsys):
    from swfactory.app.task import publish as task_publish
    from swfactory.cli.spec import task_context

    publish(capsys)
    fake_gh.set_pr(1, checks=[{"name": "test", "bucket": "pass"}])
    ctx = task_context()
    data, _ = task_publish.publish(TASK, ctx, wait_ci=0, merge=True)
    assert data["merged"] is True
    assert data["state"] == "done"
    assert len(fake_gh.prs()) == 1
    assert fake_gh.prs()[0]["state"] == "MERGED"


def test_republish_keeps_when_the_task_was_first_published(done, fake_gh, capsys):
    publish(capsys)
    done["store"].update_task(TASK, lambda s: {**s, "published_at": "2026-01-01T00:00:00Z"}, "x")
    code, out = publish(capsys)
    assert code == 0, out
    assert done["store"].read_task(TASK)["published_at"] == "2026-01-01T00:00:00Z"
