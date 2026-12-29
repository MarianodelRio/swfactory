// --- Why a card reads as it does ---------------------------------------------------------------------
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
const stateBadge = (item) => h("span", { class: "st " + cardTone(item.card), style: "font-size:12px" }, cardText(item));
// Where the factory does what `why` would ask of the person, its cause is said and nothing looks like asking.
const factoryDoes = (task) => Boolean(task.card.cause && ["Working", "Merging"].includes(task.card.state));
// A task ready to merge waits for GitHub: the board asks about every 15 seconds, and says so when it cannot.
const waitsForMerge = (task) => task.state === "to_merge" && Boolean(task.merge_wait) && !(task.ci && task.ci.status === "pending");
function mergeWaitLine(task) {
  if (!waitsForMerge(task)) return null;
  const failed = task.merge_wait.error;
  const errText = failed && task.merge_wait.error_code ? trErr(task.merge_wait.error_code, failed) : failed;
  return h("div", { class: "merge-wait" + (failed ? " bad" : ""), title: errText || "" },
    failed ? tr("Cannot check GitHub for the merge: {error}", { error: errText }) : tr("Waiting for the merge on GitHub…"), prTag(task));
}
// New code scanning alerts of the PR (`[git] code_scanning`): warn shows them, block says auto-merge stopped.
const scanning = (task) => task.state === "to_merge" && task.code_scanning && task.code_scanning.count > 0 ? task.code_scanning : null;
const scanningPending = (task) => task.state === "to_merge" && task.code_scanning && task.code_scanning.status === "pending" ? task.code_scanning : null;
function reviewerWhy(task) {
  const ra = task.review_agent;
  if (!ra || !ra.why || !ra.source || ra.source === "config") return null;
  return ra.why;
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

const toneColor = (tone) => ({ blue: "var(--blue-dot)", teal: "var(--teal-dot)", green: "var(--green-dot)", amber: "var(--amber-dot)",
  red: "var(--red-dot)", grey: "var(--n8)" })[tone] || "var(--n8)";
