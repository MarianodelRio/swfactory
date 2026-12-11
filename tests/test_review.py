import json

import pytest
from review_support import commit_work, deliver_review, manual_evidence, prove, report_data
from test_claim_launch import TASK, orca_calls
from test_claim_launch import project as project  # noqa: F401
from test_verify import configure

from swfactory import tasks
from swfactory.cli import UsageError, build_parser, main
from swfactory.output import FactoryError
from swfactory.state import TaskStore


@pytest.fixture
def working(project, capsys):  # noqa: F811
    assert main(["task", "claim", TASK]) == 0
    assert main(["task", "launch", TASK, "--agent", "codex", "--reviewer", "claude"]) == 0
    capsys.readouterr()
    return project


@pytest.fixture
def store(working):
    return TaskStore(working.root / ".factory" / "state")


def cli(capsys, *argv):
    code = main([*argv, "--json", *([] if argv[:2] == ("task", "review") else ["--full"])])
    return code, json.loads(capsys.readouterr().out)


def workspace_head():
    """HEAD of the task's workspace, as a reviewer reports it (`git rev-parse HEAD`)."""
    from pathlib import Path

    from conftest import git

    from swfactory.state import TaskStore
    record = TaskStore(Path.cwd() / ".factory" / "state").read_task("CHG-0012-01")
    return git("rev-parse", "HEAD", cwd=record["workspace"]["orca_id"].split("::", 1)[1])


MAJOR = {"severity": "major", "file": "src/x.py", "line": 4, "problem": "no error handling", "fix": "raise"}
MINOR = {"severity": "minor", "file": "src/x.py", "line": 9, "problem": "long name", "fix": "rename"}


@pytest.mark.parametrize(("field", "quality", "conformance", "expected"), [
    (["quality"], "auto", "auto", ["quality"]),
    ([], "auto", "auto", []),
    (["quality", "conformance"], "auto", "auto", ["quality", "conformance"]),
    ([], "always", "auto", ["quality"]),
    (["quality"], "never", "always", ["conformance"]),
    (["quality", "conformance"], "never", "never", []),
])
def test_effective_review_types(field, quality, conformance, expected):
    cfg = {"review": {"quality": quality, "conformance": conformance, "max_rounds": 2}}
    assert tasks.effective_reviews({"review": field}, cfg) == expected


@pytest.fixture
def proven(working):
    commit_work(working)
    prove()
    return working


def refused(capsys, *argv):
    code, out = cli(capsys, "task", "review", TASK, "--type", "quality", *argv)
    assert code == 3, out
    return out["error"]


def test_first_review_hands_over_notes_and_moves_to_in_review(proven, store, fake_orca, capsys):
    cli(capsys, "task", "note", TASK, "--text", "remember the changelog")
    code, out = cli(capsys, "task", "review", TASK, "--type", "quality")
    assert code == 0, out
    assert store.read_task(TASK)["state"] == "in_review"
    assert [n["text"] for n in out["data"]["notes"]] == ["remember the changelog"]
    assert out["data"]["paused"] is False and out["data"]["review_id"]
    card = orca_calls(fake_orca, "worktree set")[-1]
    assert card[card.index("--workspace-status") + 1] == "in-review"
    assert card[card.index("--comment") + 1] == "pending reviews: quality"


@pytest.mark.parametrize("verified", [True, False])
def test_pause_note_stops_the_first_review(working, store, capsys, verified):
    if verified:
        commit_work(working)
        prove()
        capsys.readouterr()
    cli(capsys, "task", "note", TASK, "--text", "hold on", "--pause")
    code, out = cli(capsys, "task", "review", TASK, "--type", "quality")
    assert code == 0, out
    assert out["data"]["paused"] is True and [n["text"] for n in out["data"]["notes"]] == ["hold on"]
    record = store.read_task(TASK)
    assert (record["state"], record["blocked_from"]) == ("blocked", "in_progress")
    assert not record.get("review_runs")


def test_review_refuses_checks_that_do_not_prove_the_code(working, store, capsys):
    commit_work(working)
    cli(capsys, "task", "note", TASK, "--text", "kept for later")
    error = refused(capsys)
    assert (error["code"], error["next"]) == ("verify_needed", f"swfactory task verify {TASK}")
    prove()
    cwd = tasks.workspace_path(store.read_task(TASK))
    working.commit("src/later.py", "x = 1\n", "after the verify", cwd=cwd)
    capsys.readouterr()
    error = refused(capsys)
    assert error["code"] == "verify_needed" and "older commit" in error["details"][0]
    record = store.read_task(TASK)
    assert record["state"] == "in_progress" and not record.get("review_runs")
    assert [n["read"] for n in record["notes"]] == [False]


def test_failed_launch_keeps_the_notes_in_the_error(proven, store, monkeypatch, capsys):
    def lost(*args, **kwargs):
        raise FactoryError("orca_unavailable", "lost reply")

    monkeypatch.setattr("swfactory.orca.launch_agent", lost)
    cli(capsys, "task", "note", TASK, "--text", "mind the dates")
    _, out = cli(capsys, "task", "review", TASK, "--type", "quality", "--agent", "codex")
    assert "note from the person: mind the dates" in out["error"]["details"]


def test_conformance_review_launches_an_orca_agent(proven, store, fake_orca, capsys, tmp_path):
    manual_evidence(TASK, tmp_path)
    deliver_review(tmp_path)
    capsys.readouterr()
    code, out = cli(capsys, "task", "review", TASK, "--type", "conformance")
    assert code == 0, out
    launch = orca_calls(fake_orca, "agent launch")[-1]
    assert launch[launch.index("--agent") + 1] == "claude"  # the attempt's --reviewer
    assert launch[launch.index("--worktree") + 1] == f"id:{store.read_task(TASK)['workspace']['orca_id']}"
    prompt = launch[launch.index("--prompt") + 1]
    assert "You verify that the implementation matches the approved design" in prompt
    assert TASK in prompt
    assert "git diff " in prompt and "review-complete" in prompt
    assert store.read_task(TASK)["review_runs"][-1]["commit"] in prompt
    assert out["data"]["launched"] is True


def test_quality_review_is_a_subagent_unless_an_agent_is_given(proven, fake_orca, capsys):
    _, out = cli(capsys, "task", "review", TASK, "--type", "quality")
    assert out["data"]["launched"] is False
    assert "subagent" in out["data"]["message"]
    assert len(orca_calls(fake_orca, "agent launch")) == 1  # only the lead
    cli(capsys, "task", "review-cancel", TASK, "--review", out["data"]["review_id"],
        "--reason", "use Orca instead of a native subagent")
    _, out = cli(capsys, "task", "review", TASK, "--type", "quality", "--agent", "codex")
    assert out["data"]["launched"] is True


def test_review_is_refused_in_other_states(proven, store, capsys):
    store.update_task(TASK, lambda s: {**s, "state": "to_merge"}, "test")
    assert refused(capsys)["code"] == "invalid_transition"


def test_pass_with_minor_findings(proven, store, tmp_path):
    deliver_review(tmp_path, findings=[MINOR])
    review = store.read_task(TASK)["reviews"][0]
    assert (review["type"], review["verdict"], review["round"]) == ("quality", "pass", 1)
    assert {k: v for k, v in review["findings"][0].items() if k != "id"} == MINOR
    assert review["reviewer"] == "codex-subagent"
    assert review["commit"] == workspace_head()


@pytest.mark.parametrize(("findings", "verdict"), [([MAJOR], "pass"), ([], "fail")])
def test_a_failed_review_is_recorded_as_fail(proven, store, tmp_path, findings, verdict):
    deliver_review(tmp_path, findings=findings, verdict=verdict)
    assert store.read_task(TASK)["reviews"][0]["verdict"] == "fail"
    assert store.read_task(TASK)["state"] == "in_review"  # first round: the lead fixes it


def test_second_round_without_pass_blocks_and_keeps_findings(proven, store, tmp_path, fake_orca):
    first = deliver_review(tmp_path, findings=[MAJOR])[0]
    still = {first["review"]["findings"][0]["id"]: {"status": "unresolved", "reason": "not fixed"}}
    deliver_review(tmp_path, findings=[{**MAJOR, "problem": "another missing error handler"}], finding_status=still)
    record = store.read_task(TASK)
    assert (record["state"], record["blocked_reason"]) == ("blocked", "review_not_converging")
    assert [r["round"] for r in record["reviews"]] == [1, 2]
    assert record["reviews"][1]["findings"][0]["problem"] == "another missing error handler"
    assert "--unread" in orca_calls(fake_orca, "worktree set")[-1]


def test_max_rounds_from_config(working, store, tmp_path):
    commit_work(working)
    configure(working, {"test": 'python -c "print(1)"'})
    path = working.root / ".factory/config.toml"
    path.write_text(path.read_text() + "[review]\nmax_rounds = 1\n")
    prove()
    deliver_review(tmp_path, findings=[MAJOR])
    assert store.read_task(TASK)["state"] == "blocked"


@pytest.mark.parametrize("content", [
    "not json",
    json.dumps({"verdict": "pass", "findings": []}),
    json.dumps({"type": "quality", "verdict": "pass", "findings": []}),
    json.dumps({"type": "quality", "commit": "not-a-sha", "verdict": "pass", "findings": []}),
    json.dumps({"type": "style", "verdict": "pass", "findings": []}),
    json.dumps({"type": "quality", "verdict": "pass", "findings": [{"severity": "huge", "problem": "x"}]}),
    json.dumps({"type": "quality", "verdict": "pass", "findings": [{"severity": "minor"}]}),
    json.dumps({"type": "quality", "verdict": "pass", "findings": "none"}),
    "MISSING_VERDICT",
    "BAD_VERDICT",
])
def test_invalid_review_json(proven, tmp_path, capsys, content):
    _, out = cli(capsys, "task", "review", TASK, "--type", "quality")
    if content in ("MISSING_VERDICT", "BAD_VERDICT"):
        report = {"type": "quality", "commit": workspace_head(), "findings": []}
        if content == "BAD_VERDICT":
            report["verdict"] = "ok"
        content = json.dumps(report)
    (tmp_path / "bad.json").write_text(content)
    code, out = cli(capsys, "task", "review-complete", TASK, "--review", out["data"]["review_id"],
                    "--file", str(tmp_path / "bad.json"))
    assert (code, out["error"]["code"]) == (3, "review_invalid")


def test_card_in_review_says_the_reviews_passed(proven, fake_orca, tmp_path):
    deliver_review(tmp_path)
    card = orca_calls(fake_orca, "worktree set")[-1]
    assert card[card.index("--comment") + 1] == "reviews passed: finish"


def test_review_stores_the_reviewed_commit_not_head(proven, store, tmp_path, capsys):
    _, out = cli(capsys, "task", "review", TASK, "--type", "quality")
    reviewed = workspace_head()
    cwd = tasks.workspace_path(store.read_task(TASK))
    proven.commit("src/later.py", "x = 1\n", "after the review", cwd=cwd)
    path = tmp_path / "late.json"
    path.write_text(json.dumps(report_data("quality", reviewed)))
    cli(capsys, "task", "review-complete", TASK, "--review", out["data"]["review_id"], "--file", str(path))
    saved = store.read_task(TASK)["reviews"][0]
    assert saved["commit"] == reviewed and saved["historical"]


@pytest.mark.parametrize("argv", [
    ["task", "submit", TASK], ["task", "proof-plan", TASK, "--template"],
    ["task", "review-wait", TASK, "--review", "r"], ["task", "review", TASK, "--record", "r.json"],
])
def test_removed_commands_are_gone(argv):
    with pytest.raises(UsageError):
        build_parser().parse_args(argv)
