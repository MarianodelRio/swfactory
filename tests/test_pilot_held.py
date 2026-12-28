"""A task Pilot set aside: what the board keeps, how to retry it, and Spanish texts without English inside."""

from __future__ import annotations

import json
from pathlib import Path

from test_board import collect, home, run_page, working  # noqa: F401

from swfactory.app import pilot as app_pilot
from swfactory.core.languages import say
from swfactory.domain import pilot as domain_pilot
from swfactory.domain import why as domain_why
from swfactory.store import pilot as store_pilot

AT = "2026-12-27T12:00:00Z"
ES = Path(__file__).parents[1] / "src/swfactory/templates/board/i18n/es.json"


def facts(**over: object) -> domain_why.TaskFacts:
    base: dict[str, object] = {"id": "CHG-0001-01", "change": "CHG-0001", "state": "ready", "approved": True,
                               "in_todo": True, "pilot_held_action": "start", "pilot_held_error": "no space"}
    return domain_why.TaskFacts(**{**base, **over})  # type: ignore[arg-type]


def test_held_why_keeps_what_the_task_was_and_says_how_to_retry() -> None:
    why = domain_why.explain_task(facts(), AT)
    assert why["code"] == "pilot_held"
    assert why["refs"] == [{"type": "why_code", "id": "ready_to_start"}]
    assert why["command"] == "swfactory pilot retry CHG-0001-01"
    assert "Retry" in why["next"]


def test_a_done_task_is_never_held() -> None:
    assert domain_why.explain_task(facts(state="done", in_todo=False), AT)["code"] != "pilot_held"


class Ctx:
    def __init__(self, root: Path) -> None:
        self.store = type("S", (), {"root": root})()


def test_retry_clears_only_that_task(tmp_path: Path) -> None:
    def apply(state: dict) -> dict:
        state["held"] = {"A-01": {"action": "start"}, "A-02": {"action": "start"}}
        state["tries"] = {"A-01 merge": {"count": 1}, "A-02 merge": {"count": 1}}
        return state

    store_pilot.update(tmp_path, apply)
    assert app_pilot.retry(Ctx(tmp_path), "A-01")[0] == {"task": "A-01", "retried": True}  # type: ignore[arg-type]
    state = store_pilot.read(tmp_path)
    assert list(state["held"]) == ["A-02"] and list(state["tries"]) == ["A-02 merge"]
    assert app_pilot.retry(Ctx(tmp_path), "A-01")[0]["retried"] is False  # type: ignore[arg-type]


def test_nested_messages_stay_translatable() -> None:
    said = say("{dep}: {next}", dep="A-01", next=say("Ready to start."))
    assert said["text"] == "A-01: Ready to start."
    assert said["msg"]["params"]["next"]["msg"] == {"key": "Ready to start."}
    task = domain_pilot.TaskPilotFact(id="A-02", state="pending", why_code="waiting_dependency",
                                      why_text="Ready to start.", why_msg={"key": "Ready to start."})
    assert domain_pilot._reason(task)["msg"] == {"key": "Ready to start."}


def test_spanish_has_the_error_codes_and_agrees_in_gender() -> None:
    es = json.loads(ES.read_text(encoding="utf-8"))
    for code in ("pilot_state_invalid", "ci_fix_used", "ci_fix_disabled", "ci_pending", "ci_not_failed",
                 "ci_cancelled", "ci_log_unavailable", "no_pull_request"):
        assert f"error:{code}" in es
    assert es["Approved; no task started."].startswith("Aprobado;")
    assert "modificando" in es["The designer is revising the design."]


def test_page_held_cards_keep_their_buttons_plus_retry(tmp_path: Path) -> None:
    run_page(tmp_path, """(() => {
Element.prototype.cloneNode = function () { return new Element(this.tag); };
data = { providers: { installed: ["claude"], configured: {} }, changes: [], tasks: [] };
const btns = (n) => !n || typeof n === "string" ? []
  : (n.tag === "BUTTON" ? [n.textContent] : []).concat(...n.children.map(btns));
const held = (under, over) => ({ id: "CHG-1.1", change: "CHG-1", title: "T", state: "blocked",
  column: "in_progress", agent: "claude", checks_failed: [], acceptance: {}, runs: [],
  card: mkCard("Stopped", null, true),
  why: { code: "pilot_held", who: "person", text: "x", next: "", refs: [{ type: "why_code", id: under }] }, ...over });
const want = (node, names) => {
  const got = btns(nextBox(node));
  for (const name of names) {
    if (got.filter((b) => b === name).length !== 1) throw new Error(name + " in " + JSON.stringify(got));
  }
};
want(held("usage_limit", { can_resume: true, can_relaunch: true }),
  ["Resume", "Relaunch on the active account", "Retry"]);
want(held("ci_failed", { state: "to_merge", column: "in_review", ci_fix_mode: "auto" }),
  ["Fix CI", "Request changes", "Retry"]);
want(held("ready_to_merge", { state: "to_merge", column: "in_review",
  ci: { status: "passed" }, pull_request: { number: 5, url: "https://github.com/o/r/pull/5" } }),
  ["Request changes", "Retry"]);
const todo = held("ready_to_start", { state: "ready", column: "todo" });
want(todo, ["Start", "Retry"]);
const styles = card(todo).children.map((c) => c.children.map((s) => s.attrs && s.attrs.style));
if (!JSON.stringify(styles).includes("--red")) {
  throw new Error("a held To do task must show its error in red");
}
const next = { text: "en", msg: { key: "es" } };
const nested = msgText({ msg: { key: "{dep}: {next}", params: { dep: "A", next } } });
if (nested !== "A: es") throw new Error("nested msg not translated: " + nested);
})();""", token="tok")


def test_a_held_task_is_counted_and_alerted(working, home) -> None:  # noqa: F811
    state_dir = working.root / ".factory" / "state"
    tid = collect(working, home)["tasks"][0]["id"]

    def apply(state: dict) -> dict:
        state["mode"] = "autopilot"
        state["held"] = {tid: {"action": "start", "error": "boom", "at": AT}}
        return state

    store_pilot.update(state_dir, apply)
    board = collect(working, home)
    row = next(r for r in board["tasks"] if r["id"] == tid)
    assert row["why"]["code"] == "pilot_held"
    assert (row["card"]["state"], row["card"]["notify"]) == ("Stopped", True)
    assert board["counts"]["development"] >= 1


def test_a_merge_hold_stays_on_the_card_when_the_merge_label_changes() -> None:
    held = facts(state="to_merge", in_todo=False, pr_number=7, review_status="stale",
                 pilot_held_action="merge", pilot_held_code="ready_to_merge")
    assert domain_why.explain_task(held, AT)["code"] == "pilot_held"


def test_switching_autopilot_to_copilot_keeps_held_tasks_visible(working, home) -> None:  # noqa: F811
    from swfactory.app import task_context
    from swfactory.store.state import TaskStore

    state_dir = working.root / ".factory" / "state"
    ctx = task_context.Context(working.root, TaskStore(state_dir))
    tid = collect(working, home)["tasks"][0]["id"]

    def apply(state: dict) -> dict:
        state["mode"] = "autopilot"
        state["held"] = {tid: {"action": "start", "error": "boom", "at": AT}}
        return state

    store_pilot.update(state_dir, apply)
    app_pilot.set_mode(ctx, "copilot", changed_by="board")

    assert tid in store_pilot.read(state_dir)["held"]
    board = collect(working, home)
    row = next(r for r in board["tasks"] if r["id"] == tid)
    assert row["why"]["code"] == "pilot_held"
    assert (row["card"]["state"], row["card"]["notify"]) == ("Stopped", True)
    assert board["counts"]["development"] >= 1

