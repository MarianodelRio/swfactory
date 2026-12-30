"""Usage limits: detection, blocking, reviews, resume and relaunch (issue #49)."""

import json
import re
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import TASK, build_once, cli, set_home, show
from launcher_support import FakeLauncher, set_liveness
from review_support import commit_work, prove, report_data
from test_claim_launch import orca_calls

import swfactory
from swfactory.adapters import orca
from swfactory.app import task_context
from swfactory.app.agents import limits
from swfactory.app.improve import improve
from swfactory.app.review import reviews
from swfactory.app.task import cards as task_cards
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import resume as task_resume
from swfactory.core import clock
from swfactory.core.output import FactoryError
from swfactory.domain import limit_text, task_states
from swfactory.store import runs
from swfactory.store.state import TaskStore


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def ago(**delta):
    return datetime.now(UTC) - timedelta(**delta)


def ahead(**delta):
    return datetime.now(UTC) + timedelta(**delta)


@pytest.fixture
def home(tmp_path, monkeypatch):
    path = tmp_path / "home"
    path.mkdir()
    set_home(monkeypatch, path)
    return path


@pytest.fixture
def working(project, home, capsys, tmp_path, snapshots, monkeypatch):  # noqa: F811
    def build():
        assert cli(capsys, "task", "claim", TASK)[0] == 0
        assert cli(capsys, "task", "launch", TASK, "--agent", "claude", "--reviewer", "claude")[0] == 0

    build_once(snapshots, "working-limits", tmp_path, monkeypatch, project.root, build)
    return project


def store_of(repo):
    return TaskStore(repo.root / ".factory" / "state")


def context(repo):
    return task_context.Context(repo.root, store_of(repo))


def workspace(repo):
    return task_context.workspace_path(store_of(repo).read_task(TASK))


def accounts(fake_orca, active="acc-1", used=100, resets=None, others=(), homes=None, provider="claude"):
    """Answer `orca account list` like Orca does."""
    window = {"usedPercent": used, "windowMinutes": 300,
              "resetsAt": int(resets.timestamp() * 1000) if resets else None}
    listed = [{"id": i, "home": str((homes or {}).get(i, f"/nowhere/{i}")), "email": "someone@example.com"}
              for i in dict.fromkeys([active, *others])]
    result = {name: {"accounts": [], "activeAccountId": None} for name in ("claude", "codex")}
    result[provider] = {"accounts": listed, "activeAccountId": active}
    result["rateLimits"] = {provider: {"session": window, "weekly": {**window, "usedPercent": 10}, "status": "ok"}}
    fake_orca.respond("account list", {"id": "x", "ok": True, "result": result})


# --- Transcripts ----------------------------------------------------------------------------------


def claude_dir(base, cwd):
    folder = base / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(cwd))
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def user(text, at):
    return {"type": "user", "timestamp": iso(at), "message": {"role": "user", "content": text}}


def assistant(text, at, **extra):
    return {"type": "assistant", "timestamp": iso(at),
            "message": {"role": "assistant", "model": "m", "content": [{"type": "text", "text": text}]}, **extra}


def limit_error(at, text="You've hit your 5-hour limit · resets 9:40pm (Europe/Madrid)"):
    entry = assistant(text, at, isApiErrorMessage=True, error="rate_limit", apiErrorStatus=429)
    entry["message"]["model"] = "<synthetic>"
    return entry


# What Claude Code writes after the error: none of it is activity.
NOISE = [{"type": "system", "subtype": "turn_duration"}, {"type": "cost-state"}, {"type": "last-prompt"}]


def write(path, entries):
    path.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    return path


def lead_transcript(home, repo, *entries, name="lead.jsonl", base=None):
    folder = claude_dir(base or home / ".claude", workspace(repo))
    return write(folder / name, [user("<command-message>factory-build</command-message>", ago(minutes=5)), *entries])


def limited_lead(home, repo, **kwargs):
    return lead_transcript(home, repo, limit_error(datetime.now(UTC)), *NOISE, **kwargs)


def codex_rollout(home, cwd, *payloads, name="rollout-1.jsonl"):
    folder = home / ".codex" / "sessions" / "2026" / "12" / "11"
    folder.mkdir(parents=True, exist_ok=True)
    lines = [{"type": "session_meta", "payload": {"id": name, "cwd": str(cwd), "source": "cli"}}]
    lines += [{"timestamp": iso(datetime.now(UTC)), "type": "event_msg", "payload": p} for p in payloads]
    return write(folder / name, lines)


# --- orca.accounts --------------------------------------------------------------------------------


def test_usage_limit_detected_accounts_are_parsed_and_optional(working, fake_orca):
    assert orca.accounts() == {}  # no `account list` in this Orca
    resets = ahead(hours=2).replace(microsecond=0)
    accounts(fake_orca, used=41, resets=resets, others=("acc-2",))
    claude = orca.accounts()["claude"]
    assert [(a["id"], a["active"]) for a in claude["accounts"]] == [("acc-1", True), ("acc-2", False)]
    assert "email" not in claude["accounts"][0]
    assert claude["session"] == {"used_percent": 41, "resets_at": resets.strftime("%Y-%m-%dT%H:%M:%SZ")}


def test_accounts_parses_antigravity_without_accounts_block(working, fake_orca):
    session_reset = ahead(hours=2).replace(microsecond=0)
    weekly_reset = ahead(days=3).replace(microsecond=0)
    fake_orca.respond("account list", {"id": "x", "ok": True, "result": {
        "claude": {"accounts": [], "activeAccountId": None},
        "codex": {"accounts": [], "activeAccountId": None},
        "rateLimits": {
            "antigravity": {
                "provider": "antigravity",
                "status": "ok",
                "error": None,
                "session": {"usedPercent": 92, "windowMinutes": 300,
                            "resetsAt": int(session_reset.timestamp() * 1000)},
                "weekly": {"usedPercent": 35, "windowMinutes": 10080,
                           "resetsAt": int(weekly_reset.timestamp() * 1000)},
                "buckets": [],
            },
        },
    }})
    parsed = orca.accounts()
    ag = parsed["antigravity"]
    assert ag == {
        "accounts": [],
        "session": {"used_percent": 92, "resets_at": session_reset.strftime("%Y-%m-%dT%H:%M:%SZ")},
        "weekly": {"used_percent": 35, "resets_at": weekly_reset.strftime("%Y-%m-%dT%H:%M:%SZ")},
    }
    assert limits.active_account(parsed, "antigravity") is None
    assert limits.used_percent(parsed, "antigravity") == (92.0, session_reset.strftime("%Y-%m-%dT%H:%M:%SZ"))

    record = {
        "state": "blocked",
        "blocked_reason": task_states.USAGE_LIMIT,
        "attempts": [{"id": 1, "agent": "antigravity"}],
        "limit": {"provider": "antigravity", "window": "session", "account": None,
                  "resets_at": session_reset.strftime("%Y-%m-%dT%H:%M:%SZ")},
    }
    assert limits.can_resume(record, parsed) is True
    assert limits.can_relaunch(record, parsed) is False

    fake_orca.respond("account list", {"id": "x", "ok": True, "result": {
        "rateLimits": {
            "antigravity": {
                "provider": "antigravity",
                "status": "ok",
                "session": {"usedPercent": 100, "windowMinutes": 300,
                            "resetsAt": int(session_reset.timestamp() * 1000)},
                "weekly": {"usedPercent": 35, "windowMinutes": 10080,
                           "resetsAt": int(weekly_reset.timestamp() * 1000)},
            },
        },
    }})
    at_limit = orca.accounts()
    assert limits.can_resume(record, at_limit) is False
    assert limits.can_relaunch(record, at_limit) is False
    with pytest.raises(FactoryError) as exc:
        limits.check_reviewer("antigravity", context(working))
    assert exc.value.code == "agent_limited"


@pytest.mark.parametrize("bad", [
    {"status": "unavailable", "error": "not signed in", "session": {"usedPercent": 0, "resetsAt": None}},
    {"status": "unavailable", "error": None, "session": None, "weekly": None},
    {"status": "ok", "session": None, "weekly": None},
])
def test_accounts_leaves_out_a_provider_without_figures(working, fake_orca, bad):
    fake_orca.respond("account list", {"id": "x", "ok": True, "result": {
        "rateLimits": {"claude": bad, "codex": bad, "antigravity": bad},
    }})
    parsed = orca.accounts()
    for provider in ("claude", "codex", "antigravity"):
        assert parsed[provider]["session"] is None
        assert parsed[provider]["weekly"] is None
        assert limits.used_percent(parsed, provider) is None


def test_accounts_keeps_the_last_figures_after_a_passing_error(working, fake_orca):
    fake_orca.respond("account list", {"id": "x", "ok": True, "result": {"rateLimits": {
        "claude": {"status": "error", "error": "timed out", "session": {"usedPercent": 91}}}}})
    assert orca.accounts()["claude"]["session"] == {"used_percent": 91, "resets_at": None}


# --- Detection and blocking -----------------------------------------------------------------------


def test_usage_limit_detected_and_blocks_with_orcas_reset(working, home, fake_orca, capsys):
    resets = ahead(hours=2).replace(microsecond=0)
    accounts(fake_orca, resets=resets)
    limited_lead(home, working)
    shown = show(capsys)
    assert (shown["state"], shown["reason"]) == ("blocked", "usage_limit")
    limit = shown["record"]["limit"]
    assert (limit["provider"], limit["window"], limit["account"]) == ("claude", "session", "acc-1")
    assert limit["resets_at"] == resets.strftime("%Y-%m-%dT%H:%M:%SZ")
    assert shown["record"]["blocked_from"] == "in_progress"
    card = orca_calls(fake_orca, "worktree set")[-1]
    assert "Claude limit until" in card[card.index("--comment") + 1]
    events = (working.root / ".factory/state" / f"{TASK}.events.jsonl").read_text()
    show(capsys)  # idempotent
    assert (working.root / ".factory/state" / f"{TASK}.events.jsonl").read_text() == events


def test_usage_limit_detected_falls_back_to_the_text(working, home, capsys):
    limited_lead(home, working)  # this Orca has no `account list`
    limit = show(capsys)["record"]["limit"]
    local = clock.parse_time(limit["resets_at"]).astimezone(limits.zone("Europe/Madrid"))
    assert (local.hour, local.minute, limit["account"]) == (21, 40, None)
    assert clock.parse_time(limit["resets_at"]) > datetime.now(UTC)


@pytest.mark.parametrize("text, expected", [
    ("You've hit your 5-hour limit · resets 9:40pm", (12, 11, 21, 40)),
    ("You've hit your 5-hour limit · resets 8am", (12, 12, 8, 0)),
    ("You've hit your weekly limit · resets Dec 23, 9am", (12, 23, 9, 0)),
    ("You've hit your weekly limit · resets Jan 2, 9am", (1, 2, 9, 0)),
    ("Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 143h57m55s.",
     (12, 17, 11, 57)),
    ("You've hit your usage limit · resets soon", None),
])
def test_usage_limit_detected_reset_text(text, expected):
    seen = datetime(2026, 12, 11, 12, 0).astimezone()
    found = limits.reset_from_text(text, seen)
    local = found.astimezone() if found else None
    assert (local and (local.month, local.day, local.hour, local.minute)) == expected


def test_usage_limit_detected_and_resumed_for_antigravity_from_run_record(working, home):
    from types import SimpleNamespace

    from swfactory.adapters.agents import get
    from swfactory.app.agents import events as agent_events
    from swfactory.store import runs
    from swfactory.supervisor import launcher

    store = store_of(working)
    ctx = context(working)
    record = store.read_task(TASK)
    run = runs.create(store.root, {"kind": "task", "id": TASK}, "lead", "antigravity", "do work",
                      str(workspace(working)), "12.1 · lead", attempt=record["attempts"][-1]["id"])
    store.update_task(
        TASK, lambda s: {**s, "attempts": [{**s["attempts"][-1], "run": run["id"], "agent": "antigravity"}]}, "test")
    quota_msg = "Individual quota reached. Resets in 143h57m55s."
    agent_events.record_event(get("antigravity"), store.root, run["id"], "Stop", {
        "conversationId": "agy-conv-1",
        "terminationReason": "ERROR",
        "error": quota_msg,
    })
    closed = launcher.Supervisor(store.root, runs.read(store.root, run["id"]), 0)  # its terminal is closed at once
    closed.child = SimpleNamespace(returncode=0)
    closed.finish("terminal_closed")
    updated = limits.refresh(TASK, ctx, home)
    assert updated is not None and updated["state"] == "blocked" and updated["blocked_reason"] == "usage_limit"
    assert updated["limit"]["provider"] == "antigravity"
    assert updated["limit"]["window"] == "weekly"

    # Once the reset time passed, resume continues the antigravity session
    store.update_task(
        TASK, lambda s: {**s, "limit": {**s["limit"], "resets_at": "2020-01-01T00:00:00Z"}}, "past")
    result, warnings = task_resume.resume(TASK, ctx)
    assert result["state"] == "in_progress" and len(result["sent"]) == 1
    assert warnings == [] or all("was not opened" in w for w in warnings)


def test_usage_limit_detected_in_an_orca_account_home_and_config_dir(working, home, fake_orca, tmp_path, monkeypatch,
                                                                     capsys):
    managed = tmp_path / "profile" / "home"
    accounts(fake_orca, resets=ahead(hours=1), homes={"acc-1": managed})
    limited_lead(home, working, base=managed)
    assert show(capsys)["reason"] == "usage_limit"

    assert cli(capsys, "task", "unblock", TASK)[0] == 0
    assert show(capsys)["state"] == "in_progress"  # the same error is not applied twice
    configured = tmp_path / "configured"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(configured))
    limited_lead(home, working, base=configured, name="other.jsonl")
    assert show(capsys)["reason"] == "usage_limit"


def test_usage_limit_detected_in_a_codex_rollout(working, home, capsys):
    codex_rollout(home, workspace(working),
                  {"type": "agent_message", "message": "You've hit your weekly limit · resets Dec 30, 9am"},
                  {"type": "token_count"}, {"type": "task_complete"})
    limit = show(capsys)["record"]["limit"]
    assert (limit["provider"], limit["window"]) == ("codex", "weekly")


def test_usage_limit_detected_in_codex_home_env(working, home, tmp_path, monkeypatch, capsys):
    custom = tmp_path / "custom-codex"
    monkeypatch.setenv("CODEX_HOME", str(custom))
    folder = custom / "sessions" / "2026" / "12" / "30"
    folder.mkdir(parents=True, exist_ok=True)
    write(folder / "rollout-custom.jsonl", [
        {"type": "session_meta", "payload": {"id": "custom-1", "cwd": str(workspace(working)), "source": "cli"}},
        {"timestamp": iso(datetime.now(UTC)), "type": "event_msg",
         "payload": {"type": "agent_message", "message": "You've hit your weekly limit · resets Dec 30, 9am"}},
    ])
    limit = show(capsys)["record"]["limit"]
    assert (limit["provider"], limit["window"]) == ("codex", "weekly")


def test_usage_limit_detected_only_for_this_workspace_and_attempt(working, home, tmp_path, capsys):
    codex_rollout(home, tmp_path, {"type": "error", "message": "You've hit your 5-hour limit · resets 9pm"})
    lead_transcript(home, working, limit_error(ago(days=1)))  # before this attempt started
    codex_rollout(home, workspace(working), {"type": "agent_message", "message": "the text says: You've hit your "
                                             "5-hour limit · resets 9pm"}, name="rollout-2.jsonl")
    assert show(capsys)["state"] == "in_progress"


def test_usage_limit_detected_then_unblocked_by_new_activity(working, home, capsys):
    at = datetime.now(UTC)
    error = limit_error(at)
    lead_transcript(home, working, error)
    assert show(capsys)["state"] == "blocked"
    # an automatic notification is not the person
    lead_transcript(home, working, error, user("<task-notification>done</task-notification>", at))
    assert show(capsys)["state"] == "blocked"
    lead_transcript(home, working, error, user("sigue", at + timedelta(seconds=1)))
    shown = show(capsys)
    assert (shown["state"], shown["record"]["limit"]) == ("in_progress", None)


def test_usage_limit_detected_by_status_and_reads_only_the_tail(working, home, capsys):
    lead_transcript(home, working, assistant("x" * 200_000, ago(minutes=1)), limit_error(datetime.now(UTC)))
    code, out = cli(capsys, "status")
    row = next(r for r in out["data"]["tasks"] if r["id"] == TASK)
    assert code == 0 and (row["state"], row["reason"]) == ("blocked", "usage_limit")
    assert row["card"]["state"].startswith(("Waits for ", "Stopped"))
    assert "task resume" in row["next_step"]


def test_usage_limit_detected_never_fails_the_caller(working, home, capsys):
    path = limited_lead(home, working)
    path.write_bytes(b"\xff\xfe not json\n{\n[1]\n")
    assert show(capsys)["state"] == "in_progress"


# --- Reviews --------------------------------------------------------------------------------------


@pytest.fixture
def in_review(working, fake_orca, capsys):
    commit_work(working)
    prove()
    return working


def launch_reviewer(repo, fake_orca):
    data, _ = reviews.start(TASK, "claude", context(repo))
    return data


def limited_reviewer(home, repo, data):
    folder = claude_dir(home / ".claude", workspace(repo))
    return write(folder / "reviewer.jsonl", [user(data["prompt"], ago(seconds=30)), limit_error(datetime.now(UTC))])


def test_review_limited_wait_says_so_and_blocks(in_review, home, fake_orca, capsys):
    resets = ahead(hours=2).replace(microsecond=0)
    data = launch_reviewer(in_review, fake_orca)
    accounts(fake_orca, resets=resets)
    limited_reviewer(home, in_review, data)
    lead_transcript(home, in_review, assistant("waiting for the review", datetime.now(UTC)))
    code, out = cli(capsys, "task", "wait", TASK, "--review", data["review_id"], "--timeout", "0")
    assert code == 0, out
    assert out["data"]["pending"] is False
    assert out["data"]["limited"] == {"provider": "claude", "resets_at": resets.strftime("%Y-%m-%dT%H:%M:%SZ")}
    assert "do not cancel" in out["data"]["next_step"]
    record = store_of(in_review).read_task(TASK)
    assert (record["state"], record["blocked_from"]) == ("blocked", "in_review")


def test_review_limited_provider_refuses_a_new_reviewer(in_review, home, fake_orca, capsys):
    accounts(fake_orca, resets=ahead(hours=2))
    launched = len(orca_calls(fake_orca, "terminal create"))
    code, out = cli(capsys, "task", "review", TASK, "--agent", "claude")
    assert (code, out["error"]["code"]) == (3, "agent_limited"), out
    assert re.search(r"until .*\d\d:\d\d", out["error"]["message"])
    assert store_of(in_review).read_task(TASK)["review_runs"] == []
    assert len(orca_calls(fake_orca, "terminal create")) == launched
    code, out = cli(capsys, "task", "review", TASK, "--agent", "codex")
    assert code == 0 and out["data"]["launched"], out


def test_review_limited_does_not_discard_a_report_delivered_meanwhile(in_review, home, fake_orca, tmp_path):
    data = launch_reviewer(in_review, fake_orca)
    lead_transcript(home, in_review, limit_error(datetime.now(UTC)))
    limits.refresh(TASK, context(in_review))
    assert store_of(in_review).read_task(TASK)["state"] == "blocked"
    report = tmp_path / "report.json"
    report.write_text(json.dumps(report_data(data["run"])))
    saved, _ = reviews.complete(TASK, data["review_id"], report, context(in_review))
    assert saved["review"]["historical"] is False and saved["state"] == "blocked"


# --- Resume in the same session -------------------------------------------------------------------


@pytest.fixture
def launchers():
    """`launchers(repo, run_id)`: a launcher that is alive for that run, answering `ok` to what it is told."""
    made = []

    def make(repo, run_id, **options):
        made.append(FakeLauncher(store_of(repo).root, run_id, **options).__enter__())
        return made[-1]

    yield make
    for launcher in made:
        launcher.__exit__()


@pytest.fixture
def stopped(in_review, home, fake_orca, capsys, launchers):
    """The lead and a launched reviewer both stopped at the limit, which has not reset yet; both
    launchers are alive. The data of the review gets `lead` and `reviewer`: their launchers."""
    data = launch_reviewer(in_review, fake_orca)
    accounts(fake_orca, resets=ahead(hours=2))
    limited_reviewer(home, in_review, data)
    limited_lead(home, in_review)
    assert show(capsys)["reason"] == "usage_limit"
    record = store_of(in_review).read_task(TASK)
    data["lead"] = launchers(in_review, record["attempts"][-1]["run"])
    data["reviewer"] = launchers(in_review, record["review_runs"][-1]["agent_run"])
    return data


def told(launcher):
    return [(r["command"], r["prompt"]) for r in launcher.requests]


def test_task_resume_is_refused_before_the_reset(stopped, in_review, fake_orca, capsys):
    code, out = cli(capsys, "task", "resume", TASK)
    assert (code, out["error"]["code"]) == (3, "agent_limited"), out
    assert told(stopped["lead"]) == [] and told(stopped["reviewer"]) == []
    assert store_of(in_review).read_task(TASK)["state"] == "blocked"


def test_task_resume_unblocks_and_tells_each_limited_agent(stopped, in_review, fake_orca, capsys):
    accounts(fake_orca, used=3, resets=ahead(hours=5))
    created = len(orca_calls(fake_orca, "terminal create"))
    code, out = cli(capsys, "task", "resume", TASK)
    assert code == 0 and out["data"]["state"] == "in_review", out
    [(lead_command, lead_prompt)] = told(stopped["lead"])
    [(reviewer_command, reviewer_prompt)] = told(stopped["reviewer"])
    assert lead_command == reviewer_command == "restart"
    assert "usage limit has reset" in lead_prompt and f"swfactory task show {TASK} --json" in lead_prompt
    assert stopped["review_id"] in reviewer_prompt and "task review-complete" in reviewer_prompt
    assert "usage limit has reset" in reviewer_prompt
    assert len(orca_calls(fake_orca, "terminal create")) == created  # in their own terminals: nothing opened
    assert len(out["data"]["sent"]) == 2
    assert show(capsys)["state"] == "in_review"  # the old error does not block it again
    code, out = cli(capsys, "task", "resume", TASK)
    assert out["error"]["code"] == "invalid_transition"


def test_task_resume_after_the_reset_time_passed(working, home, fake_orca, capsys, launchers):
    accounts(fake_orca, resets=ahead(hours=1))
    limited_lead(home, working)
    show(capsys)
    lead = launchers(working, store_of(working).read_task(TASK)["attempts"][-1]["run"])

    def past(state):
        state["limit"]["resets_at"] = "2026-01-01T00:00:00Z"
        return state

    store_of(working).update_task(TASK, past, "test")
    code, out = cli(capsys, "task", "resume", TASK)
    assert code == 0 and [c for c, _ in told(lead)] == ["restart"], out


def test_task_resume_keeps_the_block_when_the_lead_ended_without_a_session(stopped, in_review, fake_orca, capsys):
    accounts(fake_orca, used=3)
    set_liveness(store_of(in_review).root, stopped["lead"].run_id, "finished")
    created = len(orca_calls(fake_orca, "terminal create"))
    code, out = cli(capsys, "task", "resume", TASK)
    assert code == 0 and out["data"]["state"] == "blocked", out
    assert told(stopped["lead"]) == [] and told(stopped["reviewer"]) == []
    assert any("--relaunch" in w for w in out["warnings"])
    assert len(orca_calls(fake_orca, "terminal create")) == created


def test_task_resume_resumes_an_ended_lead_in_a_new_run(stopped, in_review, fake_orca, capsys):
    accounts(fake_orca, used=3)
    root = store_of(in_review).root
    old = stopped["lead"].run_id
    runs.update(root, old, lambda r: r.update(session_id="sess-lead-1"))
    set_liveness(root, old, "finished")
    code, out = cli(capsys, "task", "resume", TASK)
    assert code == 0 and out["data"]["state"] == "in_review", out
    new = store_of(in_review).read_task(TASK)["attempts"][-1]["run"]
    assert new != old and new in out["data"]["sent"]
    run = runs.read(root, new)
    assert (run["resume_session"], run["role"], run["attempt"], run["provider"], run["cwd"]) == (
        "sess-lead-1", "lead", 1, "claude", str(workspace(in_review)))
    assert "usage limit has reset" in run["prompt"] and run["terminal"]["ref"]
    launch = orca_calls(fake_orca, "terminal create")[-1]
    assert launch[launch.index("--worktree") + 1] == f"path:{workspace(in_review)}"
    assert told(stopped["lead"]) == []
    assert [c for c, _ in told(stopped["reviewer"])] == ["restart"]


def test_task_resume_skips_a_reviewer_that_ended_without_a_session(stopped, in_review, fake_orca, capsys):
    accounts(fake_orca, used=3)
    set_liveness(store_of(in_review).root, stopped["reviewer"].run_id, "finished")
    code, out = cli(capsys, "task", "resume", TASK)
    assert code == 0 and [c for c, _ in told(stopped["lead"])] == ["restart"], out
    assert told(stopped["reviewer"]) == []
    assert any("review-cancel" in w for w in out["warnings"])


def test_task_resume_resumes_an_ended_reviewer_in_a_new_run(stopped, in_review, fake_orca, capsys):
    accounts(fake_orca, used=3)
    root = store_of(in_review).root
    runs.update(root, stopped["reviewer"].run_id, lambda r: r.update(session_id="sess-rev-1"))
    set_liveness(root, stopped["reviewer"].run_id, "finished")
    code, out = cli(capsys, "task", "resume", TASK)
    assert code == 0, out
    new = store_of(in_review).read_task(TASK)["review_runs"][-1]["agent_run"]
    assert new != stopped["reviewer"].run_id
    run = runs.read(root, new)
    assert (run["resume_session"], run["role"], run["review_id"]) == ("sess-rev-1", "reviewer", stopped["review_id"])
    assert stopped["review_id"] in run["prompt"]


def test_task_resume_blocks_again_when_nothing_could_be_sent(stopped, in_review, fake_orca, capsys):
    accounts(fake_orca, used=3)
    stopped["lead"].answer_no = True  # alive on record, but it refuses
    code, out = cli(capsys, "task", "resume", TASK)
    assert (code, out["error"]["code"]) == (1, "control_refused"), out
    record = store_of(in_review).read_task(TASK)
    assert (record["state"], record["blocked_reason"], record["limit"]["provider"]) == (
        "blocked", "usage_limit", "claude")


def test_task_resume_of_a_record_from_before_runs_says_so(stopped, in_review, fake_orca, capsys):
    accounts(fake_orca, used=3)
    store_of(in_review).update_task(TASK, lambda s: s["attempts"][-1].update(run=None, terminal="term_old") or s, "x")
    code, out = cli(capsys, "task", "resume", TASK)
    assert code == 0, out
    assert any("no agent run is recorded" in w for w in out["warnings"])


# --- Resume with the active account ---------------------------------------------------------------


def test_task_resume_same_session_ignores_another_active_account(stopped, in_review, fake_orca, capsys):
    """The stopped session keeps its own account: another account below 100 % is for --relaunch."""
    accounts(fake_orca, active="acc-2", used=5, others=("acc-1",))
    code, out = cli(capsys, "task", "resume", TASK)
    assert (code, out["error"]["code"]) == (3, "agent_limited"), out
    assert not [r for r in stopped["lead"].requests]


def test_task_resume_relaunch_needs_another_account(stopped, in_review, fake_orca, capsys):
    accounts(fake_orca, used=3)  # below 100 %, but the same account
    code, out = cli(capsys, "task", "resume", TASK, "--relaunch")
    assert (code, out["error"]["code"]) == (3, "agent_limited"), out
    accounts(fake_orca, active="acc-2", used=100, resets=ahead(hours=1))
    assert cli(capsys, "task", "resume", TASK, "--relaunch")[1]["error"]["code"] == "agent_limited"
    assert told(stopped["lead"]) == [] and told(stopped["reviewer"]) == []


def test_task_resume_relaunch_replaces_the_lead_in_order(stopped, in_review, fake_orca, capsys):
    accounts(fake_orca, active="acc-2", used=5, others=("acc-1",))
    before = len(fake_orca.calls())
    code, out = cli(capsys, "task", "resume", TASK, "--relaunch")
    assert code == 0, out
    calls = fake_orca.calls()[before:]
    root = store_of(in_review).root
    assert told(stopped["lead"]) == [("stop", None)] and told(stopped["reviewer"]) == [("stop", None)]
    for launcher in (stopped["lead"], stopped["reviewer"]):  # stopped for good, with nothing closed in Orca
        assert runs.liveness(runs.read(root, launcher.run_id)) == "finished"
    assert [c[:2] for c in calls if c[0] == "terminal"] == [["terminal", "create"]]
    record = store_of(in_review).read_task(TASK)
    assert (record["state"], record["limit"]) == ("in_progress", None)
    [run] = record["review_runs"]
    assert (run["status"], run["cancel_reason"]) == ("cancelled", "usage limit: relaunched")
    old, new = record["attempts"]
    assert old["result"] == "replaced" and old["limit"]["account"] == "acc-1"
    assert (new["agent"], new["reviewer"], new["relaunched_after"]) == ("claude", "claude", "usage_limit")
    assert store_of(in_review).read_claim(TASK)["attempt"] == 2
    prompt = runs.read(root, new["run"])["prompt"]
    assert prompt.startswith(f"/factory-build {TASK} --reviewer claude\n")
    assert "Relaunched after a usage limit: the previous lead (attempt 1) stopped at" in prompt
    assert "task show" in prompt and "do not start over" in prompt
    shown = show(capsys)
    assert shown["state"] == "in_progress"  # the old transcripts belong to the previous attempt
    assert shown["previous_limit"]["provider"] == "claude"


def test_task_resume_relaunch_stops_if_an_agent_stays_alive(stopped, in_review, fake_orca, capsys, launchers):
    accounts(fake_orca, active="acc-2", used=5)
    stubborn = launchers(in_review, stopped["reviewer"].run_id, refuse_stop=True)
    launched = len(orca_calls(fake_orca, "terminal create"))
    code, out = cli(capsys, "task", "resume", TASK, "--relaunch")
    assert (code, out["error"]["code"]) == (3, "terminal_still_open"), out
    assert [c for c, _ in told(stubborn)] == ["stop"]
    assert len(orca_calls(fake_orca, "terminal create")) == launched
    record = store_of(in_review).read_task(TASK)
    assert (record["state"], len(record["attempts"]), record["review_runs"][0]["status"]) == ("blocked", 1, "running")


def test_task_resume_relaunch_twice_launches_once(stopped, in_review, fake_orca):
    accounts(fake_orca, active="acc-2", used=5)
    launched = len(orca_calls(fake_orca, "terminal create"))
    results = []

    def go():
        try:
            task_resume.resume(TASK, context(in_review), relaunch=True)
            results.append("ok")
        except FactoryError as exc:
            results.append(exc.code)

    threads = [threading.Thread(target=go) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert sorted(results) == ["invalid_transition", "ok"]
    assert len(orca_calls(fake_orca, "terminal create")) == launched + 1


def test_task_resume_needs_a_usage_limit_block(working, capsys):
    code, out = cli(capsys, "task", "resume", TASK)
    assert (code, out["error"]["code"]) == (3, "invalid_transition"), out


def test_skills_describe_the_usage_limit():
    root = Path(swfactory.__file__).parent / "templates" / "skills"
    lead = (root / "factory-build" / "references" / "lead.md").read_text()
    status = (root / "factory-status" / "references" / "limits.md").read_text()
    assert "usage limit" in lead and "git status" in lead
    assert "usage_limit" in (root / "factory-status" / "SKILL.md").read_text()
    assert "task resume" in status and "--relaunch" in status


def test_usage_limit_detected_account_home_sessions_reach_improve(working, home, fake_orca, tmp_path, capsys):
    managed = tmp_path / "profile" / "home"
    accounts(fake_orca, homes={"acc-1": managed})
    lead_transcript(home, working, assistant("done", datetime.now(UTC)), base=managed)
    found = improve.extract([TASK], store_of(working), home)["tasks"][0]
    assert found["evidence"]["claude"]["sessions"] == 1


def test_a_long_transcripts_head_is_read_once_and_a_growing_one_again(tmp_path, monkeypatch):
    path = tmp_path / "session.jsonl"
    write(path, [user("x" * 100, ago(minutes=5))])
    reads = []
    real = limits._lines
    monkeypatch.setattr(limits, "_lines", lambda *args, **kwargs: reads.append(args) or real(*args, **kwargs))
    limits._heads.clear()
    assert limits._review_of(path, ["R1"]) is None  # short: read again as it grows
    write(path, [user("x" * 100 + " --review R1", ago(minutes=4))])
    assert limits._review_of(path, ["R1"]) == "R1" and len(reads) == 2
    monkeypatch.setattr(limits, "HEAD_BYTES", 50)
    assert limits._review_of(path, ["R1"]) is None  # only the first 50 bytes count
    path.write_text(path.read_text() + "more\n")  # beyond the head: the answer cannot change
    assert limits._review_of(path, ["R1"]) is None and len(reads) == 3


def _finish_lead(repo, session_id: str | None = "sess-lead-1") -> str:
    store = store_of(repo)
    run_id = store.read_task(TASK)["attempts"][-1]["run"]
    runs.update(store.root, run_id, lambda r: r.update(
        status="finished", ended_at=runs.now(), end_reason="exited", session_id=session_id,
    ))
    return run_id


@pytest.mark.parametrize("state", ["interrupted", "in_progress", "in_review"])
def test_task_resume_continues_interrupted_or_finished_lead(working, capsys, state):
    store = store_of(working)
    old_run = _finish_lead(working, "sess-abc")
    if state == "interrupted":
        store.update_task(TASK, lambda s: task_states.transition(s, "interrupt"), "interrupted")
    elif state == "in_review":
        store.update_task(TASK, lambda s: task_states.transition(s, "submit"), "submit")
    attempt_before = store.read_task(TASK)["attempts"][-1]["id"]
    ws_before = store.read_task(TASK)["workspace"]

    code, out = cli(capsys, "task", "resume", TASK)
    assert code == 0, out
    data = out["data"]
    expected = "in_review" if state == "in_review" else "in_progress"
    assert data["state"] == expected
    assert len(data["sent"]) == 1 and data["sent"][0] != old_run

    record = store.read_task(TASK)
    assert record["state"] == expected
    assert len(record["attempts"]) == 1 and record["attempts"][-1]["id"] == attempt_before
    assert record["workspace"] == ws_before
    new_run_id = record["attempts"][-1]["run"]
    assert new_run_id == data["sent"][0]
    new_run = runs.read(store.root, new_run_id)
    assert new_run["resume_session"] == "sess-abc"
    assert "interrupted" in new_run["prompt"].lower()


def test_task_resume_interrupted_refusals_leave_record_unchanged(working, capsys, tmp_path):
    store = store_of(working)
    lead_id = _finish_lead(working, "sess-abc")
    store.update_task(TASK, lambda s: task_states.transition(s, "interrupt"), "interrupted")

    # 1. --relaunch is refused when not at a usage limit.
    before = store.read_task(TASK)
    code, out = cli(capsys, "task", "resume", TASK, "--relaunch")
    assert (code, out["error"]["code"]) == (3, "invalid_transition")
    assert store.read_task(TASK) == before

    # 2. Lead left no session -> session_unknown, suggests task recover.
    runs.update(store.root, lead_id, lambda r: r.update(session_id=None))
    before = store.read_task(TASK)
    code, out = cli(capsys, "task", "resume", TASK)
    assert (code, out["error"]["code"]) == (3, "session_unknown")
    assert f"swfactory task recover {TASK}" in out["error"]["message"]
    assert store.read_task(TASK) == before
    runs.update(store.root, lead_id, lambda r: r.update(session_id="sess-abc"))

    # 3. Lead is alive -> session_alive.
    set_liveness(store.root, lead_id, "alive")
    before = store.read_task(TASK)
    code, out = cli(capsys, "task", "resume", TASK)
    assert (code, out["error"]["code"]) == (3, "session_alive")
    assert store.read_task(TASK) == before
    set_liveness(store.root, lead_id, "finished")

    # 4. Design not approved -> approval_not_valid.
    design_file = working.root / ".factory/changes/CHG-0012/design.md"
    original_design = design_file.read_text()
    design_file.write_text(original_design + "\nchanged\n")
    code, out = cli(capsys, "task", "resume", TASK)
    assert (code, out["error"]["code"]) == (3, "approval_not_valid")
    assert store.read_task(TASK)["blocked_reason"] == task_states.DESIGN_CHANGED  # recorded, as by any command
    assert store.read_task(TASK)["attempts"] == before["attempts"]
    design_file.write_text(original_design)
    task_catalog.started_task(TASK, context(working))  # the design is valid again: any command unblocks the task

    # 5. Workspace is gone -> workspace_missing.
    missing_ws = tmp_path / "gone-workspace"
    store.update_task(TASK, lambda s: {**s, "workspace": {**s["workspace"], "path": str(missing_ws)}}, "test")
    before = store.read_task(TASK)
    code, out = cli(capsys, "task", "resume", TASK)
    assert (code, out["error"]["code"]) == (3, "workspace_missing")
    assert store.read_task(TASK) == before


def test_task_resume_interrupted_rolls_back_when_terminal_fails(working, monkeypatch):
    store = store_of(working)
    _finish_lead(working, "sess-abc")
    store.update_task(TASK, lambda s: task_states.transition(s, "interrupt"), "interrupted")
    before = store.read_task(TASK)

    def boom(*args, **kwargs):
        raise FactoryError("terminal_unavailable", "no terminal", 5)

    monkeypatch.setattr(task_resume.spawn, "start", boom)
    with pytest.raises(FactoryError) as exc:
        task_resume.resume(TASK, context(working))
    assert exc.value.code == "terminal_unavailable"
    assert store.read_task(TASK) == before


def test_task_resume_goes_back_to_the_review_that_was_running(working, monkeypatch):
    monkeypatch.setattr(task_cards, "card", lambda *a: [])  # it reads more of a review than this sample has
    store = store_of(working)
    _finish_lead(working, "sess-abc")

    def reviewing(state):
        state = task_states.transition(task_states.transition(state, "submit"), "interrupt")
        return {**state, "review_runs": [{"id": "R1", "type": "review", "status": "running"}]}

    store.update_task(TASK, reviewing, "test")
    task_resume.resume(TASK, context(working))
    assert store.read_task(TASK)["state"] == "in_review"


def test_task_resume_is_undone_by_any_failure_and_an_earlier_failed_run_is_not_the_lead(working, monkeypatch):
    store = store_of(working)
    old = _finish_lead(working, "sess-abc")
    store.update_task(TASK, lambda s: task_states.transition(s, "interrupt"), "interrupted")
    failed = runs.create(store.root, {"kind": "task", "id": TASK}, "lead", "claude", "p", ".", "t", attempt=1)
    runs.abandon(store.root, failed["id"])
    before = store.read_task(TASK)
    for error in (orca.OrcaError("timed out"), KeyboardInterrupt(), OSError("disk full")):
        def fail(*args, error=error, **kwargs):
            raise error
        monkeypatch.setattr(task_context, "opener", fail)  # before any run is created
        with pytest.raises(type(error)):
            task_resume.resume(TASK, context(working))
        assert store.read_task(TASK) == before and before["attempts"][-1]["run"] == old


def test_task_resume_keeps_a_lead_orca_did_not_confirm(working, monkeypatch):
    store = store_of(working)
    old = _finish_lead(working, "sess-abc")
    store.update_task(TASK, lambda s: task_states.transition(s, "interrupt"), "interrupted")

    def no_answer(*args, **kwargs):
        raise orca.OrcaError("timed out")

    monkeypatch.setattr(orca.OrcaTerminal, "open", no_answer)
    with pytest.raises(FactoryError) as exc:
        task_resume.resume(TASK, context(working))
    assert exc.value.code == "launch_unconfirmed"
    record, count = store.read_task(TASK), len(runs.list_runs(store.root))
    assert record["state"] == "in_progress" and record["attempts"][-1]["run"] != old
    with pytest.raises(FactoryError):  # it may still start: never a second agent on the same session
        task_resume.resume(TASK, context(working))
    assert len(runs.list_runs(store.root)) == count


def test_task_resume_unconfirmed_non_orca_opener_uses_its_label(working, monkeypatch):
    from swfactory.adapters import hosts, terminals
    from swfactory.core.output import EXIT_UNAVAILABLE

    class CustomOpener(terminals.TerminalOpener):
        name = "custom-term"
        label = "CustomTerm"

        def available(self) -> bool:
            return True

        def open(self, title, cwd, argv, key):
            err = FactoryError("terminal_failed", "no reply", EXIT_UNAVAILABLE)
            err.unconfirmed = True
            raise err

    store = store_of(working)
    old = _finish_lead(working, "sess-abc")
    runs.update(store.root, old, lambda r: r.update(terminal={"opener": "custom-term", "ref": "r1"}))
    store.update_task(TASK, lambda s: task_states.transition(s, "interrupt"), "interrupted")
    custom = CustomOpener()
    monkeypatch.setattr(hosts, "opener", lambda name, settings=None: custom if name == "custom-term" else None)
    monkeypatch.setattr(task_context, "opener", lambda ctx, prefer=None: custom)
    with pytest.raises(FactoryError) as exc:
        task_resume.resume(TASK, context(working))
    assert exc.value.code == "launch_unconfirmed"
    assert exc.value.message.startswith("CustomTerm did not confirm the launch (no reply);")


def test_task_resume_interrupted_concurrent_starts_only_one_agent(working):
    store = store_of(working)
    _finish_lead(working, "sess-abc")
    store.update_task(TASK, lambda s: task_states.transition(s, "interrupt"), "interrupted")
    before_runs = len(runs.list_runs(store.root))
    results = []

    def go():
        try:
            task_resume.resume(TASK, context(working))
            results.append("ok")
        except FactoryError as exc:
            results.append(exc.code)

    threads = [threading.Thread(target=go) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert results.count("ok") == 1 and len(results) == 2
    assert len(runs.list_runs(store.root)) == before_runs + 1


def test_limit_text_describe_uses_supplied_labels():
    text = limit_text.describe({"provider": "claude", "resets_at": None}, labels={"claude": "Claude"})
    assert text == "⏸ Claude limit (reset time unknown)"
    unknown = limit_text.describe({"provider": "nope", "resets_at": None}, labels={})
    assert unknown == "⏸ Usage limit (reset time unknown)"


def test_limits_refresh_reuses_run_index(working, home, monkeypatch):  # noqa: F811
    ctx = context(working)
    run_index = runs.by_subject(ctx.store.root)
    list_calls = 0
    real_list = runs.list_runs

    def counted_list(root):
        nonlocal list_calls
        list_calls += 1
        return real_list(root)

    monkeypatch.setattr(runs, "list_runs", counted_list)
    limits.refresh(TASK, ctx, home, run_index=run_index)
    assert list_calls == 0
