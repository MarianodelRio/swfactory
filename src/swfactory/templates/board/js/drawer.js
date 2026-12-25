// --- Drawer -----------------------------------------------------------------------------------------
let drawerKey = "";
function fetchDesign(id) {
  if (EMBEDDED) return;
  fetch("api/design?change=" + encodeURIComponent(id), { cache: "no-store" }).then((r) => r.json()).then((answer) => {
    ui.design[id] = answer.markdown !== undefined ? answer : { error: answer.error || "not found" }; renderDrawer();
  }).catch((e) => { ui.design[id] = { error: e.message }; renderDrawer(); });
}
const tokensInFlight = new Set();
async function fetchTokens(taskId) {
  if (EMBEDDED || !TOKEN || tokensInFlight.has(taskId)) return;
  tokensInFlight.add(taskId);
  if (!ui.tokens[taskId]) { ui.tokens[taskId] = { loading: true }; renderDrawer(); }
  try {
    const reply = await fetch("api/tokens?task=" + encodeURIComponent(taskId), {
      cache: "no-store",
      headers: { "X-Swfactory-Token": TOKEN },
    });
    const text = await reply.text();
    let answer = null;
    try { answer = JSON.parse(text); } catch (e) { answer = null; }
    ui.tokens[taskId] = reply.ok && answer ? answer : { error: (answer && answer.error) || text || `HTTP ${reply.status}` };
  } catch (e) {
    ui.tokens[taskId] = { error: e.message || String(e) };
  } finally {
    tokensInFlight.delete(taskId);
    renderDrawer();
  }
}
const timelineInFlight = new Set();
async function fetchTimeline(taskId) {
  if (EMBEDDED || !TOKEN || timelineInFlight.has(taskId)) return;
  timelineInFlight.add(taskId);
  if (!ui.timelines[taskId]) { ui.timelines[taskId] = { loading: true }; renderDrawer(); }
  try {
    const reply = await fetch("api/timeline?task=" + encodeURIComponent(taskId), {
      cache: "no-store",
      headers: { "X-Swfactory-Token": TOKEN },
    });
    const text = await reply.text();
    let answer = null;
    try { answer = JSON.parse(text); } catch (e) { answer = null; }
    ui.timelines[taskId] = reply.ok && answer ? answer : { error: (answer && answer.error) || text || `HTTP ${reply.status}` };
  } catch (e) {
    ui.timelines[taskId] = { error: e.message || String(e) };
  } finally {
    timelineInFlight.delete(taskId);
    renderDrawer();
  }
}
function rememberTrigger() {
  const active = document.activeElement;
  if (active && !$("drawer").contains(active) && active.dataset && active.dataset.key) lastTriggerKey = active.dataset.key;
}
function openTask(id) {
  rememberTrigger();
  ui.drawer = { kind: "task", id }; setHash(); renderDrawer();
  const task = taskOf(id);
  if (!EMBEDDED && task) {
    fetchTimeline(id);
    if (ui.open.has("tok:" + id)) fetchTokens(id);
  }
}
function openChange(id, fromTask) {
  rememberTrigger();
  ui.drawer = { kind: "change", id, fromTask: fromTask || null }; setHash(); renderDrawer();
  if (!ui.design[id]) fetchDesign(id);
}
function closeDrawer() {
  ui.drawer = null; drawerKey = ""; document.body.classList.remove("drawer-open"); setHash();
  if (lastTriggerKey) {
    const key = lastTriggerKey; lastTriggerKey = "";
    const target = [...document.querySelectorAll("[data-key]")].find((el) => el.dataset.key === key);
    if (target) target.focus({ preventScroll: true });
  }
}
function renderDrawer() {
  const drawer = $("drawer");
  if (!ui.drawer || !data) return closeDrawer();
  const item = ui.drawer.kind === "task" ? taskOf(ui.drawer.id) : changeOf(ui.drawer.id);
  const change = item && ui.drawer.kind === "task" ? changeOf(item.change) : null;
  const runIds = item && ui.drawer.kind === "task" ? (item.runs || []).filter((r) => r.kind !== "subagent").map((r) => r.run)
    : item && item.agent ? [item.agent.run] : [];
  const key = semantic([ui.drawer, item, change && change.title, ui.design[ui.drawer.id], ui.requests[ui.drawer.id],
    ui.changes[ui.drawer.id], runIds.map((id) => ui.commands[id]), ui.pending, ui.armed, data.approval_categories]);
  if (key === drawerKey) return;
  const typing = document.activeElement;
  if (drawer.contains(typing) && ["INPUT", "TEXTAREA", "SELECT"].includes(typing.tagName)) return;
  const scroll = drawer.scrollTop;
  const content = ui.drawer.kind === "task" ? taskDrawer(item) : changeDrawer(item);
  if (!content) return closeDrawer();
  keepingFocus(drawer, () => drawer.replaceChildren(content));
  drawerKey = key;
  drawer.scrollTop = scroll;
  document.body.classList.add("drawer-open");
}
// A criterion checked by a project check or a named verification: "check:test" -> "Check: test".
function howText(how) {
  const named = String(how).match(/^(check|verification):\s*(.+)$/);
  if (!named) return how;
  const names = named[2].split(/\s*,\s*/);
  return `${named[1] === "check" ? "Check" : "Verification"}${names.length > 1 ? "s" : ""}: ${names.join(", ")}`;
}
// The task's introduction: its brief (or the change's goal), what it touches and what it depends on.
function taskIntro(task) {
  const scope = task.scope || [], needs = task.needs || [];
  if (!task.intro && !scope.length && !needs.length) return null;
  return h("div", { class: "sec" }, h("h3", {}, task.intro_source === "brief" ? "Brief" : "About"),
    task.intro ? h("div", { class: "intro" }, task.intro) : null,
    scope.length ? h("div", { class: "intro-kv" }, "Touches", scope.map((g) => h("span", { class: "mono" }, g))) : null,
    needs.length ? h("div", { class: "intro-kv" }, "Depends on", needs.map((id) => taskOf(id)
      ? h("button", { class: "link", onclick: () => openTask(id) }, `${shortId(id)} ${taskOf(id).title}`)
      : h("span", { class: "mono" }, shortId(id)))) : null);
}
function taskDrawer(task) {
  if (!task) return null;
  const change = changeOf(task.change) || {};
  const phase = phaseOf(task);
  const crits = (task.criteria || []).map((c) => h("div", { class: "crit" },
    h("span", { style: `color:${c.status === "verified" ? "var(--green)" : c.status === "failed" ? "var(--red)" : "var(--n8)"}` },
      c.status === "verified" ? "✓" : c.status === "failed" ? "✕" : "○"),
    h("span", { class: "mono faint" }, c.id),
    h("span", { class: "how", title: c.status === "verified" ? "Verified" : cap(c.status.replaceAll("_", " ")) }, howText(c.how))));
  return h("div", { class: "d-in" },
    h("div", { class: "d-top" }, h("span", { class: "mono" }, task.id), "·",
      h("button", { class: "link", onclick: () => openChange(task.change, task.id) }, change.title || task.change),
      button("", { cls: "ghost icon", aria: "Close", icon: ICON.close(), onclick: closeDrawer })),
    h("div", {}, h("h2", { class: "d-title" }, task.title),
      h("div", { class: `st ${phase.tone}`, style: "margin-top:4px" }, h("i", { class: "dot", style: `background:${toneColor(phase.tone)}` }), phase.text)),
    taskIntro(task),
    task.agent ? h("div", { class: "people" },
      h("div", { class: "person" }, avatar(task.agent, { lg: true }), h("div", {}, h("small", {}, "Builds"), [agentName(task.agent), task.model].filter(Boolean).join(" · "))),
      (() => {
        const rev = (task.review_agent && task.review_agent.agent) || task.reviewer;
        if (!rev) return null;
        const why = reviewerWhy(task);
        return h("div", { class: "person" }, avatar(rev, { lg: true }), h("div", {}, h("small", {}, "Reviews"),
          [agentName(rev), task.reviewer_model].filter(Boolean).join(" · "),
          why ? h("div", { class: "faint", style: "font-size:12px" }, `(${why})`) : null));
      })()) : null,
    phone ? null : nextBox(task),
    agentsSection(task),
    tokensSection(task),
    task.criteria && task.criteria.length ? (phone ? lazy("crit:" + task.id, `Acceptance criteria · ${task.acceptance.verified}/${task.acceptance.total}`, () => crits)
      : h("div", { class: "sec" }, h("h3", {}, `Acceptance criteria · ${task.acceptance.verified}/${task.acceptance.total}`), crits)) : null,
    !phone && task.review_diagnosis ? h("div", { class: "sec" }, h("h3", {}, "Review diagnosis"),
      h("div", { class: "callout" }, h("div", {}, `${task.review_diagnosis.failed_rounds}/${task.review_diagnosis.limit} failed review rounds`),
        h("div", { class: "dim" }, task.review_diagnosis.explanation))) : null,
    categoriesSection(task),
    phone ? lazy("hist:" + task.id, "History", () => timeline(task) || []) : timeline(task),
    h("details", { class: "tech" }, h("summary", {}, "Technical details"),
      h("div", { class: "kv" },
        h("span", {}, "Branch"), h("span", { class: "mono" }, task.branch || "—"),
        h("span", {}, "Attempts"), h("span", { class: "num" }, task.attempts || "—"),
        h("span", {}, "Complexity"), h("span", {}, task.complexity || "—"),
        h("span", {}, "Review"), h("span", {}, ((task.review_status || {}).review || "").replaceAll("_", " ") || ((task.required_reviews || []).length ? "required" : "none")),
        h("span", {}, "Next step"), h("span", { class: "mono", style: "word-break:break-word" }, task.next_step || "—"),
        h("span", {}, "Subagents"), h("span", {}, (task.runs || []).filter((r) => r.kind === "subagent").map((r) => r.label || r.type || "subagent").join(", ") || "—")),
      canAct() && task.state === "blocked" ? h("div", { class: "actions", style: "margin-top:8px" },
        button("Unblock", { cls: "sm", key: "tech-unblock:" + task.id, onclick: () => unblockDialog(task) }),
        button("Recover", { cls: "sm", key: "tech-recover:" + task.id, onclick: () => recoverDialog(task) }),
        task.can_continue ? button("Resume", { cls: "sm", key: "tech-resume:" + task.id, onclick: () => resumeTask(task, false) }) : null) : null),
    phone ? nextBox(task) : null);
}
function agentTone(state) {
  if (["working", "starting"].includes(state)) return "blue";
  if (["unstarted", "waiting", "asking", "limited"].includes(state)) return "amber";
  if (["error", "launch_failed", "setup_failed", "stopped"].includes(state)) return "red";
  return "grey";
}
// Tokens are read from the sessions only when the person opens the section, never by the board's refresh.
function tokenCount(n) {
  if (n >= 1e6) return (n / 1e6).toFixed(1).replace(/\.0$/, "") + "M";
  if (n >= 1e3) return (n / 1e3).toFixed(1).replace(/\.0$/, "") + "k";
  return String(n);
}
function tokensBody(taskId) {
  const data = ui.tokens[taskId];
  if (!data || data.loading) return h("div", { class: "faint", style: "font-size:12px;padding:6px 0" }, "Loading…");
  if (data.error) return h("div", { class: "err", style: "padding:6px 0" }, String(data.error));
  const rows = [["Lead", data.roles.lead], ["Helpers", data.roles.helpers], ["Reviewers", data.roles.reviewers], ["Total", data.total]];
  const notes = [];
  const body = rows.map(([label, row], i) => {
    const total = i === rows.length - 1;
    const unknown = (row.unknown || []).length;
    if (unknown) notes.push(`${label}: ${unknown} session${unknown === 1 ? "" : "s"} unknown (${[...new Set(row.unknown)].join("; ")})`
      + (row.tokens ? ", not counted" : ""));
    const cells = row.tokens
      ? ["new", "cached", "written", "output"].map((k) => h("td", { title: row.tokens[k].toLocaleString("en-US") }, tokenCount(row.tokens[k])))
      : [h("td", { colspan: 4, class: "faint" }, unknown ? "unknown" : "—")];
    return h("tr", { class: total ? "tok-total" : "" }, h("td", {}, label), cells);
  });
  return h("div", {},
    h("table", { class: "tok" },
      h("thead", {}, h("tr", {}, ["", "New", "Cached", "Written", "Output"].map((c) => h("th", {}, c)))),
      h("tbody", {}, body)),
    notes.map((n) => h("div", { class: "faint", style: "font-size:11px;padding-top:4px" }, n)));
}
function tokensSection(task) {
  if (EMBEDDED || !(task.runs || []).length) return null;
  const key = "tok:" + task.id;
  const isOpen = ui.open.has(key);
  return h("details", { class: "agent-fold", "data-key": key, open: isOpen ? true : null, ontoggle: (e) => {
    const box = e.currentTarget;
    if (box.open === ui.open.has(key)) return;
    if (box.open) { ui.open.add(key); saveUiState(); fetchTokens(task.id); } else { ui.open.delete(key); saveUiState(); renderDrawer(); }
  } }, h("summary", {}, "Tokens"), isOpen ? tokensBody(task.id) : null);
}
function agentsSection(task) {
  const agents = (task.runs || []).filter((r) => r.kind !== "subagent");
  if (!agents.length) return null;
  return h("div", { class: "sec" }, h("h3", {}, "Agents"), h("div", { class: "agent-list" }, agents.map((r) => {
    const verifying = Boolean(task.verify_lock && r.role === "lead" && r.state === "idle");
    const stateLabel = verifying
      ? (task.verify_lock.state === "queued" ? "waiting for local checks" : "running local checks")
      : AGENT_STATES[r.state] || r.state;
    const tone = verifying ? "blue" : agentTone(r.state);
    const cmd = r.status === "created" ? ui.commands[r.run] : null;
    const actions = [];
    if (canAct()) {
      if (r.active) {
        if (r.status !== "created") actions.push(button("Open terminal", { cls: "sm desk", icon: ICON.terminal(), key: "term:" + r.run,
          onclick: () => focusTerminal({ run: r.run }, "term:" + r.run) }));
        actions.push(armedButton("stop:" + r.run, "Stop", "Stop agent?",
          () => act("stop:" + r.run, "api/runs/stop", { run: r.run }, () => toast(`${cap(r.role || "agent")} stopped`)), "sm", true));
      }
      if (r.status === "created") {
        actions.push(button(r.state === "unstarted" ? "Show command" : "Open again", { cls: "sm", key: "open:" + r.run,
          onclick: () => openRun(task, r.run) }));
      }
      if (r.role === "lead" && !r.active && task.can_continue) {
        actions.push(button("Resume", { cls: "sm", key: "resume:" + task.id, onclick: () => resumeTask(task, false) }));
      }
    }
    return h("div", { class: "agent-card" },
      h("div", { class: "agent-top" },
        avatar(r.provider, { role: r.role }),
        h("div", { class: "agent-info" },
          h("div", { class: "agent-head" },
            h("span", {}, cap(r.role || "agent")),
            r.model ? h("span", { class: "faint mono" }, r.model) : null),
          h("div", { class: "agent-meta" },
            h("span", { class: `st ${tone}`, style: "font-size:12px" },
              h("i", { class: "dot", style: `background:${toneColor(tone)}` }), stateLabel),
            r.since ? ["· started ", when(r.since)] : null)),
        actions.length ? h("div", { class: "agent-acts" }, actions) : null),
      r.detail && ["waiting", "asking", "limited", "error", "setup_failed"].includes(r.state)
        ? h("div", { class: "dim ell", style: "font-size:12px", title: r.detail }, r.detail) : null,
      cmd ? h("div", { class: "agent-cmd" }, h("code", { class: "mono" }, cmd), button("Copy", { cls: "sm", onclick: () => copy(cmd) })) : null);
  })));
}
function nextBox(task) {
  const att = task.attention;
  let text = null, actions = [];
  if (task.starting) {
    text = "Starting: its workspace is being created and its lead agent launched.";
  } else if (task.column === "todo") {
    text = task.state === "ready" ? "Ready to start. Starting creates its workspace and launches the lead agent." : `${waitWords(task)}: it can start once that is merged.`;
    if (task.start_failed) text = [text, h("div", { style: "color:var(--red)" }, attentionText(task))];
    if (canAct()) actions = [task.start_failed ? button("Dismiss", { key: "dismiss:" + task.id, onclick: () => dismissStart(task) }) : null,
      button("Start", { cls: "primary", disabled: task.state !== "ready", key: "start:" + task.id, onclick: () => startDialog(task) }),
      button("Move back to Planning", { cls: "desk", key: "todo:" + task.id, onclick: () => sendToDo(task, true) })];
  } else if (task.column === "planning") {
    text = task.state === "ready" ? "Approved and ready. Send it to To do when you want it in this round of work." : waitWords(task) + ".";
    if (canAct() && task.state !== "pending") actions = [button("Send to To do", { cls: "primary desk", key: "todo:" + task.id, onclick: () => sendToDo(task) })];
  } else if (task.state === "to_merge" && !(task.pull_request && task.pull_request.closed)) {
    text = task.verify_lock ? activityOf(task).text : att && ["ci_failed", "code_scanning_blocked"].includes(att.kind) ? att.text
      : task.ci && task.ci.status === "pending" ? `${task.pull_request && task.pull_request.number ? `PR #${task.pull_request.number}: ` : ""}CI is still running`
      : task.pull_request ? "Finished: review the pull request, then merge it on GitHub or request changes."
      : task.unpublished ? "Not published. Publish to open a pull request."
      : "Finished. " + (task.next_step || "");
    if (waitsForMerge(task)) text = [text, h("div", {}, mergeWaitLine(task))];
    if (scanning(task) || scanningPending(task)) text = [text, scanBox(task)];
    if (canAct()) actions = [
      task.unpublished ? button("Publish", { cls: "primary", key: "publish:" + task.id, onclick: () => publishTask(task) }) : null,
      task.pull_request && safeUrl(task.pull_request.url) ? h("a", { class: "btn primary", href: safeUrl(task.pull_request.url), target: "_blank", rel: "noopener noreferrer" }, `Open PR #${task.pull_request.number}`, ICON.arrow()) : null,
      checkNowButton(task), button("Request changes", { key: "rework:" + task.id, onclick: () => reworkDialog(task) })];
  } else if (att) {
    text = att.kind === "design_change_requested" && task.blocked_detail
      ? [attentionText(task), h("div", { class: "dim", style: "margin-top:4px" }, task.blocked_detail)]
      : attentionText(task);
    actions = [attentionAction(task)];
  } else if (task.state === "done") {
    text = ["Merged ", when(task.merged_at), "."];
  } else if (task.verify_lock || (task.checks_failed || []).length || task.next_step) {
    text = activityOf(task).text;
  }
  if (!text) return null;
  const has = actions.flat().filter(Boolean).length > 0;
  if (phone) return [h("div", { class: "callout" }, h("div", {}, text)), has ? h("div", { class: "pin" }, actions) : null];  // the action stays at the bottom
  return h("div", { class: "callout" }, h("div", {}, text), has ? h("div", { class: "actions" }, actions) : null);
}
const SENSITIVE_STATE = { needed: ["Approval needed", "amber"], outdated: ["Approval expired", "red"], approved: ["Approved", "green"] };
// The category the person is asked about first: an expired approval, then one not given yet.
const pendingApproval = (task) => (task.sensitive || []).find((c) => c.state === "outdated") || (task.sensitive || []).find((c) => c.state === "needed");
function approveCategoryDialog(task, category) {
  const values = {};
  const key = `category:${task.id}:${category.category}`;
  const commit = (category.approval && category.approval.commit) ? category.approval.commit.slice(0, 7) : null;
  openDialog((close) => h("form", { class: "dlg", method: "dialog", onsubmit: (e) => { e.preventDefault();
      if (!(values.note || "").trim()) return toast("Write why you approve it", true); close();
      act(key, "api/tasks/approve-category", { task: task.id, category: category.category, note: values.note.trim() },
        () => toast(`${category.category} approved for ${shortId(task.id)}`)); } },
    h("h2", {}, `Approve ${category.category} for ${shortId(task.id)}`),
    category.description ? h("div", { class: "dim" }, category.description) : null,
    category.state === "outdated" ? h("div", { class: "warn-line" }, `Your approval${commit ? " at " + commit : ""} expired: ${(category.changed || []).join(", ") || "its files"} changed since.`) : null,
    h("div", { class: "faint", style: "font-size:12px" }, "You approve the changes to these files, as they are now. The approval ends if one of them changes; other files do not matter."),
    h("ul", { class: "mono", style: "margin:0;padding-left:18px;font-size:12px" }, category.files.map((f) => h("li", {}, f))),
    h("textarea", { class: "field", required: true, "data-key": key, placeholder: "Why you approve these changes (required)", oninput: (e) => { values.note = e.target.value; } }),
    h("div", { class: "actions" }, cancelButton(close),
      h("button", { class: "btn primary", type: "submit" }, `Approve ${category.category}`))));
}
function categoriesSection(task) {
  const found = task.sensitive || [];
  if (!found.length || !["in_progress", "in_review", "blocked", "interrupted"].includes(task.state)) return null;
  return h("div", { class: "sec" }, h("h3", {}, "Sensitive approvals"), found.map((category) => {
    const [label, tone] = SENSITIVE_STATE[category.state] || SENSITIVE_STATE.needed;
    const done = category.approval;
    return h("div", { class: "callout" },
      h("div", { class: "meta" }, h("span", { class: "mono", style: "color:var(--n12)" }, category.category),
        h("span", { class: `st ${tone}`, style: "font-size:12px" }, done && category.state === "approved" && done.legacy ? "Approved (earlier version)" : label)),
      category.description ? h("div", { class: "dim", style: "font-size:13px" }, category.description) : null,
      h("div", { class: "mono dim", style: "font-size:12px" }, category.files.join(", ")),
      done && category.state === "approved" ? h("div", { class: "dim", style: "font-size:13px" }, "Note: " + done.note, done.commit ? ` · commit ${done.commit.slice(0, 7)}` : "", " · ", when(done.approved_at)) : null,
      category.state !== "approved" && canAct() ? h("div", { class: "actions" },
        button(category.state === "outdated" ? "Approve again" : "Review & approve", { cls: "sm", key: `category:${task.id}:${category.category}`, onclick: () => approveCategoryDialog(task, category) })) : null);
  }));
}
function formatSeconds(sec) {
  if (sec == null) return "";
  const s = Math.round(sec);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60), rem = s % 60;
  return rem ? `${m}m ${rem}s` : `${m}m`;
}
function timeline(task) {
  const data = EMBEDDED ? ((EMBEDDED.timelines || {})[task.id] || null) : ui.timelines[task.id];
  if (!data) return null;
  if (data.loading) return h("div", { class: "sec" }, h("h3", {}, "History"), h("div", { class: "faint", style: "font-size:12px" }, "Loading…"));
  if (data.error) return h("div", { class: "sec" }, h("h3", {}, "History"), h("div", { class: "err" }, String(data.error)));
  const rounds = data.rounds || [];
  if (!rounds.length) return null;
  const dotColor = (s) => s.tone === "red" ? "var(--red-dot)" : s.tone === "amber" ? "var(--amber-dot)"
    : s.tone === "green" ? "var(--green-dot)" : "var(--n8)";
  return h("div", { class: "sec" }, h("h3", {}, "History"),
    data.truncated ? h("div", { class: "faint", style: "font-size:11px" }, data.notice || "Older events not shown") : null,
    rounds.map((r) => h("div", {},
      h("div", { class: "tl-round" }, r.label || `Round ${r.round}`),
      h("div", { class: "timeline" }, (r.steps || []).map((s) => {
        const cls = "ev" + (s.stand_out ? (s.tone === "amber" ? " stand-out-amber" : " stand-out-red") : s.folded ? " folded" : "");
        const dur = s.seconds != null ? formatSeconds(s.seconds) : "";
        return h("div", { class: cls },
          h("i", { class: "dot", style: `background:${dotColor(s)}` }),
          h("div", {}, h("div", { class: "what" }, s.what,
            s.via === "board" ? h("span", { class: "faint" }, " · from board") : null)),
          h("time", { datetime: s.when || "", title: s.when ? new Date(s.when).toLocaleString() : "" },
            dur, dur && s.when ? " · " : "", s.when ? when(s.when) : null));
      })))));
}
// [what to read, the button]: on the phone the button comes after the design and stays at the bottom
function approveBox(change) {
  const text = change.reapproval ? "The design changed after it was approved: its tasks in progress wait until you approve it again."
    : "Read the design. Approving it makes its tasks ready to plan. Or reject it, with a reason.";
  const approve = approveControl(change, `Approve ${change.id}`, `Confirm: approve ${change.id}`);
  const reject = button("Reject", { cls: "ghost reject", key: "reject:" + change.id, onclick: () => rejectDialog(change) });
  const lines = change.critique_warnings || [];
  const note = lines.length ? critiqueWarning(lines) : change.critique && change.critique.status === "reviewed" ? h("div", { class: "faint", style: "font-size:12px" }, "✓ Critical review passed") : null;
  return phone ? [h("div", { class: "callout" }, h("div", {}, text), note), h("div", { class: "pin" }, approve, reject)]
    : [h("div", { class: "callout" }, h("div", {}, text), note, h("div", { class: "actions" }, approve, reject)), null];
}
