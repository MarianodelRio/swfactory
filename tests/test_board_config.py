"""Tests for board Config payload/route (`git.cleanup`) and Activity log facts."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from test_board import get, home, live, post, run_page  # noqa: F401

from swfactory.app import snapshot
from swfactory.app.pilot import pilot as app_pilot
from swfactory.app.task_context import Context
from swfactory.board import collect as board_collect
from swfactory.board import page as board_page
from swfactory.board import server
from swfactory.core.languages import say
from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.store import config as store_config
from swfactory.store import pilot as store_pilot
from swfactory.store.state import TaskStore


def test_collect_includes_config_git_cleanup(project, home) -> None:  # noqa: F811
    ctx = Context(project.root, TaskStore(project.root / ".factory" / "state"))
    payload = board_collect.collect(ctx, home)
    assert payload["config"] == {"git": {"cleanup": True}}

    cfg_path = project.root / ".factory" / "config.toml"
    cfg_path.write_text('schema_version = 1\n\n[git]\ncleanup = false\n', encoding="utf-8")
    ctx = Context(project.root, TaskStore(project.root / ".factory" / "state"))  # the board makes one per refresh
    payload = board_collect.collect(ctx, home)
    assert payload["config"] == {"git": {"cleanup": False}}


def test_set_git_cleanup_updates_toml_preserving_comments_and_other_keys(tmp_path: Path) -> None:
    factory_dir = tmp_path / ".factory"
    state_dir = factory_dir / "state"
    cfg_path = factory_dir / "config.toml"

    # Creates config.toml when missing
    data, warnings = store_config.set_git_cleanup(tmp_path, state_dir, False)
    assert data == {"git": {"cleanup": False}}
    assert warnings == []
    assert store_config.load_config(cfg_path)["git"]["cleanup"] is False

    # Preserves comments and unrelated keys when updating an existing [git] section
    cfg_path.write_text(
        'schema_version = 1\n\n# repo comment\n[git]\nbase = "main"\ncleanup = false  # keep\n'
        'ci_fix = "once"\n\n[board]\nport = 8765\n',
        encoding="utf-8",
    )
    data, _ = store_config.set_git_cleanup(tmp_path, state_dir, True)
    assert data == {"git": {"cleanup": True}}
    text = cfg_path.read_text(encoding="utf-8")
    assert "# repo comment" in text
    assert 'base = "main"' in text
    assert 'ci_fix = "once"' in text
    assert "port = 8765" in text
    assert store_config.load_config(cfg_path)["git"]["cleanup"] is True

    # Appends [git] section when config.toml lacks [git]
    cfg_path.write_text("schema_version = 1\n\n[board]\nport = 9000\n", encoding="utf-8")
    store_config.set_git_cleanup(tmp_path, state_dir, False)
    loaded = store_config.load_config(cfg_path)
    assert loaded["git"]["cleanup"] is False
    assert loaded["board"]["port"] == 9000

    # Refuses uneditable inline [git] table cleanly
    cfg_path.write_text("schema_version = 1\ngit = { cleanup = true }\n", encoding="utf-8")
    with pytest.raises(FactoryError) as exc:
        store_config.set_git_cleanup(tmp_path, state_dir, False)
    assert exc.value.exit_code == EXIT_PRECONDITION


@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_set_git_cleanup_keeps_the_rest_of_the_file_as_it_was(tmp_path: Path, ending: str) -> None:
    """#560: the switch changed secrets-like values to `[redacted]`, the mode and the line endings."""
    path = tmp_path / ".factory" / "config.toml"
    path.parent.mkdir()
    lines = ["schema_version = 1", "", "[checks]", 'test = "DB_PASSWORD=localdev pytest -q"',
             'e2e = "pytest --url postgres://user:pass@localhost/db"', "", "[git]", "cleanup = true", ""]
    path.write_bytes(ending.join(lines).encode())
    path.chmod(0o644)
    store_config.set_git_cleanup(tmp_path, tmp_path / "state", False)
    assert path.read_bytes() == ending.join(lines).replace("cleanup = true", "cleanup = false").encode()
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o644


def test_board_config_route_validates_and_updates(live) -> None:  # noqa: F811
    url, token, state = live
    repo_root = state.parent.parent

    status, body = post(url + server.SET_CONFIG.lstrip("/"), {}, token)
    assert status == 400 and body["error"]["code"] == "usage_error"

    status, body = post(url + server.SET_CONFIG.lstrip("/"), {"git_cleanup": "yes"}, token)
    assert status == 400 and body["error"]["code"] == "usage_error"

    status, body = post(url + server.SET_CONFIG.lstrip("/"), {"git_cleanup": False}, token)
    assert status == 200, body
    assert body["data"] == {"git": {"cleanup": False}}
    assert store_config.load_config(repo_root / ".factory" / "config.toml")["git"]["cleanup"] is False

    board = json.loads(get(url + "api/board")[1])
    assert board["config"] == {"git": {"cleanup": False}}


def test_activity_log_filters_to_facts_newest_first(tmp_path: Path) -> None:
    state_dir = tmp_path / ".factory" / "state"
    entries = [
        {"at": "2026-12-27T10:00:00Z", "mode": "autopilot", "action": None, "task": None,
         "outcome": "engine", "code": None, "error": None, **say("The pilot started.")},
        {"at": "2026-12-27T10:01:00Z", "mode": "autopilot", "action": None, "task": "CHG-0001-01",
         "outcome": "waiting", "code": "slots", "error": None,
         **say("{task} — waits for a free place", task="CHG-0001-01")},
        {"at": "2026-12-27T10:02:00Z", "mode": "autopilot", "action": "start", "task": "CHG-0001-01",
         "outcome": "skipped", "code": "task_claimed", "error": None,
         **say("{task} was already claimed.", task="CHG-0001-01")},
        {"at": "2026-12-27T10:03:00Z", "mode": "autopilot", "action": "mode", "task": None,
         "outcome": "mode", "code": "autopilot", "error": None, **say("Mode: Autopilot, up to {n} at once.", n=2)},
        {"at": "2026-12-27T10:04:00Z", "mode": "autopilot", "action": "start", "task": "CHG-0001-01",
         "outcome": "done", "code": "ready_to_start", "error": None, **say("Started {task}.", task="CHG-0001-01")},
        {"at": "2026-12-27T10:05:00Z", "mode": "autopilot", "action": "merge", "task": "CHG-0001-01",
         "outcome": "done", "code": "ready_to_merge", "error": None, **say("Merged {task}.", task="CHG-0001-01")},
        {"at": "2026-12-27T10:06:00Z", "mode": "autopilot", "action": "merge", "task": "CHG-0001-02",
         "outcome": "held", "code": "merge_failed", "error": "conflict",
         **say("{task} set aside: it needs you ({error})", task="CHG-0001-02", error="conflict")},
        {"at": "2026-12-27T10:07:00Z", "mode": "autopilot", "action": None, "task": None,
         "outcome": "engine", "code": None, "error": "bad json",
         **say("The pilot hit an error: {error}", error="bad json")},
    ]
    for entry in entries:
        store_pilot.append_log(state_dir, entry)

    facts = app_pilot.activity_log(state_dir)
    assert [f["at"] for f in facts] == [
        "2026-12-27T10:07:00Z",
        "2026-12-27T10:06:00Z",
        "2026-12-27T10:05:00Z",
        "2026-12-27T10:04:00Z",
        "2026-12-27T10:03:00Z",
    ]
    assert [f["outcome"] for f in facts] == ["engine", "held", "done", "done", "mode"]

    ctx = Context(tmp_path, TaskStore(state_dir))
    cfg = store_config.load_config(tmp_path / ".factory" / "config.toml")
    payload = app_pilot.board_payload(ctx, [], None, snapshot.read(ctx, cfg=cfg, planning_doc={"todo": []}))
    assert payload["activity"] == facts


@pytest.mark.integration
def test_header_config_activity_quick_and_column_mode_ui(tmp_path: Path) -> None:
    html = board_page.page()
    header = html.split("<header>")[1].split("</header>")[0]
    for expected in ('id="tab-planning"', 'id="tab-development"', 'id="activity-btn"',
                     'id="quick-btn"', 'id="pilot-btn"', 'id="pause-btn"', 'id="config-btn"'):
        assert expected in header, f"missing {expected} in header"
    for removed in ('id="usage-btn"', 'id="analyze"', 'id="notify"', 'id="theme"', 'id="live"', 'id="base"',
                    'id="search"', 'id="tab-activity"'):
        assert removed not in header, f"unexpected {removed} in header"
    assert 'id="search-bar"' in html and 'id="search"' in html

    run_page(tmp_path, r"""
const _els = {};
const origGetById = document.getElementById;
document.getElementById = (id) => _els[id] || (_els[id] = origGetById(id));
Element.prototype.addEventListener = function(ev, fn) { (this._on = this._on || {})[ev] = fn; };
Element.prototype.classList = {
  _set: new Set(),
  add(c) { this._set.add(c); },
  remove(c) { this._set.delete(c); },
  contains(c) { return this._set.has(c); },
  toggle(c, on) { if (on === undefined) { if (this._set.has(c)) this._set.delete(c); else this._set.add(c); }
    else if (on) this._set.add(c); else this._set.delete(c); },
};
Element.prototype.focus = function() { document.activeElement = this; };
Element.prototype.contains = function(other) {
  if (other === this) return true;
  return (this.children || []).some((c) => c instanceof Element && c.contains(other));
};
Element.prototype.querySelectorAll = function() { return []; };
Element.prototype.cloneNode = function() { return new Element(this.tag); };
Object.defineProperty(Element.prototype, "textContent", {
  get() { return this.children.map((c) => typeof c === "string" ? c : c.textContent).join(""); },
  set(v) { this.children = v === null || v === undefined ? [] : [String(v)]; },
});

const calls = [];
global.fetch = async (url, opts) => {
  calls.push({ url, body: opts && opts.body ? JSON.parse(opts.body) : null });
  return { ok: true, status: 200, json: async () => ({ ok: true, data: {}, warnings: [] }) };
};

const todayIso = new Date().toISOString();
const yestIso = new Date(Date.now() - 86400000).toISOString();
data = {
  repo: "demo",
  counts: { planning: 0, development: 0 },
  providers: { installed: ["claude", "codex"], agent: "claude", reviewer: null,
    machine: { lead: "codex", reviewer: null } },
  usage: [{ provider: "claude", plan: "max", usage_status: "ok",
    session: { used_percent: 85, resets_at: "2099-01-01T12:00:00Z" }, weekly: null }],
  config: { git: { cleanup: true } },
  pilot: {
    mode: "autopilot", paused: true, max_running: 3, max_running_source: "config",
    quota_threshold: 90, running: 1,
    engine: { alive: true, running: true, last_tick_at: todayIso, error: null },
    activity: [
      { at: todayIso, mode: "autopilot", action: "merge", task: "CHG-1.1", outcome: "done",
        text: "Merged CHG-1.1.", msg: { key: "Merged {task}.", params: { task: "CHG-1.1" } } },
      { at: yestIso, mode: "autopilot", action: "pause", task: null, outcome: "mode", code: "paused",
        text: "Paused.", msg: { key: "Paused.", params: {} } },
    ],
  },
  quick: [
    { id: "Q-1", what: "Fix header spacing", state: "open", started_at: todayIso },
    { id: "Q-2", what: "Old quick fix", state: "merged", finished_at: yestIso, pull_request: { number: 12 } },
  ],
  groups: [], ideas: [], changes: [], rejected: [], tasks: [],
};

// 1. Config drawer: cleanup switch posts api/config, theme toggles, max/quota inputs work
const content = configDrawerContent();
const walk = (n) => (typeof n === "string" ? [] : [n, ...(n.children || []).flatMap(walk)]);
const nodes = walk(content);
const cleanupSw = nodes.find((e) => e.tag === "BUTTON" && e.attrs["aria-label"] === "Cleanup after merge");
if (!cleanupSw || cleanupSw.attrs["aria-checked"] !== "true") {
  throw new Error("expected checked Cleanup after merge switch");
}
await cleanupSw._on.click();
const cfgCall = calls.find((c) => c.url === "api/config");
if (!cfgCall || cfgCall.body.git_cleanup !== false) {
  throw new Error("expected POST api/config git_cleanup=false, got " + JSON.stringify(calls));
}
{
const pick = (label) => nodes.find((e) => e.tag === "SELECT" && e.attrs["aria-label"] === label);
const chosen = (sel) => sel.children.filter((o) => "selected" in o.attrs).map((o) => o.value);
if (chosen(pick("Implements"))[0] !== "codex" || chosen(pick("Reviews"))[0] !== "") {
  throw new Error("expected the saved agents selected");
}
if (!pick("Implements").textContent.includes("From the repository (Claude")) throw new Error("repo lead not named");
if (!pick("Reviews").textContent.includes("Same as implements")) throw new Error("no 'same as implements'");
await pick("Reviews")._on.change({ target: { value: "claude", blur() {} } });
const saved = calls.find((c) => c.url === "api/config/agents");
if (!saved || saved.body.lead !== "codex" || saved.body.reviewer !== "claude") {
  throw new Error("expected both agents posted, got " + JSON.stringify(calls));
}
const startValues = {}, designValues = {};
providerForm(startValues, true);
providerForm(designValues, false);
if (startValues.agent !== "codex" || startValues.reviewer !== "codex") {
  throw new Error("Start must preselect this computer's agent: " + JSON.stringify(startValues));
}
if (designValues.agent !== "claude") throw new Error("the design dialog stays on the repository's agent");
}
const darkBtn = nodes.find((e) => e.tag === "BUTTON" && e.textContent === "Dark");
darkBtn._on.click();
if (theme !== "dark") throw new Error("expected dark theme");

// 2. Activity dropdown: unread dot until opened, grouped by Today and Yesterday, seen state kept
const dot = () => $("activity-btn").children.some((c) => (c.className || "").includes("btn-dot"));
renderActivity();
if (!dot()) throw new Error("expected an unread dot before the first opening");
setActivityOpen(true);
const actText = $("activity-panel").textContent;
for (const expected of ["Today", "Yesterday", "Merged CHG-1.1.", "Paused."]) {
  if (!actText.includes(expected)) throw new Error("missing in Activity dropdown: " + expected + "\\nGOT: " + actText);
}
if (dot() || ui.activitySeen !== todayIso) throw new Error("opening must mark the activity as seen");
setActivityOpen(false);
const newer = (_, i) => ({ at: "2999-01-01T00:00:00Z", outcome: "mode", text: "entry" + i });
data.pilot.activity = Array.from({ length: 30 }, newer);
renderActivity();
if (!dot()) throw new Error("expected the dot again for newer entries");
if (activityItems().length !== 20) throw new Error("expected the latest 20 entries");

// 3. Quick changes header button and dropdown, and no quick strip in Development
const qbtn = new Element("button");
quickButton(qbtn);
if (!qbtn.textContent.includes("Quick changes") || !qbtn.textContent.includes("1")) {
  throw new Error("expected Quick changes button with active count 1, got " + qbtn.textContent);
}
const qpanel = h("div");
qpanel.replaceChildren(...quickPanel());
if (!qpanel.textContent.includes("Fix header spacing") || !qpanel.textContent.includes("1 merged")) {
  throw new Error("unexpected quickPanel text: " + qpanel.textContent);
}

// 4. Development view: pause banner + corner mode badge, no quick strip
const devNode = developmentView();
const devText = devNode.textContent;
if (!devText.includes("Autopilot is paused") || !devText.includes("Paused")) {
  throw new Error("expected pause banner and corner mode badge in Development: " + devText);
}
if (devText.includes("Fix header spacing")) {
  throw new Error("quick changes must not render inside Development view");
}

// 5. openSearch unhides #search-bar and focuses #search
openSearch();
if ($("search-bar").hidden !== false || document.activeElement !== $("search")) {
  throw new Error("expected openSearch to show #search-bar and focus #search");
}
""", token="tok")
