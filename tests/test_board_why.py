from __future__ import annotations

from test_board import collect, home, run_page, working  # noqa: F401

from swfactory.app import planning
from swfactory.domain import why as domain_why


def test_collect_attaches_why_and_why_needs_you_to_tasks_changes_and_ideas(working, home) -> None:  # noqa: F811
    planning.add_idea(working.root / ".factory" / "state", "Add dark mode", title="Dark mode")
    data = collect(working, home)

    for task in data["tasks"]:
        assert isinstance(task["why"], dict)
        assert task["why"]["code"] in domain_why.CODES
        assert isinstance(task["why_needs_you"], bool)
        assert task["why_needs_you"] == domain_why.is_needs_you(task["why"])

    assert data["changes"]
    for change in data["changes"]:
        assert isinstance(change["why"], dict)
        assert isinstance(change["why_needs_you"], bool)

    assert len(data["ideas"]) == 1
    idea = data["ideas"][0]
    assert idea["why"]["code"] == "idea_new"
    assert idea["why"]["who"] == "person"
    assert idea["why_needs_you"] is True


def test_why_ui_covers_all_domain_codes(tmp_path) -> None:
    codes = sorted(domain_why.CODES)
    run_page(tmp_path, f"""(() => {{
const codes = {codes!r};
if (typeof WHY_UI !== "object" || WHY_UI === null) throw new Error("WHY_UI missing");
for (const c of codes) {{
  if (!WHY_UI[c]) throw new Error("WHY_UI missing code: " + c);
  if (!["red", "amber", "teal", "blue", "green", "grey"].includes(WHY_UI[c].tone)) {{
    throw new Error("WHY_UI invalid tone for " + c + ": " + WHY_UI[c].tone);
  }}
}}
}})()""")


def test_board_why_card_tooltip_drawer_and_must_not_be_lost(tmp_path) -> None:
    run_page(tmp_path, """(() => {
Element.prototype.cloneNode = function () { return new Element(this.tag); };
const mkWhy = (code, text, who = "person", extra = {}) => ({
  code,
  text,
  msg: { key: text },
  who,
  next: extra.next || "Next",
  next_msg: { key: extra.next || "Next" },
  command: extra.command || null,
  since: extra.since || null,
});
data = {
  repo: "demo",
  providers: { installed: ["claude", "codex"], configured: {} },
  changes: [{
    id: "CHG-0001",
    title: "Feat",
    phase: "in_development",
    tasks: ["CHG-0001-01"],
    why: mkWhy("tasks_moving", "1 task(s) in progress.", "agent", { next: "Finish" }),
  }],
  tasks: [],
};
const findAll = (node, pred) => {
  if (!node || typeof node === "string") return [];
  const hits = pred(node) ? [node] : [];
  return hits.concat(...node.children.map((c) => findAll(c, pred)));
};
const base = {
  id: "CHG-0001-01",
  change: "CHG-0001",
  title: "Test task",
  state: "in_progress",
  column: "in_progress",
  agent: "claude",
  liveness: "alive",
  lead_run: "r-1",
  can_continue: true,
  checks_failed: [],
  runs: [{ run: "r-1", role: "lead", provider: "claude", active: true, state: "working" }],
  acceptance: { verified: 1, total: 2 },
  why_needs_you: false,
};

// 1. working keeps checkpoint text on card, why.text + next + since in tooltip
const workingTask = {
  ...base,
  last_checkpoint: { done: ["added parser"], next: "run tests", at: "2026-12-27T14:00:00Z" },
  why: mkWhy("working", "The agent is working.", "agent", {
    next: "run tests",
    since: "2026-12-27T14:00:00Z",
  }),
};
const wCard = card(workingTask);
if (!wCard.textContent.includes("added parser")) {
  throw new Error("working card lost checkpoint: " + wCard.textContent);
}
const wTip = findAll(
  wCard,
  (n) => n.tag === "SPAN" && String(n.attrs.title || "").includes("The agent is working."),
);
const tipTitle = wTip.length ? wTip[0].attrs.title : "";
if (!tipTitle.includes("Next: run tests") || !tipTitle.includes("since ")) {
  throw new Error("working tooltip missing why/next/since: " + JSON.stringify(tipTitle));
}

// 2. Drawer callout: text, Next, command with Copy ONLY when who === "person"
const personTask = {
  ...base,
  state: "blocked",
  why_needs_you: true,
  why: mkWhy("paused", "Paused by you.", "person", {
    next: "Continue in its terminal, or unblock.",
    command: "swfactory task unblock CHG-0001-01",
    since: "2026-12-27T14:00:00Z",
  }),
};
const pBox = nextBox(personTask);
if (
  !pBox.textContent.includes("Paused by you.")
  || !pBox.textContent.includes("Next:")
  || pBox.textContent.includes("Who")
) {
  throw new Error("person nextBox missing fields: " + pBox.textContent);
}
if (!pBox.textContent.includes("swfactory task unblock CHG-0001-01") || !pBox.textContent.includes("Copy")) {
  throw new Error("person nextBox missing command/Copy: " + pBox.textContent);
}

const agentBox = nextBox({
  ...workingTask,
  why: { ...workingTask.why, command: "swfactory internal-cmd" },
});
if (!agentBox.textContent.includes("added parser")) {
  throw new Error("working nextBox should show the latest news: " + agentBox.textContent);
}
if (agentBox.textContent.includes("Copy") || agentBox.textContent.includes("swfactory internal-cmd")) {
  throw new Error("agent nextBox should not show command/Copy: " + agentBox.textContent);
}

// 3. Tone & buttons per main codes
const cases = [
  [{
    ...base,
    state: "to_merge",
    why: mkWhy("ready_to_merge", "Ready: PR #5.", "person", { next: "Review and merge." }),
    integrate: "merge",
    ci: { status: "passed" },
    pull_request: { number: 5, url: "https://github.com/o/r/pull/5" },
    why_needs_you: true,
  }, "teal", "Publish"],
  [{
    ...base,
    state: "to_merge",
    why: mkWhy("ci_failed", "PR #5: CI failed.", "person", { next: "Request changes." }),
    ci_fix_mode: "auto",
    pull_request: { number: 5, url: "https://github.com/o/r/pull/5" },
    why_needs_you: true,
  }, "red", "Fix CI"],
  [{
    ...base,
    state: "interrupted",
    why: mkWhy("agent_closed", "Its agent stopped before finishing.", "person", { next: "Resume it." }),
    why_needs_you: true,
  }, "red", "Resume"],
  [{
    ...base,
    state: "blocked",
    why: mkWhy("blocked", "Stopped: missing dep", "person", { next: "Suggested: Continue." }),
    blocked_suggestion: "continue",
    why_needs_you: true,
  }, "amber", "Open terminal"],
];
for (const [task, wantTone, wantBtn] of cases) {
  const c = card(task);
  if (!c.className.includes(wantTone)) {
    throw new Error(`${task.why.code}: expected ${wantTone}, got ${c.className}`);
  }
  const btns = findAll(c, (n) => n.tag === "BUTTON").map((b) => b.textContent);
  if (!btns.includes(wantBtn)) {
    throw new Error(`${task.why.code}: expected button ${wantBtn}, got ${JSON.stringify(btns)}`);
  }
}

// 4. Must not be lost items on the card
const mustNotBeLostCard = card({
  ...base,
  state: "to_merge",
  why: mkWhy("ready_to_merge", "Ready: PR #9.", "person", { next: "Review and merge." }),
  pull_request: { number: 9, url: "https://github.com/o/r/pull/9" },
  merge_wait: { checked_at: "2026-12-27T14:00:00Z" },
  code_scanning: { count: 2, blocked: false, new: [] },
  ci: { status: "passed" },
  rework: [{ at: "2026-12-27T13:00:00Z", feedback: "fix edge case" }],
  sensitive: [{ category: "auth", state: "needed", files: ["auth.py"] }],
  why_needs_you: true,
});
const lostItems = [
  "Waiting for the merge on GitHub",
  "PR #9",
  "2 new code scanning alerts on PR #9",
  "CI passed",
  "Round 2",
  "Approve: auth",
];
for (const expected of lostItems) {
  if (!mustNotBeLostCard.textContent.includes(expected)) {
    throw new Error("mustNotBeLost missing " + expected + " in: " + mustNotBeLostCard.textContent);
  }
}

const reworkCard = card({
  ...base,
  state: "in_progress",
  rework: [{ at: "2026-12-27T14:00:00Z", feedback: "please rename helper" }],
  why: mkWhy("changes_requested", "Working on your changes (round 2).", "agent"),
});
if (!reworkCard.textContent.includes("please rename helper")) {
  throw new Error("rework feedback text lost: " + reworkCard.textContent);
}

const verifyCard = card({
  ...base,
  verify_lock: { state: "running", step: "pytest", elapsed_seconds: 120, expected_seconds: 300 },
  why: mkWhy("checks_running", "Running checks: pytest.", "factory"),
});
if (!verifyCard.textContent.includes("2 of ~5 min")) {
  throw new Error("verify ETA lost: " + verifyCard.textContent);
}
})();""", token="tok")


def test_page_needs_you_cards_and_snapshot(tmp_path) -> None:
    script = """
Element.prototype.cloneNode = function () { return new Element(this.tag); };
data = { providers: { installed: ["claude"], configured: {} }, changes: [], tasks: [] };
const btns = (n) => !n || typeof n === "string" ? []
  : (n.tag === "BUTTON" ? [n] : []).concat(...n.children.map(btns));
const primaries = (n) => btns(n).filter((b) => (b.className || "").includes("primary"));
const taskBase = { id: "CHG-7.1", change: "CHG-7", title: "T", state: "in_progress", column: "in_progress",
  agent: "claude", checks_failed: [], acceptance: {}, liveness: "alive" };
const mkWhy = (code, text) => ({
  code, text, msg: { key: text }, who: "person", next: "", next_msg: { key: "" },
});
const askCard = card({ ...taskBase, why_needs_you: true, why: mkWhy("agent_asks", "The agent asks: Which DB?"),
  runs: [{ kind: "agent", run: "r1", role: "lead", provider: "claude", state: "asking", active: true, detail: "Q" }] });
if (!askCard.className.includes("amber") || !askCard.textContent.includes("The agent asks: Which DB?")) {
  throw new Error("askCard");
}
if (primaries(askCard).length !== 1 || primaries(askCard)[0].textContent !== "Open terminal") {
  throw new Error("askBtn: " + primaries(askCard).map((b) => b.textContent));
}
const stopCard = card({ ...taskBase, why_needs_you: true,
  why: mkWhy("agent_idle", "The agent stopped without finishing."),
  runs: [{ kind: "agent", run: "r1", role: "lead", provider: "claude", state: "idle", active: true }] });
if (!stopCard.className.includes("amber") || !stopCard.textContent.includes("The agent stopped without finishing.")) {
  throw new Error("stopCard");
}
if (primaries(stopCard).length !== 1 || primaries(stopCard)[0].textContent !== "Open terminal") {
  throw new Error("stopBtn");
}
const createdCard = card({ ...taskBase, why_needs_you: true,
  why: mkWhy("agent_idle", "The agent stopped without finishing."),
  runs: [{ kind: "agent", run: "r1", role: "lead", provider: "claude",
           state: "idle", active: true, status: "created" }] });
if (btns(createdCard).some((b) => b.textContent === "Open terminal")) {
  throw new Error("created run must not offer Open terminal");
}
"""
    run_page(tmp_path, script, token="tok")
    snap = """
Element.prototype.cloneNode = function () { return new Element(this.tag); };
data = { providers: { installed: ["claude"], configured: {} }, changes: [], tasks: [] };
const btns = (n) => !n || typeof n === "string" ? []
  : (n.tag === "BUTTON" ? [n] : []).concat(...n.children.map(btns));
const c = card({ id: "CHG-7.1", change: "CHG-7", title: "T", state: "in_progress", column: "in_progress",
  agent: "claude", checks_failed: [], acceptance: {}, liveness: "alive", why_needs_you: true,
  why: { code: "agent_idle", text: "The agent stopped without finishing.",
         msg: { key: "The agent stopped without finishing." }, who: "person", next: "", next_msg: { key: "" } },
  runs: [{ kind: "agent", run: "r1", role: "lead", provider: "claude", state: "idle", active: true }] });
if (!c.className.includes("amber") || !c.textContent.includes("The agent stopped without finishing.")) {
  throw new Error("snap");
}
if (btns(c).length) throw new Error("snapshot must have no buttons: " + btns(c).map((b) => b.textContent));
"""
    run_page(tmp_path, snap, token="")


def test_closed_pr_on_to_merge_offers_recovery_actions(tmp_path) -> None:
    run_page(tmp_path, """(() => {
Element.prototype.cloneNode = function () { return new Element(this.tag); };
data = { providers: { installed: ["claude"], configured: {} }, changes: [], tasks: [] };
const labels = (node) => {
  if (!node) return [];
  if (Array.isArray(node)) return node.flatMap(labels);
  if (typeof node === "string") return [];
  const own = (node.tag === "BUTTON" || (node.tag === "A" && (node.className || "").includes("btn")))
    ? [node.textContent.trim()] : [];
  return own.concat(...node.children.map(labels));
};
const task = {
  id: "CHG-7.1",
  change: "CHG-7",
  title: "Closed PR task",
  state: "to_merge",
  column: "in_review",
  agent: "claude",
  liveness: null,
  checks_failed: [],
  acceptance: {},
  runs: [],
  pull_request: { number: 7, url: "https://github.com/o/r/pull/7", closed: true },
  why_needs_you: true,
  why: {
    code: "pr_closed",
    text: "PR #7 was closed without merging.",
    msg: { key: "PR #{n} was closed without merging.", params: { n: 7 } },
    who: "person",
    next: "Reopen it, or request changes.",
    next_msg: { key: "Reopen it, or request changes." },
  },
};
for (const [name, got] of [
  ["attentionAction", labels(attentionAction(task))],
  ["nextBox", labels(nextBox(task))],
  ["card", labels(card(task))],
]) {
  for (const want of ["Publish", "Request changes"]) {
    if (!got.includes(want)) throw new Error(name + " missing " + want + ": " + JSON.stringify(got));
  }
}
for (const [name, got] of [
  ["attentionAction", labels(attentionAction(task))],
  ["nextBox", labels(nextBox(task))],
]) {
  if (!got.some((s) => s.includes("Open PR #7"))) {
    throw new Error(name + " missing Open PR #7: " + JSON.stringify(got));
  }
}
})();""", token="tok")

