from __future__ import annotations

import shutil
import subprocess

import pytest
from test_board import PAGE_DOM, run_page

from swfactory.board import attention as board_attention
from swfactory.board import page as board_page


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

const mkWhy = (code, text, who = "agent") => ({
  code, text, msg: { key: text }, who, next: "Next", next_msg: { key: "Next" }, command: null, since: null,
});

// fixing_findings -> blue
const working = { ...base, why: mkWhy("fixing_findings", "Fixing review findings.", "agent"), why_needs_you: false };
assertEq(phaseOf(working).text, "Fixing review findings.", "working phase text");
assertEq(phaseOf(working).tone, "blue", "working phase tone");

// findings_unattended -> amber
const idle = {
  ...base,
  why: mkWhy("findings_unattended", "The review found problems and no agent is working on them.", "person"),
  why_needs_you: true,
};
assertEq(phaseOf(idle).text, "The review found problems and no agent is working on them.", "idle phase text");
assertEq(phaseOf(idle).tone, "amber", "idle phase tone");
const spans = (el) => (typeof el === "string" ? [] : [el, ...el.children.flatMap(spans)]);
const lineOf = (task, text) => spans(card(task)).find((s) => s.tag === "SPAN" && s.textContent === text);
const idleLine = lineOf(idle, "The review found problems and no agent is working on them.");
if (!idleLine || !String(idleLine.attrs.style || "").includes("--amber")) throw new Error("idle line not amber");
const workingLine = lineOf(working, "Fixing review findings.");
if (!workingLine || String(workingLine.attrs.style || "").includes("--amber")) throw new Error("working line amber");

// reviewer_ended -> amber
const ended = {
  ...base,
  why: mkWhy("reviewer_ended", "The reviewer ended without a result.", "person"),
  why_needs_you: true,
};
assertEq(phaseOf(ended).text, "The reviewer ended without a result.", "reviewer_ended phase text");
assertEq(phaseOf(ended).tone, "amber", "reviewer_ended phase tone");

// to_merge with running review of incoming code -> blue
const incomingRunning = {
  ...base,
  state: "to_merge",
  why: mkWhy("incoming_review_running", "Reviewing the code that came in.", "agent"),
  why_needs_you: false,
};
assertEq(phaseOf(incomingRunning).text, "Reviewing the code that came in.", "incomingRunning phase text");
assertEq(phaseOf(incomingRunning).tone, "blue", "incomingRunning phase tone");

// to_merge with review findings -> amber
const incomingFailed = {
  ...base,
  state: "to_merge",
  why: mkWhy("incoming_findings", "The review of what came in found problems.", "person"),
  why_needs_you: true,
};
assertEq(phaseOf(incomingFailed).text, "The review of what came in found problems.", "incomingFailed phase text");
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
  why: {
    code: "checks_queued",
    text: "Checks wait their turn: 1 in line.",
    msg: { key: "Checks wait their turn: {position} in line.", params: { position: 1 } },
    who: "factory",
    next: "Start when the one ahead ends.",
    next_msg: { key: "Start when the one ahead ends." },
    command: null,
    since: null,
  },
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
if (!queuedNext || !queuedNext.textContent.includes("Checks wait their turn: 1 in line.")) {
  throw new Error("expected nextBox to show queued local checks, got: " + (queuedNext && queuedNext.textContent));
}
const failedTask = {
  ...queuedTask,
  verify_lock: null,
  checks_failed: ["pytest"],
  why: {
    code: "checks_failed",
    text: "Local checks failed: pytest.",
    msg: { key: "Local checks failed: {checks}.", params: { checks: "pytest" } },
    who: "person",
    next: "Fix, then verify again.",
    next_msg: { key: "Fix, then verify again." },
    command: null,
    since: null,
  },
};
const failedNext = nextBox(failedTask);
if (!failedNext || !failedNext.textContent.includes("Local checks failed: pytest.")) {
  throw new Error("expected nextBox to show failed local checks, got: " + (failedNext && failedNext.textContent));
}
""")


def test_waiting_for_ci_and_merge_green_publish_en_and_es(tmp_path) -> None:
    if not shutil.which("node"):
        pytest.skip("needs node")
    for lang, wait_text, green_text, publish_label in (
        ("en", "PR #7: CI is still running.", "Ready to merge: PR #7.", "Publish"),
        ("es", "PR #7: el CI sigue corriendo.", "Lista para fusionar: PR #7.", "Publicar"),
    ):
        script = board_page.page(token="t", lang=lang).split("<script>")[2].split("</script>")[0]
        checks = f"""(() => {{
const assertEq = (got, want, label) => {{
  if (got !== want) throw new Error(`${{label}}: expected ${{JSON.stringify(want)}}, got ${{JSON.stringify(got)}}`);
}};
const findAll = (node, pred) => {{
  if (!node || typeof node === "string") return [];
  const hits = pred(node) ? [node] : [];
  return hits.concat(...node.children.map((c) => findAll(c, pred)));
}};

data = {{
  providers: {{ installed: ["claude"], configured: {{}} }},
  changes: [{{ id: "CHG-0001", title: "Feat" }}],
  tasks: [],
}};

// AC6: pending CI -> "Waiting for CI" in card and drawer, no "Needs you", no "Waiting for the merge on GitHub"
const pendingTask = {{
  id: "CHG-0001-01",
  change: "CHG-0001",
  title: "Test task",
  state: "to_merge",
  column: "in_review",
  integrate: "merge",
  pull_request: {{ number: 7, url: "https://github.com/o/r/pull/7" }},
  ci: {{ status: "pending", failed: [], pending: ["test"] }},
  merge_wait: {{ checked_at: "2026-12-27T10:00:00Z", error: null }},
  why: {{
    code: "ci_running",
    text: "PR #7: CI is still running.",
    msg: {{ key: "PR #{{n}}: CI is still running.", params: {{ n: 7 }} }},
    who: "ci",
    next: "Merge when it passes.",
    next_msg: {{ key: "Merge when it passes." }},
    command: null,
    since: null,
  }},
  why_needs_you: false,
  runs: [],
  acceptance: {{ verified: 1, total: 1 }},
}};
assertEq(phaseOf(pendingTask).text, {wait_text!r}, "pending phase text (" + {lang!r} + ")");
const pendingCard = card(pendingTask);
if (!pendingCard.textContent.includes({wait_text!r})) {{
  throw new Error("card missing Waiting for CI (" + {lang!r} + "): " + pendingCard.textContent);
}}
if (pendingCard.textContent.includes("Needs you") || pendingCard.textContent.includes("Te necesita")) {{
  throw new Error("card should not say Needs you while CI pending");
}}
if (pendingCard.textContent.includes("Waiting for the merge")
    || pendingCard.textContent.includes("Esperando la fusión")) {{
  throw new Error("card should not show mergeWaitLine while CI pending");
}}
const pendingNext = nextBox(pendingTask);
if (!pendingNext || !pendingNext.textContent.toLowerCase().includes({wait_text!r}.toLowerCase())) {{
  throw new Error("drawer missing Waiting for CI (" + {lang!r} + "): " + (pendingNext && pendingNext.textContent));
}}
if (pendingNext.textContent.includes("Waiting for the merge")
    || pendingNext.textContent.includes("Esperando la fusión")) {{
  throw new Error("drawer should not show mergeWaitLine while CI pending");
}}

// AC8: merge-mode task with green CI offers Publish
const greenMergeTask = {{
  ...pendingTask,
  ci: {{ status: "passed", failed: [], pending: [] }},
  why: {{
    code: "ready_to_merge",
    text: "Ready to merge: PR #7.",
    msg: {{ key: "Ready to merge: PR #{{n}}.", params: {{ n: 7 }} }},
    who: "person",
    next: "Review and merge it, or request changes.",
    next_msg: {{ key: "Review and merge it, or request changes." }},
    command: null,
    since: null,
  }},
  why_needs_you: true,
}};
const greenCard = card(greenMergeTask);
if (!greenCard.textContent.includes({green_text!r})) {{
  throw new Error("card missing green merge text (" + {lang!r} + "): " + greenCard.textContent);
}}
const cardBtns = findAll(greenCard, (n) => n.tag === "BUTTON").map((b) => b.textContent);
if (!cardBtns.includes({publish_label!r})) {{
  throw new Error("card missing Publish button (" + {lang!r} + "): " + JSON.stringify(cardBtns));
}}
const greenNext = nextBox(greenMergeTask);
if (!greenNext || !greenNext.textContent.includes({green_text!r})) {{
  throw new Error("drawer missing green merge text (" + {lang!r} + ")");
}}
const drawerBtns = findAll(greenNext, (n) => n.tag === "BUTTON").map((b) => b.textContent);
if (!drawerBtns.includes({publish_label!r})) {{
  throw new Error("drawer missing Publish button (" + {lang!r} + "): " + JSON.stringify(drawerBtns));
}}
}})();"""
        file = tmp_path / f"page_{lang}.js"
        file.write_text(PAGE_DOM + script + checks, encoding="utf-8")
        done = subprocess.run(["node", str(file)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert done.returncode == 0, done.stderr


def test_attention_ci_pending_and_merge_green() -> None:
    base_row = {
        "id": "CHG-0001-01",
        "state": "to_merge",
        "liveness": None,
        "broken_link": False,
        "design_changed": False,
        "integrate": "merge",
        "pull_request": {"number": 7, "url": "https://github.com/o/r/pull/7"},
        "ci": {"status": "pending", "failed": [], "pending": ["test"]},
    }
    assert board_attention.attention(base_row) is None

    green_merge = {**base_row, "ci": {"status": "passed", "failed": [], "pending": []}}
    att = board_attention.attention(green_merge)
    assert att is not None
    assert att["kind"] == "ci_passed_merge"
    assert att["text"] == "CI passed: publish to merge"
    assert att["msg"] == {"key": "CI passed: publish to merge"}

    green_pr = {**green_merge, "integrate": "pr"}
    att_pr = board_attention.attention(green_pr)
    assert att_pr is not None and att_pr["kind"] == "ready_to_merge"
