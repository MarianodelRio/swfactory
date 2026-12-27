from __future__ import annotations

from test_board import run_page


def test_review_words_and_tones_reflect_lead_activity(tmp_path) -> None:
    run_page(tmp_path, """(() => {
const assertEq = (got, want, label) => {
  if (got !== want) throw new Error(`${label}: expected ${JSON.stringify(want)}, got ${JSON.stringify(got)}`);
};

const base = {
  id: "CHG-0001-01",
  change: "CHG-0001",
  title: "Test task",
  state: "in_review",
  review_status: { review: "failed" },
  updated_at: "2026-12-24T10:00:00Z",
};

// Lead working -> blue "Fixing review findings"
const working = { ...base, runs: [{ role: "lead", active: true, state: "working" }] };
assertEq(leadWorking(working), true, "leadWorking(working)");
assertEq(phaseOf(working).text, "Fixing review findings", "working phase text");
assertEq(phaseOf(working).tone, "blue", "working phase tone");
assertEq(activityOf(working).text, "Fixing review findings", "working activity text");
assertEq(activityOf(working).tone, "blue", "working activity tone");

// Lead starting -> blue "Fixing review findings"
const starting = { ...base, runs: [{ role: "lead", active: true, state: "starting" }] };
assertEq(leadWorking(starting), true, "leadWorking(starting)");
assertEq(phaseOf(starting).tone, "blue", "starting phase tone");

// Legacy record without runs falls back to liveness
const legacyAlive = { ...base, runs: [], liveness: "alive" };
assertEq(leadWorking(legacyAlive), true, "leadWorking(legacyAlive)");
assertEq(phaseOf(legacyAlive).text, "Fixing review findings", "legacyAlive phase text");

// Subagent working does not count as lead working
const subagentOnly = { ...base, runs: [{ kind: "subagent", role: "lead", active: true, state: "working" }] };
assertEq(leadWorking(subagentOnly), false, "leadWorking(subagentOnly)");
assertEq(phaseOf(subagentOnly).text, "Review findings — no agent working", "subagentOnly phase text");
assertEq(phaseOf(subagentOnly).tone, "amber", "subagentOnly phase tone");

// Lead idle -> amber "Review findings — no agent working"
const idle = { ...base, runs: [{ role: "lead", active: false, state: "idle" }] };
assertEq(leadWorking(idle), false, "leadWorking(idle)");
assertEq(phaseOf(idle).text, "Review findings — no agent working", "idle phase text");
assertEq(phaseOf(idle).tone, "amber", "idle phase tone");
assertEq(activityOf(idle).text, "Review findings — no agent working", "idle activity text");
assertEq(activityOf(idle).tone, "amber", "idle activity tone");
const spans = (el) => (typeof el === "string" ? [] : [el, ...el.children.flatMap(spans)]);
const lineOf = (task, text) => spans(card(task)).find((s) => s.tag === "SPAN" && s.textContent === text);
const idleLine = lineOf(idle, "Review findings — no agent working");
if (!idleLine || !String(idleLine.attrs.style || "").includes("--amber")) throw new Error("idle line not amber");
const workingLine = lineOf(working, "Fixing review findings");
if (!workingLine || String(workingLine.attrs.style || "").includes("--amber")) throw new Error("working line amber");

// Lead asking / waiting -> amber "Review findings — waiting for you"
for (const st of ["asking", "waiting"]) {
  const waiting = { ...base, runs: [{ role: "lead", active: true, state: st }] };
  assertEq(leadWorking(waiting), false, `leadWorking(${st})`);
  assertEq(phaseOf(waiting).text, "Review findings — waiting for you", `${st} phase text`);
  assertEq(phaseOf(waiting).tone, "amber", `${st} phase tone`);
  assertEq(activityOf(waiting).text, "Review findings — waiting for you", `${st} activity text`);
  assertEq(activityOf(waiting).tone, "amber", `${st} activity tone`);
}

// verify_lock counts as leadWorking (blue phase), and activityOf shows local checks
const verifying = {
  ...base,
  runs: [{ role: "lead", active: true, state: "idle" }],
  verify_lock: { state: "running", step: "pytest", elapsed_seconds: 30 },
};
assertEq(leadWorking(verifying), true, "leadWorking(verifying)");
assertEq(phaseOf(verifying).text, "Fixing review findings", "verifying phase text");
assertEq(phaseOf(verifying).tone, "blue", "verifying phase tone");
if (!activityOf(verifying).text.includes("Local checks: running pytest")) {
  throw new Error("expected local checks in activityOf, got: " + activityOf(verifying).text);
}

// reviewer_ended -> amber in both phaseOf and activityOf
const ended = { ...base, review_status: { review: "reviewer_ended" }, runs: [] };
assertEq(phaseOf(ended).text, "The reviewer ended without a result", "reviewer_ended phase text");
assertEq(phaseOf(ended).tone, "amber", "reviewer_ended phase tone");
assertEq(activityOf(ended).text, "The reviewer ended without a result", "reviewer_ended activity text");
assertEq(activityOf(ended).tone, "amber", "reviewer_ended activity tone");

// to_merge with running review of incoming code -> blue "Reviewing what came in"
const incomingRunning = {
  ...base,
  state: "to_merge",
  review_status: { review: "running" },
  runs: [],
};
assertEq(phaseOf(incomingRunning).text, "Reviewing what came in", "incomingRunning phase text");
assertEq(phaseOf(incomingRunning).tone, "blue", "incomingRunning phase tone");
assertEq(activityOf(incomingRunning).text, "Reviewing what came in", "incomingRunning activity text");

// to_merge with review findings -> amber "Review findings" and attention alert
const incomingFailed = {
  ...base,
  state: "to_merge",
  review_status: { review: "failed" },
  attention: { kind: "review_findings", text: "The review of what came in found problems" },
  runs: [],
};
assertEq(phaseOf(incomingFailed).text, "Review findings", "incomingFailed phase text");
assertEq(phaseOf(incomingFailed).tone, "amber", "incomingFailed phase tone");
})();""")


def test_drawer_local_checks_queued_vs_running_and_before_checkpoint(tmp_path) -> None:
    run_page(tmp_path, """
Element.prototype.cloneNode = function () { return new Element(this.tag); };
data = {
  providers: { installed: ["claude"], configured: {} },
  changes: [{ id: "CHG-0001", title: "Feat" }],
  tasks: [],
};

const findAll = (node, pred) => {
  if (!node || typeof node === "string") return [];
  const hits = pred(node) ? [node] : [];
  return hits.concat(...node.children.map((c) => findAll(c, pred)));
};

const queuedTask = {
  id: "CHG-0001-01",
  change: "CHG-0001",
  title: "Test task",
  state: "in_progress",
  column: "in_progress",
  agent: "claude",
  next_step: "",
  last_checkpoint: null,
  checks_failed: [],
  verify_lock: { state: "queued", position: 1 },
  runs: [{ run: "r-1", role: "lead", provider: "claude", active: true, state: "idle" }],
  acceptance: { verified: 0, total: 1 },
};

const queuedAgents = agentsSection(queuedTask);
const queuedSt = findAll(queuedAgents, (n) => (n.attrs.class || "").includes("st "))[0];
if (!queuedSt || !queuedSt.attrs.class.includes("blue")) {
  throw new Error("expected blue tone for queued local checks, got: " + (queuedSt && queuedSt.attrs.class));
}
if (!queuedSt.textContent.includes("waiting for local checks")) {
  throw new Error("expected 'waiting for local checks', got: " + (queuedSt && queuedSt.textContent));
}

const runningTask = { ...queuedTask, verify_lock: { state: "running", step: "pytest" } };
const runningAgents = agentsSection(runningTask);
const runningSt = findAll(runningAgents, (n) => (n.attrs.class || "").includes("st "))[0];
if (!runningSt || !runningSt.attrs.class.includes("blue")) {
  throw new Error("expected blue tone for running local checks, got: " + (runningSt && runningSt.attrs.class));
}
if (!runningSt.textContent.includes("running local checks")) {
  throw new Error("expected 'running local checks', got: " + (runningSt && runningSt.textContent));
}

// nextBox shows local checks even when next_step is empty (before first checkpoint)
const queuedNext = nextBox(queuedTask);
if (!queuedNext || !queuedNext.textContent.includes("Local checks: waiting, next")) {
  throw new Error("expected nextBox to show queued local checks, got: " + (queuedNext && queuedNext.textContent));
}
const failedTask = { ...queuedTask, verify_lock: null, checks_failed: ["pytest"] };
const failedNext = nextBox(failedTask);
if (!failedNext || !failedNext.textContent.includes("Local checks failed: pytest")) {
  throw new Error("expected nextBox to show failed local checks, got: " + (failedNext && failedNext.textContent));
}
""")
