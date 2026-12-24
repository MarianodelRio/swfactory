// --- What a task is doing, in words -----------------------------------------------------------------
function phaseOf(task) {
  const att = task.attention;
  if (att && att.kind === "usage_limit") return { text: att.text, tone: "amber" };
  if (task.state === "blocked") return { text: att && att.kind === "paused" ? "Paused"
    : att && att.kind === "design_change_requested" ? "Waiting for design"
    : att && att.kind === "blocked" ? "Stopped" : "Blocked",
    tone: att && ["blocked", "design_change_requested", "usage_limit", "design_changed", "paused"].includes(att.kind) ? "amber" : "red" };
  if (task.state === "interrupted" || (att && att.kind === "lead_closed")) return { text: "Agent stopped", tone: "red" };
  if (task.state === "in_progress") return reworkPending(task)
    ? { text: `Changes requested · round ${task.rework.length}`, tone: "blue" } : { text: "In progress", tone: "blue" };
  if (task.state === "in_review") return { text: reviewWords(task) || "In review", tone: reviewTone(task) };
  if (task.state === "to_merge") return task.pull_request && task.pull_request.closed
    ? { text: "Pull request closed", tone: "red" }
    : att && att.kind === "ci_failed" ? { text: "CI failed", tone: "red" }
    : att && att.kind === "code_scanning_blocked" ? { text: "Auto-merge stopped", tone: "red" }
    : task.ci && task.ci.status === "pending" ? { text: "CI running", tone: "blue" }
    : task.unpublished ? { text: "Not published", tone: "amber" }
    : { text: "Ready to merge", tone: "teal" };
  if (task.state === "done") return { text: "Merged", tone: "green" };
  if (task.todo) return task.state === "ready" ? { text: "To do", tone: "grey" } : { text: "To do · " + waitWords(task), tone: "grey" };
  if (task.state === "ready") return { text: "Ready", tone: "grey" };
  return { text: waitWords(task), tone: "grey" };
}
function waitWords(task) {
  const dep = (task.reason || "").match(/waiting for (CHG-\d+(?:[.-]\d+)?)/);
  if (dep) return `Waits for ${shortId(dep[1])}`;
  if ((task.reason || "").includes("awaiting approval")) return "Design not approved";
  return task.reason || "Pending";
}
function leadWorking(task) {
  if (task.verify_lock) return true;
  const leads = (task.runs || []).filter((r) => r.kind !== "subagent" && r.role === "lead");
  if (leads.length) return leads.some((r) => r.active && ["working", "starting"].includes(r.state));
  return !(task.runs || []).length && task.liveness === "alive";
}
function reviewTone(task) {
  const status = (task.review_status || {}).review;
  return status === "reviewer_ended" || (status === "failed" && !leadWorking(task)) ? "amber" : "blue";
}
function reviewWords(task) {
  const status = (task.review_status || {}).review;
  if (status === "reviewer_ended") return "The reviewer ended without a result";
  if (status === "running" || status === "pending")
    return `Review · round ${(task.review_details || []).filter((r) => r.type === "review").length + 1}`;
  if (status !== "failed") return null;
  if (leadWorking(task)) return "Fixing review findings";
  const waiting = (task.runs || []).some(
    (r) => r.kind !== "subagent" && r.role === "lead" && r.active && ["asking", "waiting"].includes(r.state));
  return waiting ? "Review findings — waiting for you" : "Review findings — no agent working";
}
// The current attempt exists because the person requested changes and the agent has not checkpointed since.
function reworkPending(task) {
  const last = (task.rework || [])[task.rework ? task.rework.length - 1 : 0];
  if (!last || task.state !== "in_progress") return false;
  return !task.last_checkpoint || Date.parse(task.last_checkpoint.at) < Date.parse(last.at);
}
const cap = (s) => s ? s[0].toUpperCase() + s.slice(1) : s;
// The latest thing the agent did, for the card.
function activityOf(task) {
  const cp = task.last_checkpoint;
  if (task.starting && !cp) return { text: "Starting…", at: task.starting.since };
  if (task.attention && task.attention.text && ["blocked", "interrupted"].includes(task.state)) return { text: task.attention.text, at: null, tone: "red" };
  const local = localChecks(task);
  if (local) return local;
  if (task.state === "to_merge") {
    const checks = task.checks === "passed"
      ? (task.checks_quick_ci ? "Related tests passed locally; full suite in CI" : "Checks passed")
      : null;
    const reviewed = (task.review_status || {}).review;
    return { text: [checks, reviewed ? "review passed" : null].filter(Boolean).join(" · ") || "Finished", at: task.updated_at };
  }
  if (task.state === "in_review") return { text: reviewWords(task) || "Waiting for review", at: task.updated_at, tone: reviewTone(task) };
  if (reworkPending(task)) return { text: task.rework[task.rework.length - 1].feedback, at: task.rework[task.rework.length - 1].at };
  if (cp) return { text: (cp.done || []).join("; ") || cp.next, at: cp.at };
  return { text: task.agent ? `${agentName(task.agent)} is starting` : "Starting", at: task.started_at };
}
// The local checks (verify) in words, while they wait or run and after they fail; null otherwise.
function localChecks(task) {
  const lock = task.verify_lock;
  if (!lock) {
    const failed = task.state === "done" ? [] : task.checks_failed || [];
    return failed.length ? { text: `Local checks failed: ${failed.join(", ")}`, at: null, tone: "red" } : null;
  }
  const minutes = (seconds) => Math.round(seconds / 60);
  if (lock.state === "queued") {
    const n = lock.position;
    const place = n === 1 ? "next" : n + (n % 100 > 10 && n % 100 < 14 ? "th" : ["th", "st", "nd", "rd"][n % 10] || "th");
    const eta = lock.eta_seconds;
    return { text: `Local checks: waiting, ${place}${lock.behind ? ` after ${shortId(lock.behind)}` : ""}`
      + (eta === undefined ? "" : eta ? `, starts in ~${minutes(eta)} min` : ", starts soon"), at: null };
  }
  const done = minutes(lock.elapsed_seconds || 0);
  const usual = lock.expected_seconds === undefined ? null : Math.max(1, minutes(lock.expected_seconds));
  const time = usual === null ? (done ? `, ${done} min so far` : "")
    : done > usual ? `, ${done} min, usually ~${usual}` : `, ${done || "under 1"} of ~${usual} min`;
  return { text: "Local checks: running" + (lock.step ? ` ${lock.step}${time}` : ""), at: null };
}
function acDots(task) {
  const { verified, total } = task.acceptance || {};
  if (!total) return null;
  const dots = Array.from({ length: Math.min(total, 8) }, (_, i) => h("i", { class: i < verified ? "on" : "" }));
  return h("span", { class: "meta", title: `${verified} of ${total} acceptance criteria verified` },
    h("span", { class: "acs" }, dots), h("span", { class: "num" }, `${verified}/${total}`));
}
// A task ready to merge waits for GitHub: the board asks about every 15 seconds, and says so when it cannot.
const waitsForMerge = (task) => task.state === "to_merge" && Boolean(task.merge_wait);
function mergeWaitLine(task) {
  if (!waitsForMerge(task)) return null;
  const failed = task.merge_wait.error;
  return h("div", { class: "merge-wait" + (failed ? " bad" : ""), title: failed || "" },
    failed ? "Cannot check GitHub for the merge: " + failed : "Waiting for the merge on GitHub…", prTag(task));
}
const checkMerge = (task) => act("check:" + task.id, "api/tasks/check-merge", { task: task.id }, (d) =>
  toast(d.merged ? `${shortId(task.id)} was merged: it is Done` : d.state === "CLOSED" ? `PR #${d.pull_request} was closed without merging`
    : `PR #${d.pull_request} is not merged yet on GitHub`));
const checkNowButton = (task) => waitsForMerge(task) && canAct()
  ? button("Check now", { cls: "sm", key: "check:" + task.id, onclick: () => checkMerge(task) }) : null;
const publishTask = (task) => act("publish:" + task.id, "api/tasks/publish", { task: task.id }, (d) =>
  toast(d.pull_request ? `${shortId(task.id)} published: PR #${d.pull_request.number}`
    : `${shortId(task.id)} branch pushed`));
// New code scanning alerts of the PR (`[git] code_scanning`): warn shows them, block says auto-merge stopped.
const scanning = (task) => task.state === "to_merge" && task.code_scanning && task.code_scanning.count > 0 ? task.code_scanning : null;
const scanningPending = (task) => task.state === "to_merge" && task.code_scanning && task.code_scanning.status === "pending" ? task.code_scanning : null;
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
function scanLine(task) {
  const scan = scanning(task);
  if (!scan) return scanningPending(task) ? h("div", { class: "dim", style: "font-size:12px" }, "Code scanning: pending") : null;
  if (scan.blocked) return null;  // blocked is the card's own alert line
  return h("div", { class: "warn-line" }, `${plural(scan.count, "new code scanning alert")} on PR #${task.pull_request.number}`);
}
function reviewerWhy(task) {
  const ra = task.review_agent;
  if (!ra || !ra.why || !ra.source || ra.source === "config") return null;
  return ra.why;
}
function reviewAgentLine(task) {
  if (task.state !== "in_review") return null;
  const ra = task.review_agent || {};
  const provider = ra.agent || task.reviewer;
  if (!provider) return null;
  const why = reviewerWhy(task);
  const text = why ? `Reviewed by ${agentName(provider)} (${why})` : `Reviewed by ${agentName(provider)}`;
  return h("div", { class: "faint", style: "font-size:12px" }, text);
}
function scanBox(task) {
  const scan = scanning(task);
  if (!scan) return scanningPending(task) ? h("div", { class: "dim", style: "margin-top:8px" }, "Code scanning: pending") : null;
  const shown = scan.new.slice(0, 5), url = safeUrl(scan.url);
  return h("div", { style: "display:grid;gap:6px;margin-top:8px" },
    h("div", { style: `font-weight:500;color:var(--${scan.blocked ? "red" : "amber"})` }, scan.blocked
      ? `Automatic merge is stopped because this pull request introduces ${plural(scan.count, "new code scanning alert")} (policy: block).`
      : `Code scanning · ${plural(scan.count, "new alert")} (warn only)`),
    shown.map((a) => h("div", { class: "scan-alert" + (scan.blocked ? " blocked" : "") },
      a.severity ? h("span", { class: "sev" }, a.severity) : null,
      h("span", { class: "mono" }, a.rule), h("span", { class: "faint mono" }, `${a.path}:${a.line}`),
      safeUrl(a.url) ? h("a", { class: "tag", href: safeUrl(a.url), target: "_blank", rel: "noopener noreferrer" }, "View", ICON.arrow()) : null)),
    scan.count > shown.length && url ? h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, `View all ${scan.count} on GitHub`) : null,
    scan.blocked ? null : h("div", { class: "faint", style: "font-size:12px" }, "Warning only — automatic merge is still allowed."));
}
function prTag(task) {
  const pr = task.pull_request;
  if (!pr || !pr.number) return null;
  const url = safeUrl(pr.url);
  const text = `PR #${pr.number}`;
  return url ? h("a", { class: "tag", href: url, target: "_blank", rel: "noopener noreferrer", onclick: (e) => e.stopPropagation() },
    text, ICON.arrow()) : h("span", { class: "tag" }, text);
}
function matches(...texts) {
  const q = ui.query.trim().toLowerCase();
  return !q || texts.some((t) => String(t || "").toLowerCase().includes(q));
}

