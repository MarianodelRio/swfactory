from __future__ import annotations

import pytest
from test_board import collect, home, run_page, working  # noqa: F401

from swfactory.app.design import planning
from swfactory.domain import why as domain_why


def test_collect_attaches_why_and_card_to_tasks_changes_and_ideas(working, home) -> None:  # noqa: F811
    planning.add_idea(working.root / ".factory" / "state", "Add dark mode", title="Dark mode")
    data = collect(working, home)

    assert data["tasks"] and data["changes"]
    for item in (*data["tasks"], *data["changes"]):
        assert isinstance(item["why"], dict) and item["card"]["state"]
    for task in data["tasks"]:
        assert task["why"]["code"] in domain_why.CODES

    [idea] = data["ideas"]
    assert (idea["why"]["code"], idea["why"]["who"]) == ("idea_new", "person")
    assert (idea["card"]["state"], idea["card"]["button"], idea["card"]["notify"]) == ("Idea", "design", False)


@pytest.mark.integration
def test_a_card_says_its_cause_and_the_panel_the_next_step(tmp_path) -> None:
    run_page(tmp_path, """(() => {
Element.prototype.cloneNode = function () { return new Element(this.tag); };
data = { providers: { installed: ["claude"], configured: {} }, changes: [], tasks: [] };
const all = (n) => !n || typeof n === "string" ? [] : [n, ...n.children.flatMap(all)];
const buttons = (n) => all(n).filter((x) => x.tag === "BUTTON").map((b) => b.textContent);
const mkWhy = (code, text, who, next, command) => ({ code, text, msg: { key: text }, who, next,
  next_msg: { key: next }, command: command || null, since: "2026-12-27T14:00:00Z" });
const task = (why, more) => ({ id: "CHG-7.1", change: "CHG-7", title: "T", state: "blocked", column: "in_progress",
  agent: "claude", checks_failed: [], acceptance: {}, runs: [], why,
  card: mkCard("Stopped", null, true), ...more });

const stopped = task(mkWhy("paused", "Paused by you.", "person", "Continue in its terminal.",
  "swfactory task unblock CHG-7.1"));
stopped.card.cause = "Paused by you.";
const node = card(stopped);
if (!node.className.includes("red") || !node.textContent.includes("Paused by you.")) throw new Error(node.textContent);
if (buttons(node).length) throw new Error("a stopped card has no button");
const tip = all(node).map((n) => n.attrs.title || "").find((t) => t.includes("Paused by you."));
if (!tip || !tip.includes("Next: Continue in its terminal.") || !tip.includes("since ")) {
  throw new Error("tooltip: " + tip);
}
const box = nextBox(stopped);
for (const words of ["Paused by you.", "Next:", "swfactory task unblock CHG-7.1", "Copy"]) {
  if (!box.textContent.includes(words)) throw new Error("panel lacks " + words + ": " + box.textContent);
}
if (buttons(box).join() !== "Copy") throw new Error("no recovery button: " + buttons(box));

const working = task(mkWhy("working", "The agent is working.", "agent", "run tests", "swfactory internal"),
  { last_checkpoint: { done: ["added parser"], at: "2026-12-27T14:00:00Z" }, card: mkCard("Working") });
const news = nextBox(working).textContent;
if (!news.includes("added parser") || news.includes("swfactory internal")) throw new Error(news);

const closed = task(mkWhy("pr_closed", "PR #7 was closed without merging.", "person", "Reopen it."),
  { state: "to_merge", pull_request: { number: 7, url: "https://github.com/o/r/pull/7", closed: true } });
const links = all(nextBox(closed)).filter((n) => n.tag === "A").map((n) => n.textContent);
if (buttons(nextBox(closed)).length || !links.some((t) => t.includes("Open PR #7"))) throw new Error(links.join());
})();""", token="tok")
