// The design's summary (the prelude gives agent, text, find).
const change = (more) => ({ id: "CHG-0012", phase: "awaiting_approval", revising: false, agent: agent({ role: "designer", state: "idle" }), ...more });
const summary = { goal: "Add recurring bookings.\nWeekly only.", tasks: [
  { id: "CHG-0012-01", title: "Rule", brief: "Add the rule", complexity: "normal", review: true, depends_on: [] },
  { id: "CHG-0012-02", title: "Sync", brief: null, complexity: "complex", review: false, depends_on: ["CHG-0012-01"] }],
  criteria: [{ id: "AC-01", text: "Weekly works" }, { id: "AC-02", text: "Monthly works" }] };
const ch = change({ critique: { status: "reviewed", blockers: ["a", "b"] } });
const box = designSummary(ch, summary);
const t = text(box);
for (const words of ["Add recurring bookings.", "What will be done", "CHG-0012-01", "Add the rule", "review: yes", "review: no",
  "depends on CHG-0012-01", "How it will be checked", "Weekly works", "Awaiting your approval", "2 blockers open"]) {
  if (!t.includes(words)) throw new Error("summary lacks " + words + ": " + t);
}
if (find(box, "BUTTON").length) throw new Error("only the designer changes the design");
const partial = designSummary(ch, { goal: null, tasks: [], criteria: [{ id: "AC-01", text: "x" }] });
if (!text(partial).includes("How it will be checked") || text(partial).includes("What will be done")) throw new Error("partial: " + text(partial));
