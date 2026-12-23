import json

import pytest
from conftest import TASK, build_once, cli
from review_support import commit_work, deliver_review, prove, report_data
from test_claim_launch import launched_run, orca_calls
from test_verify import configure

from swfactory import tasks
from swfactory.cli import UsageError, build_parser, main
from swfactory.output import FactoryError
from swfactory.state import TaskStore


@pytest.fixture
def working(project, capsys, tmp_path, snapshots, monkeypatch):  # noqa: F811
    """The task claimed and launched; the first test of a worker builds it, the others copy it."""
    def build():
        assert main(["task", "claim", TASK]) == 0
        assert main(["task", "launch", TASK, "--agent", "codex", "--reviewer", "claude"]) == 0

    build_once(snapshots, "working-review", tmp_path, monkeypatch, project.root, build)
    capsys.readouterr()
    return project


@pytest.fixture
def store(working):
    return TaskStore(working.root / ".factory" / "state")


def workspace_head():
    """HEAD of the task's workspace, as a reviewer reports it (`git rev-parse HEAD`)."""
    from pathlib import Path

    from conftest import git

    from swfactory.state import TaskStore
    record = TaskStore(Path.cwd() / ".factory" / "state").read_task("CHG-0012-01")
    return git("rev-parse", "HEAD", cwd=record["workspace"]["path"])


MAJOR = {"severity": "major", "kind": "quality", "file": "src/x.py", "line": 4,
         "problem": "no error handling", "fix": "raise"}
MINOR = {"severity": "minor", "kind": "quality", "file": "src/x.py", "line": 9,
         "problem": "long name", "fix": "rename"}


@pytest.mark.parametrize(("field", "mode", "expected"), [
    (True, "auto", True), (False, "auto", False), (["quality"], "auto", True),
    (["quality", "conformance"], "auto", True), ([], "auto", False),
    ([], "always", True), (True, "never", False),
])
def test_needs_review(field, mode, expected):
    assert tasks.needs_review({"review": field}, {"review": {"mode": mode}}) is expected


@pytest.fixture
def proven(working, capsys, tmp_path, snapshots, monkeypatch):
    def build():
        commit_work(working)
        prove()

    build_once(snapshots, "proven-review", tmp_path, monkeypatch, working.root, build)
    capsys.readouterr()
    return working


def refused(capsys, *argv):
    code, out = cli(capsys, "task", "review", TASK, *argv)
    assert code == 3, out
    return out["error"]


def test_first_review_hands_over_notes_and_moves_to_in_review(proven, store, fake_orca, capsys):
    cli(capsys, "task", "note", TASK, "--text", "remember the changelog")
    code, out = cli(capsys, "task", "review", TASK)
    assert code == 0, out
    assert store.read_task(TASK)["state"] == "in_review"
    assert [n["text"] for n in out["data"]["notes"]] == ["remember the changelog"]
    assert out["data"]["paused"] is False and out["data"]["review_id"]
    card = orca_calls(fake_orca, "worktree set")[-1]
    assert card[card.index("--workspace-status") + 1] == "in-review"
    assert card[card.index("--comment") + 1] == "review pending"


@pytest.mark.parametrize("verified", [True, False])
def test_pause_note_stops_the_first_review(working, store, capsys, verified):
    if verified:
        commit_work(working)
        prove()
        capsys.readouterr()
    cli(capsys, "task", "note", TASK, "--text", "hold on", "--pause")
    code, out = cli(capsys, "task", "review", TASK)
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

    monkeypatch.setattr("swfactory.orca.open_terminal", lost)
    cli(capsys, "task", "note", TASK, "--text", "mind the dates")
    _, out = cli(capsys, "task", "review", TASK, "--agent", "codex")
    assert "note from the person: mind the dates" in out["error"]["details"]


def test_review_launches_an_orca_agent_with_the_reviewer_provider(proven, store, fake_orca, capsys):
    code, out = cli(capsys, "task", "review", TASK)
    assert code == 0, out
    launch = orca_calls(fake_orca, "terminal create")[-1]
    run = launched_run(store, fake_orca)
    assert (run["provider"], run["role"]) == ("claude", "reviewer")  # the attempt's --reviewer
    assert run["review_id"] == store.read_task(TASK)["review_runs"][-1]["id"]
    assert launch[launch.index("--worktree") + 1] == f"path:{store.read_task(TASK)['workspace']['path']}"
    assert launch[launch.index("--title") + 1] == f"{TASK} · review"
    assert store.read_task(TASK)["review_runs"][-1]["agent_run"] == run["id"]
    prompt = run["prompt"]
    assert "for conformance and quality" in " ".join(prompt.split()) and TASK in prompt
    assert "git diff " in prompt and "review-complete" in prompt
    assert store.read_task(TASK)["review_runs"][-1]["commit"] in prompt
    assert out["data"]["launched"] is True and out["data"]["agent"] == "claude"


def test_agent_option_overrides_the_provider(proven, store, fake_orca, capsys):
    _, out = cli(capsys, "task", "review", TASK, "--agent", "codex")
    assert out["data"]["agent"] == "codex"
    assert launched_run(store, fake_orca)["provider"] == "codex"


def test_review_type_option_is_gone():
    with pytest.raises(UsageError):
        build_parser().parse_args(["task", "review", TASK, "--type", "quality"])


def test_review_is_refused_in_other_states(proven, store, capsys):
    store.update_task(TASK, lambda s: {**s, "state": "to_merge"}, "test")
    assert refused(capsys)["code"] == "invalid_transition"


def test_pass_with_minor_findings(proven, store, tmp_path):
    deliver_review(tmp_path, findings=[MINOR])
    review = store.read_task(TASK)["reviews"][0]
    assert (review["type"], review["verdict"], review["round"]) == ("review", "pass", 1)
    assert {k: v for k, v in review["findings"][0].items() if k != "id"} == MINOR
    assert review["reviewer"] == "claude"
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
    json.dumps({"commit": "not-a-sha", "verdict": "pass", "findings": []}),
    json.dumps({"verdict": "pass", "findings": [{"severity": "huge", "kind": "rule", "problem": "x"}]}),
    json.dumps({"verdict": "pass", "findings": [{"severity": "minor", "kind": "rule"}]}),
    json.dumps({"verdict": "pass", "findings": [{"severity": "minor", "kind": "style", "problem": "x"}]}),
    json.dumps({"verdict": "pass", "findings": "none"}),
    "MISSING_VERDICT",
    "BAD_VERDICT",
])
def test_invalid_review_json(proven, tmp_path, capsys, content):
    _, out = cli(capsys, "task", "review", TASK)
    if content in ("MISSING_VERDICT", "BAD_VERDICT"):
        report = {"commit": workspace_head(), "findings": []}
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
    assert card[card.index("--comment") + 1] == "review passed: finish"


def test_review_stores_the_reviewed_commit_not_head(proven, store, tmp_path, capsys):
    _, out = cli(capsys, "task", "review", TASK)
    reviewed = workspace_head()
    cwd = tasks.workspace_path(store.read_task(TASK))
    proven.commit("src/later.py", "x = 1\n", "after the review", cwd=cwd)
    path = tmp_path / "late.json"
    path.write_text(json.dumps(report_data({**store.read_task(TASK)["review_runs"][-1], "commit": reviewed})))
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
