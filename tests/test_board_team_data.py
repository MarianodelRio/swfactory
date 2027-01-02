from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import set_home

from swfactory.adapters import github
from swfactory.app.pilot import pilot as app_pilot
from swfactory.app.task_context import Context
from swfactory.board import collect as board_collect
from swfactory.board import jobs as board_jobs
from swfactory.board import team as board_team
from swfactory.board import team_kpis
from swfactory.core.output import FactoryError
from swfactory.store import runs
from swfactory.store.state import TaskStore


@pytest.fixture(autouse=True)
def _reset_team_kpis() -> Any:
    team_kpis.clear()
    yield
    team_kpis.clear()


def _ctx(tmp_path: Path) -> Context:
    checkout = tmp_path / "repo"
    checkout.mkdir(exist_ok=True)
    state_dir = checkout / ".factory" / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    return Context(checkout, TaskStore(state_dir))


def _make_run(
    run_id: str,
    *,
    role: str = "lead",
    provider: str = "stub-provider",
    model: str | None = None,
    title: str = "Update import preview",
    subject_kind: str = "task",
    subject_id: str = "CHG-0012-01",
    created_at: str = "2027-01-02T18:00:00Z",
    opened_at: str | None = None,
    ended_at: str | None = None,
    status: str = "running",
    end_reason: str | None = None,
    agent_state: str | None = "working",
    last_event_at: str | None = "2027-01-02T18:55:00Z",
    last_message: str | None = None,
    question: str | None = None,
    session_id: str | None = None,
    resume_session: str | None = None,
    terminal: dict[str, Any] | None = None,
    wrapper: dict[str, Any] | None = None,
    replies: list[dict[str, Any]] | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "id": run_id,
        "subject": {"kind": subject_kind, "id": subject_id},
        "role": role,
        "review_id": None,
        "attempt": 1 if subject_kind == "task" else None,
        "provider": provider,
        "model": model,
        "effort": None,
        "prompt": "SECRET_PROMPT_DO_NOT_LEAK",
        "cwd": "/tmp/ws",
        "title": title,
        "created_at": created_at,
        "opened_at": opened_at,
        "status": status,
        "wrapper": (
            wrapper
            if wrapper is not None
            else ({"pid": 999999, "start": None} if status == "running" else None)
        ),
        "child": None,
        "restarts": 0,
        "started_at": created_at,
        "ended_at": ended_at,
        "exit_code": 0 if status == "finished" else None,
        "signal": None,
        "end_reason": end_reason,
        "control": {"port": 43210, "token": "super-secret-control-token"},
        "session_id": f"sess-{run_id}" if session_id is None else session_id,
        "transcript_path": "/tmp/transcript-secret-path.jsonl",
        "agent_state": agent_state,
        "last_event": None,
        "last_event_at": last_event_at,
        "last_message": last_message,
        "question": question,
        "notification": None,
        "error": error,
        "terminal": terminal,
        "resume_session": resume_session,
        "setup": None,
        "subagents": [],
        "replies": replies or [],
    }


def _write_run(state_dir: Path, run: dict[str, Any]) -> None:
    runs_dir = state_dir / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / f"{run['id']}.json").write_text(json.dumps(run), encoding="utf-8")


# --- adapters/github.py: merged_prs_since ---------------------------------------------------------


def test_merged_prs_since_builds_expected_gh_command(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: list[list[str]] = []

    def fake_gh_done(args: list[str], cwd: Path, timeout: float | None) -> subprocess.CompletedProcess[str]:
        seen.append(args)
        payload = [{"number": 42, "mergedAt": "2027-01-01T12:00:00Z"}]
        return subprocess.CompletedProcess(["gh", *args], 0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(github, "_gh_done", fake_gh_done)
    got = github.merged_prs_since("2026-12-26", tmp_path)
    assert got == [{"number": 42, "mergedAt": "2027-01-01T12:00:00Z"}]
    assert seen[0] == [
        "pr", "list", "--state", "merged", "--search", "merged:>=2026-12-26",
        "--limit", "1000", "--json", "number,mergedAt",
    ]


def test_merged_prs_since_rejects_non_list(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def fake_gh_done(args: list[str], cwd: Path, timeout: float | None) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(["gh", *args], 0, stdout='{"not": "a list"}', stderr="")

    monkeypatch.setattr(github, "_gh_done", fake_gh_done)
    with pytest.raises(ValueError):
        github.merged_prs_since("2026-12-26", tmp_path)


# --- board/team_kpis.py ---------------------------------------------------------------------------


def test_team_kpis_boundaries_dedup_and_state_transitions(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    assert team_kpis.prs_merged_7d(ctx.store.root) == {"value": None, "as_of": None, "status": "unavailable"}

    as_of = datetime(2027, 1, 2, 19, 0, 0, tzinfo=UTC)
    exact_start = as_of - timedelta(days=7)
    before_start = exact_start - timedelta(seconds=1)
    after_end = as_of + timedelta(seconds=1)

    calls: list[str] = []

    def fake_fetch(since_date: str, cwd: Path) -> list[dict[str, Any]]:
        calls.append(since_date)
        return [
            {"number": 10, "mergedAt": exact_start.strftime("%Y-%m-%dT%H:%M:%SZ")},  # included
            {"number": 10, "mergedAt": exact_start.strftime("%Y-%m-%dT%H:%M:%SZ")},  # duplicate
            {"number": 11, "mergedAt": before_start.strftime("%Y-%m-%dT%H:%M:%SZ")},  # excluded
            {"number": 12, "mergedAt": "2027-01-02T20:00:00+02:00"},  # 18:00Z, included
            {"number": 13, "mergedAt": as_of.strftime("%Y-%m-%dT%H:%M:%SZ")},  # included
            {"number": 14, "mergedAt": after_end.strftime("%Y-%m-%dT%H:%M:%SZ")},  # excluded
        ]

    now_mono = [100.0]
    warnings = team_kpis.refresh(
        ctx.main_checkout,
        ctx.store.root,
        now_fn=lambda: as_of,
        monotonic_fn=lambda: now_mono[0],
        fetch_fn=fake_fetch,
    )
    assert warnings == []
    assert calls == ["2026-12-26"]
    assert team_kpis.prs_merged_7d(ctx.store.root) == {
        "value": 3,
        "as_of": "2027-01-02T19:00:00Z",
        "status": "current",
    }

    # Within 60s: does not re-fetch
    now_mono[0] = 159.0
    team_kpis.refresh(
        ctx.main_checkout,
        ctx.store.root,
        now_fn=lambda: as_of + timedelta(seconds=59),
        monotonic_fn=lambda: now_mono[0],
        fetch_fn=fake_fetch,
    )
    assert len(calls) == 1

    # After 60s, a failure marks status stale while preserving last value and as_of
    now_mono[0] = 161.0

    def failing_fetch(since_date: str, cwd: Path) -> list[dict[str, Any]]:
        raise FactoryError("gh_failed", "network down")

    warnings = team_kpis.refresh(
        ctx.main_checkout,
        ctx.store.root,
        now_fn=lambda: as_of + timedelta(seconds=61),
        monotonic_fn=lambda: now_mono[0],
        fetch_fn=failing_fetch,
    )
    assert len(warnings) == 1
    assert team_kpis.prs_merged_7d(ctx.store.root) == {
        "value": 3,
        "as_of": "2027-01-02T19:00:00Z",
        "status": "stale",
    }


def test_team_kpis_saturation_and_malformed_cannot_be_current(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    as_of = datetime(2027, 1, 2, 19, 0, 0, tzinfo=UTC)

    saturated = [{"number": i + 1, "mergedAt": "2027-01-02T18:00:00Z"} for i in range(1000)]
    warnings = team_kpis.refresh(
        ctx.main_checkout,
        ctx.store.root,
        now_fn=lambda: as_of,
        monotonic_fn=lambda: 100.0,
        fetch_fn=lambda _d, _c: saturated,
    )
    assert warnings
    assert team_kpis.prs_merged_7d(ctx.store.root) == {"value": None, "as_of": None, "status": "unavailable"}

    malformed = [{"number": "not-an-int", "mergedAt": "2027-01-02T18:00:00Z"}]
    warnings = team_kpis.refresh(
        ctx.main_checkout,
        ctx.store.root,
        now_fn=lambda: as_of,
        monotonic_fn=lambda: 200.0,
        fetch_fn=lambda _d, _c: malformed,
    )
    assert warnings
    assert team_kpis.prs_merged_7d(ctx.store.root) == {"value": None, "as_of": None, "status": "unavailable"}


# --- board/team.py: roster, ordering, counts, detail, masking -------------------------------------


def _patch_liveness(monkeypatch: pytest.MonkeyPatch, alive_ids: set[str]) -> None:
    def fake_liveness(run: runs.Run, at: datetime | None = None) -> str:
        if run["id"] in alive_ids:
            return "alive"
        if run["status"] == "finished":
            return "finished"
        return "unknown"

    monkeypatch.setattr(runs, "liveness", fake_liveness)


def test_roster_inclusion_suppression_ordering_and_live_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _ctx(tmp_path)
    alive_ids = {"R-ask-late", "R-ask-early", "R-rev-1", "R-wait-rev", "R-manual", "R-working"}
    _patch_liveness(monkeypatch, alive_ids)

    # Predecessor finished + successor exists -> suppressed
    _write_run(
        ctx.store.root,
        _make_run(
            "R-old-pred",
            subject_id="CHG-1",
            created_at="2027-01-02T17:00:00Z",
            status="finished",
            end_reason="exited",
            agent_state="idle",
            session_id="sess-chain",
        ),
    )
    _write_run(
        ctx.store.root,
        _make_run(
            "R-working",
            subject_id="CHG-1",
            title="Beta task",
            created_at="2027-01-02T18:00:00Z",
            status="running",
            agent_state="working",
            session_id="sess-chain",
            resume_session="sess-chain",
            terminal={"opener": "orca", "ref": "term-1"},
        ),
    )
    # Two attention runs with valid timestamps + one with missing timestamp + one launch_failed
    _write_run(
        ctx.store.root,
        _make_run(
            "R-ask-late",
            subject_id="CHG-2",
            created_at="2027-01-02T18:00:00Z",
            status="running",
            agent_state="asking",
            last_event_at="2027-01-02T18:55:00Z",
            question="Include invalid rows?",
            terminal={"opener": "orca", "ref": "term-2"},
        ),
    )
    _write_run(
        ctx.store.root,
        _make_run(
            "R-ask-early",
            subject_id="CHG-3",
            created_at="2027-01-02T18:00:00Z",
            status="running",
            agent_state="waiting",
            last_event_at="2027-01-02T18:40:00Z",
        ),
    )
    _write_run(
        ctx.store.root,
        _make_run(
            "R-fail-unknown-time",
            subject_id="CHG-4",
            created_at="2027-01-02T18:00:00Z",
            status="finished",
            end_reason="launch_failed",
            ended_at=None,
            last_event_at=None,
        ),
    )
    # Pending launch in grace period (liveness unknown) -> in roster, NOT in agents_running_now
    _write_run(
        ctx.store.root,
        _make_run(
            "R-pending",
            subject_id="CHG-5",
            title="Alpha pending",
            created_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            status="created",
            wrapper=None,
            agent_state=None,
        ),
    )
    # Unstarted manual run -> attention=unstarted, terminal=manual, NOT in agents_running_now
    _write_run(
        ctx.store.root,
        _make_run(
            "R-manual",
            subject_id="CHG-6",
            created_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            opened_at="2027-01-02T18:50:00Z",
            status="created",
            wrapper=None,
            agent_state=None,
            terminal={"opener": "manual", "ref": None},
        ),
    )
    # Active reviewer appears separately
    _write_run(
        ctx.store.root,
        _make_run(
            "R-rev-1",
            role="reviewer",
            subject_id="CHG-1",
            title="Review CHG-1",
            created_at="2027-01-02T18:10:00Z",
            status="running",
            agent_state="working",
        ),
    )
    # Lead waiting for review -> state=waiting_review, attention=None, counted in agents_running_now
    _write_run(
        ctx.store.root,
        _make_run(
            "R-wait-rev",
            subject_id="CHG-7",
            title="Gamma waiting review",
            created_at="2027-01-02T18:15:00Z",
            status="running",
            agent_state="idle",
        ),
    )
    # Finished Director turn -> included as idle with finished liveness, NOT in agents_running_now
    _write_run(
        ctx.store.root,
        _make_run(
            "R-dir-1",
            role="director",
            subject_kind="director",
            subject_id="repo",
            title="Director",
            created_at="2027-01-02T18:20:00Z",
            ended_at="2027-01-02T18:21:00Z",
            status="finished",
            end_reason="exited",
            agent_state="idle",
            terminal={"opener": "orca", "ref": "ignored"},
        ),
    )
    # Finished run without attention or eligible quiet session -> excluded from roster
    _write_run(
        ctx.store.root,
        _make_run(
            "R-done-quiet",
            subject_id="CHG-8",
            created_at="2027-01-02T16:00:00Z",
            status="finished",
            end_reason="stopped",
            agent_state="ended",
        ),
    )
    # Finished latest lead WITH eligible quiet session via capability -> included
    _write_run(
        ctx.store.root,
        _make_run(
            "R-quiet-eligible",
            subject_id="CHG-9",
            title="Zeta quiet",
            created_at="2027-01-02T16:30:00Z",
            status="finished",
            end_reason="exited",
            agent_state="idle",
        ),
    )

    def stub_cap(_ctx: Context, run: runs.Run, _idx: Any, _rec: Any) -> tuple[str | None, str | None]:
        if run["id"] == "R-quiet-eligible":
            return ("reply", "v1:quiet")
        if run["id"] == "R-ask-late":
            return ("reply", "v1:ask")
        return (None, None)

    run_index = runs.by_subject(ctx.store.root)
    payload = board_team.board_payload(
        ctx,
        run_index,
        waiting_review_tasks={"CHG-7"},
        capability=stub_cap,
    )
    ids = [r["id"] for r in payload["runs"]]
    assert "R-old-pred" not in ids
    assert "R-done-quiet" not in ids
    assert "R-quiet-eligible" in ids

    # Attention rows first: R-ask-early (18:40), R-manual (18:50), R-ask-late (18:55), R-fail-unknown-time (None)
    assert ids[:4] == ["R-ask-early", "R-manual", "R-ask-late", "R-fail-unknown-time"]
    # Other rows sorted by (role, case-folded title, id)
    assert ids[4:] == ["R-dir-1", "R-pending", "R-working", "R-wait-rev", "R-quiet-eligible", "R-rev-1"]

    by_id = {r["id"]: r for r in payload["runs"]}
    assert by_id["R-dir-1"]["state"] == "idle"
    assert by_id["R-dir-1"]["liveness"] == "finished"
    assert by_id["R-dir-1"]["terminal"] == "none"
    assert by_id["R-manual"]["terminal"] == "manual"
    assert by_id["R-manual"]["attention"] == {"code": "unstarted", "since": "2027-01-02T18:50:00Z"}
    assert by_id["R-working"]["terminal"] == "focus"
    assert by_id["R-wait-rev"]["state"] == "waiting_review"
    assert by_id["R-wait-rev"]["attention"] is None
    assert by_id["R-ask-late"]["message_mode"] == "reply"

    # Live count: R-ask-late, R-ask-early, R-working, R-rev-1, R-wait-rev (excludes R-manual, R-pending, R-dir-1)
    assert payload["kpis"]["agents_running_now"] == 5


def test_run_detail_schema_masking_and_notes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _ctx(tmp_path)
    _patch_liveness(monkeypatch, {"R-101"})
    secret = "ghp_1234567890abcdef1234567890abcdef123456"

    replies = [
        {"at": "bad-timestamp", "kind": "answer", "by": "board", "chars": 5, "excerpt": "skip", "outcome": "resumed"},
        *[
            {
                "at": f"2027-01-02T18:{i:02d}:00Z",
                "kind": "answer",
                "by": "board",
                "chars": 10,
                "excerpt": f"Reply {i} {secret} " + ("x" * 140),
                "outcome": "resumed",
            }
            for i in range(25)
        ],
    ]
    run = _make_run(
        "R-101",
        title=f"Title with {secret}",
        status="running",
        agent_state="asking",
        question=f"Question with {secret} " + ("q" * 320),
        last_message=f"Latest with {secret} " + ("m" * 320),
        replies=replies,
        terminal={"opener": "orca", "ref": "term-101"},
    )
    _write_run(ctx.store.root, run)

    (ctx.store.root / "CHG-0012-01.json").write_text(
        json.dumps({
            "schema_version": 1,
            "task": "CHG-0012-01",
            "state": "in_progress",
            "notes": [
                {"at": "2027-01-02T18:35:00Z", "text": "Pause now", "pause": True, "read": False},
                {"at": "invalid", "text": "Bad stamp", "pause": False, "read": False},
                {"at": "2027-01-02T18:40:00Z", "text": f"Note with {secret}", "pause": False, "read": True},
                {"at": "2027-01-02T18:45:00Z", "text": "Queued note", "pause": False, "read": False},
            ],
        }),
        encoding="utf-8",
    )

    detail = board_team.run_detail(
        ctx,
        "R-101",
        capability=lambda _c, _r, _i, _t: ("reply", "v1:03d2aca2"),
    )
    assert set(detail.keys()) == {"run", "expect", "question", "latest_excerpt", "reply_excerpts", "task_notes"}
    assert set(detail["run"].keys()) == {
        "id", "role", "provider", "model", "title", "subject",
        "liveness", "state", "attention", "terminal", "message_mode",
    }
    assert detail["expect"] == "v1:03d2aca2"
    assert secret not in detail["run"]["title"]
    assert detail["question"] is not None and len(detail["question"]) <= 300 and secret not in detail["question"]
    assert (
        detail["latest_excerpt"] is not None
        and len(detail["latest_excerpt"]) <= 300
        and secret not in detail["latest_excerpt"]
    )
    assert len(detail["reply_excerpts"]) == 20
    assert all(len(item["text"]) <= 120 and secret not in item["text"] for item in detail["reply_excerpts"])
    assert detail["reply_excerpts"][0]["at"] == "2027-01-02T18:05:00Z"

    assert len(detail["task_notes"]) == 2
    assert detail["task_notes"][0]["receipt"] == "handed_over"
    assert secret not in detail["task_notes"][0]["text"]
    assert detail["task_notes"][1] == {
        "at": "2027-01-02T18:45:00Z",
        "text": "Queued note",
        "receipt": "queued_for_checkpoint",
    }


def test_run_detail_errors_and_non_asking_question(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    with pytest.raises(FactoryError) as exc_nf:
        board_team.run_detail(ctx, "R-missing")
    assert exc_nf.value.code == "run_not_found"

    with pytest.raises(FactoryError) as exc_bad:
        board_team.run_detail(ctx, "../bad")
    assert exc_bad.value.code == "invalid_run_id"

    _write_run(
        ctx.store.root,
        _make_run(
            "R-idle",
            role="designer",
            subject_kind="idea",
            subject_id="IDEA-1",
            status="finished",
            end_reason="exited",
            agent_state="idle",
            question="Should not be exposed",
        ),
    )
    detail = board_team.run_detail(ctx, "R-idle")
    assert detail["question"] is None
    assert detail["expect"] is None
    assert detail["task_notes"] == []


def test_collect_includes_team_without_network(
    project: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    set_home(monkeypatch, home)
    ctx = Context(project.root, TaskStore(project.root / ".factory" / "state"))

    def forbid_gh(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("collect must not call gh")

    monkeypatch.setattr(github, "merged_prs_since", forbid_gh)
    snap = board_collect.collect(ctx, home, fetch_usage=False, fetch_remote=False)
    assert "team" in snap
    assert set(snap["team"].keys()) == {"runs", "kpis"}
    assert snap["team"]["kpis"]["prs_merged_7d"]["status"] == "unavailable"
    assert isinstance(snap["team"]["kpis"]["agents_running_now"], int)


def test_jobs_run_due_refreshes_team_kpis_and_triggers_on_change(
    project: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = project.root / ".factory" / "state"
    changes: list[int] = []
    jobs = board_jobs.Jobs(project.root, state_dir, on_change=lambda: changes.append(1))
    monkeypatch.setattr(
        github,
        "merged_prs_since",
        lambda _d, _c: [{"number": 1, "mergedAt": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}],
    )
    # Prevent unrelated sync.fetch from needing git remotes
    monkeypatch.setattr("swfactory.app.sync.fetch", lambda *_a, **_kw: [])
    jobs.run_due()
    assert len(changes) == 1
    assert team_kpis.prs_merged_7d(state_dir)["status"] == "current"
    assert team_kpis.prs_merged_7d(state_dir)["value"] == 1


def test_jobs_run_due_team_kpis_failure_does_not_log_to_pilot_activity(
    project: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = project.root / ".factory" / "state"
    jobs = board_jobs.Jobs(project.root, state_dir)

    def fail_gh(_d: str, _c: Path) -> list[dict[str, Any]]:
        raise FactoryError("gh_failed", "none of the git remotes point to GitHub")

    monkeypatch.setattr(github, "merged_prs_since", fail_gh)
    monkeypatch.setattr("swfactory.app.sync.fetch", lambda *_a, **_kw: [])
    jobs.run_due()
    assert team_kpis.prs_merged_7d(state_dir)["status"] == "unavailable"
    assert app_pilot.activity_log(state_dir) == []
