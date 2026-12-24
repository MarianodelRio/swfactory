import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from conftest import TASK, build_once, cli, set_home, worktree_paths
from launcher_support import set_liveness, wait_for, without_hooks
from test_claim_launch import orca_calls
from test_finish import ready_to_finish as ready_to_finish  # noqa: F401
from test_limits import accounts, ahead, limited_lead
from test_publish import done as finished  # noqa: F401

from swfactory import (
    board,
    critiques,
    design_model,
    orca,
    planning,
    reviews,
    runs,
    spawn,
    task_context,
    task_states,
    tasks,
)
from swfactory.output import EXIT_UNAVAILABLE, FactoryError
from swfactory.state import TaskStore, iso

Q = "'"  # commands are compared without quotes: Windows prints `& 'prog' 'arg'` for PowerShell


@pytest.fixture
def home(tmp_path, monkeypatch):
    path = tmp_path / "home"
    path.mkdir()
    set_home(monkeypatch, path)  # the background server reads the agents' folders from here
    return path


@pytest.fixture
def working(project, capsys, tmp_path, snapshots, monkeypatch):  # noqa: F811
    def build():
        config = project.root / ".factory" / "config.toml"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text("[board]\nidle_minutes = 1\n")  # a board a failing test leaves behind goes away soon
        cli(capsys, "task", "claim", TASK)
        cli(capsys, "task", "launch", TASK, "--agent", "claude", "--reviewer", "claude")
        cli(capsys, "task", "checkpoint", TASK, "--done", "tests for AC-01", "--next", "implement")

    build_once(snapshots, "working-board", tmp_path, monkeypatch, project.root, build)
    set_liveness(project.root / ".factory" / "state", lead_run(project), "alive")  # its launcher runs
    return project


def lead_run(repo):
    return TaskStore(repo.root / ".factory" / "state").read_task(TASK)["attempts"][-1]["run"]


def collect(repo, home):
    ctx = tasks.Context(repo.root, TaskStore(repo.root / ".factory" / "state"))
    return board.collect(ctx, home)


def task_in(data, task=TASK):
    return next(t for t in data["tasks"] if t["id"] == task)


def state_files(repo):
    folder = repo.root / ".factory" / "state"
    return {p.name: p.read_bytes() for p in folder.glob("*") if p.is_file()}


def test_board_shows_columns_and_agents(working, home):
    data = collect(working, home)
    task = task_in(data)
    assert (task["state"], task["column"], task["liveness"]) == ("in_progress", "in_progress", "alive")
    assert (task["attention"], task["todo"]) == (None, False)
    assert task_in(data, "CHG-0012-02")["column"] == "planning"  # not sent to To do yet
    assert task["last_checkpoint"]["next"] == "implement"
    assert [c["id"] for c in task["criteria"]] == ["AC-01", "AC-02"]
    [lead] = task["runs"]
    assert (lead["kind"], lead["role"], lead["state"], lead["provider"]) == ("agent", "lead", "starting", "claude")
    assert task["needs_you"] is False
    assert task["lead_run"] and task["started_at"]
    [change] = data["changes"]
    assert (change["id"], change["phase"], change["group"]) == ("CHG-0012", "in_development", None)
    assert change["tasks"] == [TASK, "CHG-0012-02"] and change["proposed"] == []
    assert change["criteria_count"] == 3 and change["path"].endswith("/design.md")
    assert data["counts"] == {"planning": 0, "development": 0}
    assert (data["ideas"], data["groups"]) == ([], [])
    providers = data["providers"]  # nothing configured: the page offers the installed ones
    assert (providers["agent"], providers["reviewer"]) == (None, None)
    assert providers["installed"] and set(providers["installed"]) <= {"claude", "codex", "antigravity"}
    assert "activity" not in data
    assert "orca" not in data["sources"] and "hooks" not in data["sources"] and "orca_error" not in data


def test_the_task_opens_with_an_introduction_from_its_brief_or_the_changes_goal(working, home):
    data = collect(working, home)
    first, second = task_in(data), task_in(data, "CHG-0012-02")
    assert (first["intro_source"], first["intro"]) == ("brief", "Add the rule. Read src/bookings/model.py first.")
    assert first["scope"] == ["src/bookings/**", "tests/bookings/**"] and first["needs"] == []
    assert second["needs"] == ["CHG-0012-01"] and second["scope"] == []
    snapshot = next((working.root / ".factory" / "changes").glob("CHG-0012*/tasks.yaml"))  # a design without briefs
    snapshot.write_text(re.sub(r"  brief: .*\n(    .*\n)?", "", snapshot.read_text()))
    task = task_in(collect(working, home))
    assert (task["intro_source"], task["intro"]) == ("goal", "Weekly recurrence.")


def test_board_only_reads(working, home, fake_orca):
    set_liveness(working.root / ".factory" / "state", lead_run(working), "finished")  # its terminal was closed
    before, cards = state_files(working), len(orca_calls(fake_orca, "worktree set"))
    data = collect(working, home)
    task = task_in(data)
    assert (task["state"], task["liveness"], task["column"]) == ("in_progress", "finished", "in_progress")
    assert task["attention"]["kind"] == "lead_closed" and data["counts"]["development"] == 1
    assert state_files(working) == before  # not marked interrupted: /factory-status does that
    assert len(orca_calls(fake_orca, "worktree set")) == cards


def test_a_terminal_list_cut_short_does_not_change_liveness(working, home, fake_orca):
    fake_orca.respond("terminal list", {"id": "x", "ok": True, "result": {"terminals": [], "truncated": True}})
    task = task_in(collect(working, home))
    assert (task["liveness"], task["column"], task["attention"]) == ("alive", "in_progress", None)


def test_a_task_from_before_runs_shows_unknown_liveness(working, home):
    store = TaskStore(working.root / ".factory" / "state")
    store.update_task(TASK, lambda s: s["attempts"][-1].update(run=None, terminal="term_old") or s, "old")
    task = task_in(collect(working, home))
    assert (task["liveness"], task["column"], task["attention"]) == ("unknown", "in_progress", None)


def test_a_task_whose_design_changed_needs_you(working, home):
    design = working.root / ".factory/changes/CHG-0012/design.md"
    design.write_text(design.read_text() + "\nOne more line.\n")
    data = collect(working, home)
    task = task_in(data)
    assert (task["state"], task["design_changed"], task["column"]) == ("in_progress", True, "in_progress")
    assert task["attention"]["kind"] == "design_changed"
    [change] = data["changes"]
    assert (change["phase"], change["reapproval"]) == ("awaiting_approval", True)
    assert data["counts"] == {"planning": 1, "development": 1}


def test_cards_are_ordered(working, home):
    store = TaskStore(working.root / ".factory" / "state")
    # two merged tasks: the one merged last comes first
    for task, when in (("CHG-0012-01", "2026-10-01T10:00:00Z"), ("CHG-0012-02", "2026-10-02T10:00:00Z")):
        store.update_task(task, lambda s, when=when: {**s, "state": "done", "merged_at": when}, "x")
    data = collect(working, home)
    assert [t["id"] for t in data["tasks"] if t["column"] == "done"] == ["CHG-0012-02", "CHG-0012-01"]
    assert task_in(data)["merged_at"] == "2026-10-01T10:00:00Z"
    assert task_in(data)["review_status"] == {}  # merged: its review gates are not computed
    assert data["changes"][0]["phase"] == "done"


def test_to_do_shows_what_can_start_first():
    rows = [{"id": i, "column": "todo", "state": s} for i, s in
            (("CHG-12.10", "ready"), ("CHG-12.2", "pending"), ("CHG-12.9", "ready"))]
    assert [r["id"] for r in sorted(rows, key=board._order)] == ["CHG-12.9", "CHG-12.10", "CHG-12.2"]


def test_a_task_sent_to_to_do_leaves_planning(working, home, capsys):
    assert cli(capsys, "task", "todo", "CHG-0012-02")[0] == 0
    data = collect(working, home)
    assert (task_in(data, "CHG-0012-02")["column"], task_in(data, "CHG-0012-02")["todo"]) == ("todo", True)


def test_a_change_being_designed_and_one_awaiting_approval(working, home):
    folder = working.root / ".factory/changes/CHG-0013-room-capacity"
    folder.mkdir()
    data = collect(working, home)
    change = next(c for c in data["changes"] if c["id"] == "CHG-0013")
    assert (change["title"], change["phase"], change["summary"]) == ("Room capacity", "in_design", None)
    (folder / "design.md").write_text("# CHG-0013 — Room capacity\n\n## Goal and scope\n\nLimit how many people "
                                      "fit in a room.\nOnly for new bookings.\n")
    change = next(c for c in collect(working, home)["changes"] if c["id"] == "CHG-0013")
    assert (change["phase"], change["problems_count"] > 0) == ("in_design", True)  # its criteria are not written
    assert change["summary"] == "Limit how many people fit in a room. Only for new bookings."
    valid = (working.root / ".factory/changes/CHG-0012/design.md").read_text().replace("CHG-0012", "CHG-0013")
    (folder / "design.md").write_text(valid)
    data = collect(working, home)
    change = next(c for c in data["changes"] if c["id"] == "CHG-0013")
    assert (change["phase"], change["reapproval"], change["tasks"]) == ("awaiting_approval", False, [])
    assert [p["id"] for p in change["proposed"]] == ["CHG-0013-01", "CHG-0013-02"]  # not approved: only proposed
    assert data["counts"]["planning"] == 1
    assert change["attention"]["kind"] == "design_ready"  # signalled, so the tab title and notifications count it


def test_groups_and_ideas_come_from_the_planning_file(working, home, capsys):
    assert cli(capsys, "design", "group", "CHG-0012", "Phase 1")[0] == 0
    assert cli(capsys, "idea", "add", "Import from a calendar")[0] == 0
    data = collect(working, home)
    assert (data["changes"][0]["group"], data["groups"]) == ("Phase 1", ["Phase 1"])
    [idea] = data["ideas"]
    assert (idea["id"], idea["text"], idea["state"]) == ("I-1", "Import from a calendar", "open")


def test_board_never_asks_orca_for_agents_or_terminals(working, home, fake_orca):
    fake_orca.fail("worktree ps", code="runtime_unavailable")
    fake_orca.fail("terminal list", code="runtime_unavailable")
    data = collect(working, home)
    task = task_in(data)
    assert (task["liveness"], task["broken_link"], task["column"]) == ("alive", False, "in_progress")
    assert not orca_calls(fake_orca, "worktree ps") and not orca_calls(fake_orca, "terminal list")
    assert task["runs"] and task["runs"][0]["run"] == lead_run(working)


def test_board_reads_no_file_of_orca(working, home):
    (home / ".config/orca/agent-hooks").mkdir(parents=True)
    (home / ".config/orca/agent-hooks/last-status.json").write_text("{broken")
    assert task_in(collect(working, home))["runs"][0]["state"] == "starting"


def hook(working, event, **payload):
    runs.record_event(working.root / ".factory" / "state", lead_run(working), event, payload)


def test_a_waiting_agent_marks_the_task_as_needing_you(working, home, capsys):
    hook(working, "UserPromptSubmit")
    task = task_in(collect(working, home))
    assert (task["runs"][0]["state"], task["needs_you"], task["attention"]) == ("working", False, None)
    hook(working, "Notification", notification_type="permission_prompt", message="Claude needs your permission")
    data = collect(working, home)
    task = task_in(data)
    assert (task["runs"][0]["state"], task["needs_you"]) == ("waiting", True)
    assert task["attention"]["kind"] == "needs_you" and data["counts"]["development"] == 1
    assert task["runs"][0]["detail"] == "Claude needs your permission"
    _, shown = cli(capsys, "status")
    assert any(f"{TASK} is waiting for you" in line for line in shown["data"]["attention"])
    hook(working, "PostToolUse")  # the person answered
    assert task_in(collect(working, home))["needs_you"] is False
    _, shown = cli(capsys, "status")
    assert not any("waiting for you" in line for line in shown["data"]["attention"])


def test_a_usage_limit_in_a_run_needs_you_too(working, home):
    hook(working, "StopFailure", error="rate_limit")
    task = task_in(collect(working, home))
    assert (task["runs"][0]["state"], task["needs_you"]) == ("limited", True)


def test_a_missing_workspace_folder_is_a_broken_link(working, home):
    import shutil

    shutil.rmtree(task_context.workspace_path(TaskStore(working.root / ".factory" / "state").read_task(TASK)))
    task = task_in(collect(working, home))
    assert task["broken_link"] is True and task["attention"]["kind"] == "workspace_missing"


# The folders the board looks for under the home folder, one per agent source it reports.
SOURCE_FOLDERS = {"claude": ".claude/projects", "codex": ".codex/sessions"}


def test_agent_sources_are_unavailable_in_an_empty_home(working, home):
    sources = collect(working, home)["sources"]
    assert {name: sources[name] for name in SOURCE_FOLDERS} == dict.fromkeys(SOURCE_FOLDERS, "unavailable")


@pytest.mark.parametrize("source", SOURCE_FOLDERS)
def test_an_agent_source_is_ok_once_its_folder_exists(working, home, source):
    (home / SOURCE_FOLDERS[source]).mkdir(parents=True)
    sources = collect(working, home)["sources"]
    assert sources[source] == "ok"
    assert all(sources[other] == "unavailable" for other in SOURCE_FOLDERS if other != source)  # only its own


def test_page_has_a_phone_layout_with_the_desktop_names_and_routes(working, home):
    page = board.page()
    assert 'matchMedia("(max-width: 600px)")' in page and "body.phone" in page
    # same names on the phone: no renamed tabs, no new routes
    assert "Now" not in page.split("<nav")[1].split("</nav>")[0] and "api/phone" not in page
    # what does not fit a phone is marked to hide
    assert "body.phone .desk" in page and 'class: "pin"' in page


def phone_rule(css, selector):
    """The declarations of the `body.phone` rule that lists `selector` (as written in the page)."""
    for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
        if selector in [part.strip() for part in match.group(1).split(",")]:
            return match.group(2)
    raise AssertionError(f"no rule for {selector}")


def test_phone_layout_rules(working, home):
    page = board.page()
    css = page.split("<style>")[1].split("</style>")[0]
    assert 'matchMedia("(max-width: 600px)")' in page  # the 600 px breakpoint that sets body.phone
    sheet = phone_rule(css, "body.phone .drawer")  # the drawer becomes a bottom sheet
    assert "top: auto" in sheet and "bottom: 0" in sheet and "width: 100%" in sheet
    assert "translateY(100%)" in sheet and "transform: none" in phone_rule(css, "body.phone.drawer-open .drawer")
    for selector in ("body.phone .tab", "body.phone .btn", "body.phone .link"):  # 44 px touch targets
        assert "min-height: 44px" in phone_rule(css, selector), selector
    inputs = phone_rule(css, "body.phone input")  # 16 px keeps iOS from zooming on focus
    assert "font-size: 16px" in inputs and "min-height: 44px" in inputs
    assert "grid-template-columns: minmax(0, 1fr)" in phone_rule(css, "body.phone .columns")  # one column


def test_page_has_an_icon_for_each_agent():
    page = board.page()
    for agent, name in (("claude", "Claude"), ("codex", "Codex"), ("antigravity", "Antigravity")):
        assert f'  {agent}: {{ name: "{name}",' in page
    assert 'color: "#4285F4"' in page and 'viewBox: "0 0 24 24"' in page


def test_page_is_self_contained_and_snapshot_embeds_the_data(working, home, tmp_path, capsys):
    page = board.page()
    assert "const EMBEDDED = null;" in page
    assert "http://" not in page.replace('"http://www.w3.org/2000/svg"', "") and "https://" not in page
    assert all(link.split('href="')[1].startswith("data:") for link in page.split("<link")[1:])
    assert "Activity" not in page
    out = tmp_path / "board.html"
    code, result = cli(capsys, "board", "snapshot", str(out))
    assert code == 0, result
    html = out.read_text()
    assert TASK in html and "const EMBEDDED = null;" not in html
    embedded = board.page({"x": "</script><!--<script>&"}).split("const EMBEDDED = ")[1].split("\n")[0]
    assert not any(c in embedded for c in "<>&")
    assert json.loads(embedded.removesuffix(";")) == {"x": "</script><!--<script>&"}


def board_log(repo):
    log = repo.root / ".factory" / "state" / "board.log"
    return log.read_text() if log.exists() else "(no board.log)"


def get(url):
    with urllib.request.urlopen(url, timeout=5) as reply:
        return reply.status, reply.read()


def test_server_serves_the_page_and_the_data_then_stops_when_idle(working, home, monkeypatch):
    monkeypatch.setattr(board, "IDLE_CHECK_SECONDS", 0.05)
    state = working.root / ".factory" / "state"
    errors = []

    def serve():
        try:
            board.serve(working.root, state, 0, 0.05, home)
        except Exception as exc:  # shown in the assertion below
            errors.append(repr(exc))

    server = threading.Thread(target=serve, daemon=True)
    server.start()
    deadline = time.monotonic() + 10
    while not (state / "board.json").exists() and time.monotonic() < deadline and not errors:
        time.sleep(0.02)
    assert (state / "board.json").exists(), errors
    url = json.loads((state / "board.json").read_text())["url"]
    assert get(url)[0] == 200 and b"<title>swfactory</title>" in get(url)[1]
    status, body = get(url + "api/board")
    assert status == 200 and task_in(json.loads(body))["id"] == TASK
    health = json.loads(get(url + "health")[1])
    assert health == {"factory_board": True, "pid": os.getpid(), "repo": str(working.root)}
    with pytest.raises(urllib.error.HTTPError):
        get(url + "nope")
    wrong_token = urllib.request.Request(url + "stop", data=b"", method="POST", headers={"X-Swfactory-Token": "x"})
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(wrong_token, timeout=5)
    assert refused.value.code == 403
    assert get(url + "health")[0] == 200  # still serving
    other_site = urllib.request.Request(url + "api/board", headers={"Host": "evil.example:80"})
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(other_site, timeout=5)
    assert refused.value.code == 403
    server.join(timeout=20)  # about 3 s without requests
    assert not server.is_alive()
    assert not (state / "board.json").exists()


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_start_status_open_and_stop_a_background_board(working, home, fake_orca, capsys):
    port = free_port()
    code, out = cli(capsys, "board", "start", "--port", str(port))
    assert code == 0, (out, board_log(working))
    started = out["data"]
    try:
        assert (started["started"], started["port"], started["url"]) == (True, port, f"http://127.0.0.1:{port}/")
        assert get(started["url"] + "api/board")[0] == 200
        _, again = cli(capsys, "board", "start")
        assert (again["data"]["started"], again["data"]["pid"]) == (False, started["pid"])
        _, opened = cli(capsys, "board", "open")
        assert opened["data"]["opened_in"] == "orca"
        tab = orca_calls(fake_orca, "tab create")[-1]
        assert tab[tab.index("--url") + 1] == started["url"]
        assert tab[tab.index("--worktree") + 1] == f"path:{working.root}"
        assert cli(capsys, "board", "status")[1]["data"]["running"] is True
    finally:
        code, stopped = cli(capsys, "board", "stop")
    assert code == 0, (stopped, board_log(working))
    assert stopped["data"]["stopped"] is True
    assert cli(capsys, "board", "status")[1]["data"] == {"running": False}
    with pytest.raises(OSError):
        get(started["url"] + "health")


def test_authenticated_stop_survives_client_disconnect(working, home, monkeypatch):
    original_server = board._Server
    disconnect = [True]

    def server_with_disconnecting_client(address, handler):
        send = handler._send

        def interrupted_send(self, status, kind, body):
            if self.path == "/stop" and disconnect[0]:
                disconnect[0] = False
                raise BrokenPipeError("client disconnected before receiving the response")
            return send(self, status, kind, body)

        handler._send = interrupted_send
        server = original_server(address, handler)
        server.handle_error = lambda *_: None  # the simulated disconnect is intentional
        return server

    monkeypatch.setattr(board, "_Server", server_with_disconnecting_client)
    state = working.root / ".factory/state"
    thread = threading.Thread(target=board.serve, args=(working.root, state, 0, 60, home), daemon=True)
    thread.start()
    info = {}
    try:
        deadline = time.monotonic() + 10
        while not info and time.monotonic() < deadline:
            info = board._read_info(state)
            time.sleep(0.02)
        assert info, "board did not start"
        request = urllib.request.Request(info["url"] + "stop", data=b"", method="POST",
                                         headers={board.TOKEN_HEADER: info["token"]})
        with pytest.raises(OSError):
            urllib.request.urlopen(request, timeout=5)
        thread.join(timeout=5)
        assert not thread.is_alive(), "an authenticated request must stop even if sending its reply fails"
    finally:
        if thread.is_alive() and info:
            disconnect[0] = False
            with urllib.request.urlopen(request, timeout=5) as reply:
                reply.read()
            thread.join(timeout=5)


def test_two_starts_at_once_give_one_board(working, home, capsys):
    port, results = free_port(), []

    def start():
        results.append(board.start(working.root, working.root / ".factory" / "state", port))

    threads = [threading.Thread(target=start) for _ in range(2)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        assert len({r["pid"] for r in results}) == 1
        assert sorted(r["started"] for r in results) == [False, True]
    finally:
        cli(capsys, "board", "stop")


def test_open_falls_back_to_the_browser(working, home, fake_orca, monkeypatch, capsys):
    fake_orca.fail("tab create")
    opened_urls = []
    monkeypatch.setattr(board.webbrowser, "open", lambda url: opened_urls.append(url) or True)
    _, out = cli(capsys, "board", "open", "--port", str(free_port()))
    try:
        assert out["data"]["opened_in"] == "browser" and opened_urls == [out["data"]["url"]]
        assert any("Orca tab" in w for w in out["warnings"])
    finally:
        cli(capsys, "board", "stop")


def test_open_without_orca_uses_the_browser_without_a_warning(working, home, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("SWFACTORY_ORCA", json.dumps([str(tmp_path / "no-such-orca")]))
    orca.reset_ready()  # the answer for the fake Orca of the fixtures is cached
    opened_urls = []
    monkeypatch.setattr(board.webbrowser, "open", lambda url: opened_urls.append(url) or True)
    _, out = cli(capsys, "board", "open", "--port", str(free_port()))
    try:
        assert out["data"]["opened_in"] == "browser" and opened_urls == [out["data"]["url"]]
        assert out["warnings"] == []
    finally:
        cli(capsys, "board", "stop")


def test_a_stale_info_file_is_not_a_running_board(working, home, capsys):
    state = working.root / ".factory" / "state"
    (state / "board.json").write_text(json.dumps({"pid": 999999, "port": free_port(), "url": "x"}))
    assert cli(capsys, "board", "status")[1]["data"] == {"running": False}
    assert not (state / "board.json").exists()
    assert cli(capsys, "board", "stop")[1]["data"]["stopped"] is False


def test_stop_never_signals_a_process_that_is_not_this_board(working, home, monkeypatch, capsys):
    state = working.root / ".factory" / "state"
    (state / "board.json").write_text(json.dumps({"pid": os.getpid(), "port": free_port(), "url": "x"}))
    real_kill = os.kill

    def kill(pid, sig):
        if sig != 0:  # 0 only asks whether the process exists
            pytest.fail("signalled a process")
        real_kill(pid, sig)

    monkeypatch.setattr(os, "kill", kill)
    assert cli(capsys, "board", "stop")[1]["data"]["stopped"] is False


def test_finished_tasks_wait_in_review_to_be_merged_and_a_closed_pr_needs_you(working, home):
    store = TaskStore(working.root / ".factory" / "state")
    store.update_task(TASK, lambda s: {**s, "state": "to_merge", "pull_request": {"number": 7, "url": "u"}}, "x")
    task = task_in(collect(working, home))
    assert (task["column"], task["attention"]["kind"]) == ("in_review", "ready_to_merge")
    store.update_task(TASK, lambda s: {**s, "pull_request": {**s["pull_request"], "closed": True}}, "x")
    task = task_in(collect(working, home))
    assert (task["column"], task["attention"]["kind"]) == ("in_review", "pr_closed")


MERGED = {"state": "MERGED", "mergedAt": "2026-10-02T09:00:00Z"}


def waiting_for_merge(working):
    store = TaskStore(working.root / ".factory" / "state")
    store.update_task(TASK, lambda s: {**s, "state": "to_merge", "published_at": "2026-10-01T10:00:00Z",
                                       "pull_request": {"number": 7, "url": "https://example.test/pr/7"}}, "x")
    board._merge_checks.clear()
    return store, tasks.Context(working.root, store)


def test_a_task_ready_to_merge_shows_that_it_waits_for_github(working, home, monkeypatch):
    monkeypatch.setattr(board.tasks, "ci_status", lambda record, ctx: None)
    assert task_in(collect(working, home))["merge_wait"] is None  # not ready to merge: nothing to wait for
    waiting_for_merge(working)
    assert task_in(collect(working, home))["merge_wait"] == {"checked_at": None, "error": None}


def test_only_tasks_ready_to_merge_are_asked_at_the_fast_pace(working, monkeypatch):
    asked = []
    monkeypatch.setattr(board.git, "pr_state", lambda number, cwd: asked.append(number) or {"state": "OPEN"})
    ctx = tasks.Context(working.root, TaskStore(working.root / ".factory" / "state"))
    board._merge_checks.clear()
    board._watch_merges(ctx)  # in progress: GitHub is not asked
    assert asked == []
    store, ctx = waiting_for_merge(working)
    board._watch_merges(ctx)
    board._watch_merges(ctx)  # answered a moment ago: reused
    assert asked == [7]
    key = (str(store.root), TASK)
    board._merge_checks[key] = (time.monotonic() - board.MERGE_WAIT_SECONDS - 1, "t", None)
    board._watch_merges(ctx)
    assert asked == [7, 7]
    store.update_task(TASK, lambda s: {**s, "pull_request": {**s["pull_request"], "closed": True}}, "x")
    board._merge_checks.clear()
    board._watch_merges(ctx)  # a closed pull request is not waiting for a merge
    assert asked == [7, 7]


def test_a_merge_on_github_moves_the_task_to_done(working, home, monkeypatch):
    monkeypatch.setattr(board.git, "pr_state", lambda number, cwd: MERGED)
    store, ctx = waiting_for_merge(working)
    board._watch_merges(ctx)
    record = store.read_task(TASK)
    assert (record["state"], record["merged_at"]) == ("done", "2026-10-02T09:00:00Z")
    assert task_in(collect(working, home))["column"] == "done"


def test_check_now_says_when_the_pull_request_is_not_merged_yet(working, monkeypatch):
    monkeypatch.setattr(board.git, "pr_state", lambda number, cwd: {"state": "OPEN", "mergedAt": None})
    store, ctx = waiting_for_merge(working)
    data, _ = board.act(board.CHECK_MERGE, {"task": TASK}, ctx)
    assert (data["merged"], data["state"], data["pull_request"]) == (False, "OPEN", 7)
    assert store.read_task(TASK)["state"] == "to_merge"  # nothing moves the task by hand


def test_check_now_records_a_merge(working, monkeypatch):
    monkeypatch.setattr(board.git, "pr_state", lambda number, cwd: MERGED)
    store, ctx = waiting_for_merge(working)
    data, _ = board.act(board.CHECK_MERGE, {"task": TASK}, ctx)
    assert data["merged"] is True and store.read_task(TASK)["state"] == "done"


def test_check_now_needs_a_task_ready_to_merge(working):
    ctx = tasks.Context(working.root, TaskStore(working.root / ".factory" / "state"))
    with pytest.raises(FactoryError):
        board.act(board.CHECK_MERGE, {"task": TASK}, ctx)  # still in progress


def test_without_gh_the_card_says_it_cannot_check(working, home, monkeypatch):
    def missing(number, cwd):
        raise FactoryError("gh_unavailable", "gh is not installed", 69)

    monkeypatch.setattr(board.git, "pr_state", missing)
    monkeypatch.setattr(board.tasks, "ci_status", lambda record, ctx: None)
    store, ctx = waiting_for_merge(working)
    board._watch_merges(ctx)  # the automatic check never raises
    task = task_in(collect(working, home))
    assert "gh is not installed" in task["merge_wait"]["error"] and task["state"] == "to_merge"
    board._merge_checks.clear()
    with pytest.raises(FactoryError) as caught:  # Check now answers with the same error
        board.act(board.CHECK_MERGE, {"task": TASK}, ctx)
    assert caught.value.code == "gh_unavailable"
    assert task_in(collect(working, home))["merge_wait"]["error"] == "gh is not installed"


def test_the_page_shows_the_waiting_line_and_check_now():
    page = board.page(token="t")
    assert board.CHECK_MERGE in board.ACTIONS and "api/tasks/check-merge" in page
    assert "Waiting for the merge on GitHub…" in page and "Check now" in page
    assert "Cannot check GitHub for the merge" in page


def test_unpublished_task_shows_not_published_and_publish_button_works(working, home, fake_gh):
    store = TaskStore(working.root / ".factory" / "state")
    store.update_task(TASK, lambda s: {**s, "state": "to_merge"}, "x")
    task = task_in(collect(working, home))
    assert task["unpublished"] is True
    assert task["attention"] == {"kind": "unpublished", "text": "Not published"}
    page = board.page(token="t")
    assert board.PUBLISH_TASK in board.ACTIONS and "api/tasks/publish" in page

    ctx = tasks.Context(working.root, store)
    data, _ = board.act(board.PUBLISH_TASK, {"task": TASK}, ctx)
    assert data["pull_request"]["number"] == 1
    assert store.read_task(TASK)["pull_request"]["number"] == 1
    assert task_in(collect(working, home))["unpublished"] is False


# --- The person's actions from the page -----------------------------------------------------------


@pytest.mark.parametrize("error", [BrokenPipeError, ConnectionResetError, ValueError])
def test_broken_pipe_leaves_no_traceback_in_the_board_log(working, home, monkeypatch, capsys, error):
    original_server = board._Server
    failed = threading.Event()

    def server_with_failing_writes(address, handler):
        setup = handler.setup

        def failing_setup(self):
            setup(self)
            write = self.wfile.write

            def failing_write(data):
                if self.path == "/api/board":
                    failed.set()
                    raise error("simulated")
                return write(data)

            self.wfile.write = failing_write

        handler.setup = failing_setup
        return original_server(address, handler)

    monkeypatch.setattr(board, "_Server", server_with_failing_writes)
    state = working.root / ".factory/state"
    thread = threading.Thread(target=board.serve, args=(working.root, state, 0, 60, home), daemon=True)
    thread.start()
    info = {}
    try:
        deadline = time.monotonic() + 10
        while not info and time.monotonic() < deadline:
            info = board._read_info(state)
            time.sleep(0.02)
        assert info, "board did not start"
        with pytest.raises(http.client.RemoteDisconnected):  # not a timeout: a loaded machine is slow here
            urllib.request.urlopen(info["url"] + "api/board", timeout=60)
        assert failed.is_set()
        assert get(info["url"] + "health")[0] == 200  # the server keeps serving
    finally:
        if info:
            board.stop(working.root, state)
        thread.join(timeout=10)
    logged = capsys.readouterr().err
    # a client that went away is not an error; anything else is still logged as before
    assert ("Traceback" in logged) is (error is ValueError), logged


@pytest.fixture
def live(project, home):  # noqa: F811
    """A board serving `project` in this process: (url, the page's action token, state dir)."""
    config = project.root / ".factory" / "config.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text('[board]\nidle_minutes = 1\n\n[approvals.categories.bookings]\npaths = ["src/**"]\n'
                      'description = "booking rules"\n')
    state = project.root / ".factory" / "state"
    thread = threading.Thread(target=board.serve, args=(project.root, state, 0, 1, home), daemon=True)
    thread.start()
    info, deadline = {}, time.monotonic() + 10
    while not info and time.monotonic() < deadline:
        info = board._read_info(state)
        time.sleep(0.02)
    assert info, board_log(project)
    page = get(info["url"])[1].decode()
    token = json.loads(page.split("const TOKEN = ")[1].split(";")[0])
    try:
        yield info["url"], token, state
    finally:
        board.stop(project.root, state)
        thread.join(timeout=10)


def post(url, body, token, headers=None):
    request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers={
        "Content-Type": "application/json", board.TOKEN_HEADER: token, **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=60) as reply:
            return reply.status, json.loads(reply.read())
    except urllib.error.HTTPError as error:
        payload = error.read()
        return error.code, json.loads(payload) if error.headers.get_content_type() == "application/json" else payload


def board_task(url, task=TASK):
    return task_in(json.loads(get(url + "api/board")[1]), task)


def test_actions_take_only_the_page_token(live):
    url, token, state = live
    stop_token = board._read_info(state)["token"]
    assert token and token != stop_token
    assert token not in (state / "board.json").read_text()  # only the served page carries it
    assert 'const TOKEN = "";' in board.page({"x": 1})  # a snapshot can never act
    for route in board.ACTIONS:
        for wrong in ("", "x", stop_token):
            assert post(url + route.lstrip("/"), {"task": TASK}, wrong) == (403, b"forbidden")
        assert post(url + route.lstrip("/"), {}, token, {"Host": "evil.example:80"})[0] == 403
        assert post(url + route.lstrip("/"), {}, token, {"Origin": "http://evil.example"})[0] == 403
    assert post(url + "stop", {}, token) == (403, b"forbidden")  # the page cannot stop the board
    assert post(url + "nope", {}, token) == (403, b"forbidden")
    assert get(url + "health")[0] == 200


def test_bad_action_requests_are_clear_errors(live):
    url, token, _ = live
    status, answer = post(url + "api/tasks/launch", {}, token)
    assert (status, answer["ok"], answer["error"]["code"]) == (400, False, "usage_error")
    assert "'task' is required" in answer["error"]["message"]
    assert post(url + "api/tasks/launch", {"task": TASK, "agent": "gpt"}, token)[0] == 400
    assert post(url + "api/tasks/launch", ["not", "an object"], token)[0] == 400
    assert post(url + "api/changes/approve", {"change": "CHG-0012-01"}, token)[0] == 400
    assert post(url + "api/changes/approve", {"change": "CHG-0099"}, token)[1]["error"]["code"] == "change_not_found"
    status, answer = post(url + "api/tasks/launch", {"task": "CHG-0099-01", "agent": "claude"}, token)
    assert (status, answer["error"]["code"]) == (404, "task_not_found")
    request = urllib.request.Request(url + "api/tasks/launch", data=b"task=x", method="POST",
                                     headers={board.TOKEN_HEADER: token})  # a form post, not JSON
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(request, timeout=5)
    assert refused.value.code == 400


def test_approve_design_from_the_board(live, project):  # noqa: F811
    url, token, _ = live
    design = project.root / ".factory/changes/CHG-0012/design.md"
    design.write_text(design.read_text() + "\nOne more line.\n")
    changes = json.loads(get(url + "api/board")[1])["changes"]
    assert next(c for c in changes if c["id"] == "CHG-0012")["phase"] == "awaiting_approval"
    status, answer = post(url + "api/changes/approve", {"change": "chg-0012"}, token)
    assert status == 200, answer
    approval = json.loads((design.parent / "approval.json").read_text())
    assert (approval["method"], approval["message"]) == ("board", "approve CHG-0012 (board)")
    changes = json.loads(get(url + "api/board")[1])["changes"]
    assert next(c for c in changes if c["id"] == "CHG-0012")["phase"] == "approved"
    status, answer = post(url + "api/changes/approve", {"change": "CHG-0012"}, token)
    assert (status, answer["error"]["code"]) == (409, "already_approved")


def test_reject_design_from_the_board(live, project, monkeypatch):  # noqa: F811
    url, token, state = live
    design_file = project.root / ".factory/changes/CHG-0012/design.md"
    design_file.write_text(design_file.read_text() + "\nOne more line.\n")
    designers = {"CHG-0012": {"run": "run-1", "agent": "claude"}}
    planning._update(state, lambda data: data.__setitem__("designers", designers))
    stopped = []
    monkeypatch.setattr(board.launcher, "stop", lambda root, run_id: stopped.append(run_id) or True)
    assert post(url + "api/changes/reject", {"change": "CHG-0012"}, token)[0] == 400  # a reason is required
    assert post(url + "api/changes/reject", {"change": "CHG-0012", "reason": "  "}, token)[0] == 400
    assert post(url + "api/changes/reject", {"change": "CHG-0099", "reason": "no"}, token)[0] == 404
    assert not (design_file.parent / "rejection.json").exists() and stopped == []
    status, answer = post(url + "api/changes/reject", {"change": "chg-0012", "reason": "Out of scope"}, token)
    assert status == 200, answer
    assert answer["data"]["designer_stopped"] is True and stopped == ["run-1"]
    rejection = json.loads((design_file.parent / "rejection.json").read_text())
    assert (rejection["method"], rejection["reason"]) == ("board", "Out of scope")
    assert "Reject CHG-0012" in subprocess.run(["git", "log", "-1", "--format=%s"], cwd=project.root,
                                               capture_output=True, text=True).stdout
    data = json.loads(get(url + "api/board")[1])
    assert next(c for c in data["changes"] if c["id"] == "CHG-0012")["phase"] == "rejected"
    assert [(r["id"], r["reason"]) for r in data["rejected"]] == [("CHG-0012", "Out of scope")]
    assert data["rejected"][0]["rejected_at"] and data["rejected"][0]["title"]
    status, answer = post(url + "api/changes/reject", {"change": "CHG-0012", "reason": "again"}, token)
    assert (status, answer["error"]["code"]) == (409, "change_rejected")
    assert stopped == ["run-1"]


def test_rejecting_warns_when_the_designer_cannot_be_stopped(live, project, monkeypatch):  # noqa: F811
    url, token, state = live
    planning._update(state, lambda data: data.__setitem__("designers", {"CHG-0012": {"run": "run-1"}}))
    monkeypatch.setattr(board.launcher, "stop", lambda root, run_id: False)
    status, answer = post(url + "api/changes/reject", {"change": "CHG-0012", "reason": "no"}, token)
    assert status == 200 and answer["data"]["designer_stopped"] is False
    assert "could not be stopped" in " ".join(answer["warnings"])


def test_page_has_the_reject_dialog_and_the_rejected_section():
    page = board.page()
    assert "api/changes/reject" in page and "Reject " in page
    assert "Files stay in" in page and "no code is deleted" in page
    assert "Rejected · " in page and "data.rejected" in page


def test_launch_a_ready_task_from_the_board(live, project, fake_orca):  # noqa: F811
    url, token, state = live
    assert board_task(url)["state"] == "ready"
    status, answer = post(url + "api/tasks/launch", {"task": TASK, "agent": "gemini"}, token)
    assert (status, answer["error"]["code"]) == (400, "usage_error")
    assert TaskStore(state).read_task(TASK) is None and len(worktree_paths(project.root)) == 1
    status, answer = post(url + "api/tasks/launch", {"task": TASK, "agent": "codex"}, token)
    assert status == 200, answer
    assert (answer["data"]["task"], answer["data"]["agent"]) == (TASK, "codex")
    record = TaskStore(state).read_task(TASK)
    assert record["state"] == "in_progress" and record["attempts"][-1]["agent"] == "codex"
    assert len(worktree_paths(project.root)) == 2
    assert (board_task(url)["state"], board_task(url)["agent"]) == ("in_progress", "codex")
    status, answer = post(url + "api/tasks/launch", {"task": TASK, "agent": "claude"}, token)
    assert (status, answer["error"]["code"]) == (409, "task_claimed")
    status, answer = post(url + "api/tasks/launch", {"task": "CHG-0012-02", "agent": "claude"}, token)
    assert (status, answer["error"]["code"]) == (409, "task_not_ready")


@pytest.fixture(autouse=True)
def no_starts_left():
    board._starts.clear()


def slow_claim(monkeypatch, fail=None):
    """`tasks.claim` that waits for `release` (and then fails with `fail`, if given); `started` says it ran."""
    started, release, real = threading.Event(), threading.Event(), board.tasks.claim

    def claim(task_id, ctx):
        started.set()
        assert release.wait(30)
        if fail:
            raise fail
        return real(task_id, ctx)

    monkeypatch.setattr(board.tasks, "claim", claim)
    return started, release


def start_in_background(url, token, agent="claude"):
    answer = []
    thread = threading.Thread(target=lambda: answer.append(post(
        url + "api/tasks/launch", {"task": TASK, "agent": agent}, token)))
    thread.start()
    return thread, answer


def test_the_card_moves_when_start_is_pressed_and_a_second_start_is_refused(live, project, fake_orca, monkeypatch):  # noqa: F811
    url, token, state = live
    assert post(url + "api/tasks/todo", {"task": TASK}, token)[0] == 200
    assert board_task(url)["column"] == "todo"
    started, release = slow_claim(monkeypatch)
    thread, answer = start_in_background(url, token, "codex")
    try:
        assert started.wait(10)
        card = board_task(url)  # the workspace is not made yet: the card is already In progress
        assert (card["column"], card["state"], card["agent"]) == ("in_progress", "ready", "codex")
        assert card["starting"]["since"] and card["start_failed"] is None
        assert board_task(url)["starting"] == card["starting"]  # another tab, or a reload, sees the same
        status, refused = post(url + "api/tasks/launch", {"task": TASK, "agent": "claude"}, token)
        assert (status, refused["error"]["code"]) == (409, "start_running")
        assert len(worktree_paths(project.root)) == 1
    finally:
        release.set()
        thread.join(30)
    assert answer[0][0] == 200, answer
    assert len(worktree_paths(project.root)) == 2  # one agent only
    card = board_task(url)
    assert (card["column"], card["state"], card["agent"]) == ("in_progress", "in_progress", "codex")
    assert card["starting"] is None


def test_a_start_that_fails_returns_the_card_to_its_column_with_the_reason(live, project, fake_orca, monkeypatch):  # noqa: F811
    url, token, state = live
    assert post(url + "api/tasks/todo", {"task": TASK}, token)[0] == 200
    real = board.tasks.claim
    full = FactoryError("workspace_failed", "no space left on /tmp", EXIT_UNAVAILABLE)
    started, release = slow_claim(monkeypatch, full)
    thread, answer = start_in_background(url, token)
    assert started.wait(10)
    assert board_task(url)["column"] == "in_progress"
    release.set()
    thread.join(30)
    assert (answer[0][0], answer[0][1]["error"]["code"]) == (503, "workspace_failed")
    first = board_task(url)
    assert (first["column"], first["starting"]) == ("todo", None)
    assert first["start_failed"]["reason"] == "no space left on /tmp"
    assert first["attention"] == {"kind": "start_failed", "text": "Did not start: no space left on /tmp"}
    assert board_task(url)["start_failed"] == first["start_failed"]  # a second tab sees the same
    assert post(url + "api/tasks/dismiss-start", {"task": TASK}, token)[0] == 200
    assert (board_task(url)["start_failed"], board_task(url)["attention"]) == (None, None)
    monkeypatch.setattr(board.tasks, "claim", lambda task_id, ctx: (_ for _ in ()).throw(
        FactoryError("workspace_failed", "again", EXIT_UNAVAILABLE)))
    assert post(url + "api/tasks/launch", {"task": TASK, "agent": "claude"}, token)[0] == 503
    assert board_task(url)["start_failed"]["reason"] == "again"
    monkeypatch.setattr(board.tasks, "claim", real)
    status, answer = post(url + "api/tasks/launch", {"task": TASK, "agent": "claude"}, token)
    assert status == 200, answer  # pressing Start again
    assert board_task(url)["start_failed"] is None


def test_a_refused_start_is_not_a_failed_one(live, project, fake_orca):  # noqa: F811
    url, token, _ = live
    assert post(url + "api/tasks/launch", {"task": TASK, "agent": "claude"}, token)[0] == 200
    again = post(url + "api/tasks/launch", {"task": TASK, "agent": "claude"}, token)
    assert again[1]["error"]["code"] == "task_claimed"
    assert board_task(url)["start_failed"] is None
    assert post(url + "api/tasks/launch", {"task": "CHG-0099-01", "agent": "claude"}, token)[0] == 404
    assert not board._starts


def test_the_page_says_starting_and_why_a_start_failed():
    page = board.page()
    assert "Starting…" in page and "task.starting" in page and "task.start_failed" in page
    assert "api/tasks/dismiss-start" in page


def fresh(project, home):
    return task_in(collect(project, home))


def test_approve_a_category_from_the_board(live, project, home, capsys):  # noqa: F811
    url, token, state = live
    status, answer = post(url + "api/tasks/approve-category", {"task": TASK, "category": "bookings", "note": "ok"},
                          token)
    assert (status, answer["error"]["code"]) == (409, "task_not_started")  # still ready: nothing to approve yet
    cli(capsys, "task", "claim", TASK)
    status, answer = post(url + "api/tasks/approve-category", {"task": TASK, "category": "bookings"}, token)
    assert (status, answer["error"]["message"]) == (400, "'note' is required")
    status, answer = post(url + "api/tasks/approve-category", {"task": TASK, "category": "nope", "note": "ok"}, token)
    assert (status, answer["error"]["code"]) == (409, "category_unknown")
    assert "bookings" in answer["error"]["message"]
    status, answer = post(url + "api/tasks/approve-category", {"task": TASK, "category": "bookings", "note": "ok"},
                          token)
    assert (status, answer["error"]["code"]) == (409, "category_not_touched")  # no change touches it
    assert fresh(project, home)["sensitive"] == []
    cli(capsys, "task", "launch", TASK, "--agent", "claude")
    workspace = Path(TaskStore(state).read_task(TASK)["workspace"]["path"])
    project.commit("src/rules.py", "A = 1\n", "Add rules", cwd=workspace)
    [found] = fresh(project, home)["sensitive"]
    assert (found["category"], found["files"], found["state"]) == ("bookings", ["src/rules.py"], "needed")
    assert fresh(project, home)["attention"] is None  # the agent works: a quiet tag, no amber card
    status, answer = post(url + "api/tasks/approve-category",
                          {"task": TASK, "category": "bookings", "note": "rules reviewed with ops"}, token)
    assert status == 200, answer
    [entry] = TaskStore(state).read_task(TASK)["category_approvals"]
    assert (entry["category"], entry["note"]) == ("bookings", "rules reviewed with ops")
    assert entry["files"] == ["src/rules.py"]
    row = fresh(project, home)
    shown = [(a["category"], a["note"]) for a in row["category_approvals"]]
    assert shown == [("bookings", "rules reviewed with ops")]
    assert row["sensitive"][0]["state"] == "approved"
    project.commit("src/rules.py", "A = 2\n", "Change them", cwd=workspace)
    row = fresh(project, home)
    assert row["sensitive"][0]["state"] == "outdated"
    assert row["attention"] == {"kind": "approval_expired", "text": "Approval expired: src/rules.py changed"}
    data = json.loads(get(url + "api/board")[1])
    assert data["approval_categories"] == [{"name": "bookings", "description": "booking rules"}]


def test_the_card_asks_for_a_needed_approval_only_while_the_lead_waits_for_it(live, project, home, capsys):  # noqa: F811
    url, token, state = live
    cli(capsys, "task", "claim", TASK)
    cli(capsys, "task", "launch", TASK, "--agent", "claude")
    workspace = Path(TaskStore(state).read_task(TASK)["workspace"]["path"])
    project.commit("src/rules.py", "A = 1\n", "Add rules", cwd=workspace)
    assert fresh(project, home)["attention"] is None
    until = iso(time.time() + 600)
    TaskStore(state).update_task(TASK, lambda s: {**s, "approval_wait": {"until": until}}, "approval_wait")
    attention = fresh(project, home)["attention"]
    assert attention["kind"] == "category_approval" and "src/rules.py" in attention["text"]


def test_the_page_offers_only_the_categories_that_apply():
    page = board.page()
    assert "task.sensitive" in page and "Sensitive approvals" in page and "approveCategoryDialog" in page
    section = page.split("function categoriesSection")[1].split("function formatSeconds")[0]
    assert "data.approval_categories" not in section
    for words in ("Approve: ", "Review & approve", "Approve again", "Why you approve these changes (required)",
                  "Approved (earlier version)", "The approval ends if one of them changes"):
        assert words in page


def test_a_pull_request_is_a_link():
    page = board.page()
    assert "safeUrl(pr.url)" in page and 'href: url, target: "_blank", rel: "noopener noreferrer"' in page


def test_plan_tasks_and_keep_ideas_from_the_board(live, project, fake_orca):  # noqa: F811
    url, token, state = live
    status, answer = post(url + "api/tasks/todo", {"task": TASK}, token)
    assert status == 200, answer
    assert board_task(url)["column"] == "todo"
    assert post(url + "api/tasks/todo", {"task": TASK, "remove": "yes"}, token)[0] == 400
    assert post(url + "api/tasks/launch", {"task": TASK, "agent": "claude"}, token)[0] == 200
    assert planning.read(state)["todo"] == []  # started: no longer on the to-do list
    assert board_task(url)["column"] == "in_progress"
    status, answer = post(url + "api/ideas/add", {"text": "  Import\nfrom a calendar "}, token)
    assert (status, answer["data"]["text"]) == (200, "Import from a calendar")
    assert post(url + "api/ideas/add", {"text": "x" * 301}, token)[0] == 400
    assert post(url + "api/changes/group", {"change": "CHG-0012", "group": "Phase 1"}, token)[0] == 200
    data = json.loads(get(url + "api/board")[1])
    assert [i["text"] for i in data["ideas"]] == ["Import from a calendar"] and data["groups"] == ["Phase 1"]
    assert post(url + "api/ideas/drop", {"idea": "I-1"}, token)[0] == 200
    assert post(url + "api/ideas/drop", {"idea": "I-1"}, token)[1]["error"]["code"] == "idea_not_found"


def test_open_an_agent_terminal_from_the_board(live, project, fake_orca, capsys):  # noqa: F811
    url, token, _ = live
    status, answer = post(url + "api/terminal", {"task": TASK}, token)
    assert (status, answer["error"]["code"]) == (409, "terminal_unknown")  # not started: no terminal
    assert post(url + "api/tasks/launch", {"task": TASK, "agent": "claude"}, token)[0] == 200
    fake_orca.respond("terminal switch", {"id": "fake", "ok": True, "result": {"switched": True}, "_meta": {}})
    status, answer = post(url + "api/terminal", {"task": TASK}, token)
    assert status == 200, answer
    [switch] = orca_calls(fake_orca, "terminal switch")
    assert answer["data"]["terminal"] in switch


def test_focus_a_manual_or_os_terminal_from_the_board(live, project, fake_orca, monkeypatch):  # noqa: F811
    url, token, _ = live
    (project.root / ".factory/config.toml").write_text('[terminal]\nopen = "manual"\n')
    assert post(url + "api/tasks/launch", {"task": TASK, "agent": "claude"}, token)[0] == 200
    status, answer = post(url + "api/terminal", {"task": TASK}, token)
    assert status == 200, answer
    assert answer["data"]["focused"] is False and answer["data"]["opener"] == "manual"
    assert "agent run --run" in answer["data"]["command"].replace(Q, "")
    assert "not opened by swfactory" in answer["data"]["message"]
    root = project.root / ".factory/state"
    run = runs.list_runs(root)[-1]

    class Term:
        name = "fake-term"
        seen: list[str] = []

        def focus(self, ref):
            self.seen.append(ref)
            return True

    term = Term()
    monkeypatch.setattr(spawn, "detect", lambda preferred=None: term)
    runs.update(root, run["id"], lambda r: r.update(terminal={"opener": "fake-term", "ref": "w:1"}))
    status, answer = post(url + "api/terminal", {"task": TASK}, token)
    assert status == 200 and answer["data"]["focused"] is True and term.seen == ["w:1"]


def test_read_a_design_from_the_board(live, project):  # noqa: F811
    url = live[0]
    status, body = get(url + "api/design?change=chg-0012")
    found = json.loads(body)
    assert (status, found["id"]) == (200, "CHG-0012") and found["title"] != "CHG-0012"
    assert found["markdown"].startswith("# CHG-0012")
    with pytest.raises(urllib.error.HTTPError) as missing:
        get(url + "api/design?change=CHG-0099")
    assert missing.value.code == 404


def test_design_error_response_masks_secrets(live, project):  # noqa: F811
    secret = "sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123"
    with pytest.raises(urllib.error.HTTPError) as missing:
        get(live[0] + f"api/design?change={secret}")
    assert missing.value.code == 404
    body = json.loads(missing.value.read())
    assert secret not in body["error"] and "sk-ant-api03" not in body["error"]


def test_the_design_reader_carries_a_summary_built_from_the_design(live, project):  # noqa: F811
    found = json.loads(get(live[0] + "api/design?change=chg-0012")[1])["summary"]
    assert found["goal"] and [t["id"] for t in found["tasks"]] == ["CHG-0012-01", "CHG-0012-02"]
    first, second = found["tasks"]
    assert first["brief"] == "Add the rule." or first["brief"].startswith("Add the rule")
    assert (first["complexity"], first["review"], first["depends_on"]) == ("normal", True, [])
    assert second["depends_on"] == ["CHG-0012-01"] and second["complexity"] == "complex"
    assert [c["id"] for c in found["criteria"]] == ["AC-01", "AC-02", "AC-03"]
    assert all(c["text"] for c in found["criteria"])


def test_a_design_summary_without_some_sections_and_with_secrets():
    text = ("# CHG-0001 — x\n\n## Goal and scope\n\nUse the key sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123.\n"
            "Second line.\nThird.\nFourth.\n\n## Acceptance criteria\n\n- AC-01: works\n")
    summary = board.design_summary(text)
    assert summary["tasks"] == [] and summary["criteria"] == [{"id": "AC-01", "text": "works"}]
    assert "sk-ant-api03" not in summary["goal"] and len(summary["goal"].splitlines()) == 3
    broken = text + "\n## Tasks\n\n```yaml\n- id: [unclosed\n```\n"
    assert board.design_summary(broken)["criteria"] and board.design_summary(broken)["tasks"] == []
    assert board.design_summary("# CHG-0001 — x\n\njust words\n") is None


def test_request_changes_on_a_finished_task(finished, fake_orca):  # noqa: F811
    store = finished["store"]
    ctx = tasks.Context(finished["repo"].root, store)
    store.update_task(TASK, lambda s: {**s, "attempts": [{**s["attempts"][-1], "agent": "codex", "model": None}]}, "x")
    with pytest.raises(board.FactoryError) as empty:
        board.act(board.REWORK_TASK, {"task": TASK, "feedback": " "}, ctx)
    assert empty.value.code == "feedback_missing"
    data, _ = board.act(board.REWORK_TASK, {"task": TASK, "feedback": "Rename next_dates to upcoming"}, ctx)
    assert (data["state"], data["round"], data["launch"]["agent"]) == ("in_progress", 1, "codex")
    record = store.read_task(TASK)
    assert record["state"] == "in_progress" and record["attempts"][-1]["agent"] == "codex"
    assert record["rework"][0]["feedback"] == "Rename next_dates to upcoming"


def test_an_unreadable_planning_file_does_not_take_the_board_down(working, home):
    (working.root / ".factory/state/planning.json").write_text("{not json")
    data = collect(working, home)
    assert data["planning_error"] and data["ideas"] == [] and task_in(data)["column"] == "in_progress"


def test_a_bad_launch_choice_does_not_move_a_finished_task(finished, fake_orca):  # noqa: F811
    store = finished["store"]
    ctx = tasks.Context(finished["repo"].root, store)
    with pytest.raises(board.FactoryError) as refused:
        board.act(board.REWORK_TASK, {"task": TASK, "feedback": "x", "agent": "gemini"}, ctx)
    assert refused.value.code == "usage_error"
    assert store.read_task(TASK)["state"] == "to_merge" and store.read_claim(TASK) is None


def test_an_approved_design_edited_into_an_invalid_one_is_in_design(working, home):
    design = working.root / ".factory/changes/CHG-0012/design.md"
    design.write_text(design.read_text().replace("## Acceptance criteria", "## Criteria"))
    [change] = collect(working, home)["changes"]
    assert (change["phase"], change["problems_count"] > 0) == ("in_design", True)  # Approve would fail


def test_a_change_from_an_idea_shows_who_designs_it(working, home, capsys):
    cli(capsys, "idea", "add", "Room capacity")
    assert cli(capsys, "idea", "design", "I-1", "--agent", "codex")[0] == 0
    change = cli(capsys, "design", "register", "--slug", "room-capacity", "--idea", "I-1")[1]["data"]["change"]
    data = collect(working, home)
    assert data["ideas"] == []
    found = next(c for c in data["changes"] if c["id"] == change)
    assert (found["phase"], found["designer"]) == ("in_design", "codex")


def test_a_change_from_an_idea_is_titled_with_the_idea_until_its_design_has_a_title(working, home, capsys):
    cli(capsys, "idea", "add", "Let guests book several rooms at once")
    assert cli(capsys, "idea", "design", "I-1", "--agent", "claude")[0] == 0
    change = cli(capsys, "design", "register", "--slug", "multi-room-bookings", "--idea", "I-1")[1]["data"]["change"]
    found = next(c for c in collect(working, home)["changes"] if c["id"] == change)
    assert found["title"] == "Let guests book several rooms at once"
    folder = design_model.change_folder(working.root / ".factory" / "changes", change)
    (folder / "design.md").write_text(f"# {change} — Multi room bookings\n\n## Goal and scope\n\nBook more rooms.\n")
    found = next(c for c in collect(working, home)["changes"] if c["id"] == change)
    assert found["title"] == "Multi room bookings"


def test_idea_titles_are_short_masked_and_fall_back_to_the_folder():
    assert board._idea_title({"text": "a" * 300}, "CHG-3-x").endswith("…")
    assert len(board._idea_title({"text": "a" * 300}, "CHG-3-x")) == board.TITLE_CHARS
    assert board._idea_title({"text": "  "}, "CHG-3-multi-room") == "Multi room"
    assert board._idea_title(None, "CHG-3-multi-room") == "Multi room"
    assert "sk-ant" not in board._idea_title({"text": "use key sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123"}, "CHG-3-x")
    assert board._idea_title({"title": "Short title", "text": "Long description"}, "CHG-3-x") == "Short title"


def test_a_change_from_a_titled_idea_uses_its_title_until_design_has_one(working, home, capsys):
    cli(capsys, "idea", "add", "Let guests book several rooms at once and pick breakfast", "--title", "Multi-room")
    assert cli(capsys, "idea", "design", "I-1", "--agent", "claude")[0] == 0
    change = cli(capsys, "design", "register", "--slug", "multi-room-bookings", "--idea", "I-1")[1]["data"]["change"]
    found = next(c for c in collect(working, home)["changes"] if c["id"] == change)
    assert found["title"] == "Multi-room"


def test_board_idea_title_and_edit_api(live, project, fake_orca):  # noqa: F811
    url, token, _ = live
    status, answer = post(url + "api/ideas/add", {"text": "Long idea text", "title": "  Short title  "}, token)
    assert (status, answer["data"]["title"]) == (200, "Short title")
    data = json.loads(get(url + "api/board")[1])
    assert data["ideas"][0]["title"] == "Short title"
    status, answer = post(url + "api/ideas/edit",
                          {"idea": "I-1", "title": "Edited title", "text": "Updated text"}, token)
    assert status == 200 and (answer["data"]["title"], answer["data"]["text"]) == ("Edited title", "Updated text")
    status, answer = post(url + "api/ideas/edit", {"idea": "I-1", "title": ""}, token)
    assert status == 200 and answer["data"]["title"] is None and answer["data"]["text"] == "Updated text"
    assert post(url + "api/ideas/edit", {"idea": "I-1"}, token)[0] == 400


def test_groups_are_alphabetical_whatever_changed_last(working, home, capsys):
    (working.root / ".factory/changes/CHG-0013-room-capacity").mkdir()
    assert cli(capsys, "design", "group", "CHG-0012", "beta")[0] == 0
    assert cli(capsys, "design", "group", "CHG-0013", "Alpha")[0] == 0
    assert cli(capsys, "design", "group", "CHG-0012", "zeta")[0] == 0
    assert collect(working, home)["groups"] == ["Alpha", "zeta"]


def test_a_snapshot_carries_each_design_masked(working, home, tmp_path, capsys):
    out = tmp_path / "board.html"
    assert cli(capsys, "board", "snapshot", str(out))[0] == 0
    html = out.read_text()
    assert '"designs": {' in html and "CHG-0012" in html.split('"designs": {')[1]
    assert "const EMBEDDED = null;" not in html



def test_usage_and_limits_on_the_board(working, home, fake_orca):
    resets = ahead(hours=2).replace(microsecond=0)
    accounts(fake_orca, resets=resets)
    limited_lead(home, working)
    data = collect(working, home)
    [usage] = [u for u in data["usage"] if u["usage_status"] == "ok"]
    assert (usage["provider"], usage["source"], usage["session"]["used_percent"]) == ("claude", "orca", 100)
    assert usage["weekly"]["used_percent"] == 10
    task = task_in(data)
    assert (task["state"], task["column"], task["attention"]["kind"]) == ("blocked", "in_progress", "usage_limit")
    assert task["attention"]["text"].startswith("⏸ Claude limit until ")
    assert task["limit"]["resets_at"] == resets.strftime("%Y-%m-%dT%H:%M:%SZ")
    assert (task["can_resume"], task["can_relaunch"]) == (False, False)
    accounts(fake_orca, active="acc-2", used=5)  # another account: only a fresh lead can use it
    task = task_in(collect(working, home))
    assert (task["can_resume"], task["can_relaunch"]) == (False, True)
    accounts(fake_orca, used=5)  # the same account below its limit: the session itself can go on
    task = task_in(collect(working, home))
    assert (task["can_resume"], task["can_relaunch"]) == (True, False)


def test_usage_entries_pass_through_plan_without_account_ids():
    entries = board._usage_entries(
        {
            "claude": {
                "accounts": [{"id": "acc-1", "home": "/h", "active": True}],
                "session": {"used_percent": 40, "resets_at": None},
                "weekly": {"used_percent": 15, "resets_at": None},
                "plan": "pro",
            },
            "codex": {"accounts": [], "session": None, "weekly": None},
        },
        agy_usage=None,
        orca_at="2026-12-23T12:00:00Z",
    )
    by_provider = {entry["provider"]: entry for entry in entries}
    assert by_provider["claude"]["plan"] == "pro"
    assert "accounts" not in by_provider["claude"]
    assert "plan" not in by_provider["codex"]


def test_usage_is_not_shown_without_account_list(working, home):
    data = collect(working, home)
    assert all(u["usage_status"] == "not_available" for u in data["usage"]) and task_in(data)["state"] == "in_progress"
    assert (task_in(data)["limit"], task_in(data)["can_resume"]) == (None, False)


def test_antigravity_usage_on_the_board(working, home, fake_orca):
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
                "session": {"usedPercent": 95, "windowMinutes": 300,
                            "resetsAt": int(session_reset.timestamp() * 1000)},
                "weekly": {"usedPercent": 20, "windowMinutes": 10080,
                           "resetsAt": int(weekly_reset.timestamp() * 1000)},
                "buckets": [],
            },
            "claude": {"provider": "claude", "status": "unavailable", "session": None, "weekly": None},
            "codex": {"provider": "codex", "status": "unavailable", "error": "not signed in"},
        },
    }})
    data = collect(working, home)
    [agy] = [u for u in data["usage"] if u["usage_status"] == "ok"]
    assert agy["provider"] == "antigravity"
    assert agy["source"] == "orca"
    assert agy["as_of"]
    assert agy["session"] == {"used_percent": 95, "resets_at": session_reset.strftime("%Y-%m-%dT%H:%M:%SZ")}
    assert agy["weekly"] == {"used_percent": 20, "resets_at": weekly_reset.strftime("%Y-%m-%dT%H:%M:%SZ")}
    assert {u["provider"] for u in data["usage"] if u["usage_status"] == "not_available"} == {"claude", "codex"}


def test_agy_usage_without_orca_and_claude_not_available(working, home, tmp_path, monkeypatch):
    script = tmp_path / "fake_agy.py"
    script.write_text(
        "import json\n"
        "print(json.dumps({'status': 'SUCCESS', 'command': {'name': 'usage', 'data': {'groups': ["
        "{'name': 'Claude and GPT models', 'buckets': [{'window': '5h', 'remaining_fraction': 0.1}]},"
        "{'name': 'Gemini Models', 'buckets': [{'window': '5h', 'remaining_fraction': 0.75}, "
        "{'window': 'weekly', 'remaining_fraction': 0.4, 'reset_time': '2026-12-26T00:00:00Z'}]}"
        "]}}}))\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("SWFACTORY_ANTIGRAVITY", json.dumps([sys.executable, str(script)]))
    data = collect(working, home)
    by_provider = {entry["provider"]: entry for entry in data["usage"]}
    assert set(by_provider) == {"claude", "codex", "antigravity"}
    agy = by_provider["antigravity"]
    assert agy["source"] == "agy"
    assert agy["usage_status"] == "ok"
    assert agy["as_of"]
    assert agy["session"] == {"used_percent": 25, "resets_at": None}
    assert agy["weekly"] == {"used_percent": 60, "resets_at": "2026-12-26T00:00:00Z"}
    for missing in ("claude", "codex"):
        assert by_provider[missing] == {
            "provider": missing,
            "session": None,
            "weekly": None,
            "source": None,
            "as_of": None,
            "usage_status": "not_available",
        }


def test_usage_cache_never_blocks_snapshot_and_backs_off_on_failure():
    now_t = [100.0]
    calls = [0]
    gate = threading.Event()
    result: list[dict[str, Any] | None] = [{"session": {"used_percent": 10, "resets_at": None},
                                            "weekly": None, "as_of": "2026-12-19T12:00:00Z"}]

    def fetcher() -> dict[str, Any] | None:
        calls[0] += 1
        gate.wait(timeout=5)
        return result[0]

    cache = board.UsageCache(fetcher, interval=60.0, backoff=300.0, clock=lambda: now_t[0])
    started = time.monotonic()
    assert cache.get() is None  # returns immediately without waiting for fetcher
    assert time.monotonic() - started < 0.2
    assert cache.get() is None  # still running: does not start a second thread
    gate.set()
    cache.close()
    assert calls[0] == 1
    assert cache.get() == result[0]
    assert calls[0] == 1  # fresh within 60s

    now_t[0] += 61.0
    result[0] = None  # simulate failure / missing agy
    cache.get()
    cache.close()
    assert calls[0] == 2
    assert cache.get() is not None  # stale-while-revalidate keeps the last good value

    now_t[0] += 299.0  # within 5-minute backoff: must not retry
    cache.get()
    assert calls[0] == 2

    now_t[0] += 2.0  # past 5-minute backoff: retries
    cache.get()
    cache.close()
    assert calls[0] == 3


@pytest.mark.parametrize("relaunch", [False, True])
def test_usage_actions_call_task_resume(working, home, monkeypatch, relaunch):
    seen = []
    monkeypatch.setattr(board.task_resume, "resume",
                        lambda task, ctx, again: seen.append((task, again)) or ({"task": task}, []))
    ctx = tasks.Context(working.root, TaskStore(working.root / ".factory" / "state"))
    data, _ = board.act(board.RESUME_TASK, {"task": TASK, "relaunch": relaunch}, ctx)
    assert (data, seen) == ({"task": TASK}, [(TASK, relaunch)])
    assert board.RESUME_TASK in board.ACTIONS and "api/tasks/resume" in board.page()
    with pytest.raises(FactoryError):
        board.act(board.RESUME_TASK, {"task": TASK, "relaunch": "yes"}, ctx)


def test_a_board_that_dies_while_answering_its_health_check_is_not_running():
    """`board stop` waits for the board to stop answering: one that closes mid-answer has stopped."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)

    def half_answer():
        conn, _ = listener.accept()
        conn.recv(1024)
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 129\r\n\r\n")
        conn.close()

    thread = threading.Thread(target=half_answer)
    thread.start()
    try:
        assert board._health({"port": listener.getsockname()[1]}) is None
    finally:
        thread.join(timeout=5)
        listener.close()


def test_a_non_ascii_token_is_refused_and_responses_carry_protective_headers(live):
    url, _, _ = live
    request = urllib.request.Request(url + "stop", data=b"", method="POST", headers={board.TOKEN_HEADER: "café"})
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(request, timeout=5)
    assert refused.value.code == 403
    with urllib.request.urlopen(url, timeout=5) as reply:
        assert reply.headers["X-Frame-Options"] == "DENY"
        assert reply.headers["X-Content-Type-Options"] == "nosniff"
        assert reply.headers["Content-Security-Policy"] == "frame-ancestors 'none'"


def test_attention_wording_follows_the_state(working, home, capsys):
    hook(working, "Notification", notification_type="permission_prompt", message="m")
    assert "waiting for you" in task_in(collect(working, home))["attention"]["text"]
    hook(working, "StopFailure", error="server_error")
    task = task_in(collect(working, home))
    assert task["attention"]["text"] == "An agent failed: server_error"
    _, shown = cli(capsys, "status")
    assert f"{TASK}: its agent failed: server_error" in shown["data"]["attention"]
    hook(working, "StopFailure", error="rate_limit", last_assistant_message="API Error: Rate limit reached")
    assert task_in(collect(working, home))["attention"]["text"] == "An agent stopped at a usage limit"
    _, shown = cli(capsys, "status")
    assert f"{TASK}: its agent stopped at a usage limit" in shown["data"]["attention"]


def test_board_and_status_read_the_run_records_once(working, home, capsys, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("one list_runs call per task")

    monkeypatch.setattr(runs, "for_subject", refuse)
    calls = []
    real = runs.list_runs
    monkeypatch.setattr(runs, "list_runs", lambda *a, **k: calls.append(1) or real(*a, **k))
    collect(working, home)
    assert len(calls) <= 2  # one index for the board (limits and spawn may read their own)
    calls.clear()
    cli(capsys, "status")
    assert len(calls) <= 2


def test_a_finished_task_is_never_marked_as_needing_you(working, home):
    hook(working, "Notification", notification_type="permission_prompt", message="m")
    store = TaskStore(working.root / ".factory" / "state")
    store.update_task(TASK, lambda s: s.update(state="done") or s, "test")
    assert task_in(collect(working, home))["needs_you"] is False


def test_a_failed_setup_shows_how_to_retry_on_the_board_and_in_status(working, home, capsys):
    store = TaskStore(working.root / ".factory" / "state")
    run_id = lead_run(working)
    runs.update(store.root, run_id, lambda r: r.update(status="finished", ended_at=runs.now(),
                                                       end_reason="setup_failed", agent_state="ended"))
    data = collect(working, home)
    task = task_in(data)
    assert task["runs"][0]["state"] == "setup_failed" and task["runs"][0]["active"] is False
    assert task["needs_you"] is True and task["attention"]["kind"] == "needs_you"
    assert f"swfactory task setup {TASK}" in task["attention"]["text"]
    _, shown = cli(capsys, "status")
    assert any(f"swfactory task setup {TASK}" in line for line in shown["data"]["attention"])


def test_conversation_route_requires_token_and_valid_run(live, tmp_path):
    url, token, state = live
    transcript = tmp_path / "session.jsonl"
    transcript.write_text(
        json.dumps({"type": "user", "timestamp": "2026-10-28T10:00:00Z",
                    "message": {"role": "user", "content": "hello"}}) + "\n"
        + json.dumps({"type": "assistant", "timestamp": "2026-10-28T10:00:01Z",
                      "message": {"role": "assistant", "model": "m",
                                  "content": [{"type": "text", "text": "world"}]}}) + "\n",
        encoding="utf-8",
    )
    run = runs.create(state, {"kind": "task", "id": TASK}, "lead", "claude", "hi", str(tmp_path), "title")
    runs.update(state, run["id"], lambda r: r.update(transcript_path=str(transcript)))

    def fetch(query: str, header_token: str | None = None):
        headers = {board.TOKEN_HEADER: header_token} if header_token is not None else {}
        request = urllib.request.Request(url + "api/conversation?" + query, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=10) as reply:
                return reply.status, json.loads(reply.read())
        except urllib.error.HTTPError as err:
            body = err.read()
            return err.code, json.loads(body) if err.headers.get_content_type() == "application/json" else body

    assert fetch(f"run={run['id']}")[0] == 403  # without token
    assert fetch(f"run={run['id']}", "wrong-token")[0] == 403  # wrong token
    code, data = fetch(f"run={run['id']}", token)
    assert code == 200 and data["run"] == run["id"] and data["truncated"] is False
    assert [e["text"] for e in data["entries"]] == ["hello", "world"]
    code, missing = fetch("run=CHG-99.1-lead-1", token)
    assert code == 404 and missing["code"] == "run_not_found"
    code, bad = fetch("run=../secret", token)
    assert code == 400 and bad["code"] == "invalid_run_id"


def test_tokens_route_requires_token_and_a_known_task(live, tmp_path, capsys):
    url, token, state = live
    cli(capsys, "task", "claim", TASK)
    transcript = tmp_path / "session.jsonl"
    transcript.write_text(json.dumps({"type": "assistant", "message": {"id": "m", "usage": {
        "input_tokens": 3, "cache_read_input_tokens": 50, "output_tokens": 4}}}) + "\n", encoding="utf-8")
    run = runs.create(state, {"kind": "task", "id": TASK}, "lead", "claude", "hi", str(tmp_path), "title")
    runs.update(state, run["id"], lambda r: r.update(transcript_path=str(transcript)))

    def fetch(query: str, header_token: str | None = None):
        headers = {board.TOKEN_HEADER: header_token} if header_token is not None else {}
        request = urllib.request.Request(url + "api/tokens?" + query, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=10) as reply:
                return reply.status, json.loads(reply.read())
        except urllib.error.HTTPError as err:
            body = err.read()
            return err.code, json.loads(body) if err.headers.get_content_type() == "application/json" else body

    assert fetch(f"task={TASK}")[0] == 403 and fetch(f"task={TASK}", "wrong")[0] == 403
    code, data = fetch(f"task={TASK}", token)
    assert code == 200 and data["task"] == TASK
    assert data["roles"]["lead"]["tokens"] == {"new": 3, "cached": 50, "written": 0, "output": 4}
    assert data["roles"]["reviewers"]["tokens"] is None
    assert fetch("task=CHG-99.9", token)[0] == 404
    assert fetch("task=", token)[0] == 400


def test_page_has_the_tokens_section(tmp_path):
    page = board.page()
    assert "api/tokens?task=" in page and "X-Swfactory-Token" in page
    assert "Tokens" in page and "unknown" in page
    run_page(tmp_path, r"""
ui.tokens["T1"] = { roles: {
  lead: { tokens: { new: 1200, cached: 3400000, written: 5, output: 7 }, sessions: 1, unknown: [] },
  helpers: { tokens: null, sessions: 0, unknown: ["a helper's session was not found"] },
  reviewers: { tokens: null, sessions: 0, unknown: [] } },
  total: { tokens: { new: 1200, cached: 3400000, written: 5, output: 7 }, sessions: 1, unknown: ["x"] } };
const body = tokensBody("T1");
const text = body.textContent;
if (!text.includes("3.4M") || !text.includes("1.2k")) throw new Error("numbers not compact: " + text);
if (!text.includes("unknown")) throw new Error("no unknown: " + text);
""")


def test_stop_run_route_stops_or_refuses_if_still_alive(live, tmp_path, monkeypatch):
    url, token, state = live
    run = runs.create(state, {"kind": "task", "id": TASK}, "lead", "claude", "hi", str(tmp_path), "title")
    code, data = post(url + "api/runs/stop", {"run": run["id"]}, token)
    assert code == 200 and data["data"] == {"run": run["id"], "stopped": True}
    assert runs.read(state, run["id"])["status"] == "finished"

    # Still alive after launcher.stop -> clean FactoryError telling the person to close its terminal.
    alive = runs.create(state, {"kind": "task", "id": TASK}, "lead", "claude", "hi", str(tmp_path), "title")
    monkeypatch.setattr(board.launcher, "stop", lambda root, run_id: False)
    code, data = post(url + "api/runs/stop", {"run": alive["id"]}, token)
    assert code == 409 and data["error"]["code"] == "terminal_still_open"
    assert "close its terminal" in data["error"]["message"]

    code, missing = post(url + "api/runs/stop", {"run": "CHG-99.1-lead-1"}, token)
    assert code == 404 and missing["error"]["code"] == "run_not_found"


def test_open_run_route_reopens_and_returns_manual_command(live, project, tmp_path):
    url, token, state = live
    (project.root / ".factory" / "config.toml").write_text('[board]\nidle_minutes = 1\n\n[terminal]\nopen = "manual"\n')
    run = runs.create(state, {"kind": "task", "id": TASK}, "lead", "claude", "hi", str(tmp_path), "title")
    code, data = post(url + "api/runs/open", {"run": run["id"]}, token)
    assert code == 200 and data["data"]["run"] == run["id"] and data["data"]["opener"] == "manual"
    assert "command" in data["data"] and run["id"] in data["data"]["command"]

    runs.abandon(state, run["id"])
    code, refused = post(url + "api/runs/open", {"run": run["id"]}, token)
    assert code == 409 and refused["error"]["code"] == "run_started"


def test_can_continue_reflects_interrupted_resumable_state(working, home):
    store = TaskStore(working.root / ".factory" / "state")
    run_id = lead_run(working)
    # Created/unknown lead with no session -> False
    assert task_in(collect(working, home))["can_continue"] is False
    # Finished lead with session_id while in_progress -> True
    runs.update(store.root, run_id, lambda r: r.update(status="finished", ended_at=runs.now(),
                                                       end_reason="exited", session_id="sess-1"))
    assert task_in(collect(working, home))["can_continue"] is True
    # Interrupted state with session_id -> True
    store.update_task(TASK, lambda s: task_states.transition(s, "interrupt"), "interrupted")
    assert task_in(collect(working, home))["can_continue"] is True
    # No session_id -> False
    runs.update(store.root, run_id, lambda r: r.update(session_id=None))
    assert task_in(collect(working, home))["can_continue"] is False
    # Alive lead -> False
    runs.update(store.root, run_id, lambda r: r.update(
        status="running", session_id="sess-1",
        wrapper={"pid": os.getpid(), "start": board.system.process_start(os.getpid())},
    ))
    assert task_in(collect(working, home))["can_continue"] is False
    # Back to finished + session_id, then unapproved design -> False
    runs.update(store.root, run_id, lambda r: r.update(status="finished", ended_at=runs.now(), wrapper=None))
    assert task_in(collect(working, home))["can_continue"] is True
    design_file = working.root / ".factory/changes/CHG-0012/design.md"
    design_file.write_text(design_file.read_text() + "\nedit\n")
    assert task_in(collect(working, home))["can_continue"] is False


def test_page_agent_controls_conversation_and_notifications(tmp_path):
    page = board.page()
    assert ".innerHTML" not in page
    scripts = [part.split("</script>")[0] for part in page.split("<script>")[1:]]
    assert len(scripts) == 2  # the theme, before the first paint, and the page
    if shutil.which("node"):
        js = tmp_path / "board.js"
        js.write_text("\n".join(scripts), encoding="utf-8")
        subprocess.run(["node", "--check", str(js)], check=True)

    # Needs you, Agents section, Conversation, Notifications and tab title
    assert 'kind === "needs_you"' in page and "attentionText(task)" in page
    assert "api/runs/stop" in page and "api/runs/open" in page and "api/tasks/resume" in page
    assert "api/conversation?run=" in page and "X-Swfactory-Token" in page
    assert "conv-person" in page and "conv-agent" in page and "conv-tool" in page
    assert "Terminals" not in page
    assert "localStorage" in page and "Notification.requestPermission" in page and "document.title" in page


def test_page_switches_between_light_and_dark():
    page = board.page()
    head, body = page.split("</head>")
    assert 'id="theme"' in body and "swfactory.theme" in head  # chosen before anything is painted
    assert ':root[data-theme="dark"] {' in head and "@media (prefers-color-scheme" not in head
    assert 'savedTheme() || (SYSTEM_DARK.matches ? "dark" : "light")' in head  # the system's, until one is chosen


def test_open_terminal_takes_the_run_whose_terminal_it_is(live, monkeypatch):
    url, token, state = live
    made = [runs.create(state, {"kind": "task", "id": TASK}, role, "claude", "p", ".", "t")
            for role in ("lead", "reviewer")]
    for n, run in enumerate(made):
        runs.update(state, run["id"], lambda r, n=n: r.update(terminal={"opener": "orca", "ref": f"term-{n}"}))
    shown = []
    monkeypatch.setattr(board.spawn, "focus", lambda run, handle: (shown.append((run["id"], handle)) or True, "ok"))
    assert post(url + "api/terminal", {"run": made[1]["id"]}, token)[0] == 200
    assert shown == [(made[1]["id"], "term-1")]
    assert post(url + "api/terminal", {"run": "CHG-9-lead-1"}, token)[0] == 409


def test_a_run_the_person_must_start_needs_them(working, home):
    state = working.root / ".factory" / "state"
    review = runs.create(state, {"kind": "task", "id": TASK}, "reviewer", "claude", "p", ".", "t", attempt=1)
    assert task_in(collect(working, home))["attention"] is None  # its terminal is opening
    runs.update(state, review["id"], lambda r: r.update(terminal={"opener": "manual", "ref": None}))
    row = task_in(collect(working, home))
    assert row["attention"]["kind"] == "needs_you" and f"agent open {review['id']}" in row["attention"]["text"]


def test_board_collects_quick_changes_and_page_renders_them(working, home, capsys):
    assert collect(working, home)["quick"] == []
    for i in range(6):
        _, out = cli(capsys, "quick", "start", f"Merged quick {i}")
        working.commit(f"m{i}.txt", "x\n", "merged work", cwd=working.root)
        cli(capsys, "quick", "finish", out["data"]["id"], "--why", "Small fix.")
    _, pub = cli(capsys, "quick", "start", "Published quick")
    from swfactory import git as swgit
    working.commit("q.txt", "x\n", "quick work", cwd=working.root)
    swgit.run(["switch", "-q", "-c", "quick/pub-board"], working.root)
    working.commit("q2.txt", "y\n", "quick branch work", cwd=working.root)
    cli(capsys, "quick", "finish", pub["data"]["id"], "--why", "Published.", "--pr", "99")
    cli(capsys, "quick", "start", "Open quick")
    _, dropped = cli(capsys, "quick", "start", "Dropped quick")
    cli(capsys, "quick", "drop", dropped["data"]["id"])

    items = collect(working, home)["quick"]
    merged = [q for q in items if q["state"] == "merged"]
    active = [q for q in items if q["state"] in ("open", "published")]
    assert len(merged) == 5
    assert [q["what"] for q in active] == ["Open quick", "Published quick"]
    assert all(q["state"] != "dropped" for q in items)

    page = board.page()
    assert ".innerHTML" not in page
    assert "Quick changes" in page and "quickBlock" in page


def test_ci_pending_is_not_attention_but_keeps_ci_status(working, home, monkeypatch):
    store = TaskStore(working.root / ".factory" / "state")
    store.update_task(TASK, lambda s: {
        **s, "state": "to_merge", "published_at": "2026-10-01T10:00:00Z",
        "pull_request": {"number": 7, "url": "https://example.test/pr/7"},
    }, "x")
    ci_reply = {"status": "pending", "failed": [], "pending": ["test"]}
    monkeypatch.setattr(board.tasks, "ci_status", lambda record, ctx: ci_reply)
    board._ci_cache.clear()
    data = collect(working, home)
    task = task_in(data)
    assert task["column"] == "in_review"
    assert task["ci"] == ci_reply
    assert task["attention"] is None
    assert data["counts"]["development"] == 0

    ci_reply = {"status": "failed", "failed": ["test"], "pending": []}
    board._ci_cache.clear()
    data = collect(working, home)
    task = task_in(data)
    assert task["attention"]["kind"] == "ci_failed"
    assert data["counts"]["development"] == 1

    ci_reply = {"status": "passed", "failed": [], "pending": []}
    board._ci_cache.clear()
    data = collect(working, home)
    task = task_in(data)
    assert task["attention"]["kind"] == "ready_to_merge"
    assert data["counts"]["development"] == 1


# A minimal DOM, to run the page's script in Node.
PAGE_DOM = """
class Node {}
class Element extends Node {
  constructor(tag) { super(); this.tag = tag.toUpperCase(); this.attrs = {}; this.style = {}; this.children = []; }
  set className(v) { this.attrs.class = v; }
  get className() { return this.attrs.class || ""; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  append(...nodes) {
    for (const n of nodes.flat(Infinity)) {
      if (n !== null && n !== undefined && n !== false) this.children.push(n);
    }
  }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  get lastChild() { return this.children[this.children.length - 1]; }
  addEventListener() {}
  get textContent() { return this.children.map((c) => typeof c === "string" ? c : c.textContent).join(""); }
}
global.setInterval = () => 1;
global.setTimeout = () => 1;
global.clearTimeout = () => {};
global.window = { matchMedia: () => ({ matches: false, addEventListener: () => {} }), addEventListener: () => {} };
global.document = {
  documentElement: { dataset: { theme: "light" } },
  body: { classList: { toggle: () => {}, add: () => {}, remove: () => {} } },
  getElementById: () => new Element("div"),
  querySelectorAll: () => [],
  createElement: (t) => new Element(t),
  createElementNS: (_ns, t) => new Element(t),
  createTextNode: (t) => String(t),
  addEventListener: () => {},
};
global.SYSTEM_DARK = { matches: false, addEventListener: () => {} };
global.THEME_KEY = "swfactory.theme";
global.savedTheme = () => null;
global.localStorage = { getItem: () => null, setItem: () => {} };
global.location = { hash: "" };
global.history = { replaceState: () => {} };
global.requestAnimationFrame = () => 1;
global.fetch = () => Promise.resolve({ ok: true, status: 304 });
"""


def run_page(tmp_path, checks, token=""):
    """Run `checks` (JavaScript) after the page's script; they throw when something is wrong."""
    if not shutil.which("node"):
        pytest.skip("needs node")
    script = board.page(token=token).split("<script>")[2].split("</script>")[0]
    file = tmp_path / "page.js"
    file.write_text(PAGE_DOM + script + checks, encoding="utf-8")
    done = subprocess.run(["node", str(file)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr


def test_page_renders_markdown_phases_and_grouped_tool_calls(tmp_path):
    run_page(tmp_path, """
const md = markdown(
  "# Title\\n\\n> Quote line\\n\\n---\\n\\n"
  + "1. First *em* [ok](https://example.com) [bad](javascript:alert(1))\\n\\n"
  + "| A | B |\\n|---|---|\\n| 1 | 2 |\\n"
);
const tags = md.map((n) => n.tag);
for (const expected of ["H1", "BLOCKQUOTE", "HR", "OL", "TABLE"]) {
  if (!tags.includes(expected)) throw new Error("Missing markdown tag: " + expected);
}
const ol = md.find((n) => n.tag === "OL");
const liText = ol.children[0].textContent;
if (!liText.includes("First") || !liText.includes("bad")) throw new Error("List text wrong: " + liText);
const links = ol.children[0].children.filter((c) => c instanceof Element && c.tag === "A");
if (links.length !== 1 || links[0].attrs.href !== "https://example.com") throw new Error("Link filtering failed");

if (phaseOf({ state: "to_merge" }).tone !== "teal") throw new Error("Expected teal for ready_to_merge");
const unpub = phaseOf({ state: "to_merge", unpublished: true });
if (unpub.text !== "Not published" || unpub.tone !== "amber") throw new Error("Expected Not published / amber");
if (phaseOf({ state: "to_merge", ci: { status: "pending" } }).tone !== "blue") {
  throw new Error("Expected blue for CI pending");
}
if (phaseOf({ state: "to_merge", attention: { kind: "ci_failed" } }).tone !== "red") {
  throw new Error("Expected red for CI failed");
}

ui.conv["r1"] = {
  entries: [
    { who: "person", text: "hi" },
    { who: "tool", text: "read a.py" },
    { who: "tool", text: "edit b.py" },
    { who: "agent", text: "done" },
  ],
  truncated: false,
};
const conv = conversationBody({ run: "r1", provider: "claude" });
const toolsGroup = conv.children.find((c) => c instanceof Element && c.tag === "DETAILS");
if (!toolsGroup || !toolsGroup.className.includes("conv-tools")) throw new Error("Expected grouped tool details");
if (toolsGroup.children[0].textContent !== "2 tool calls") {
  throw new Error("Wrong tool summary: " + toolsGroup.children[0].textContent);
}
if (!toolsGroup.children[1].className.includes("conv-tool")) throw new Error("Missing conv-tool class");
""")


def test_page_italics_leave_globs_alone_and_numbers_go_on(tmp_path):
    run_page(tmp_path, r"""
const text = "src/*.py, tests/*.py, *.js and *.ts, 2 * 3 * 4";
const plain = inline(text);
if (plain.length !== 1 || plain[0] !== text) throw new Error("globs changed: " + JSON.stringify(plain));
const em = inline("an *important* word");
if (em[1].tag !== "EM" || em[1].textContent !== "important") throw new Error("no italics");
const second = markdown("1. one\n\n```\ncode\n```\n\n2. two")[2];
if (second.tag !== "OL" || second.attrs.start !== "2") throw new Error("the list starts again at 1");
""")


def test_page_usage_button_and_panel(tmp_path):
    html = board.page()
    assert 'id="usage-btn"' in html
    assert 'aria-expanded="false"' in html
    assert 'id="usage-panel"' in html
    assert 'role="dialog"' in html
    run_page(tmp_path, """
data = {
  providers: { installed: ["claude", "codex"] },
  usage: [
    { provider: "claude", plan: "pro",
      session: { used_percent: 92, resets_at: "2099-01-01T18:50:00Z" },
      weekly: { used_percent: 19, resets_at: "2099-01-05T10:00:00Z" },
      usage_status: "ok" },
    { provider: "codex",
      session: { used_percent: 40, resets_at: null },
      weekly: { used_percent: 10, resets_at: null },
      usage_status: "ok" }
  ]
};
const btn = new Element("button");
usageButton(btn);
if (!btn.textContent.includes("Usage")) throw new Error("missing Usage label: " + btn.textContent);
if (!btn.children.some((c) => c instanceof Element && c.className.includes("usage-dot")
    && c.className.includes("amber"))) {
  throw new Error("expected amber dot at 92%");
}
if (btn.title !== "Claude 5 h at 92 %") throw new Error("wrong title: " + btn.title);

const blocks = usagePanel();
if (blocks.length !== 2) throw new Error("expected 2 blocks: " + blocks.length);
if (!blocks[0].textContent.includes("Claude") || !blocks[0].textContent.includes("Pro")) {
  throw new Error("expected Claude + Pro: " + blocks[0].textContent);
}
if (!blocks[0].textContent.includes("5 h") || !blocks[0].textContent.includes("92 %")
    || !blocks[0].textContent.includes("Week") || !blocks[0].textContent.includes("19 %")
    || !blocks[0].textContent.includes("resets ")) {
  throw new Error("expected both windows and reset times: " + blocks[0].textContent);
}

data.usage[0].session.used_percent = 100;
usageButton(btn);
if (!btn.children.some((c) => c instanceof Element && c.className.includes("usage-dot")
    && c.className.includes("red"))) {
  throw new Error("expected red dot at 100%");
}

data.usage[0].session.used_percent = 79;
usageButton(btn);
if (btn.children.some((c) => c instanceof Element && c.className.includes("usage-dot"))) {
  throw new Error("expected no dot below 80%");
}
""")


def test_page_usage_panel_shows_unavailable_reason_and_hides_uninstalled(tmp_path):
    run_page(tmp_path, """
data = { providers: { installed: ["claude", "antigravity"] }, usage: [
  { provider: "claude", session: null, weekly: null, source: null, as_of: null, usage_status: "not_available" },
  { provider: "codex", session: null, weekly: null, source: null, as_of: null, usage_status: "not_available" },
  { provider: "antigravity", session: { used_percent: 25, resets_at: null }, weekly: null,
    source: "agy", as_of: "2026-12-19T12:00:00Z", usage_status: "ok" }
] };
const blocks = usagePanel();
if (blocks.length !== 2) throw new Error("an agent that is not installed must stay hidden: " + blocks.length);
const [claude, agy] = blocks;
if (!claude.textContent.includes("Claude") || !claude.textContent.includes("Orca is running")) {
  throw new Error("expected unavailable reason: " + claude.textContent);
}
if (claude.textContent.includes("0 %") || claude.textContent.includes("0%")) {
  throw new Error("must never show 0%: " + claude.textContent);
}
if (!agy.textContent.includes("Antigravity") || !agy.textContent.includes("25 %")) {
  throw new Error("expected Antigravity 25 %: " + agy.textContent);
}
""")


def test_page_keys_on_a_button_inside_a_card_are_the_buttons(tmp_path):
    run_page(tmp_path, """
let opened = 0, prevented = 0;
const key = pressed(() => { opened++; });
const cardNode = {}, buttonNode = {};
const event = (target, name) => ({ target, currentTarget: cardNode, key: name,
                                  preventDefault: () => { prevented++; } });
key(event(buttonNode, "Enter")); key(event(buttonNode, " ")); key(event(cardNode, "a"));
if (opened || prevented) throw new Error("the card took the button's key");
key(event(cardNode, "Enter")); key(event(cardNode, " "));
if (opened !== 2 || prevented !== 2) throw new Error("the card does not open with the keyboard");
""")
    assert board.page().count("onkeydown: pressed(") + board.page().count("= pressed(") == 3


def test_page_remembered_group_filter_and_search_hide_nothing(tmp_path):
    run_page(tmp_path, """
const task = { id: "CHG-1.1", title: "Login", change: "CHG-1", state: "done", column: "done", runs: [],
               merged_at: new Date().toISOString(), acceptance: { verified: 1, total: 1 } };
data = { repo: "r", tasks: [task],
         changes: [{ id: "CHG-1", title: "Accounts", phase: "done", group: null, tasks: ["CHG-1.1"] }],
         groups: [], ideas: [], quick: [], providers: { installed: [] } };
tasksById = new Map([[task.id, task]]); changesById = new Map([["CHG-1", data.changes[0]]]);
ui.group = "Phase 1";  // remembered, and the group is gone
if (!developmentView().textContent.includes("Login")) throw new Error("the old filter hides the tasks");
if (planningView().textContent.includes("Accounts")) throw new Error("finished features should be folded");
ui.query = "accounts";
if (!planningView().textContent.includes("Accounts")) throw new Error("the search hides what it found");
""")


def test_page_batch_does_not_call_a_blocked_task_resumed(tmp_path):
    run_page(tmp_path, """
const said = [];
toast = (text) => said.push(text); render = () => {}; poll = async () => {};
postAction = async (route, body) => ({ data: { state: body.task === "a" ? "in_progress" : "blocked" }, warnings: [] });
resumeAll([{ id: "a" }, { id: "b" }], false).then(() => {
  if (said.join("|") !== "Resumed 1 task|1 task is still blocked") { console.error(said); process.exit(1); }
  if (Object.keys(ui.pending).length) { console.error("buttons left disabled"); process.exit(1); }
});
""")


def test_page_idea_title_in_form_and_card(tmp_path):
    run_page(tmp_path, """
const now = new Date().toISOString();
data = { repo: "r", changes: [], groups: [], tasks: [], quick: [], providers: { installed: [] },
         ideas: [{ id: "I-1", title: "Short title", text: "Long description", state: "open", created_at: now },
                 { id: "I-2", title: null, text: "Untitled idea text", state: "open", created_at: now }] };
const view = planningView();
const text = view.textContent;
if (!text.includes("Short title")) throw new Error("titled idea should show its title");
if (text.includes("Long description")) throw new Error("titled idea card should not show description text");
if (!text.includes("Untitled idea text")) throw new Error("untitled idea should show its text");
if (!text.includes("Edit")) throw new Error("idea card should have an Edit button");
const ids = new Set();
const walk = (n) => {
  if (n && n.attrs && n.attrs.id) ids.add(n.attrs.id);
  for (const c of (n && n.children) || []) if (typeof c === "object") walk(c);
};
walk(view);
if (!ids.has("idea-title-input")) throw new Error("idea form should have #idea-title-input");
if (!ids.has("idea-input")) throw new Error("idea form should have #idea-input");
""", token="t")

def test_a_turn_that_ends_with_a_question_asks_you_and_one_that_ends_with_work_is_finished(working, home, capsys):
    hook(working, "UserPromptSubmit")
    hook(working, "Stop", last_assistant_message="Tests pass and the parser is done.")
    task = task_in(collect(working, home))
    assert (task["runs"][0]["state"], task["needs_you"], task["attention"]) == ("idle", False, None)
    hook(working, "UserPromptSubmit")
    hook(working, "Stop", last_assistant_message="I stopped half way.\n\nShould the cache be per user or global?")
    data = collect(working, home)
    task = task_in(data)
    assert (task["runs"][0]["state"], task["needs_you"]) == ("asking", True)
    assert task["attention"] == {"kind": "needs_you",
                                 "text": "An agent asks you: Should the cache be per user or global?"}
    assert data["counts"]["development"] == 1
    _, shown = cli(capsys, "status")
    assert any(f"{TASK} asks you: Should the cache be per user or global?" in line
               for line in shown["data"]["attention"])
    hook(working, "UserPromptSubmit")  # the person answered
    assert task_in(collect(working, home))["needs_you"] is False


def test_a_permission_request_says_the_agent_waits_in_its_terminal(working, home):
    hook(working, "PermissionRequest", tool_name="Bash", tool_input={"command": "rm x"})
    task = task_in(collect(working, home))
    assert (task["runs"][0]["state"], task["needs_you"]) == ("waiting", True)
    assert "waiting for you in its terminal" in task["attention"]["text"]


def test_a_lead_that_waits_in_the_background_for_its_review_neither_asks_nor_finished(working, home, monkeypatch):
    store = TaskStore(working.root / ".factory" / "state")
    store.update_task(TASK, lambda s: {**s, "state": "in_review"}, "test")
    monkeypatch.setattr(reviews, "gates", lambda *args, **kwargs: {"review": "running"})
    hook(working, "Stop", last_assistant_message="Waiting for the review. Shall I look at it later?")
    task = task_in(collect(working, home))
    assert (task["state"], task["runs"][0]["state"], task["needs_you"]) == ("in_review", "waiting_review", False)
    assert task["attention"] is None


def design_with_designer(working, capsys, slug="room-capacity"):
    cli(capsys, "idea", "add", "Room capacity")
    assert cli(capsys, "idea", "design", "I-1", "--agent", "codex")[0] == 0
    state = working.root / ".factory" / "state"
    [run] = runs.list_runs(state, {"kind": "idea", "id": "I-1"})
    return state, run["id"]


def test_a_designer_that_asks_is_flagged_on_its_idea_and_on_its_change(working, home, capsys):
    state, run = design_with_designer(working, capsys)
    set_liveness(state, run, "alive")
    runs.record_event(state, run, "Stop", {"last_assistant_message": "Who is the audience for this feature?"})
    data = collect(working, home)
    [idea] = data["ideas"]
    assert idea["attention"] == {"kind": "needs_you",
                                 "text": "The designer asks you: Who is the audience for this feature?"}
    assert (idea["agent"]["state"], idea["agent"]["active"], idea["agent"]["run"]) == ("asking", True, run)
    assert data["counts"]["planning"] == 1
    change = cli(capsys, "design", "register", "--slug", "room-capacity", "--idea", "I-1")[1]["data"]["change"]
    found = next(c for c in collect(working, home)["changes"] if c["id"] == change)
    assert found["phase"] == "in_design" and found["attention"]["text"].startswith("The designer asks you")
    runs.record_event(state, run, "UserPromptSubmit", {})  # answered
    found = next(c for c in collect(working, home)["changes"] if c["id"] == change)
    assert found["attention"] is None


def test_a_designer_that_ended_is_not_shown_as_running(working, home, capsys):
    state, run = design_with_designer(working, capsys)
    runs.update(state, run, lambda r: r.update(status="finished", ended_at=runs.now(), end_reason="terminal_closed",
                                               agent_state="ended"))
    [idea] = collect(working, home)["ideas"]
    assert (idea["state"], idea["agent"]["active"], idea["agent"]["state"], idea["attention"]) == (
        "designing", False, "ended", None)


def test_the_page_shows_alerts_on_the_cards_and_no_task_in_the_top_block():
    page = board.page()
    assert "attentionBlock" not in page and "attn:" not in page  # no entry per task above the columns
    assert ".card.amber { background: var(--amber-bg);" in page
    assert "Asks you" in page and "Waiting for the review" in page and "Designer needs you" in page
    assert "(data.changes || [])" in page and "(data.ideas || [])" in page  # the title and alerts count designs too


def _write_events(state_dir, task_id, entries):
    path = state_dir / f"{task_id}.events.jsonl"
    path.write_text("\n".join(json.dumps(e) if isinstance(e, dict) else e for e in entries) + "\n", encoding="utf-8")


def test_timeline_from_events_has_rounds_order_durations_folding_standout_and_masking(working):
    state_dir = working.root / ".factory" / "state"
    secret = "sk-ant-api03-secretvalue1234567890abcdefghij"
    events = [
        {"at": "2026-12-19T10:00:00Z", "event": "launch",
         "state": {"attempts": [{"id": 1, "agent": "claude", "model": "claude-sonnet-4-5"}]}},
        {"at": "2026-12-19T10:01:00Z", "event": "checkpoint",
         "state": {"last_checkpoint": {"at": "2026-12-19T10:01:00Z", "done": ["step 1"], "next": "step 2"}}},
        {"at": "2026-12-19T10:02:00Z", "event": "checkpoint",
         "state": {"last_checkpoint": {"at": "2026-12-19T10:02:00Z", "done": ["step 2"], "next": "verify"}}},
        {"at": "2026-12-19T10:03:00Z", "event": "verify",
         "state": {"checks": {"status": "failed", "at": "2026-12-19T10:03:00Z"},
                   "verification_runs": [{"id": "tests", "status": "failed", "seconds": 12.4}]}},
        {"at": "2026-12-19T10:04:00Z", "event": "checkpoint",
         "state": {"last_checkpoint": {"at": "2026-12-19T10:04:00Z", "done": ["fixed"], "next": "verify"}}},
        {"at": "2026-12-19T10:05:00Z", "event": "verify",
         "state": {"checks": {"status": "passed", "at": "2026-12-19T10:05:00Z"},
                   "verification_runs": [{"id": "tests", "status": "passed", "seconds": 8.2}]}},
        {"at": "2026-12-19T10:06:00Z", "event": "verify",
         "state": {"checks": {"status": "passed", "at": "2026-12-19T10:06:00Z"},
                   "verification_runs": [{"id": "tests", "status": "passed", "seconds": 5.0}]}},
        {"at": "2026-12-19T10:07:45Z", "event": "review",
         "state": {"reviews": [{"type": "review", "round": 1, "verdict": "pass", "reviewer": "codex",
                                "run_id": "rev1", "at": "2026-12-19T10:07:45Z", "findings": []}],
                   "review_runs": [{"id": "rev1", "requested_at": "2026-12-19T10:07:00Z",
                                    "completed_at": "2026-12-19T10:07:45Z"}]}},
        {"at": "2026-12-19T10:08:00Z", "event": "publish",
         "state": {"attempts": [{"id": 1, "agent": "claude"}],
                   "pull_request": {"number": 42, "url": "https://github.com/o/r/pull/42"}}},
        {"at": "2026-12-19T10:10:00Z", "event": "rework",
         "state": {"rework": [{"round": 1, "at": "2026-12-19T10:10:00Z", "feedback": f"Fix token {secret}"}]}},
        {"at": "2026-12-19T10:11:00Z", "event": "launch",
         "state": {"attempts": [{"id": 1, "agent": "claude"},
                                {"id": 2, "agent": "codex", "model": "gpt-5.2"}]}},
        {"at": "2026-12-19T10:15:20Z", "event": "review",
         "state": {"reviews": [{"type": "review", "round": 2, "verdict": "fail", "reviewer": "claude",
                                "run_id": "rev2", "at": "2026-12-19T10:15:20Z",
                                "findings": [{"severity": "major"}, {"severity": "minor"}]}],
                   "review_runs": [{"id": "rev2", "requested_at": "2026-12-19T10:15:00Z",
                                    "completed_at": "2026-12-19T10:15:20Z"}]}},
        {"at": "2026-12-19T10:20:00Z", "event": "launch",
         "state": {"attempts": [{"id": 1, "agent": "claude"},
                                {"id": 2, "agent": "codex"},
                                {"id": 3, "agent": "claude", "model": "claude-opus-4-6"}]}},
        {"at": "2026-12-19T10:22:00Z", "event": "merged",
         "state": {"merged_at": "2026-12-19T10:22:00Z", "pull_request": {"number": 42}}},
    ]
    _write_events(state_dir, TASK, events)
    tl = board.task_timeline(state_dir, TASK)
    assert tl["truncated"] is False
    assert secret not in json.dumps(tl)
    assert len(tl["rounds"]) == 3
    r1, r2, r3 = tl["rounds"]
    assert r1["round"] == 1
    assert "changes asked for" in r2["label"].lower()
    assert "relaunch" in r3["label"].lower()

    # Round 1: launch, folded checkpoints (2), failed verify (stand_out, 12.4s), checkpoint, passing verify (8.2s),
    # repeated passing verify (folded into 1 checkpoint), review (pass, 45s), publish
    assert r1["steps"][0]["who"] == {"role": "lead", "provider": "claude"}
    assert r1["steps"][0]["when"] == "2026-12-19T10:00:00Z"
    assert "claude" in r1["steps"][0]["what"].lower()
    assert r1["steps"][1]["what"] == "2 checkpoints"
    assert r1["steps"][2]["stand_out"] is True and r1["steps"][2]["seconds"] == 12.4
    assert r1["steps"][4]["seconds"] == 8.2 and not r1["steps"][4].get("stand_out")
    assert r1["steps"][5]["what"] == "1 checkpoint"
    rev1 = r1["steps"][6]
    assert rev1["who"] == {"role": "reviewer", "provider": "codex"} and rev1["seconds"] == 45.0
    assert "PR #42" in r1["steps"][7]["what"]

    # Round 2: changes asked for (stand_out, masked), launch (same round), failed review (stand_out, 2 findings)
    assert r2["steps"][0]["stand_out"] is True and r2["steps"][0]["who"] == {"role": "person", "provider": None}
    assert r2["steps"][1]["who"] == {"role": "lead", "provider": "codex"}
    assert r2["steps"][2]["stand_out"] is True and "2 findings" in r2["steps"][2]["what"]

    # Round 3: relaunch, merged
    assert r3["steps"][0]["who"] == {"role": "lead", "provider": "claude"}
    assert r3["steps"][1]["what"] == "Merged PR #42"


def test_timeline_caps_at_500_events_and_flags_older_events_not_shown(working):
    state_dir = working.root / ".factory" / "state"
    events = [{"at": "2026-12-19T09:00:00Z", "event": "launch",
               "state": {"attempts": [{"id": 1, "agent": "claude", "model": "claude-sonnet-4-5"}]}}]
    for i in range(599):
        events.append({"at": f"2026-12-19T10:{i // 60:02d}:{i % 60:02d}Z", "event": "checkpoint",
                       "state": {"last_checkpoint": {"done": [f"s{i}"], "next": "more"}}})
    _write_events(state_dir, TASK, events)
    tl = board.task_timeline(state_dir, TASK)
    assert tl["truncated"] is True
    assert "older events not shown" in (tl.get("notice") or "").lower()
    assert len(tl["rounds"]) == 1
    assert tl["rounds"][0]["steps"][0]["what"] == "500 checkpoints"
    assert tl["rounds"][0]["steps"][0]["folded"] is True


def test_timeline_handles_old_task_with_missing_fields_and_unknown_events(working):
    state_dir = working.root / ".factory" / "state"
    events = [
        "not valid json at all",
        {"at": "2026-12-19T10:00:00Z", "event": "some_unknown_legacy_event", "state": {}},
        {"at": "2026-12-19T10:01:00Z", "event": "launch", "state": {}},
        {"at": "2026-12-19T10:02:00Z", "event": "verify", "state": {}},
        {"event": "review", "state": {"reviews": [{}]}},
        {"at": "2026-12-19T10:03:00Z", "event": "merged", "state": {}},
    ]
    _write_events(state_dir, TASK, events)
    tl = board.task_timeline(state_dir, TASK)
    assert tl["truncated"] is False
    assert len(tl["rounds"]) == 1
    assert len(tl["rounds"][0]["steps"]) == 4


def test_timeline_route_requires_token_and_returns_timeline(live):
    url, token, state_dir = live
    _write_events(state_dir, TASK, [
        {"at": "2026-12-19T10:00:00Z", "event": "launch",
         "state": {"attempts": [{"id": 1, "agent": "claude", "model": "claude-sonnet-4-5"}]}},
    ])
    for headers, expected in [({}, 403), ({"X-Swfactory-Token": token}, 200)]:
        query = urllib.parse.urlencode({"task": TASK})
        request = urllib.request.Request(url + "api/timeline?" + query, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=5) as resp:
                status, data = resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            status, data = exc.code, None
        assert status == expected
    assert len(data["rounds"]) == 1
    assert data["rounds"][0]["steps"][0]["who"]["provider"] == "claude"


def test_page_has_the_timeline_section():
    page = board.page()
    assert "api/timeline?task=" in page and "X-Swfactory-Token" in page
    assert "Older events not shown" in page


def test_board_approve_with_a_critique_asks_then_confirms(live, project):  # noqa: F811
    url, token, state = live
    design_file = project.root / ".factory/changes/CHG-0012/design.md"
    design_file.write_text(design_file.read_text() + "\nOne more line.\n")
    digest = design_model.digest(design_file.read_text())
    critiques.start(state, "CHG-0012", digest)
    critiques.result(state, "CHG-0012", None, "blockers", ["no rollback path"])
    change = next(c for c in json.loads(get(url + "api/board")[1])["changes"] if c["id"] == "CHG-0012")
    assert change["critique"]["status"] == "reviewed" and change["critique"]["blockers"] == ["no rollback path"]
    assert "no rollback path" in " ".join(change["critique_warnings"])
    status, answer = post(url + "api/changes/approve", {"change": "CHG-0012"}, token)
    assert (status, answer["error"]["code"]) == (409, "critique_unconfirmed")
    assert "no rollback path" in " ".join(answer["error"]["details"])
    assert post(url + "api/changes/approve", {"change": "CHG-0012", "confirm": "yes"}, token)[0] == 400
    status, answer = post(url + "api/changes/approve", {"change": "CHG-0012", "confirm": True}, token)
    assert status == 200, answer
    assert "The design changed after its last critique" in board.page()


def test_a_running_critique_shows_on_the_change_row(working, home):
    folder = working.root / ".factory/changes/CHG-0013"
    folder.mkdir()
    valid = (working.root / ".factory/changes/CHG-0012/design.md").read_text().replace("CHG-0012", "CHG-0013")
    (folder / "design.md").write_text(valid)
    change = next(c for c in collect(working, home)["changes"] if c["id"] == "CHG-0013")
    assert change["critique"]["status"] == "none" and change["critique_warnings"] == []
    critiques.start(working.root / ".factory" / "state", "CHG-0013", design_model.digest(valid))
    change = next(c for c in collect(working, home)["changes"] if c["id"] == "CHG-0013")
    assert change["critique"]["status"] == "running"
    assert change["attention"]["text"] == "The design is ready, but its review is still running"


# --- Answering and discussing from the board (#183) -----------------------------------------------
SECRET = "password=hunter2xyz"


def reply_run(state, role="lead", agent_state="asking", subject=None, session="sess-1", **fields):
    run = runs.create(state, subject or {"kind": "task", "id": TASK}, role, "claude", "hi", str(state), "title")
    runs.update(state, run["id"], lambda r: r.update(agent_state=agent_state, session_id=session,
                                                     last_event_at="2026-12-20T10:00:00Z", **fields))
    return run["id"]


def test_the_reply_route_gives_the_text_to_the_agent_as_the_board(live, monkeypatch):
    url, token, state = live
    sent = []
    monkeypatch.setattr(board.replies, "send",
                        lambda *args: sent.append(args) or {"run": args[2], "mode": "restarted"})
    code, data = post(url + "api/runs/reply", {"run": "r-1", "text": f"use {SECRET}", "kind": "answer",
                                              "expect": {"event_at": "2026-12-20T10:00:00Z"}}, token)
    assert code == 200 and data["data"] == {"run": "r-1", "mode": "restarted"}
    [(root, _context, run_id, text, kind, by, expect)] = sent
    assert (root, run_id, text, kind, by, expect) == (state, "r-1", f"use {SECRET}", "answer", "board",
                                                      "2026-12-20T10:00:00Z")
    assert "hunter2xyz" not in json.dumps(data)
    assert post(url + "api/runs/reply", {"run": "r-1", "text": "x"}, "wrong")[0] == 403


def test_the_reply_route_hands_on_a_new_run_and_its_command(live, monkeypatch):
    url, token, _ = live
    monkeypatch.setattr(board.replies, "send", lambda *a: {"run": a[2], "mode": "new_run", "new_run": "r-2",
                                                            "command": "claude --resume x", "terminal": {"x": 1}})
    code, data = post(url + "api/runs/reply", {"run": "r-1", "text": "go on"}, token)
    assert code == 200 and data["data"] == {"run": "r-1", "mode": "new_run", "new_run": "r-2",
                                            "command": "claude --resume x"}


@pytest.mark.parametrize(("make", "status", "code"), [
    (dict(agent_state="working"), 409, "agent_busy"),
    (dict(agent_state="waiting"), 409, "needs_terminal"),
    (dict(role="reviewer"), 409, "role_not_replyable"),
    (dict(expect="2026-12-20T09:00:00Z"), 409, "reply_stale"),
    (dict(session=None), 409, "session_unknown"),
])
def test_the_reply_route_refuses_with_its_reason_and_sends_nothing(live, make, status, code):
    url, token, state = live
    make = dict(make)
    expect = make.pop("expect", None)
    run_id = reply_run(state, **make)
    set_liveness(state, run_id, "alive")
    body = {"run": run_id, "text": f"hello {SECRET}", "expect": {"event_at": expect or "2026-12-20T10:00:00Z"}}
    got, data = post(url + "api/runs/reply", body, token)
    assert (got, data["error"]["code"]) == (status, code)
    assert "hunter2xyz" not in json.dumps(data) and data["error"]["message"]
    after = runs.read(state, run_id)
    assert after["restarts"] == 0 and not after.get("replies")


def test_the_note_route_saves_a_note_for_the_lead_without_pausing_it(live, capsys):
    url, token, state = live
    cli(capsys, "task", "claim", TASK)
    code, data = post(url + "api/tasks/note", {"task": TASK, "text": f"use UTC {SECRET}"}, token)
    assert (code, data["data"]) == (200, {"task": TASK, "saved": True})
    assert "hunter2xyz" not in json.dumps(data)
    [note] = TaskStore(state).read_task(TASK)["notes"]
    assert (note["pause"], note["read"], note["text"].startswith("use UTC")) == (False, False, True)
    assert "hunter2xyz" not in note["text"]
    row = board_task(url)
    assert row["unread_notes"] == 1 and row["notes"][0]["text"] == note["text"]
    assert post(url + "api/tasks/note", {"task": TASK, "text": "x"}, "wrong")[0] == 403


@pytest.mark.parametrize(("body", "status", "code"), [
    ({"task": TASK, "text": "  \n"}, 400, "usage_error"),
    ({"task": TASK, "text": "x" * 4001}, 400, "usage_error"),
    ({"task": TASK, "text": "a\x00b"}, 400, "usage_error"),
    ({"task": TASK}, 400, "usage_error"),
    ({"text": "hi"}, 400, "usage_error"),
    ({"task": "CHG-99.1", "text": "hi"}, 404, "task_not_found"),
])
def test_the_note_route_refuses_bad_requests_and_saves_nothing(live, capsys, body, status, code):
    url, token, state = live
    cli(capsys, "task", "claim", TASK)
    got, data = post(url + "api/tasks/note", body, token)
    assert (got, data["error"]["code"]) == (status, code)
    assert "hunter2" not in json.dumps(data)
    assert not TaskStore(state).read_task(TASK)["notes"]


def test_the_reply_route_refuses_bad_requests_and_old_launchers(live, monkeypatch):
    url, token, state = live
    run_id = reply_run(state)
    set_liveness(state, run_id, "alive")
    for body in ({"run": run_id}, {"run": run_id, "text": "   "}, {"run": run_id, "text": "x" * 4001},
                 {"run": run_id, "text": "a\x07b"}, {"run": run_id, "text": "hi", "kind": "changes"},
                 {"run": run_id, "text": "hi", "expect": {"event_at": 5}}, {"text": "hi"}):
        got, data = post(url + "api/runs/reply", body, token)
        assert (got, data["error"]["code"]) == (400, "usage_error"), body
    assert post(url + "api/runs/reply", {"run": "CHG-99.1-lead-1", "text": "hi"}, token)[0] == 404
    monkeypatch.setattr(board.launcher, "control", lambda *a, **k: {"ok": False, "error": "unknown command 'reply'"})
    got, data = post(url + "api/runs/reply", {"run": run_id, "text": "hi"}, token)
    assert (got, data["error"]["code"]) == (409, "reply_unsupported")


@pytest.mark.parametrize("role", ["lead", "designer"])
def test_a_question_answered_from_the_board_reaches_the_agent(live, tmp_path, role):
    from launcher_support import resumed_argv, start_waiting_agent
    from test_replies import stop

    url, token, state = live
    run_id = reply_run(state, role, session=None)
    seen = tmp_path / "seen.json"
    wrapper = start_waiting_agent(state, run_id, FAKE_AGENT_OUT=str(seen))
    try:
        first = wait_for(lambda: (r := runs.read(state, run_id)) and r["child"] and r["control"] and r, what="start")
        runs.update(state, run_id, lambda r: r.update(agent_state="asking", last_event_at="2026-12-20T10:00:00Z",
                                                      session_id=first.get("session_id") or "sess-1"))
        body = {"run": run_id, "text": f"the second one\nplease {SECRET}", "kind": "answer",
                "expect": {"event_at": "2026-12-20T10:00:00Z"}}
        code, data = post(url + "api/runs/reply", body, token)
        assert code == 200 and data["data"] == {"run": run_id, "mode": "restarted"}
        argv = without_hooks(wait_for(lambda: resumed_argv(seen), what="the resumed agent"))
        assert "the second one\nplease " + SECRET in argv[-1] and "The person answers from the board" in argv[-1]
        after = runs.read(state, run_id)
        assert after["restarts"] == 1 and [r["by"] for r in after["replies"]] == ["board"]
        assert "hunter2xyz" not in (state / "runs" / f"{run_id}.json").read_text(encoding="utf-8")
        # the same old question again: it moved on
        again, refused = post(url + "api/runs/reply", {**body, "text": "again"}, token)
        assert again == 409 and refused["error"]["code"] in ("agent_busy", "reply_stale")
    finally:
        stop(state, wrapper, run_id)


def test_the_rows_say_whether_an_agent_can_be_answered_and_the_event_to_expect(working, home, capsys):
    state = working.root / ".factory" / "state"
    lead = lead_run(working)
    runs.update(state, lead, lambda r: r.update(agent_state="asking", session_id="s1",
                                                last_event_at="2026-12-20T10:00:00Z"))
    agent = task_in(collect(working, home))["runs"][0]
    assert (agent["can_reply"], agent["event_at"], agent["state"]) == (True, "2026-12-20T10:00:00Z", "asking")
    runs.update(state, lead, lambda r: r.update(agent_state="idle"))
    assert task_in(collect(working, home))["runs"][0]["can_reply"] is True
    for busy in ("working", "waiting", "limited"):  # nothing to expect, so a busy agent's events do not move the page
        runs.update(state, lead, lambda r, busy=busy: r.update(agent_state=busy, last_event_at="2026-12-20T10:00:09Z"))
        agent = task_in(collect(working, home))["runs"][0]
        assert (agent["can_reply"], agent["event_at"]) == (False, None)
    runs.update(state, lead, lambda r: r.update(agent_state="asking", session_id=None))
    assert task_in(collect(working, home))["runs"][0]["can_reply"] is False  # no session to resume
    assert "hunter2xyz" not in json.dumps(collect(working, home))


def test_the_designer_of_an_idea_and_of_a_change_can_be_answered_also_after_it_ended(working, home, capsys):
    state, run = design_with_designer(working, capsys)
    set_liveness(state, run, "alive")
    runs.update(state, run, lambda r: r.update(agent_state="asking", session_id="s1", question="Which one?",
                                               last_event_at="2026-12-20T10:00:00Z"))
    [idea] = collect(working, home)["ideas"]
    agent = idea["agent"]
    assert (agent["can_reply"], agent["event_at"], agent["role"], agent["provider"]) == (
        True, "2026-12-20T10:00:00Z", "designer", "codex")
    change = cli(capsys, "design", "register", "--slug", "room-capacity", "--idea", "I-1")[1]["data"]["change"]
    found = next(c for c in collect(working, home)["changes"] if c["id"] == change)
    assert found["agent"]["run"] == run and found["agent"]["can_reply"] is True
    runs.update(state, run, lambda r: r.update(agent_state="idle"))  # it did not ask: the person can still talk
    assert next(c for c in collect(working, home)["changes"] if c["id"] == change)["agent"]["can_reply"] is True
    set_liveness(state, run, "finished")  # ended with a known session: resumed in a new run
    found = next(c for c in collect(working, home)["changes"] if c["id"] == change)
    assert (found["agent"]["active"], found["agent"]["can_reply"]) == (False, True)
    runs.update(state, run, lambda r: r.update(session_id=None))
    assert next(c for c in collect(working, home)["changes"] if c["id"] == change)["agent"]["can_reply"] is False


def test_the_conversation_route_serves_a_designers_run(live, tmp_path):
    url, token, state = live
    transcript = tmp_path / "designer.jsonl"
    transcript.write_text(json.dumps({"type": "assistant", "timestamp": "2026-10-28T10:00:01Z", "message": {
        "role": "assistant", "model": "m", "content": [{"type": "text", "text": "SQLite is enough here"}]}}) + "\n",
        encoding="utf-8")
    run_id = reply_run(state, "designer", subject={"kind": "idea", "id": "I-1"}, transcript_path=str(transcript))
    request = urllib.request.Request(url + f"api/conversation?run={run_id}", headers={board.TOKEN_HEADER: token})
    with urllib.request.urlopen(request, timeout=10) as answer:
        assert [e["text"] for e in json.loads(answer.read())["entries"]] == ["SQLite is enough here"]


def test_the_page_has_the_composer_and_the_designer_talk():
    page = board.page()
    assert "api/runs/reply" in page and "REPLY_TIMEOUT_MS" in page and "Ctrl+Enter sends" in page
    for words in ("is reading", "This question is no longer open — the agent already moved on",
                  "Waiting for a permission in its terminal. Answer it there — the board cannot approve permissions.",
                  "is working — wait until it finishes its turn", "Message the designer", "function designerTalk"):
        assert words in page, words


COMPOSER_JS = Path(__file__).parent / "fixtures" / "board"


def composer_page(tmp_path, name):
    """Run a composer check of tests/fixtures/board/<name>.js (JavaScript that throws when wrong) in the page."""
    prelude = (COMPOSER_JS / "composer_prelude.js").read_text(encoding="utf-8")
    run_page(tmp_path, prelude + (COMPOSER_JS / f"{name}.js").read_text(encoding="utf-8"), token="t")


def test_page_composer_states(tmp_path):
    composer_page(tmp_path, "composer_states")


def test_page_summarises_the_design_and_builds_requests_item_by_item(tmp_path):
    composer_page(tmp_path, "composer_summary")


def test_page_message_the_lead_box_is_a_reply_a_note_or_the_terminal(tmp_path):
    composer_page(tmp_path, "composer_note")


def test_page_sends_the_reply_with_its_expect_and_shows_sent_on_a_slow_answer(tmp_path):
    composer_page(tmp_path, "composer_send")
def _scanning_view(mode, count, blocked=None):
    new = [{"number": n, "rule": "py/xss", "severity": "high", "path": "a.py", "line": n,
            "url": f"https://github.com/o/r/security/code-scanning/{n}", "message": ""} for n in range(1, count + 1)]
    return {"mode": mode, "status": "alerts" if count else "ok", "count": count, "new": new,
            "blocked": mode == "block" and count > 0 if blocked is None else blocked,
            "url": "https://github.com/o/r/security/code-scanning?query=pr%3A7"}


def _to_merge(working, home, monkeypatch, view):
    store = TaskStore(working.root / ".factory" / "state")
    store.update_task(TASK, lambda s: {
        **s, "state": "to_merge", "published_at": "2026-10-01T10:00:00Z",
        "pull_request": {"number": 7, "url": "https://example.test/pr/7"}}, "x")
    calls = []
    monkeypatch.setattr(board.tasks, "ci_status", lambda record, ctx: {"status": "passed", "failed": [], "pending": []})
    monkeypatch.setattr(board.tasks, "code_scanning_status", lambda record, ctx: calls.append(1) or view)
    board._ci_cache.clear()
    board._scan_cache.clear()
    return calls


def test_warn_keeps_the_card_ready_to_merge_and_carries_the_alerts(working, home, monkeypatch):
    _to_merge(working, home, monkeypatch, _scanning_view("warn", 2))
    task = task_in(collect(working, home))
    assert task["attention"]["kind"] == "ready_to_merge"
    assert task["code_scanning"]["count"] == 2 and task["code_scanning"]["new"][0]["rule"] == "py/xss"


def test_block_makes_the_card_say_auto_merge_stopped(working, home, monkeypatch):
    _to_merge(working, home, monkeypatch, _scanning_view("block", 3))
    task = task_in(collect(working, home))
    assert task["attention"]["kind"] == "code_scanning_blocked"
    assert task["attention"]["text"] == "Auto-merge stopped: 3 new code scanning alerts on PR #7"


def test_a_failed_ci_comes_before_blocked_scanning(working, home, monkeypatch):
    _to_merge(working, home, monkeypatch, _scanning_view("block", 1))
    failed = {"status": "failed", "failed": ["t"], "pending": []}
    monkeypatch.setattr(board.tasks, "ci_status", lambda record, ctx: failed)
    board._ci_cache.clear()
    assert task_in(collect(working, home))["attention"]["kind"] == "ci_failed"


def test_unreadable_or_off_scanning_adds_nothing_to_the_card(working, home, monkeypatch):
    view = {"mode": "block", "status": "unavailable", "why": "no_permission", "count": 0, "new": [], "blocked": False}
    _to_merge(working, home, monkeypatch, view)
    task = task_in(collect(working, home))
    assert task["attention"]["kind"] == "ready_to_merge"
    _to_merge(working, home, monkeypatch, None)
    board._scan_cache.clear()
    assert task_in(collect(working, home))["code_scanning"] is None


def test_the_scanning_answer_is_cached_like_the_ci(working, home, monkeypatch):
    calls = _to_merge(working, home, monkeypatch, _scanning_view("warn", 1))
    collect(working, home)
    collect(working, home)
    assert len(calls) == 1


def test_the_page_shows_the_alerts_and_the_stop():
    page = board.page()
    assert "scanBox" in page and "View all" in page and "Auto-merge stopped" in page
    assert "Code scanning: pending" in page
    assert "new code scanning alert" in page and ".innerHTML" not in page


def test_pending_scanning_keeps_card_ready_and_carries_pending_status(working, home, monkeypatch):
    view = {"mode": "block", "status": "pending", "count": 0, "new": [], "blocked": False}
    _to_merge(working, home, monkeypatch, view)
    task = task_in(collect(working, home))
    assert task["attention"]["kind"] == "ready_to_merge"
    assert task["code_scanning"]["status"] == "pending"


def board_ctx(repo):
    return tasks.Context(repo.root, TaskStore(repo.root / ".factory" / "state"))


def test_recover_and_unblock_are_board_actions_and_the_page_explains_first(working):
    for route in (board.RECOVER_TASK, board.UNBLOCK_TASK):
        assert route in board.ACTIONS
    page = board.page()
    for text in ("api/tasks/recover", "api/tasks/unblock", "What will happen:", "Recover task", "Unblock task",
                 "preview: true", "providerForm(values, false)", "agent: values.agent"):
        assert text in page
    assert "Copy command" not in page  # the button that copied `/factory-status recover` is Recover now


def test_the_recover_preview_changes_nothing(working, fake_orca):
    store = TaskStore(working.root / ".factory" / "state")
    set_liveness(store.root, lead_run(working), "finished")  # the lead stopped; the task is not yet `interrupted`
    before = state_files(working)
    data, _ = board.act(board.RECOVER_TASK, {"task": TASK, "preview": True}, board_ctx(working))
    assert data["liveness"] == "finished" and data["refusal"] is None and data["needs_replace"] is False
    steps = " ".join(data["steps"])
    assert "attempt 2" in steps and "Stop the previous agent" not in steps
    assert store.read_task(TASK)["state"] == "in_progress" and len(store.read_task(TASK)["attempts"]) == 1
    assert state_files(working) == before
    assert len(orca_calls(fake_orca, "terminal create")) == 1  # nothing launched


def test_recover_from_the_board_opens_a_new_attempt_and_launches_a_lead(working, fake_orca):
    store = TaskStore(working.root / ".factory" / "state")
    set_liveness(store.root, lead_run(working), "finished")
    data, _ = board.act(board.RECOVER_TASK, {"task": TASK}, board_ctx(working))
    assert data["state"] == "in_progress" and data["attempt"] == 2 and data["launch"]["agent"] == "claude"
    record = store.read_task(TASK)
    assert [a["result"] for a in record["attempts"]] == ["interrupted", None]
    assert record["attempts"][-1]["agent"] == "claude"
    assert len(orca_calls(fake_orca, "terminal create")) == 2


def test_recover_from_the_board_with_another_agent_launches_and_records_it(working, fake_orca):
    store = TaskStore(working.root / ".factory" / "state")
    set_liveness(store.root, lead_run(working), "finished")
    ctx = board_ctx(working)
    preview, _ = board.act(board.RECOVER_TASK, {"task": TASK, "preview": True, "agent": "codex"}, ctx)
    assert "Start a new codex agent" in " ".join(preview["steps"])
    data, _ = board.act(board.RECOVER_TASK, {"task": TASK, "agent": "codex"}, ctx)
    assert data["state"] == "in_progress" and data["attempt"] == 2 and data["launch"]["agent"] == "codex"
    record = store.read_task(TASK)
    assert record["attempts"][-1]["agent"] == "codex"
    created = orca_calls(fake_orca, "terminal create")
    assert len(created) == 2
    assert runs.read(store.root, data["launch"]["run"])["provider"] == "codex"


def test_recover_from_the_board_refuses_an_unknown_agent(working):
    store = TaskStore(working.root / ".factory" / "state")
    set_liveness(store.root, lead_run(working), "finished")
    ctx = board_ctx(working)
    for payload in ({"task": TASK, "preview": True, "agent": "bogus"}, {"task": TASK, "agent": "bogus"}):
        with pytest.raises(board.FactoryError) as refused:
            board.act(board.RECOVER_TASK, payload, ctx)
        assert refused.value.code == "usage_error" and "bogus" in refused.value.message
    assert len(store.read_task(TASK)["attempts"]) == 1


def test_recover_a_live_lead_needs_replace(working):
    store = TaskStore(working.root / ".factory" / "state")
    ctx = board_ctx(working)
    preview, _ = board.act(board.RECOVER_TASK, {"task": TASK, "preview": True}, ctx)
    assert preview["needs_replace"] is True and "will be stopped" in preview["steps"][0]
    with pytest.raises(board.FactoryError) as refused:
        board.act(board.RECOVER_TASK, {"task": TASK}, ctx)
    assert refused.value.code == "session_alive" and "--replace" in refused.value.message
    assert len(store.read_task(TASK)["attempts"]) == 1
    with pytest.raises(board.FactoryError) as bad:
        board.act(board.RECOVER_TASK, {"task": TASK, "replace": "yes"}, ctx)
    assert bad.value.code == "usage_error"


def test_the_recover_preview_names_a_missing_workspace(working):
    set_liveness(working.root / ".factory" / "state", lead_run(working), "finished")
    record = TaskStore(working.root / ".factory" / "state").read_task(TASK)
    shutil.rmtree(task_context.workspace_path(record), ignore_errors=True)
    data, _ = board.act(board.RECOVER_TASK, {"task": TASK, "preview": True}, board_ctx(working))
    assert data["refusal"]["code"] == "workspace_missing"
    with pytest.raises(board.FactoryError) as refused:
        board.act(board.RECOVER_TASK, {"task": TASK}, board_ctx(working))
    assert refused.value.code == "workspace_missing"


def test_the_unblock_preview_changes_nothing_and_unblock_calls_the_cli_code(working, capsys):
    store = TaskStore(working.root / ".factory" / "state")
    ctx = board_ctx(working)
    with pytest.raises(board.FactoryError) as running:  # not blocked: nothing to explain
        board.act(board.UNBLOCK_TASK, {"task": TASK, "preview": True}, ctx)
    assert running.value.code == "invalid_transition"
    cli(capsys, "task", "block", TASK, "--reason", "waiting for the API key")
    before = state_files(working)
    data, _ = board.act(board.UNBLOCK_TASK, {"task": TASK, "preview": True}, ctx)
    assert (data["blocked_reason"], data["returns_to"]) == ("waiting for the API key", "in_progress")
    assert data["refusal"] is None
    assert data["steps"][0] == "Return the task to 'in_progress'." and "Nothing is launched" in data["steps"][-1]
    assert state_files(working) == before
    data, _ = board.act(board.UNBLOCK_TASK, {"task": TASK}, ctx)
    assert data == {"task": TASK, "state": "in_progress"} and store.read_task(TASK)["blocked_reason"] is None


def test_unblock_is_refused_while_the_design_is_not_approved(working, capsys):
    cli(capsys, "task", "block", TASK, "--reason", "stuck")
    design_file = working.root / ".factory/changes/CHG-0012/design.md"
    design_file.write_text(design_file.read_text() + "\nOne more note.\n")
    ctx = board_ctx(working)
    data, _ = board.act(board.UNBLOCK_TASK, {"task": TASK, "preview": True}, ctx)
    assert data["refusal"]["code"] == "approval_not_valid"
    with pytest.raises(board.FactoryError) as refused:
        board.act(board.UNBLOCK_TASK, {"task": TASK}, ctx)
    assert refused.value.code == "approval_not_valid"



# --- Ask the designer for changes -----------------------------------------------------------------


def awaiting_designer(live, project, **fields):  # noqa: F811
    """CHG-0012 waits for approval and was designed from idea I-1 by an idle designer: (url, token, state, run)."""
    url, token, state = live
    design_file = project.root / ".factory/changes/CHG-0012/design.md"
    design_file.write_text(design_file.read_text() + "\nOne more line.\n")
    holder = {"CHG-0012": {"idea": "I-1", "agent": "claude"}}
    planning._update(state, lambda data: data.__setitem__("designers", holder))
    run = reply_run(state, "designer", "idle", {"kind": "idea", "id": "I-1"}, **fields)
    set_liveness(state, run, "alive")
    return url, token, state, run


def change_row(url):
    return next(c for c in json.loads(get(url + "api/board")[1])["changes"] if c["id"] == "CHG-0012")


def test_ask_for_changes_reaches_the_designer_and_approve_waits_for_it(live, project, monkeypatch):  # noqa: F811
    url, token, state, run = awaiting_designer(live, project)
    sent = []
    monkeypatch.setattr(planning.replies, "send",
                        lambda *args: sent.append(args) or {"run": args[2], "mode": "restarted"})
    assert change_row(url)["revising"] is False
    code, data = post(url + "api/changes/request-changes", {"change": "chg-0012", "text": f"drop the cache {SECRET}",
                                                            "expect": {"event_at": "2026-12-20T10:00:00Z"}}, token)
    assert code == 200 and data["data"] == {"change": "CHG-0012", "run": run, "mode": "restarted"}
    assert "hunter2xyz" not in json.dumps(data)
    [(root, _context, run_id, text, kind, by, expect)] = sent
    assert (root, run_id, text, kind, by, expect) == (state, run, f"drop the cache {SECRET}", "changes", "board",
                                                      "2026-12-20T10:00:00Z")
    stored = planning.read(state)["designers"]["CHG-0012"]
    assert stored["idea"] == "I-1" and stored["revising"]["run"] == run and "hunter2xyz" not in json.dumps(stored)
    # the resumed agent starts working: revising shows, and approve is refused until its turn ends
    runs.update(state, run, lambda r: r.update(agent_state="working", last_event="userpromptsubmit"))
    row = change_row(url)
    assert row["revising"] is True and row["attention"] is None  # not the person's turn: the row is not amber
    status, answer = post(url + "api/changes/approve", {"change": "CHG-0012"}, token)
    assert (status, answer["error"]["code"]) == (409, "design_revising")
    runs.update(state, run, lambda r: r.update(agent_state="idle", last_event="stop",
                                               last_event_at="2999-01-01T00:00:00Z"))
    row = change_row(url)
    assert row["revising"] is False and row["attention"] is not None  # the person's turn again
    status, answer = post(url + "api/changes/approve", {"change": "CHG-0012"}, token)
    assert status == 200, answer


def test_revising_ends_when_the_designer_ends_or_crashes(live, project, monkeypatch):  # noqa: F811
    url, _, state, run = awaiting_designer(live, project)
    monkeypatch.setattr(planning.replies, "send", lambda *args: {"run": args[2], "mode": "restarted"})
    planning.request_changes("CHG-0012", "x", False, tasks.Context(project.root, TaskStore(state)))
    runs.update(state, run, lambda r: r.update(agent_state="working"))
    assert planning.revising(state, "CHG-0012")
    runs.update(state, run, lambda r: r.update(agent_state="asking", last_event="stop",
                                               last_event_at="2999-01-01T00:00:00Z"))
    assert planning.revising(state, "CHG-0012") is None  # it asks the person something: its turn ended
    runs.update(state, run, lambda r: r.update(agent_state="working"))
    assert planning.revising(state, "CHG-0012")
    set_liveness(state, run, "finished")  # the launcher died mid-revision
    assert planning.revising(state, "CHG-0012") is None and change_row(url)["revising"] is False
    # idle since before the request: it has not started yet, for a while only; a restart's sessionend is no end
    set_liveness(state, run, "alive")
    runs.update(state, run, lambda r: r.update(agent_state="idle", last_event="sessionend",
                                               last_event_at="2999-01-01T00:00:00Z"))
    assert planning.revising(state, "CHG-0012")
    monkeypatch.setattr(planning, "REVISING_GRACE", -1)
    assert planning.revising(state, "CHG-0012") is None


def test_ask_for_changes_refuses_with_its_reason_and_echoes_nothing(live, project, monkeypatch):  # noqa: F811
    url, token, state, run = awaiting_designer(live, project)
    ask = lambda body: post(url + "api/changes/request-changes", body, token)  # noqa: E731
    for body in ({"change": "CHG-0012"}, {"text": "x"}, {"change": "CHG-0012", "text": "  "},
                 {"change": "CHG-0012", "text": "x" * 4001}, {"change": "CHG-0012", "text": "x", "fresh": "yes"},
                 {"change": "CHG-0012", "text": "x", "expect": {"event_at": 5}}):
        got, data = ask(body)
        assert (got, data["error"]["code"]) == (400, "usage_error"), body
    assert post(url + "api/changes/request-changes", {"change": "CHG-0012", "text": "x"}, "wrong")[0] == 403
    got, data = ask({"change": "CHG-0099", "text": f"x {SECRET}"})
    assert (got, data["error"]["code"]) == (404, "change_not_found") and "hunter2xyz" not in json.dumps(data)
    planning._update(state, lambda d: d.__setitem__("designers", {}))  # designed in a terminal
    got, data = ask({"change": "CHG-0012", "text": f"x {SECRET}"})
    assert (got, data["error"]["code"]) == (409, "no_designer") and "hunter2xyz" not in json.dumps(data)
    (project.root / ".factory/changes/CHG-0012/rejection.json").write_text("{}")
    assert ask({"change": "CHG-0012", "text": "x"})[1]["error"]["code"] == "change_rejected"


def test_ask_for_changes_to_a_busy_designer_marks_nothing(live, project):  # noqa: F811
    url, token, state, run = awaiting_designer(live, project)
    runs.update(state, run, lambda r: r.update(agent_state="working"))
    got, data = post(url + "api/changes/request-changes", {"change": "CHG-0012", "text": "x"}, token)
    assert (got, data["error"]["code"]) == (409, "agent_busy")
    assert "revising" not in planning.read(state)["designers"]["CHG-0012"]


def test_fresh_starts_a_new_designer_only_when_there_is_no_session(live, project, monkeypatch):  # noqa: F811
    url, token, state, run = awaiting_designer(live, project, session=None)
    started = []

    def start(root, subject, role, provider, prompt, cwd, title, model, effort, where, **kw):
        record = runs.create(root, subject, role, provider, prompt, cwd, title)
        started.append((subject, role, prompt))
        return record

    monkeypatch.setattr(planning.spawn, "start", start)
    monkeypatch.setattr(planning.task_context, "opener", lambda ctx, prefer=None: None)
    body = {"change": "CHG-0012", "text": f"fewer tasks {SECRET}"}
    got, data = post(url + "api/changes/request-changes", body, token)
    assert (got, data["error"]["code"]) == (409, "session_unknown") and not started
    got, data = post(url + "api/changes/request-changes", {**body, "fresh": True}, token)
    assert got == 200 and data["data"]["mode"] == "new_run" and data["data"]["new_run"] != run, data
    assert started == [({"kind": "idea", "id": "I-1"}, "designer",
                        "/factory-design revise CHG-0012: the person asks for changes before approving: "
                        + body["text"])]
    new = runs.read(state, data["data"]["new_run"])
    assert "hunter2xyz" not in json.dumps(new) and "fewer tasks" in new["prompt"]
    assert planning.read(state)["designers"]["CHG-0012"]["revising"]["run"] == data["data"]["new_run"]
    assert "hunter2xyz" not in (state / "planning.json").read_text()


def test_the_cli_approve_waits_for_a_revising_designer_too(live, project, capsys, monkeypatch):  # noqa: F811
    _, _, state, run = awaiting_designer(live, project)
    monkeypatch.setattr(planning.replies, "send", lambda *args: {"run": args[2], "mode": "restarted"})
    planning.request_changes("CHG-0012", "x", False, tasks.Context(project.root, TaskStore(state)))
    runs.update(state, run, lambda r: r.update(agent_state="working"))
    code, out = cli(capsys, "design", "approve", "CHG-0012", "--message", "approve CHG-0012")
    assert code == 3 and out["error"]["code"] == "design_revising"


def test_the_page_asks_for_changes_and_waits_for_the_designer(tmp_path):
    page = board.page()
    assert "api/changes/request-changes" in page and "Ask for changes" in page and "Designer is revising…" in page
    composer_page(tmp_path, "composer_changes")


def test_cleanup_is_a_board_action_and_the_page_explains_first():
    assert board.CLEANUP_TASK in board.ACTIONS
    page = board.page()
    for text in ("api/tasks/cleanup", "Clean up", "These ignored files will be deleted", "Remove workspace",
                 "can_cleanup", "cleanupDialog"):
        assert text in page
    assert "ignore_hook_failure" not in page


def test_a_merged_task_with_its_workspace_can_be_cleaned_up_from_the_board(finished, home, capsys):  # noqa: F811
    assert task_in(collect(finished["repo"], home))["can_cleanup"] is False  # not merged yet
    subprocess.run(["git", "-C", str(finished["repo"].root), "merge", "-q", "--no-ff", "-m", "merge",
                    TaskStore(finished["repo"].root / ".factory" / "state").read_task(TASK)["workspace"]["branch"]],
                   check=True)
    cli(capsys, "status")  # records the merge
    assert task_in(collect(finished["repo"], home))["can_cleanup"] is True
    cli(capsys, "task", "cleanup", TASK)
    assert task_in(collect(finished["repo"], home))["can_cleanup"] is False


def test_board_rows_name_the_failed_local_checks_until_they_pass(working, home):
    store = TaskStore(working.root / ".factory" / "state")

    def runs_of(status):
        store.update_task(TASK, lambda s: {**s, "verification_runs": [
            {"id": "check:test", "status": status, "commit": "x", "evidence": "e"},
            {"id": "ac:AC-01", "status": "passed", "commit": "x", "evidence": "e"}]}, "x")
        return task_in(collect(working, home))["checks_failed"]

    assert runs_of("failed") == ["test"]
    assert runs_of("passed") == []


def test_no_finished_words_for_a_published_task_while_it_verifies():
    row = {"state": "to_merge", "reason": "", "pull_request": None, "broken_link": False, "liveness": None,
           "design_changed": False, "needs_you": False, "next_step": "publish it"}
    assert board._attention(row)["text"].startswith("Finished")
    assert board._attention({**row, "verify_lock": {"state": "running"}}) is None


def test_page_shows_one_local_checks_line_and_never_finished_meanwhile(tmp_path):
    run_page(tmp_path, """
const base = { id: "CHG-0007-01", change: "CHG-0007", title: "t", state: "in_progress", column: "in_progress",
  agent: "claude", last_checkpoint: { done: ["wrote tests"], at: "2026-10-01T10:00:00Z" }, checks_failed: [],
  runs: [{ run: "r", role: "lead", state: "idle", active: true, provider: "claude" }], acceptance: {} };
const expect = (task, text) => {
  const got = activityOf({ ...base, ...task }).text;
  if (got !== text) throw new Error(got + " != " + text);
};
expect({}, "wrote tests");
expect({ checks_failed: ["test", "lint"] }, "Local checks failed: test, lint");
const queued = { state: "queued", position: 2, behind: "CHG-7.2", eta_seconds: 720 };
expect({ verify_lock: queued, checks_failed: ["test"] },
  "Local checks: waiting, 2nd after 7.2, starts in ~12 min");
expect({ verify_lock: { state: "queued", position: 1 } }, "Local checks: waiting, next");
const running = { state: "running", step: "test", elapsed_seconds: 480, expected_seconds: 1200 };
expect({ verify_lock: running }, "Local checks: running test, 8 of ~20 min");
expect({ verify_lock: { ...running, elapsed_seconds: 1500 } }, "Local checks: running test, 25 min, usually ~20");
expect({ verify_lock: { state: "running", step: "test", elapsed_seconds: 0 } }, "Local checks: running test");
expect({ verify_lock: { state: "running" }, state: "in_review" }, "Local checks: running");
expect({ verify_lock: running, state: "to_merge" }, "Local checks: running test, 8 of ~20 min");
Element.prototype.cloneNode = function () { return new Element(this.tag); };
const shown = (task) => card({ ...base, ...task }).textContent;
if (!shown({}).includes("Finished")) throw new Error("idle lead: " + shown({}));
const busy = shown({ verify_lock: running });
if (busy.includes("Finished") || busy.split("Local checks").length !== 2) throw new Error(busy);
""")


def test_board_row_and_page_show_reviewer_and_why(working, tmp_path, capsys):
    (working.root / ".factory/config.toml").write_text('[agents]\nreviewer = "antigravity"\n')
    snap = board.collect(board_ctx(working), tmp_path)
    row = next(t for t in snap["tasks"] if t["id"] == TASK)
    assert row["review_agent"] == {
        "agent": "claude", "source": "chosen", "config": "antigravity",
        "why": "chosen at launch; config says Antigravity",
    }

    run_page(tmp_path, """
const base = { id: "CHG-0007-01", change: "CHG-0007", title: "t", state: "in_review", column: "in_review",
  agent: "antigravity", reviewer: "claude", checks_failed: [], runs: [], acceptance: {} };
Element.prototype.cloneNode = function () { return new Element(this.tag); };
const chosen = card({ ...base, review_agent: { agent: "claude", source: "chosen", config: "antigravity",
  why: "chosen at launch; config says Antigravity" } }).textContent;
if (!chosen.includes("Reviewed by Claude (chosen at launch; config says Antigravity)")) throw new Error(chosen);
const fromCfg = card({ ...base, reviewer: "antigravity",
  review_agent: { agent: "antigravity", source: "config", config: "antigravity",
  why: "configured in [agents] reviewer" } }).textContent;
if (!fromCfg.includes("Reviewed by Antigravity") || fromCfg.includes("configured in")) throw new Error(fromCfg);
""")


def test_account_error_shows_agent_account_attention_and_continue_with_another_agent(working, home, tmp_path):
    hook(working, "StopFailure", error="oauth_org_not_allowed", last_assistant_message="Org not allowed")
    task = task_in(collect(working, home))
    assert task["needs_you"] is True
    assert task["attention"] == {
        "kind": "agent_account",
        "text": "Claude cannot use your account: Org not allowed. Fix the account, or continue with another agent",
    }

    run_page(tmp_path, """
data = { providers: { installed: ["claude", "codex"], configured: {} }, changes: [], tasks: [] };
const t = { id: "CHG-0007-01", change: "CHG-0007", title: "t", state: "in_progress", column: "in_progress",
  agent: "claude", needs_you: true, checks_failed: [], acceptance: {},
  attention: { kind: "agent_account",
    text: "Claude cannot use your account: Org not allowed. Fix the account, or continue with another agent" },
  runs: [{ run: "r-1", role: "lead", state: "error", error_kind: "account", active: true, provider: "claude",
    detail: "Org not allowed" }] };
Element.prototype.cloneNode = function () { return new Element(this.tag); };
Element.prototype.showModal = () => {};
Element.prototype.close = () => {};
Element.prototype.querySelector = () => null;
Element.prototype.addEventListener = function (ev, fn) { (this._on || (this._on = {}))[ev] = fn; };
const el = card(t);
if (!el.className.includes("amber")) throw new Error("expected amber card: " + el.className);
const findButtons = (n) => !n || typeof n === "string" ? []
  : (n.tag === "BUTTON" ? [n] : []).concat(...n.children.map(findButtons));
const btns = findButtons(el);
if (!btns.some((b) => b.textContent === "Continue with another agent")) {
  throw new Error("missing button: " + btns.map((b) => b.textContent).join(", "));
}
const btn = btns.find((b) => b.textContent === "Continue with another agent");
let posted = null;
postAction = (route, body) => {
  posted = { route, body };
  return Promise.resolve({ data: { needs_replace: true, steps: ["s"] } });
};
btn._on.click({ stopPropagation() {} });
if (!posted || posted.route !== "api/tasks/recover" || posted.body.agent !== "codex") {
  throw new Error("unexpected recover preview: " + JSON.stringify(posted));
}
""", token="tok")


def test_board_keeps_merge_warnings_and_dismisses_them(finished, home, capsys):  # noqa: F811
    from swfactory import config

    # Set cleanup = "always" and leave an uncommitted file so merge produces a warning.
    cfg_path = finished["repo"].root / ".factory" / "config.toml"
    cfg_path.write_text(cfg_path.read_text(encoding="utf-8") + '\n[git]\ncleanup = "always"\n', encoding="utf-8")
    config.load_config.cache_clear() if hasattr(config.load_config, "cache_clear") else None
    (finished["workspace"] / "notes.txt").write_text("not committed\n")
    branch = TaskStore(finished["repo"].root / ".factory" / "state").read_task(TASK)["workspace"]["branch"]
    subprocess.run(["git", "-C", str(finished["repo"].root), "merge", "-q", "--no-ff", "-m", "merge", branch],
                   check=True)
    ctx = tasks.Context(finished["repo"].root, TaskStore(finished["repo"].root / ".factory" / "state"))
    tasks.record_merges(ctx)
    row = task_in(collect(finished["repo"], home))
    assert any("was kept" in w for w in row["merge_warnings"])
    assert board.DISMISS_MERGE_WARNINGS in board.ACTIONS
    board.act(board.DISMISS_MERGE_WARNINGS, {"task": TASK}, ctx)
    assert task_in(collect(finished["repo"], home))["merge_warnings"] == []
    assert "api/tasks/dismiss-merge-warnings" in board.page()


def test_blocked_card_shows_stopped_suggestion_and_single_action(working, home, tmp_path):
    store = TaskStore(working.root / ".factory" / "state")
    store.update_task(TASK, lambda s: {**s, "state": "blocked", "blocked_reason": "missing dependency CHG-0006",
                                       "blocked_from": "in_progress", "blocked_suggestion": "continue"}, "block")
    task = task_in(collect(working, home))
    assert task["attention"] == {
        "kind": "blocked",
        "text": "Stopped: missing dependency CHG-0006",
        "suggestion": "continue",
    }

    store.update_task(TASK, lambda s: {**{k: v for k, v in s.items() if k != "blocked_suggestion"},
                                       "blocked_reason": "needs API key"}, "block")
    assert task_in(collect(working, home))["attention"] == {
        "kind": "blocked",
        "text": "Stopped: needs API key",
    }

    store.update_task(TASK, lambda s: {**s, "blocked_reason": "design_change_requested",
                                       "blocked_detail": "Clarify timeout"}, "block")
    req = task_in(collect(working, home))
    assert req["attention"] == {"kind": "design_change_requested", "text": "Waiting for the design change"}
    assert req["blocked_detail"] == "Clarify timeout"

    run_page(tmp_path, """
data = {
  providers: { installed: ["claude", "codex"], configured: {} },
  changes: [{ id: "CHG-0007", title: "Feat" }], tasks: []
};
Element.prototype.cloneNode = function () { return new Element(this.tag); };
Element.prototype.showModal = () => {};
Element.prototype.close = () => {};
Element.prototype.querySelector = () => null;
Element.prototype.addEventListener = function (ev, fn) { (this._on || (this._on = {}))[ev] = fn; };
const findButtons = (n) => !n || typeof n === "string" ? []
  : (n.tag === "BUTTON" ? [n] : []).concat(...n.children.map(findButtons));

// The other attention kinds keep their own single action.
const kindButtons = (attention, extra) => findButtons(card({
  id: "CHG-0007-01", change: "CHG-0007", title: "t", state: "blocked", column: "in_progress",
  agent: "claude", liveness: "alive", lead_run: "r-1", can_continue: true, checks_failed: [], runs: [],
  acceptance: {}, attention, ...extra,
})).map((b) => b.textContent);
const expected = [["design_changed", "Review design"], ["paused", "Open terminal"], ["review_stuck", "Open terminal"]];
for (const [kind, want] of expected) {
  const got = JSON.stringify(kindButtons({ kind, text: kind }));
  if (got !== JSON.stringify([want])) throw new Error(kind + ": expected " + want + ", got " + got);
}
const approval = attentionAction({ id: "CHG-0007-01", attention: { kind: "category_approval" },
  sensitive: [{ category: "deps", state: "needed" }] });
if (!approval || !/approve/i.test(approval.textContent)) throw new Error("category_approval lost its button");

const aliveCard = card({
  id: "CHG-0007-01", change: "CHG-0007", title: "t", state: "blocked", column: "in_progress",
  agent: "claude", liveness: "alive", lead_run: "r-1", can_continue: true, checks_failed: [], runs: [], acceptance: {},
  attention: { kind: "blocked", text: "Stopped: missing dependency", suggestion: "continue" }
});
if (!aliveCard.className.includes("amber")) throw new Error("expected amber card: " + aliveCard.className);
if (!aliveCard.textContent.includes("Stopped: missing dependency · Suggests: Continue")) {
  throw new Error("unexpected text: " + aliveCard.textContent);
}
const aliveBtns = findButtons(aliveCard).map((b) => b.textContent);
if (JSON.stringify(aliveBtns) !== JSON.stringify(["Open terminal"])) {
  throw new Error("expected only Open terminal, got: " + JSON.stringify(aliveBtns));
}

const setAside = card({
  id: "CHG-0007-01", change: "CHG-0007", title: "t", state: "blocked", column: "in_progress",
  agent: "claude", liveness: "dead", lead_run: null, can_continue: true, checks_failed: [], runs: [], acceptance: {},
  attention: { kind: "blocked", text: "Stopped: flaky test", suggestion: "set_aside" }
});
if (!setAside.textContent.includes("Stopped: flaky test · Suggests: Set it aside")) {
  throw new Error("unexpected set_aside text: " + setAside.textContent);
}
const deadBtns = findButtons(setAside);
if (JSON.stringify(deadBtns.map((b) => b.textContent)) !== JSON.stringify(["Start a new agent"])) {
  throw new Error("expected only Start a new agent, got: " + JSON.stringify(deadBtns.map((b) => b.textContent)));
}
let posted = null;
postAction = (route, body) => { posted = { route, body }; return Promise.resolve({ data: { steps: ["s"] } }); };
deadBtns[0]._on.click({ stopPropagation() {} });
if (!posted || posted.route !== "api/tasks/recover") {
  throw new Error("expected Start a new agent to open recover dialog: " + JSON.stringify(posted));
}

const changeDesign = card({
  id: "CHG-0007-01", change: "CHG-0007", title: "t", state: "blocked", column: "in_progress",
  checks_failed: [], runs: [], acceptance: {},
  attention: { kind: "blocked", text: "Stopped: scope mismatch", suggestion: "change_design" }
});
if (!changeDesign.textContent.includes("Suggests: Change the design")) {
  throw new Error("unexpected change_design text: " + changeDesign.textContent);
}

const reqCard = card({
  id: "CHG-0007-01", change: "CHG-0007", title: "t", state: "blocked", column: "in_progress",
  checks_failed: [], runs: [], acceptance: {},
  attention: { kind: "design_change_requested", text: "Waiting for the design change" }
});
if (!reqCard.className.includes("amber")) throw new Error("expected amber card for design_change_requested");
if (!reqCard.textContent.includes("Waiting for the design change")) throw new Error(reqCard.textContent);
let openedChange = null;
switchView = () => {};
openChange = (id) => { openedChange = id; };
const reqBtns = findButtons(reqCard);
if (!reqBtns.some((b) => b.textContent === "View design")) {
  throw new Error("expected View design button, got: " + JSON.stringify(reqBtns.map((b) => b.textContent)));
}
reqBtns.find((b) => b.textContent === "View design")._on.click({ stopPropagation() {} });
if (openedChange !== "CHG-0007") throw new Error("expected openChange(CHG-0007), got: " + openedChange);

const limitCard = card({
  id: "CHG-0007-01", change: "CHG-0007", title: "t", state: "blocked", column: "in_progress",
  agent: "claude", checks_failed: [], runs: [], acceptance: {},
  attention: { kind: "usage_limit", text: "Usage limit" }
});
const limitBtns = findButtons(limitCard).map((b) => b.textContent);
if (!limitBtns.includes("Resume")) throw new Error("usage_limit card should keep Resume: " + limitBtns);

const drawerEl = taskDrawer({
  id: "CHG-0007-01", change: "CHG-0007", title: "t", state: "blocked", column: "in_progress",
  can_continue: true, checks_failed: [], runs: [], acceptance: { verified: 0, total: 1 },
  attention: { kind: "blocked", text: "Stopped: missing dependency", suggestion: "continue" }
});
const drawerBtns = findButtons(drawerEl).map((b) => b.textContent);
for (const expected of ["Unblock", "Recover", "Resume"]) {
  if (!drawerBtns.includes(expected)) throw new Error("drawer missing " + expected + ": " + drawerBtns);
}
""", token="tok")


def test_ideas_show_origin_tag_and_open_task(working, home, tmp_path):
    planning_path = working.root / ".factory" / "state" / "planning.json"
    planning_data = (json.loads(planning_path.read_text(encoding="utf-8"))
                     if planning_path.exists() else {"ideas": [], "groups": {}, "todo": []})
    planning_data["ideas"] = [
        {"id": "I-1", "title": None, "text": "Cache invalidation", "created_at": "2026-12-23T10:00:00Z",
         "state": "open", "designing": None, "origin": {"task": "CHG-0007-01", "file": "cache.py:88"}},
        {"id": "I-2", "title": None, "text": "Plain idea", "created_at": "2026-12-23T10:00:00Z",
         "state": "open", "designing": None},
    ]
    planning_path.write_text(json.dumps(planning_data), encoding="utf-8")
    ideas = collect(working, home)["ideas"]
    assert ideas[0]["origin"] == {"task": "CHG-0007-01", "file": "cache.py:88"}
    assert ideas[1].get("origin") is None

    run_page(tmp_path, """
data = { providers: { installed: ["claude"], configured: {} }, changes: [], tasks: [] };
Element.prototype.addEventListener = function (ev, fn) { (this._on || (this._on = {}))[ev] = fn; };
const findButtons = (n) => !n || typeof n === "string" ? []
  : (n.tag === "BUTTON" ? [n] : []).concat(...n.children.map(findButtons));
const block = ideasBlock([
  { id: "I-1", text: "Cache invalidation", state: "open", origin: { task: "CHG-7.3", file: "cache.py:88" } },
  { id: "I-2", text: "Plain idea", state: "open" }
]);
if (!block.textContent.includes("from CHG-7.3 · cache.py:88")) {
  throw new Error("missing origin tag in: " + block.textContent);
}
let opened = null;
openTask = (id) => { opened = id; };
const taskLink = findButtons(block).find((b) => b.textContent === "CHG-7.3");
if (!taskLink) throw new Error("missing CHG-7.3 link button");
taskLink._on.click({ stopPropagation() {} });
if (opened !== "CHG-7.3") throw new Error("expected openTask(CHG-7.3), got: " + opened);
""", token="tok")
