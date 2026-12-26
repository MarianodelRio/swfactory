"""Compact output by default, `--full` for everything, and reads that look for nothing."""

import json

import pytest
from conftest import CHANGE, TASK, cli

from swfactory import git, limits, orca, task_context, task_merges, task_show
from swfactory.cli import dispatch as swfactory_cli
from swfactory.cli import registry
from swfactory.output import Compact, FactoryError, compact, error_envelope, render

LONG = "first line\n" + "x" * 3000

# What the commands with a shape of their own project; the others get `GENERIC`.
SHAPED = {
    "task wait": {"pending": True, "task": TASK, "run": {"id": "r"}},
    "status": {"summary": {"tasks": {}}, "attention": [f"{TASK} is blocked: why"],
               "tasks": [{"id": TASK, "state": "blocked", "next_step": "unblock", "agent": "claude"}]},
    "task list": {"tasks": [{"id": TASK, "title": "t", "state": "ready", "reason": None}]},
    "design show": {"change": CHANGE, "digest": "d", "state": "approved", "problems": [], "approval": {},
                    "tasks": [{"id": TASK, "title": "t", "state": None, "scope": []}]},
    "design register": {"change": CHANGE, "digest": "d", "acceptance_criteria": [],
                        "tasks": [{"id": TASK, "title": "t"}]},
    "check": {"passed": False, "skipped": [], "checks": {
        "unit": {"command": "make", "status": "failed", "seconds": 1.0, "log": "/tmp/l",
                 "output": "\n".join(map(str, range(50)))}}},
}
GENERIC = {"runs": [{"n": 1}, {"n": 2}], "text": LONG, "evidence": "evidence/execution-1.txt",
           "problems": [], "warnings": [], "factory": {"installed": True}, "checks": {}}


def subset(small, big):
    """Every value of `small` comes from `big`, but for the two ways of shortening one."""
    if isinstance(small, dict) and isinstance(big, list):  # {count, latest}
        return small["count"] == len(big) and subset(small["latest"], big[-1])
    if isinstance(small, dict):
        return all(key in big and subset(value, big[key]) for key, value in small.items())
    if isinstance(small, list):
        return len(small) == len(big) and all(map(subset, small, big))
    if isinstance(small, str) and small != big:
        return big.startswith(small.split("…")[0]) or big.endswith(small)
    return small == big


ARGUMENTS = {
    "design register": [], "design critique start": [CHANGE],
    "design critique result": [CHANGE, "--verdict", "pass"], "design show": [CHANGE],
    "design approve": [CHANGE], "design reject": [CHANGE, "--reason", "r"],
    "idea add": ["x"], "idea drop": ["I-1"], "idea design": ["I-1"],
    "design group": [CHANGE, "g"], "task checkpoint": [TASK, "--done", "d", "--next", "n"],
    "task note": [TASK, "--text", "t"], "task block": [TASK, "--reason", "r"], "task redesign": [TASK, "--reason", "r"],
    "task review": [TASK],
    "task review-complete": [TASK, "--review", "r", "--file", "f"],
    "task review-cancel": [TASK, "--review", "r", "--reason", "r"],
    "task session-attach": [TASK, "--provider", "claude", "--session", "s", "--role", "lead"],
    "task finish": [TASK, "--memory", "none"], "task approve-category": [TASK, "c", "--note", "n"],
    "task rework": [TASK, "--feedback", "f"], "improve extract": ["--tasks", TASK], "improve start": ["--all"],
    "init": ["--plan"],
    "env lock": ["e", "--task", TASK], "env unlock": ["e", "--task", TASK],
    "env heartbeat": ["e", "--task", TASK], "env status": ["e"], "board snapshot": ["f"],
    "quick start": ["x"], "quick proof": ["Q-1", "--passes"], "quick check": ["Q-1"],
    "quick finish": ["Q-1", "--why", "w"], "quick drop": ["Q-1"], "agent reply": ["r", "--stdin"],
}
TASKLESS = {"idea list", "quick list", "task list", "status", "sync", "check", "memory check", "improve audit",
            "doctor", "report", "models", "install-skill", "board start", "board open", "board status",
            "board stop", "board serve"}


# Commands whose output is not their data: `agent run` ends with the agent's exit code and
# `agent-event` prints nothing (tests/test_launcher.py and tests/test_agent_event.py).
NO_DATA_OUTPUT = {"agent run", "agent-event"}


@pytest.mark.parametrize("command", sorted(set(swfactory_cli.HANDLERS) - NO_DATA_OUTPUT))
def test_full_returns_the_handler_data_and_compact_is_a_part_of_it(command, monkeypatch, capsys):
    data = SHAPED.get(command, GENERIC)
    monkeypatch.setitem(swfactory_cli.HANDLERS, command, lambda args: (data, []))
    argv = [*command.split(), *ARGUMENTS.get(command, [] if command in TASKLESS else [TASK]), "--json"]
    assert swfactory_cli.main([*argv, "--full"]) == 0
    assert json.loads(capsys.readouterr().out)["data"] == data
    assert swfactory_cli.main(argv) == 0
    short = json.loads(capsys.readouterr().out)["data"]
    if command == "status":  # attention moves from one list to each task
        assert short["tasks"][0].pop("attention") == data["attention"]
    if command == "check":
        assert short["checks"]["unit"].pop("output").splitlines() == [str(n) for n in range(30, 50)]
    assert subset(short, data)


def test_long_lists_and_strings_are_shortened_and_evidence_stays_a_path():
    data = compact(Compact(), {"runs": [{"n": 1}, {"n": 2, "log": LONG}], "one": [{"n": 1}],
                                  "names": ["a", "b"], "text": LONG, "evidence": "evidence/e.txt"})
    short = f"first line… ({len(LONG)} chars, use --full)"
    assert data == {"runs": {"count": 2, "latest": {"n": 2, "log": short}}, "one": [{"n": 1}],
                    "names": ["a", "b"], "text": short, "evidence": "evidence/e.txt"}


def test_payload_lists_and_strings_are_kept_whole():
    data = {"findings": [{"id": 1, "problem": LONG}, {"id": 2}]}
    assert compact(registry.COMMANDS["task review"].compact, data) == data
    assert compact(swfactory_cli.COMMANDS["models"].compact, GENERIC) == GENERIC


def test_review_drops_what_the_lead_never_reads_unless_full():
    started = {"review_id": "r", "prompt": LONG, "run": {"id": "r"}, "notes": [], "next_step": "wait"}
    assert compact(registry.COMMANDS["task review"].compact, started) == {
        "review_id": "r", "notes": [], "next_step": "wait"}
    done = {"task": "T", "state": "in_review", "review": {
        "verdict": "fail", "findings": [{"id": "r.F1", "problem": LONG}], "submitted_report": {"verdict": "fail"},
        "diagnosis": {"cause": "x"}, "design_digest": "sha256:a", "run_id": "r"}}
    assert compact(registry.COMMANDS["task review-complete"].compact, done) == {
        "task": "T", "state": "in_review", "review": {
            "verdict": "fail", "findings": [{"id": "r.F1", "problem": LONG}], "run_id": "r"}}


def test_a_plan_has_no_diffs_and_keeps_its_id():
    plan = {"plan_id": "abc", "create": [{"path": "a"}, {"path": "b"}],
            "modify": [{"path": "c", "reason": "r", "diff": "-x"}]}
    assert compact(swfactory_cli.COMMANDS["init"].compact, plan) == {
        "plan_id": "abc", "create": [{"path": "a"}, {"path": "b"}], "modify": [{"path": "c", "reason": "r"}],
    }


def test_errors_carry_next_and_capped_details():
    error = FactoryError("gates_not_met", "no", details=[f"p{n}" for n in range(8)], next="do this")
    body = error_envelope(error)["error"]
    assert body["next"] == "do this"
    assert body["details"] == ["p0", "p1", "p2", "p3", "p4", "… and 3 more (use --full)"]
    assert error_envelope(error, full=True)["error"]["details"] == error.details
    assert render(error_envelope(error), False).splitlines()[-1] == "next: do this"


@pytest.mark.parametrize(("argv", "code", "next_step"), [
    (["task", "review", TASK], "task_not_started", f"swfactory task claim {TASK}"),
    (["task", "show", "CHG-0099-01"], "task_not_found", "swfactory task list"),
    (["task", "finish", TASK, "--memory", "none"], "task_not_started", f"swfactory task claim {TASK}"),
    (["check"], "checks_missing", "[checks]"),
    (["init", "--apply", "nope"], "plan_changed", "swfactory init --plan"),
])
def test_command_errors_say_what_to_do_next(project, capsys, argv, code, next_step):  # noqa: F811
    status, out = cli(capsys, *argv)
    assert status != 0 and out["error"]["code"] == code
    assert next_step in out["error"]["next"]


def test_an_invalid_transition_and_config_say_what_to_do_next(project, store, capsys):  # noqa: F811
    store.update_task(TASK, lambda s: {**s, "state": "to_merge"}, "finish")
    assert cli(capsys, "task", "block", TASK, "--reason", "r")[1]["error"]["next"] == f"swfactory task show {TASK}"
    (project.root / ".factory/config.toml").write_text("nope")
    assert "config.toml" in cli(capsys, "task", "show", TASK)[1]["error"]["next"]


def forbid(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("a read ran git, gh or Orca, or scanned transcripts")

    for module, names in ((git, ("run", "ref_exists", "pr_state", "pr_checks", "behind")),
                          (orca, ("run", "update_card", "accounts")),
                          (limits, ("scan",))):
        for name in names:
            monkeypatch.setattr(module, name, fail)


@pytest.mark.parametrize("state", [None, "to_merge", "done"])
def test_show_and_list_read_only_the_files(project, store, monkeypatch, state):  # noqa: F811
    if state:
        path = project.add_worktree(f"user/{TASK}")
        store.update_task(TASK, lambda s: {
            **s, "state": state, "workspace": {"path": str(path), "branch": f"user/{TASK}"},
            "pull_request": {"number": 7, "url": "https://example.test/7"}}, "finish")
    ctx = task_context.Context(project.root, store)
    forbid(monkeypatch)
    shown = task_show.brief_task(TASK, ctx)
    listed = task_show.list_tasks(ctx, observe=False)
    assert shown["state"] == (state or "ready") and listed["tasks"][0]["state"] == shown["state"]
    assert shown["next_step"]


def test_task_show_has_the_compact_shape(project, store, capsys):  # noqa: F811
    assert swfactory_cli.main(["task", "show", TASK, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)["data"]
    assert set(data) == {"id", "title", "state", "reason", "branch", "workspace_path", "setup", "next_step",
                         "acceptance", "review_status", "checks", "pr", "last_checkpoint", "brief", "design_sections",
                         "design_path"}
    assert data["acceptance"]["verified"] == 0 and data["acceptance"]["pending"]


def test_task_show_gives_the_brief_and_the_design_parts_that_concern_the_task(project, capsys):  # noqa: F811
    for extra in ([], ["--full"]):
        assert swfactory_cli.main(["task", "show", TASK, "--json", *extra]) == 0
        data = json.loads(capsys.readouterr().out)["data"]
        assert data["brief"].strip() == "Add the rule. Read src/bookings/model.py first."
        assert data["design_path"].endswith("design.md")
        sections = data["design_sections"]
        assert sections["Goal and scope"] == "Weekly recurrence."
        assert [line[:6] for line in sections["Acceptance criteria"].splitlines()] == ["- AC-0"] * 2
        assert "AC-03" not in sections["Acceptance criteria"]  # that one is the other task's
        assert sections["Implementation notes"] == "`src/bookings/`."  # names this task's scope
    assert swfactory_cli.main(["task", "show", "CHG-0012-02", "--json"]) == 0
    other = json.loads(capsys.readouterr().out)["data"]
    criteria = other["design_sections"]["Acceptance criteria"]
    assert "AC-03" in criteria and "AC-01" not in criteria


def test_status_looks_for_merges_at_most_once_a_minute_unless_full(project, monkeypatch, capsys):  # noqa: F811
    looks = []
    monkeypatch.setattr(task_merges, "record_merges", lambda ctx: looks.append(1) or [])
    for extra in ([], [], ["--full"]):
        assert swfactory_cli.main(["status", "--json", *extra]) == 0
    assert len(looks) == 2
    assert swfactory_cli.main(["sync", "--json"]) == 0
    assert len(looks) == 3


def test_show_of_a_claimed_task_only_reads(project, store, monkeypatch):  # noqa: F811
    path = project.add_worktree(f"user/{TASK}")
    commit = git.run(["rev-parse", "HEAD"], path)
    store.update_task(TASK, lambda s: {
        **s, "state": "in_progress", "workspace": {"path": str(path), "branch": f"user/{TASK}"},
        "attempts": [{"id": 1}], "rework": [{"attempt": 1, "feedback": "again"}],
        "checks": {"status": "passed", "commit": commit}}, "claim")
    for module, names in ((git, ("pr_state", "pr_checks")), (orca, ("update_card", "accounts")),
                          (limits, ("scan",))):
        for name in names:
            monkeypatch.setattr(module, name, lambda *a, **k: pytest.fail("a read looked at the world"))
    ctx = task_context.Context(project.root, store)
    events = (store.root / f"{TASK}.events.jsonl").read_text()
    shown = task_show.brief_task(TASK, ctx)
    assert shown["checks"] == "pass" and shown["rework"]["feedback"] == "again"
    assert shown["workspace_path"] == str(path) and shown["behind"] == 0
    project.commit("code.py", "x = 1\n", "more code", cwd=path)
    assert task_show.brief_task(TASK, ctx)["checks"] == "stale"
    assert (store.root / f"{TASK}.events.jsonl").read_text() == events
