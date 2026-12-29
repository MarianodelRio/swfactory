"""The board's cards and panels: one state word, at most one button, idea cards with title and text."""

# ruff: noqa: F811  (the imported `project` fixture is used by name as a test argument)
import json

import pytest
from conftest import cli

from swfactory.app.design import planning
from swfactory.board import server as board_server
from swfactory.core.output import FactoryError
from swfactory.store import runs


@pytest.fixture
def state(project):
    return project.root / ".factory" / "state"


def test_idea_title_and_text_limits_keep_paragraphs(state):
    idea, _ = planning.add_idea(state, "First  line\r\n- a\t b\n\n\n\nLast", "t" * 80)
    assert idea["text"] == "First line\n- a b\n\nLast"
    assert planning.add_idea(state, "x" * 1000)[0]["text"] == "x" * 1000
    for text, title in (("x" * 1001, None), ("body", "t" * 81)):
        with pytest.raises(FactoryError) as caught:
            planning.add_idea(state, text, title)
        assert caught.value.code == "usage_error"


def test_idea_title_and_text_must_differ(state):
    with pytest.raises(FactoryError) as caught:
        planning.add_idea(state, "Same  words", "same words")
    assert caught.value.code == "usage_error" and "differ" in caught.value.message
    planning.add_idea(state, "Body", "Title")
    for change in ({"title": "body"}, {"text": "TITLE"}):
        with pytest.raises(FactoryError):
            planning.edit_idea(state, "I-1", **change)
    assert planning.read(state)["ideas"][0]["title"] == "Title"


def test_idea_add_from_a_task_needs_a_title(project, capsys):
    code, out = cli(capsys, "idea", "add", "A problem", "--from", "CHG-1.1")
    assert code == 2 and "--title" in out["error"]["message"]
    code, out = cli(capsys, "idea", "add", "A problem", "--from", "CHG-1.1", "--title", "Short")
    assert code == 0, out


def test_an_agents_idea_records_its_provider(project, state, monkeypatch, capsys):
    run = runs.create(state, {"kind": "idea", "id": "I-9"}, "designer", "codex", "p", str(project.root), "t")
    monkeypatch.setenv(runs.RUN_VARIABLE, run["id"])
    code, out = cli(capsys, "idea", "add", "A problem", "--title", "Short")
    assert code == 0, out
    assert out["data"]["origin"] == {"agent": "codex"}
    monkeypatch.delenv(runs.RUN_VARIABLE)
    assert "origin" not in cli(capsys, "idea", "add", "By a person")[1]["data"]


def test_design_brief_separates_title_and_text():
    brief = planning.design_brief({"id": "I-1", "title": "Title", "text": "Body"})
    assert brief.startswith("/factory-design Title\n\nBody (board idea I-1")


def test_board_has_no_recovery_or_terminal_routes():
    gone = ("changes/reject", "changes/request-changes", "tasks/rework", "tasks/resume", "tasks/check-merge",
            "tasks/publish", "tasks/dismiss-start", "tasks/dismiss-merge-warnings", "tasks/unblock",
            "tasks/recover", "tasks/cleanup", "runs/open", "pilot/retry")
    assert not [route for route in gone if "/api/" + route in board_server.ACTIONS]
    assert "/api/tasks/merge" in board_server.ACTIONS


PRELUDE = """
Element.prototype.addEventListener = function (kind, fn) { (this.listeners ||= {})[kind] = fn; };
Element.prototype.contains = () => false;
document.body.classList.contains = () => false;
Element.prototype.focus = () => {};
Element.prototype.cloneNode = function () { return new Element(this.tag); };
data = { providers: { installed: ["claude"], configured: {} }, changes: [], tasks: [], ideas: [], groups: [] };
const all = (n, keep) => !n ? [] : Array.isArray(n) ? n.flatMap((c) => all(c, keep)) : typeof n === "string" ? []
  : (keep(n) ? [n] : []).concat(all(n.children, keep));
const buttons = (n) => all(n, (x) => x.tag === "BUTTON").map((b) => b.textContent.trim());
const check = (ok, what) => { if (!ok) throw new Error(what); };
const task = (over) => Object.assign({ id: "CHG-7.1", change: "CHG-7", title: "Title", state: "in_progress",
  column: "in_progress", agent: "claude", acceptance: { verified: 1, total: 2 }, liveness: "alive", runs: [],
  card: mkCard("Working"), why: { code: "working", who: "agent", text: "Long why text", next: "" },
  last_checkpoint: { done: ["a long checkpoint"], at: new Date().toISOString() },
  pull_request: { number: 7, url: "https://github.com/o/r/pull/7" }, checks: "failed" }, over || {});
"""

IDEAS = PRELUDE + """
const now = new Date().toISOString();
const idea = { id: "I-3", title: "Short title", text: "First paragraph\\n\\nSecond one", state: "open",
  created_at: now, origin: { agent: "codex", task: "CHG-7.1", file: "src/pay/stripe.py:84" },
  card: mkCard("Idea", "design"), why: { code: "idea_new", text: "x" } };
data.ideas = [idea];
"""


@pytest.fixture(scope="module")
def _card_js_results(tmp_path_factory):
    from board_page_support import run_page_batch

    return run_page_batch(tmp_path_factory.mktemp("board_cards_js"), _CARD_JS_CASES, token="tok")


_CARD_JS_CASES = [
    ("card_shows_id_title_state_cause", PRELUDE + """
const busy = card(task());
for (const part of ["7.1", "Title", "Working"]) check(busy.textContent.includes(part), part);
for (const part of ["a long checkpoint", "Long why text", "PR #7", "Checks failed", "1/2"])
  check(!busy.textContent.includes(part), "the card says " + part);
check(buttons(busy).length === 0, "working: " + buttons(busy));
const stopped = card(task({ card: Object.assign(mkCard("Stopped", null, true), { cause: "No terminal" }) }));
check(stopped.className.includes("red") && stopped.textContent.includes("No terminal"), "stopped");
check(buttons(stopped).length === 0, "stopped: " + buttons(stopped));
const todo = { column: "todo", state: "ready", card: mkCard("To do", "start") };
check(String(buttons(card(task(todo)))) === "Start", "todo: " + buttons(card(task(todo))));
const merge = card(task({ state: "to_merge", column: "in_review", card: mkCard("Ready to merge", "merge", true) }));
check(String(buttons(merge)) === "Merge", "merge: " + buttons(merge));
const done = card(task({ state: "done", column: "done", card: mkCard("Done"), can_cleanup: true,
  merge_warnings: ["left behind"] }));
check(buttons(done).length === 0 && !done.textContent.includes("left behind"), "done: " + done.textContent);
"""),
    ("panel_no_recovery_buttons_except_merge", PRELUDE + """
const why = (code) => ({ code, who: "person", text: code, next: "", command: null });
const recovery = ["Resume", "Recover", "Unblock", "Publish", "Request changes", "Check now", "Fix CI", "Retry",
  "Dismiss", "Open terminal", "Show command", "Stop", "Clean up", "Relaunch on the active account"];
const cases = [["agent_asks"], ["blocked", "blocked"], ["pr_closed", "to_merge"], ["ci_failed", "to_merge"],
  ["usage_limit"], ["start_failed", "ready", "todo"], ["merge_failed", "to_merge"]];
for (const [code, state, column] of cases) {
  const t = task({ why: why(code), card: mkCard("Stopped", null, true), state: state || "in_progress",
    column: column || "in_review", can_continue: true, can_resume: true, can_relaunch: true, can_cleanup: true,
    runs: [{ kind: "agent", run: "r1", role: "lead", provider: "claude", state: "asking", active: true,
             status: "open" }] });
  data.tasks = [t];
  tasksById = new Map([[t.id, t]]);
  const panel = taskDrawer(t);
  for (const label of recovery) check(!buttons(panel).includes(label), code + " offers " + label);
  check(buttons(panel).includes("Merge") === (code === "merge_failed"), code + ": " + buttons(panel));
  check(all(panel, (x) => x.tag === "A" && x.textContent.includes("PR #7")).length > 0, code + " lost the PR link");
}
"""),
    ("design_approved_not_rejected_from_board", PRELUDE + """
const change = { id: "CHG-7", title: "T", phase: "awaiting_approval", tasks: [],
  card: mkCard("Design ready", "approve"),
  agent: { run: "r1", role: "designer", state: "idle", active: true, can_reply: true } };
data.changes = [change];
changesById = new Map([[change.id, change]]);
ui.drawer = { kind: "change", id: change.id };
ui.design[change.id] = { markdown: "## Goal\\nx", summary: { goal: "x", tasks: [{ id: "T1", title: "a" }],
  criteria: [{ id: "AC1", text: "b" }] } };
const got = buttons(changeDrawer(change));
check(got.some((b) => b.startsWith("Approve")), "no approve: " + got);
for (const label of ["Reject", "Request changes", "Drop", "Change…", "Open terminal"])
  check(!got.includes(label), "offers " + label);
ui.open.add(change.id);
check(!buttons(featureRow(change)).includes("Read design"), "the row has two buttons");
"""),
    ("idea_card_shows_title_text_source_and_design", IDEAS + """
const block = ideasBlock([idea]);
const [node] = all(block, (x) => x.attrs["data-key"] === "card:I-3");
for (const part of ["I-3", "Short title", "Second one", "Codex", "CHG-7.1", "stripe.py:84", "Idea"])
  check(node.textContent.includes(part), "card lacks " + part);
check(!node.textContent.includes("src/pay/"), "the card shows the basename");
check(String(buttons(node)) === "Design", "card buttons: " + buttons(node));
const mine = all(ideasBlock([{ ...idea, origin: undefined }]), (x) => x.attrs["data-key"] === "card:I-3")[0];
check(mine.textContent.includes("You"), "no source: " + mine.textContent);
node.listeners.click({ stopPropagation() {} });
check(ui.drawer && ui.drawer.kind === "idea" && ui.drawer.id === "I-3", "the card opens the panel");
"""),
    ("idea_panel_shows_full_idea_and_edits_in_place", IDEAS + """
const panel = ideaDrawer(idea);
for (const part of ["Short title", "First paragraph\\n\\nSecond one", "src/pay/stripe.py:84", "CHG-7.1"])
  check(panel.textContent.includes(part), "panel lacks " + part);
for (const label of ["Design", "Edit", "Dismiss"]) check(buttons(panel).includes(label), "no " + label);
ui.ideaEdit = { id: "I-3", title: idea.title, text: idea.text };
const form = ideaDrawer(idea);
const [title] = all(form, (x) => x.tag === "INPUT"), [text] = all(form, (x) => x.tag === "TEXTAREA");
check(title.attrs.maxlength === "80" && text.attrs.maxlength === "1000", "limits");
check(buttons(form).includes("Save") && buttons(form).includes("Cancel"), "form buttons: " + buttons(form));
"""),
    ("idea_form_takes_title_and_text", IDEAS + """
ui.ideaOpen = true;
const sent = [];
act = (key, route, body) => { sent.push(body); };
const [form] = all(ideasBlock([]), (x) => x.tag === "FORM");
const [title] = all(form, (x) => x.tag === "INPUT"), [text] = all(form, (x) => x.tag === "TEXTAREA");
check(title.attrs.maxlength === "80" && text.attrs.maxlength === "1000", "limits");
const submit = (t, x) => { ui.ideaTitleDraft = t; ui.ideaDraft = x; form.listeners.submit({ preventDefault() {} }); };
submit("Head", "Body");
submit("", "Only a text");
submit("Only a title", "");
submit("", "");
check(JSON.stringify(sent) === JSON.stringify([{ text: "Body", title: "Head" }, { text: "Only a text", title: null },
  { text: "Only a title", title: null }]), JSON.stringify(sent));
"""),
]


@pytest.mark.integration
def test_a_card_shows_id_title_state_cause_and_at_most_one_button(_card_js_results):
    err = _card_js_results["card_shows_id_title_state_cause"]
    assert err is None, err


@pytest.mark.integration
def test_the_panel_has_no_recovery_buttons_except_merge_after_a_failed_merge(_card_js_results):
    err = _card_js_results["panel_no_recovery_buttons_except_merge"]
    assert err is None, err


@pytest.mark.integration
def test_a_design_is_approved_but_not_rejected_or_changed_from_the_board(_card_js_results):
    err = _card_js_results["design_approved_not_rejected_from_board"]
    assert err is None, err


@pytest.mark.integration
def test_an_idea_card_shows_title_text_source_and_only_design(_card_js_results):
    err = _card_js_results["idea_card_shows_title_text_source_and_design"]
    assert err is None, err


@pytest.mark.integration
def test_the_idea_panel_shows_the_full_idea_and_edits_it_in_place(_card_js_results):
    err = _card_js_results["idea_panel_shows_full_idea_and_edits_in_place"]
    assert err is None, err


@pytest.mark.integration
def test_the_idea_form_takes_a_title_and_a_text(_card_js_results):
    err = _card_js_results["idea_form_takes_title_and_text"]
    assert err is None, err


def test_the_ideas_list_round_trips_its_new_fields(project, state, capsys):
    cli(capsys, "idea", "add", "Line one\n\nLine two", "--title", "Short")
    assert json.loads((state / "planning.json").read_text())["ideas"][0]["text"] == "Line one\n\nLine two"
