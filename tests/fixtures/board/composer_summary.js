// The design's summary and the requests built from it (the prelude gives agent, text, find).
const change = (more) => ({ id: "CHG-0012", phase: "awaiting_approval", revising: false, agent: agent({ role: "designer", state: "idle" }), ...more });
const buttons = (node) => find(node, "BUTTON").map((b) => text(b));
const summary = { goal: "Add recurring bookings.\nWeekly only.", tasks: [
  { id: "CHG-0012-01", title: "Rule", brief: "Add the rule", complexity: "normal", review: true, depends_on: [] },
  { id: "CHG-0012-02", title: "Sync", brief: null, complexity: "complex", review: false, depends_on: ["CHG-0012-01"] }],
  criteria: [{ id: "AC-01", text: "Weekly works" }, { id: "AC-02", text: "Monthly works" }] };
const ch = change({ critique: { status: "reviewed", blockers: ["a", "b"] } });
const own = (id) => buttons(designSummary(ch, summary, true)).filter((b) => b === id).length;
let box = designSummary(ch, summary, true);
const t = text(box);
for (const words of ["Add recurring bookings.", "What will be done", "CHG-0012-01", "Add the rule", "review: yes", "review: no",
  "depends on CHG-0012-01", "How it will be checked", "Weekly works", "Awaiting your approval", "2 blockers open"]) {
  if (!t.includes(words)) throw new Error("summary lacks " + words + ": " + t);
}
if (own("Drop") !== 2 || own("Change…") !== 4 || own("Add a task…") !== 1 || own("Add a criterion…") !== 1) throw new Error("buttons: " + buttons(box));
// read-only (nobody to ask): no request buttons; a design with only some sections shows the rest
const quiet = designSummary(ch, summary, false);
if (buttons(quiet).length) throw new Error("no buttons without a designer: " + buttons(quiet));
const partial = designSummary(ch, { goal: null, tasks: [], criteria: [{ id: "AC-01", text: "x" }] }, false);
if (!text(partial).includes("How it will be checked") || text(partial).includes("What will be done")) throw new Error("partial: " + text(partial));
// who can ask: only a designer that can be answered, while the design waits
if (!canRequest(ch)) throw new Error("offered");
if (canRequest(change({ phase: "in_design" })) || canRequest(change({ revising: true })) || canRequest(change({ agent: null }))
  || canRequest(change({ agent: agent({ role: "designer", state: "working", can_reply: false }) }))) throw new Error("offered when it should not be");
// requests pile up, are edited and removed
reqDraft(ch, "change", "CHG-0012-02"); reqState(ch.id).draft.text = "retry once, not three times"; reqCommit(ch);
reqDraft(ch, "change", "AC-02"); reqState(ch.id).draft.text = "monthly too"; reqCommit(ch);
reqDraft(ch, "add_task", ""); reqState(ch.id).draft.text = "migration rollback"; reqCommit(ch);
reqDraft(ch, "add_ac", ""); reqState(ch.id).draft.text = "  "; reqCommit(ch);  // empty: nothing added
reqDrop(ch, "CHG-0012-01"); reqDrop(ch, "CHG-0012-01");  // twice: once
let items = reqState(ch.id).items;
if (items.length !== 4) throw new Error("items: " + JSON.stringify(items));
items[0].text = "retry once";  // edited in the list
reqRemove(ch, items[1]);
const list = text(requestsList(ch));
if (!list.includes("Drop CHG-0012-01") || list.includes("monthly too") || !list.includes("Add a task:")) throw new Error("list: " + list);
if (find(requestsList(ch), "INPUT").length !== 2) throw new Error("inputs");
if (!text(requestsList(ch)).includes("Your requests (3) — sent with Request changes") || text(designSummary(ch, summary, true)).includes("Your requests")) throw new Error("list title");
const composed = composeRequest(ch, "also: why SQLite?");
const want = "Please change the design in these ways:\n1. CHG-0012-02: retry once\n2. Add a task: migration rollback\n3. Drop CHG-0012-01\n\nalso: why SQLite?";
if (composed !== want) throw new Error("composed: " + JSON.stringify(composed));
if (composeRequest(change({ id: "CHG-9" }), "free") !== "free") throw new Error("no requests: the text as it is");
(async () => {
  const calls = [];
  global.fetch = (route, init) => { calls.push([route, JSON.parse(init.body)]); return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ ok: true, data: {} }) }); };
  global.poll = () => {};
  if (calls.length) throw new Error("sent before pressing");
  const r1 = await submitChangeRequest(ch, "also: why SQLite?");
  if (!r1.ok || calls.length !== 1 || calls[0][1].text !== want || calls[0][0] !== "api/changes/request-changes") throw new Error(JSON.stringify(calls));
  if (reqState(ch.id).items.length) throw new Error("requests not cleared after sending");
  // only the requests, no free text
  reqDrop(ch, "CHG-0012-02");
  const ch2 = change({ agent: agent({ role: "designer", state: "idle", event_at: "T2" }) });
  const r2 = await submitChangeRequest(ch2, "");
  if (!r2.ok || calls[1][1].text !== "Please change the design in these ways:\n1. Drop CHG-0012-02") throw new Error(JSON.stringify(calls[1]));
})().catch((e) => { console.error(e); process.exit(1); });
