// --- What a task is doing, in words -----------------------------------------------------------------
function phaseOf(task) {
  const att = task.attention;
  if (att && att.kind === "usage_limit") return { text: msgText(att), tone: "amber" };
  if (task.state === "blocked") return { text: att && att.kind === "paused" ? tr("Paused")
    : att && att.kind === "design_change_requested" ? tr("Waiting for design")
    : att && att.kind === "blocked" ? tr("Stopped") : tr("Blocked"),
    tone: att && ["blocked", "design_change_requested", "usage_limit", "design_changed", "paused"].includes(att.kind) ? "amber" : "red" };
  if (task.state === "interrupted" || (att && att.kind === "lead_closed")) return { text: tr("Agent stopped"), tone: "red" };
  if (task.state === "in_progress") {
    const ciCheck = reworkPending(task) && ciFixingCheck(task);
    return ciCheck ? { text: tr("Fixing CI ({check})", { check: ciCheck }), tone: "blue" }
      : reworkPending(task) ? { text: tr("Changes requested · round {n}", { n: task.rework.length }), tone: "blue" }
      : { text: tr("In progress"), tone: "blue" };
  }
  if (task.state === "in_review") return { text: reviewWords(task) || tr("In review"), tone: reviewTone(task) };
  if (task.state === "to_merge") return task.pull_request && task.pull_request.closed
    ? { text: tr("Pull request closed"), tone: "red" }
    : att && att.kind === "ci_failed" ? { text: task.ci_fix ? tr("CI failed again after one automatic fix") : tr("CI failed"), tone: "red" }
    : att && att.kind === "code_scanning_blocked" ? { text: tr("Auto-merge stopped"), tone: "red" }
    : att && att.kind === "review_findings" ? { text: tr("Review findings"), tone: "amber" }
    : att && att.kind === "reviewer_ended" ? { text: tr("The reviewer ended without a result"), tone: "amber" }
    : ["running", "reserved", "launch_unknown", "pending"].includes((task.review_status || {}).review)
      ? { text: tr("Reviewing what came in"), tone: "blue" }
    : task.ci && task.ci.status === "pending" ? { text: tr("Waiting for CI"), tone: "blue" }
    : task.unpublished ? { text: tr("Not published"), tone: "amber" }
    : { text: tr("Ready to merge"), tone: "teal" };
  if (task.state === "done") return { text: tr("Merged"), tone: "green" };
  if (task.todo) return task.state === "ready" ? { text: tr("To do"), tone: "grey" } : { text: tr("To do · {reason}", { reason: waitWords(task) }), tone: "grey" };
  if (task.state === "ready") return { text: tr("Ready"), tone: "grey" };
  return { text: waitWords(task), tone: "grey" };
}
function waitWords(task) {
  const dep = (task.reason || "").match(/waiting for (CHG-\d+(?:[.-]\d+)?)/);
  if (dep) return tr("Waits for {id}", { id: shortId(dep[1]) });
  if ((task.reason || "").includes("awaiting approval")) return tr("Design not approved");
  return task.reason || tr("Pending");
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
  if (status === "reviewer_ended") return tr("The reviewer ended without a result");
  if (status === "running" || status === "pending")
    return tr("Review · round {n}", { n: (task.review_details || []).filter((r) => r.type === "review").length + 1 });
  if (status !== "failed") return null;
  if (leadWorking(task)) return tr("Fixing review findings");
  const waiting = (task.runs || []).some(
    (r) => r.kind !== "subagent" && r.role === "lead" && r.active && ["asking", "waiting"].includes(r.state));
  return waiting ? tr("Review findings — waiting for you") : tr("Review findings — no agent working");
}
// The current attempt exists because the person requested changes and the agent has not checkpointed since.
function reworkPending(task) {
  const last = (task.rework || [])[task.rework ? task.rework.length - 1 : 0];
  if (!last || task.state !== "in_progress") return false;
  return !task.last_checkpoint || Date.parse(task.last_checkpoint.at) < Date.parse(last.at);
}
function ciFixingCheck(task) {
  const last = (task.rework || [])[task.rework ? task.rework.length - 1 : 0];
  if (!last || last.source !== "ci") return null;
  return (last.checks || []).join(", ") || "CI";
}
const cap = (s) => s ? s[0].toUpperCase() + s.slice(1) : s;
// The latest thing the agent did, for the card.
function activityOf(task) {
  const cp = task.last_checkpoint;
  if (task.starting && !cp) return { text: tr("Starting…"), at: task.starting.since };
  if (task.attention && task.attention.text && ["blocked", "interrupted"].includes(task.state)) return { text: msgText(task.attention), at: null, tone: "red" };
  const local = localChecks(task);
  if (local) return local;
  if (task.state === "to_merge") {
    const rev = (task.review_status || {}).review;
    if (["running", "reserved", "launch_unknown", "pending"].includes(rev)) {
      return { text: tr("Reviewing what came in"), at: task.updated_at, tone: "blue" };
    }
    const checks = task.checks === "passed"
      ? (task.checks_quick_ci ? tr("Related tests passed locally; full suite in CI") : tr("Checks passed"))
      : null;
    return { text: [checks, rev === "passed" ? tr("review passed") : null].filter(Boolean).join(" · ") || tr("Finished"), at: task.updated_at };
  }
  if (task.state === "in_review") return { text: reviewWords(task) || tr("Waiting for review"), at: task.updated_at, tone: reviewTone(task) };
  if (reworkPending(task)) {
    const ciCheck = ciFixingCheck(task);
    const last = task.rework[task.rework.length - 1];
    return { text: ciCheck ? tr("Fixing CI ({check})", { check: ciCheck }) : last.feedback, at: last.at };
  }
  if (cp) return { text: (cp.done || []).join("; ") || cp.next, at: cp.at };
  return { text: task.agent ? tr("{agent} is starting", { agent: agentName(task.agent) }) : tr("Starting"), at: task.started_at };
}
// The local checks (verify) in words, while they wait or run and after they fail; null otherwise.
function localChecks(task) {
  const lock = task.verify_lock;
  if (!lock) {
    const failed = task.state === "done" ? [] : task.checks_failed || [];
    return failed.length ? { text: tr("Local checks failed: {checks}", { checks: failed.join(", ") }), at: null, tone: "red" } : null;
  }
  const minutes = (seconds) => Math.round(seconds / 60);
  if (lock.state === "queued") {
    const n = lock.position;
    const place = n === 1 ? tr("next")
      : LANG === "en" ? n + (n % 100 > 10 && n % 100 < 14 ? "th" : ["th", "st", "nd", "rd"][n % 10] || "th")
      : `${n}.º`;
    const eta = lock.eta_seconds;
    const waitPart = lock.behind
      ? tr("Local checks: waiting, {place} after {id}", { place, id: shortId(lock.behind) })
      : tr("Local checks: waiting, {place}", { place });
    const etaPart = eta === undefined ? "" : eta ? tr(", starts in ~{minutes} min", { minutes: minutes(eta) }) : tr(", starts soon");
    return { text: waitPart + etaPart, at: null };
  }
  const done = minutes(lock.elapsed_seconds || 0);
  const usual = lock.expected_seconds === undefined ? null : Math.max(1, minutes(lock.expected_seconds));
  const time = usual === null ? (done ? tr(", {done} min so far", { done }) : "")
    : done > usual ? tr(", {done} min, usually ~{usual}", { done, usual })
    : tr(", {done} of ~{usual} min", { done: done || tr("under 1"), usual });
  return { text: lock.step ? tr("Local checks: running {step}{time}", { step: lock.step, time }) : tr("Local checks: running"), at: null };
}
function acDots(task) {
  const { verified, total } = task.acceptance || {};
  if (!total) return null;
  const dots = Array.from({ length: Math.min(total, 8) }, (_, i) => h("i", { class: i < verified ? "on" : "" }));
  return h("span", { class: "meta", title: tr("{verified} of {total} acceptance criteria verified", { verified, total }) },
    h("span", { class: "acs" }, dots), h("span", { class: "num" }, `${verified}/${total}`));
}
// A task ready to merge waits for GitHub: the board asks about every 15 seconds, and says so when it cannot.
const waitsForMerge = (task) => task.state === "to_merge" && Boolean(task.merge_wait) && !(task.ci && task.ci.status === "pending");
function mergeWaitLine(task) {
  if (!waitsForMerge(task)) return null;
  const failed = task.merge_wait.error;
  return h("div", { class: "merge-wait" + (failed ? " bad" : ""), title: failed || "" },
    failed ? tr("Cannot check GitHub for the merge: {error}", { error: failed }) : tr("Waiting for the merge on GitHub…"), prTag(task));
}
const checkMerge = (task) => act("check:" + task.id, "api/tasks/check-merge", { task: task.id }, (d) =>
  toast(d.merged ? tr("{id} was merged: it is Done", { id: shortId(task.id) })
    : d.state === "CLOSED" ? tr("PR #{number} was closed without merging", { number: d.pull_request })
    : tr("PR #{number} is not merged yet on GitHub", { number: d.pull_request })));
const checkNowButton = (task) => waitsForMerge(task) && canAct()
  ? button(tr("Check now"), { cls: "sm", key: "check:" + task.id, onclick: () => checkMerge(task) }) : null;
const publishTask = (task) => act("publish:" + task.id, "api/tasks/publish", { task: task.id }, (d) =>
  toast(d.pull_request ? tr("{id} published: PR #{number}", { id: shortId(task.id), number: d.pull_request.number })
    : tr("{id} branch pushed", { id: shortId(task.id) })));
// New code scanning alerts of the PR (`[git] code_scanning`): warn shows them, block says auto-merge stopped.
const scanning = (task) => task.state === "to_merge" && task.code_scanning && task.code_scanning.count > 0 ? task.code_scanning : null;
const scanningPending = (task) => task.state === "to_merge" && task.code_scanning && task.code_scanning.status === "pending" ? task.code_scanning : null;
function scanLine(task) {
  const scan = scanning(task);
  if (!scan) return scanningPending(task) ? h("div", { class: "dim", style: "font-size:12px" }, tr("Code scanning: pending")) : null;
  if (scan.blocked) return null;  // blocked is the card's own alert line
  return h("div", { class: "warn-line" }, trn("{count} new code scanning alert on PR #{number}", scan.count, { number: task.pull_request.number }));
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
  const text = why ? tr("Reviewed by {agent} ({why})", { agent: agentName(provider), why }) : tr("Reviewed by {agent}", { agent: agentName(provider) });
  return h("div", { class: "faint", style: "font-size:12px" }, text);
}
function scanBox(task) {
  const scan = scanning(task);
  if (!scan) return scanningPending(task) ? h("div", { class: "dim", style: "margin-top:8px" }, tr("Code scanning: pending")) : null;
  const shown = scan.new.slice(0, 5), url = safeUrl(scan.url);
  return h("div", { style: "display:grid;gap:6px;margin-top:8px" },
    h("div", { style: `font-weight:500;color:var(--${scan.blocked ? "red" : "amber"})` }, scan.blocked
      ? trn("Automatic merge is stopped because this pull request introduces {count} new code scanning alert (policy: block).", scan.count)
      : trn("Code scanning · {count} new alert (warn only)", scan.count)),
    shown.map((a) => h("div", { class: "scan-alert" + (scan.blocked ? " blocked" : "") },
      a.severity ? h("span", { class: "sev" }, a.severity) : null,
      h("span", { class: "mono" }, a.rule), h("span", { class: "faint mono" }, `${a.path}:${a.line}`),
      safeUrl(a.url) ? h("a", { class: "tag", href: safeUrl(a.url), target: "_blank", rel: "noopener noreferrer" }, tr("View"), ICON.arrow()) : null)),
    scan.count > shown.length && url ? h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, tr("View all {count} on GitHub", { count: scan.count })) : null,
    scan.blocked ? null : h("div", { class: "faint", style: "font-size:12px" }, tr("Warning only — automatic merge is still allowed.")));
}
function prTag(task) {
  const pr = task.pull_request;
  if (!pr || !pr.number) return null;
  const url = safeUrl(pr.url);
  const text = tr("PR #{number}", { number: pr.number });
  return url ? h("a", { class: "tag", href: url, target: "_blank", rel: "noopener noreferrer", onclick: (e) => e.stopPropagation() },
    text, ICON.arrow()) : h("span", { class: "tag" }, text);
}
function matches(...texts) {
  const q = ui.query.trim().toLowerCase();
  return !q || texts.some((t) => String(t || "").toLowerCase().includes(q));
}

