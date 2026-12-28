// --- What a task is doing, in words -----------------------------------------------------------------
const WHY_UI = {
  start_failed: { tone: "red" },
  pilot_held: { tone: "red" },
  workspace_missing: { tone: "red" },
  setup_failed: { tone: "red" },
  account_error: { tone: "red" },
  agent_error: { tone: "red" },
  pr_closed: { tone: "red" },
  agent_closed: { tone: "red" },
  checks_failed: { tone: "red" },
  ci_failed: { tone: "red" },
  scanning_blocked: { tone: "red" },
  merge_failed: { tone: "red" },
  review_stuck: { tone: "red" },
  merge_unchecked: { tone: "red" },
  usage_limit: { tone: "amber" },
  design_changed: { tone: "amber" },
  design_change_requested: { tone: "amber" },
  paused: { tone: "amber" },
  blocked: { tone: "amber" },
  agent_asks: { tone: "amber" },
  agent_permission: { tone: "amber" },
  agent_unstarted: { tone: "amber" },
  category_approval: { tone: "amber" },
  approval_expired: { tone: "amber" },
  reviewer_ended: { tone: "amber" },
  findings_unattended: { tone: "amber" },
  agent_idle: { tone: "amber" },
  agent_unknown: { tone: "amber" },
  incoming_findings: { tone: "amber" },
  incoming_review_needed: { tone: "amber" },
  not_published: { tone: "amber" },
  pushed_no_pr: { tone: "amber" },
  finished: { tone: "amber" },
  ready_to_merge: { tone: "teal" },
  done: { tone: "green" },
  merged_cleanup: { tone: "green" },
  starting: { tone: "blue" },
  checks_queued: { tone: "blue" },
  checks_running: { tone: "blue" },
  pause_requested: { tone: "blue" },
  review_running: { tone: "blue" },
  fixing_findings: { tone: "blue" },
  changes_requested: { tone: "blue" },
  agent_starting: { tone: "blue" },
  working_quiet: { tone: "blue" },
  working: { tone: "blue" },
  incoming_review_running: { tone: "blue" },
  merging: { tone: "blue" },
  ci_running: { tone: "blue" },
  scanning_pending: { tone: "blue" },
  design_not_approved: { tone: "grey" },
  waiting_dependency: { tone: "grey" },
  not_queued: { tone: "grey" },
  ready_to_start: { tone: "grey" },
  unknown: { tone: "grey" },
};
function whyUi(why) {
  const code = (why && why.code) || "unknown";
  return WHY_UI[code] || WHY_UI.unknown;
}
function whyNextText(why) {
  if (!why) return "";
  return why.next_msg ? msgText({ text: why.next, msg: why.next_msg }) : (why.next || "");
}
function whyTooltip(why) {
  if (!why) return "";
  const parts = [msgText(why)];
  const next = whyNextText(why);
  if (next) parts.push(tr("Next: {next}", { next }));
  if (why.since) parts.push(tr("since {when}", { when: ago(why.since) }));
  return parts.join("\n");
}
// --- The card: the server's one engine says its state word, cause, button and whether to notify ----
const cardText = (item) => msgText({ text: item.card.state, msg: item.card.state_msg });
const causeText = (item) => item.card.cause ? msgText({ text: item.card.cause, msg: item.card.cause_msg }) : "";
const cardLit = (card) => card.state === "Stopped" || card.notify;
function cardTone(card) {
  if (card.state === "Stopped") return "red";
  if (card.button === "merge") return "teal";
  if (card.button === "approve" || card.button === "approve_category") return "amber";
  if (card.state === "Done") return "green";
  return ["Idea", "To do"].includes(card.state) || card.state.startsWith("Waits for ") ? "grey" : "blue";
}
const stateBadge = (item, style) => h("span", { class: "st " + cardTone(item.card), style: "font-size:12px" + (style || "") }, cardText(item));
// Where the factory does what `why` would ask of the person, its cause is said and nothing looks like asking.
const factoryDoes = (task) => Boolean(task.card && task.card.cause && ["Working", "Merging"].includes(task.card.state));
function toneOf(task) {
  const tone = whyUi(task.why).tone;
  return factoryDoes(task) && tone !== "grey" ? "blue" : tone;
}
function phaseOf(task) {
  if (task.why) return { text: factoryDoes(task) ? causeText(task) : msgText(task.why), tone: toneOf(task) };
  if (task.state === "done") return { text: tr("Merged"), tone: "green" };
  return { text: tr("No reason recorded."), tone: "grey" };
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
function verifyTimePart(lock) {
  if (!lock) return "";
  const minutes = (seconds) => Math.round(seconds / 60);
  if (lock.state === "queued") {
    const eta = lock.eta_seconds;
    return eta === undefined ? "" : eta ? tr(", starts in ~{minutes} min", { minutes: minutes(eta) }) : tr(", starts soon");
  }
  const done = minutes(lock.elapsed_seconds || 0);
  const usual = lock.expected_seconds === undefined ? null : Math.max(1, minutes(lock.expected_seconds));
  if (usual === null) return done ? tr(", {done} min so far", { done }) : "";
  return done > usual ? tr(", {done} min, usually ~{usual}", { done, usual })
    : tr(", {done} of ~{usual} min", { done: done || tr("under 1"), usual });
}
// The latest checkpoint or quick-CI status for `working` / `working_quiet` / `to_merge`.
function activityOf(task) {
  const cp = task.last_checkpoint;
  if (task.state === "to_merge") {
    const checks = task.checks === "passed"
      ? (task.checks_quick_ci ? tr("Related tests passed locally; full suite in CI") : tr("Checks passed"))
      : null;
    const rev = (task.review_status || {}).review;
    return { text: [checks, rev === "passed" ? tr("review passed") : null].filter(Boolean).join(" · ") || tr("Finished"), at: task.updated_at };
  }
  if (cp) return { text: (cp.done || []).join("; ") || cp.next, at: cp.at };
  return { text: msgText(task.why) || tr("Starting"), at: task.started_at };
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
  const errText = failed && task.merge_wait.error_code ? trErr(task.merge_wait.error_code, failed) : failed;
  return h("div", { class: "merge-wait" + (failed ? " bad" : ""), title: errText || "" },
    failed ? tr("Cannot check GitHub for the merge: {error}", { error: errText }) : tr("Waiting for the merge on GitHub…"), prTag(task));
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

