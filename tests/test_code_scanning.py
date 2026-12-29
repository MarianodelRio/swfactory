"""A pull request's new code scanning alerts: reading them (github.py), `[git] code_scanning` in landing,
`task publish` and `swfactory status`, with the fake `gh`."""

import pytest
from conftest import TASK, cli
from test_finish import ready_to_finish as ready_to_finish  # noqa: F401
from test_integrate import publish_merge, set_git
from test_landing import GREEN, clock, env  # noqa: F401
from test_publish import done as finished  # noqa: F401

from swfactory.adapters import git as swgit
from swfactory.adapters import github as swgithub
from swfactory.app.task import landing

PR_REF, PR_HEAD_REF, BASE_REF = "refs/pull/1/merge", "refs/pull/1/head", "refs/heads/main"


def alert(number, rule="py/path-injection", path="src/app.py", line=10, severity="high"):
    return {"number": number, "html_url": f"https://github.com/example/repo/security/code-scanning/{number}",
            "rule": {"id": rule, "severity": "error", "security_severity_level": severity,
                     "description": "Uncontrolled data"},
            "most_recent_instance": {"location": {"path": path, "start_line": line},
                                     "message": {"text": f"flows to {rule}"}}}


def scan(fake_gh, cwd):
    return swgithub.code_scanning_alerts(1, "main", cwd)


def test_only_alerts_not_open_on_the_base_are_new(repo, fake_gh):
    fake_gh.set_scanning({PR_REF: [alert(1), alert(2, rule="py/xss", path="b.py", line=3)], BASE_REF: [alert(1)]})
    found = scan(fake_gh, repo.root)
    assert found["status"] == "ok" and found["count"] == 1
    assert found["new"][0] | {} == {
        "number": 2, "rule": "py/xss", "severity": "high", "path": "b.py", "line": 3,
        "url": "https://github.com/example/repo/security/code-scanning/2", "message": "flows to py/xss"}


def test_the_same_rule_at_the_same_place_is_not_new_even_with_another_number(repo, fake_gh):
    fake_gh.set_scanning({PR_REF: [alert(7)], BASE_REF: [alert(3)]})
    assert scan(fake_gh, repo.root) == {"status": "ok", "new": [], "count": 0}


def test_gh_is_asked_with_an_argument_list_for_both_refs(repo, fake_gh):
    fake_gh.set_scanning({})
    scan(fake_gh, repo.root)
    calls = fake_gh.scanning_calls()
    assert len(calls) == 3
    assert ("ref=refs/pull/1/head&per_page=1" in calls[0] and "ref=refs/pull/1/merge" in calls[1]
            and "ref=refs/heads/main" in calls[2])
    assert all("state=open" in c for c in calls[1:])


def test_alerts_are_capped_but_counted_and_masked(repo, fake_gh):
    many = [alert(n, line=n) for n in range(1, 31)]
    many[0]["most_recent_instance"]["message"]["text"] = "token ghp_" + "a" * 36 + " leaked"
    fake_gh.set_scanning({PR_REF: many})
    found = scan(fake_gh, repo.root)
    assert found["count"] == 30 and len(found["new"]) == swgithub.CODE_SCANNING_MAX
    assert "ghp_" + "a" * 36 not in found["new"][0]["message"]


def test_code_scanning_paginates_both_pr_and_base_beyond_100_alerts(repo, fake_gh):
    base_alerts = [alert(n, line=n) for n in range(1, 106)]
    pr_alerts = [*base_alerts, alert(106, rule="py/xss", path="new.py", line=7)]
    fake_gh.set_scanning({PR_REF: pr_alerts, BASE_REF: base_alerts})
    found = scan(fake_gh, repo.root)
    assert found["status"] == "ok"
    assert found["count"] == 1
    assert [a["number"] for a in found["new"]] == [106]


@pytest.mark.parametrize(("error", "why"), [
    ("gh: HTTP 403: You are not authorized to read code scanning alerts", "no_permission"),
    ("gh: HTTP 403: Resource not accessible by integration", "no_permission"),
    ("gh: HTTP 403: Advanced Security must be enabled for this repository", "not_enabled"),
    ("gh: HTTP 404: no analysis found", "not_enabled"),
    ("gh: boom", "error"),
])
def test_an_unreadable_scan_is_unavailable_and_never_raises(repo, fake_gh, error, why):
    fake_gh.set_scanning(error=error)
    assert scan(fake_gh, repo.root) == {"status": "unavailable", "why": why}


def test_scanning_never_run_on_the_base_does_not_hide_the_pr_alerts(repo, fake_gh, monkeypatch):
    fake_gh.set_scanning({PR_REF: [alert(1)]})
    real = swgithub._open_alerts

    def open_alerts(ref, cwd, timeout):
        if ref == BASE_REF:
            raise swgithub.FactoryError("gh_failed", "gh api failed: no analysis found for the ref", 1)
        return real(ref, cwd, timeout)

    monkeypatch.setattr(swgithub, "_open_alerts", open_alerts)
    assert scan(fake_gh, repo.root)["count"] == 1


def test_code_scanning_is_enabled_by_default_setup_or_analyses(repo, fake_gh):
    fake_gh.set_scanning(default_setup={"state": "configured"})
    assert swgithub.code_scanning_enabled(repo.root) is True
    fake_gh.set_scanning(default_setup={"state": "not-configured"}, analyses=[{"id": 1}])
    assert swgithub.code_scanning_enabled(repo.root) is True
    fake_gh.set_scanning(default_setup={"state": "not-configured"}, analyses=[])
    assert swgithub.code_scanning_enabled(repo.root) is False


def test_code_scanning_enabled_is_none_when_it_cannot_be_known(repo, fake_gh):
    fake_gh.set_scanning(error="gh: HTTP 403: not authorized")
    assert swgithub.code_scanning_enabled(repo.root) is None
    fake_gh.set_scanning(error="gh: HTTP 404: no analysis found")
    assert swgithub.code_scanning_enabled(repo.root) is False


def test_pending_when_codeql_check_run_is_in_progress(repo, fake_gh):
    fake_gh.set_scanning({PR_HEAD_REF: [alert(1)]}, check_runs=[{"name": "Analyze (python)", "status": "in_progress"}])
    assert swgithub.code_scanning_alerts(1, "main", repo.root, head="abc123") == {"status": "pending"}
    fake_gh.set_scanning({PR_HEAD_REF: [alert(1)]}, check_runs=[{"name": "CodeQL", "status": "queued"}])
    assert swgithub.code_scanning_alerts(1, "main", repo.root, head="abc123") == {"status": "pending"}
    fake_gh.set_scanning(
        {PR_HEAD_REF: [alert(1)]},
        check_runs=[{"name": "Analyze (python)", "status": "completed"}, {"name": "CodeQL", "status": "completed"}],
    )
    found = swgithub.code_scanning_alerts(1, "main", repo.root, head="abc123")
    assert found["status"] == "ok" and found["count"] == 1


def test_no_analyze_check_runs_is_not_pending(repo, fake_gh):
    fake_gh.set_scanning({PR_REF: [alert(1)]}, check_runs=[{"name": "pytest", "status": "in_progress"}])
    found = swgithub.code_scanning_alerts(1, "main", repo.root, head="abc123")
    assert found["status"] == "ok" and found["count"] == 1


def test_reads_pr_alerts_from_head_ref_when_head_has_an_analysis(repo, fake_gh):
    fake_gh.set_scanning({PR_HEAD_REF: [alert(1)]})
    found = scan(fake_gh, repo.root)
    assert found["status"] == "ok" and found["count"] == 1


# landing ---------------------------------------------------------------------------------------------------

def test_block_stops_the_merge_and_says_what_and_where(env):  # noqa: F811
    env.gh.set_scanning({PR_REF: [alert(1), alert(2, rule="py/xss", path="b.py", line=3)]})
    result = env.land(code_scanning="block")
    assert not result.merged and env.merges() == []
    assert "2 new code scanning alerts" in result.reason
    assert "py/path-injection src/app.py:10 https://github.com/example/repo/security/code-scanning/1" in result.reason
    assert result.code_scanning["count"] == 2


def test_warn_merges_and_reports_the_alerts(env):  # noqa: F811
    env.gh.set_scanning({PR_REF: [alert(1)]})
    result = env.land(code_scanning="warn")
    assert result.merged and len(env.merges()) == 1 and result.code_scanning["count"] == 1


def test_alerts_already_on_the_base_do_not_block(env):  # noqa: F811
    env.gh.set_scanning({PR_REF: [alert(1)], BASE_REF: [alert(1)]})
    assert env.land(code_scanning="block").merged


@pytest.mark.parametrize("error", ["gh: HTTP 403: not authorized to read code scanning alerts",
                                   "gh: HTTP 404: no analysis found", "gh: boom"])
def test_block_fails_open_when_the_alerts_cannot_be_read(env, error):  # noqa: F811
    env.gh.set_scanning(error=error)
    result = env.land(code_scanning="block")
    assert result.merged and result.code_scanning["status"] == "unavailable"


def test_block_fails_open_without_code_scanning_at_all(env):  # noqa: F811
    assert env.land(code_scanning="block").merged


def test_off_asks_github_nothing(env):  # noqa: F811
    env.gh.set_scanning({PR_REF: [alert(1)]})
    assert env.land(code_scanning="off").merged and env.gh.scanning_calls() == []


def test_block_does_not_merge_while_scanning_is_pending(env):  # noqa: F811
    env.gh.set_scanning({PR_REF: []}, check_runs=[{"name": "Analyze (python)", "status": "in_progress"}])
    result = env.land(code_scanning="block")
    assert not result.merged and env.merges() == []
    assert result.code_scanning == {"status": "pending"}
    assert "pending" in result.reason


def test_warn_still_merges_when_scanning_is_pending(env):  # noqa: F811
    env.gh.set_scanning({PR_REF: []}, check_runs=[{"name": "CodeQL", "status": "in_progress"}])
    result = env.land(code_scanning="warn")
    assert result.merged and result.code_scanning == {"status": "pending"}


# publish and status -----------------------------------------------------------------------------------------

def published_with(finished, fake_gh, mode, alerts, capsys):  # noqa: F811
    set_git(finished["repo"], code_scanning=mode)
    fake_gh.set_scanning({PR_REF: alerts})
    return publish_merge()


def test_publish_with_warn_merges_and_shows_the_alert_with_its_link(finished, fake_gh, capsys, clock):  # noqa: F811
    first = cli(capsys, "task", "publish", TASK)
    assert first[0] == 0
    fake_gh.set_pr(1, checks=GREEN)
    code, out = published_with(finished, fake_gh, "warn", [alert(1)], capsys)
    assert code == 0, out
    assert out["data"]["merged"] is True
    shown = out["data"]["code_scanning"]
    assert shown["status"] == "alerts" and shown["count"] == 1 and not shown["blocked"]
    assert shown["new"][0]["url"].endswith("/code-scanning/1")
    assert any("1 new code scanning alert" in w and "src/app.py:10" in w for w in out["warnings"])


def test_publish_with_block_does_not_merge_and_says_why(finished, fake_gh, capsys, clock):  # noqa: F811
    assert cli(capsys, "task", "publish", TASK)[0] == 0
    fake_gh.set_pr(1, checks=GREEN)
    code, out = published_with(finished, fake_gh, "block", [alert(1)], capsys)
    assert code == 0, out
    assert out["data"]["merged"] is False and out["data"]["state"] == "to_merge"
    assert out["data"]["code_scanning"]["blocked"] is True
    assert "code scanning alert" in out["data"]["next_step"] and "src/app.py:10" in out["data"]["next_step"]
    assert [c for c in fake_gh.calls() if c[:2] == ["pr", "merge"]] == []


def test_publish_with_block_goes_on_when_scanning_cannot_be_read(finished, fake_gh, capsys, clock):  # noqa: F811
    assert cli(capsys, "task", "publish", TASK)[0] == 0
    fake_gh.set_pr(1, checks=GREEN)
    set_git(finished["repo"], code_scanning="block")
    fake_gh.set_scanning(error="gh: HTTP 403: You are not authorized to read code scanning alerts")
    code, out = publish_merge()
    assert code == 0 and out["data"]["merged"] is True
    assert out["data"]["code_scanning"]["status"] == "unavailable"
    assert any("code scanning could not be read" in w for w in out["warnings"])


def test_publish_without_code_scanning_is_unchanged(finished, fake_gh, capsys, clock):  # noqa: F811
    assert cli(capsys, "task", "publish", TASK)[0] == 0
    fake_gh.set_pr(1, checks=GREEN)
    code, out = publish_merge()
    assert code == 0 and out["data"]["merged"] is True
    assert not any("code scanning" in w for w in out["warnings"])


def test_publish_reports_pending_code_scanning(finished, fake_gh, capsys, clock):  # noqa: F811
    assert cli(capsys, "task", "publish", TASK)[0] == 0
    fake_gh.set_pr(1, checks=GREEN)
    set_git(finished["repo"], code_scanning="block")
    fake_gh.set_scanning({}, check_runs=[{"name": "Analyze (python)", "status": "in_progress"}])
    code, out = publish_merge()
    assert code == 0 and out["data"]["merged"] is False
    assert out["data"]["code_scanning"]["status"] == "pending"
    assert "pending" in out["data"]["next_step"]


def test_status_lists_the_new_alerts_of_a_published_task(finished, fake_gh, capsys):  # noqa: F811
    assert cli(capsys, "task", "publish", TASK)[0] == 0  # opens the PR, default `pr` mode: not merged
    fake_gh.set_pr(1, checks=GREEN)
    fake_gh.set_scanning({PR_REF: [alert(1)]})
    code, out = cli(capsys, "status")
    assert code == 0
    row = next(r for r in out["data"]["tasks"] if r["id"] == TASK)
    assert row["code_scanning"]["count"] == 1 and row["code_scanning"]["new"][0]["rule"] == "py/path-injection"
    _, shown = cli(capsys, "task", "show", TASK)
    assert shown["data"]["code_scanning"]["count"] == 1


def test_status_with_off_reads_nothing(finished, fake_gh, capsys):  # noqa: F811
    set_git(finished["repo"], code_scanning="off")
    assert cli(capsys, "task", "publish", TASK)[0] == 0
    fake_gh.set_scanning({PR_REF: [alert(1)]})
    _, out = cli(capsys, "status")
    row = next(r for r in out["data"]["tasks"] if r["id"] == TASK)
    assert "code_scanning" not in row and fake_gh.scanning_calls() == []


def test_the_scanning_view_names_the_policy():
    view = __import__("swfactory.app.task.remote_checks", fromlist=["x"]).code_scanning_view
    scan_ok = {"status": "ok", "new": [alert(1)], "count": 1}
    pr = {"number": 4, "url": "https://github.com/o/r/pull/4"}
    assert view("block", scan_ok, pr)["blocked"] is True and view("warn", scan_ok, pr)["blocked"] is False
    assert view("warn", scan_ok, pr)["url"] == "https://github.com/o/r/security/code-scanning?query=pr%3A4"
    assert view("block", {"status": "unavailable", "why": "error"}, pr)["status"] == "unavailable"
    assert view("block", {"status": "pending"}, pr)["status"] == "pending"
    assert not view("block", {"status": "pending"}, pr)["blocked"]
    assert landing.alert_places({"new": [], "count": 0}) == ""


def test_the_live_check_reads_alerts_at_the_head_of_the_task_branch(monkeypatch, tmp_path):
    from swfactory.app.task import remote_checks as task_remote_checks

    seen: dict[str, object] = {}
    monkeypatch.setattr(task_remote_checks.task_context, "task_config",
                        lambda ctx: {"git": {"code_scanning": "warn"}})
    monkeypatch.setattr(swgit, "commit_of", lambda ref, cwd: "branchtip" if ref == "refs/heads/feat/t-1" else None)
    def alerts(number, base, cwd, timeout, head=None):
        seen["head"] = head
        return {"status": "unavailable", "why": "test"}

    monkeypatch.setattr(swgithub, "code_scanning_alerts", alerts)

    class Ctx:
        main_checkout = tmp_path

        def base(self):
            return "main"

    record = {"pull_request": {"number": 1}, "workspace": {"path": str(tmp_path), "branch": "feat/t-1"},
              "commits": ["oldsha"]}
    task_remote_checks.code_scanning_status(record, Ctx())  # type: ignore[arg-type]
    assert seen["head"] == "branchtip"  # not the last recorded commit: later pushes count
