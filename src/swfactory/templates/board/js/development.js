// --- Development --------------------------------------------------------------------------------------
const COLUMNS = [["todo", tr("To do"), "var(--n8)"], ["in_progress", tr("In progress"), "var(--blue-dot)"],
  ["in_review", tr("In review"), "var(--blue-dot)"], ["done", tr("Done"), "var(--green-dot)"]];
function developmentView() {
  const groups = (data.groups || []).filter((g) => (data.changes || []).some((c) => c.group === g));
  if (!groups.includes(ui.group)) ui.group = "";  // a remembered filter whose group is gone would hide every task
  const visible = data.tasks.filter((t) => t.column !== "planning")
    .filter((t) => !ui.group || ((changeOf(t.change) || {}).group || "") === ui.group)
    .filter((t) => matches(t.id, t.title, (changeOf(t.change) || {}).title));
  const working = visible.filter((t) => ["in_progress", "in_review"].includes(t.state)).length;
  const agents = visible.filter((t) => ["in_progress", "in_review"].includes(t.state) && t.liveness === "alive").length;
  const recentDone = visible.filter((t) => t.column === "done" && withinDays(t.merged_at, DONE_DAYS)).length;
  const quickItems = (data.quick || []).filter((q) => matches(q.id, q.what, q.branch, q.why));
  const activeQuick = quickItems.filter((q) => q.state === "open" || q.state === "published").length;
  const subParts = [trn("{count} active task", working),
    agents ? trn("{count} agent running", agents) : null,
    recentDone ? trn("{count} merged this week", recentDone) : null].filter(Boolean);
  const emptySearch = ui.query.trim() && !visible.length && !quickItems.length;
  return h("div", { class: "page" },
    h("div", { class: "head" }, h("div", {}, h("h1", {}, tr("Development")),
      h("div", { class: "sub" }, subParts.join(" · "),
        activeQuick ? [" · ", h("button", { class: "link", onclick: () => {
          const el = $("quick-changes"); if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
        } }, trn("{count} quick change", activeQuick))] : null)),
      h("div", { class: "spacer" }),
      groups.length ? h("div", { class: "seg", role: "group", "aria-label": tr("Filter by group") },
        [["", tr("All")], ...groups.map((g) => [g, g])].map(([value, label]) => h("button", { "aria-pressed": String(ui.group === value), "data-key": "filter:" + value,
          onclick: () => { ui.group = value; saveUiState(); render(); } }, label))) : null),
    limitBar(visible),
    emptySearch ? h("div", { class: "panel" }, h("div", { class: "empty" },
        h("div", {}, tr("Nothing matches your search.")),
        h("div", { style: "margin-top:10px" }, clearSearchButton())))
      : h("div", { class: "columns" }, COLUMNS.map(([key, label, color]) => column(key, label, color, visible))),
    quickBlock(quickItems));
}
function quickRow(q) {
  const stateLabel = { open: tr("Open"), published: tr("Waiting to merge"), merged: tr("Merged|quick") }[q.state] || q.state;
  const ringKind = q.state === "merged" ? "done" : q.state === "published" ? "waiting" : "working";
  const marks = [];
  if (q.checks && q.checks.status) {
    const ok = q.checks.status === "passed";
    marks.push(h("span", { class: "qmark " + (ok ? "ok" : "bad") }, ok ? tr("checks passed") : tr("checks {status}", { status: trEnum(q.checks.status, "checks") })));
  }
  if (q.proof && (q.proof.before || q.proof.after)) {
    const ok = Boolean(q.proof.after && q.proof.after.status === "passed");
    marks.push(h("span", { class: "qmark " + (ok ? "ok" : "") }, ok ? tr("fix proven") : tr("fix not proven yet")));
  }
  if (q.review === "passed") marks.push(h("span", { class: "qmark ok" }, tr("reviewed")));
  const pr = q.pull_request && q.pull_request.number ? (safeUrl(q.pull_request.url)
    ? h("a", { class: "tag", href: safeUrl(q.pull_request.url), target: "_blank", rel: "noopener noreferrer" },
        tr("PR #{number}", { number: q.pull_request.number }), ICON.arrow())
    : h("span", { class: "tag" }, tr("PR #{number}", { number: q.pull_request.number }))) : null;
  return h("div", { class: "qrow" },
    ring(ringKind),
    h("div", { class: "grow ell", title: q.why ? `${q.what} — ${q.why}` : q.what }, q.what),
    marks.length ? h("span", { class: "qmarks" }, marks) : null,
    h("span", { class: "faint", style: "font-size:12px" }, stateLabel),
    h("span", { class: "faint", style: "font-size:12px" }, when(q.finished_at || q.started_at)),
    pr);
}
function quickBlock(items) {
  if (!items.length) return null;
  const active = items.filter((q) => q.state !== "merged");
  const merged = items.filter((q) => q.state === "merged");
  const showMerged = Boolean(ui.quickMerged);
  return h("section", { class: "block", id: "quick-changes" },
    h("div", { class: "block-h" },
      h("span", { class: "label" }, tr("Quick changes")),
      h("span", { class: "count" }, items.length)),
    h("div", { class: "panel" },
      active.map(quickRow),
      merged.length ? h("div", { class: "qfold" },
        h("button", { class: "fold", "aria-expanded": String(showMerged), "data-key": "fold:quick-merged",
          onclick: () => { ui.quickMerged = !showMerged; saveUiState(); render(); } },
          ICON.chevron(), h("span", { class: "faint", style: "font-size:12px" },
            trn("{count} merged", merged.length)))) : null,
      showMerged ? merged.map(quickRow) : null));
}
const withinDays = (iso, days) => iso && Date.now() - Date.parse(iso) < days * 86400000;
const unstarted = (task) => (task.runs || []).find((r) => r.kind !== "subagent" && r.state === "unstarted");
// Opens a terminal for a run nobody has started; one the person starts shows its command in the task's panel.
const openRun = (task, run) => act("open:" + run, "api/runs/open", { run }, (d) => {
  if (d.command) { cacheSet(ui.commands, run, d.command, run); openTask(task.id); }
  toast(d.command ? tr("Run the command in any terminal") : d.message || tr("Terminal opened"));
});
const SUGGESTION_LABELS = {
  continue: tr("Continue"),
  set_aside: tr("Set it aside"),
  change_design: tr("Change the design"),
};
function whyText(task) {
  const w = task.why;
  if (!w) return "";
  if (w.code === "blocked" && task.blocked_suggestion) {
    const label = SUGGESTION_LABELS[task.blocked_suggestion] || task.blocked_suggestion;
    return tr("{text} · Suggests: {suggestion}", { text: msgText(w), suggestion: label });
  }
  return msgText(w);
}
const isCiPassedMerge = (task) => Boolean(
  task.why && actionCode(task) === "ready_to_merge" && task.integrate === "merge"
  && task.ci && task.ci.status === "passed" && task.pull_request && task.pull_request.number
);
// A task Pilot set aside keeps the buttons of what it was before (in `why.refs`).
const isHeld = (task) => Boolean(task.why && task.why.code === "pilot_held");
function actionCode(task) {
  const under = isHeld(task) && (task.why.refs || []).find((r) => r.type === "why_code");
  return under ? under.id : (task.why && task.why.code) || "";
}
const retryButton = (task) => isHeld(task) && canAct()
  ? button(tr("Retry"), { cls: "sm", key: "pilot-retry:" + task.id, onclick: () => retryPilot(task) }) : null;
const retryPilot = (task) => act("pilot-retry:" + task.id, "api/pilot/retry", { task: task.id },
  () => toast(tr("The pilot will try {id} again", { id: shortId(task.id) })));
function attentionAction(task) {
  const code = actionCode(task);
  if (!canAct()) return null;
  if (code === "usage_limit") return limitButtons(task);
  if (code === "account_error") {
    const installed = (data.providers && data.providers.installed) || [];
    const other = installed.find((p) => p !== task.agent);
    return button(tr("Continue with another agent"), { cls: "sm", key: "recover:" + task.id,
      onclick: () => recoverDialog(task, other) });
  }
  if (code === "not_published") return [button(tr("Publish"), { cls: "sm primary", key: "publish:" + task.id, onclick: () => publishTask(task) }),
    button(tr("Request changes"), { cls: "sm", key: "rework:" + task.id, onclick: () => reworkDialog(task) })];
  if (["ready_to_merge", "ci_failed", "ci_running", "scanning_blocked", "scanning_pending",
       "incoming_findings", "incoming_review_needed", "merge_unchecked", "pushed_no_pr", "finished"].includes(code)) {
    const ciMerge = isCiPassedMerge(task);
    return [
      code === "ci_failed" && !task.ci_fix && task.ci_fix_mode !== "off"
        ? button(tr("Fix CI"), { cls: "sm primary", key: "fix-ci:" + task.id, onclick: () => fixCiTask(task) }) : null,
      ciMerge ? button(tr("Publish"), { cls: "sm primary", key: "publish:" + task.id, onclick: () => publishTask(task) }) : null,
      prTag(task) ? h("a", { class: code === "ready_to_merge" && !ciMerge ? "btn sm primary" : "btn sm", href: safeUrl(task.pull_request.url) || "#",
        target: "_blank", rel: "noopener noreferrer", onclick: (e) => e.stopPropagation() }, tr("Open PR #{number}", { number: task.pull_request.number }), ICON.arrow()) : null,
      button(tr("Request changes"), { cls: "sm", key: "rework:" + task.id, onclick: () => reworkDialog(task) })];
  }
  if (["agent_asks", "agent_permission", "agent_unstarted", "agent_error", "agent_idle",
       "agent_unknown", "setup_failed", "reviewer_ended", "findings_unattended"].includes(code)) {
    if (task.can_continue) return button(tr("Resume"), { cls: "sm", key: "resume:" + task.id, onclick: () => resumeTask(task, false) });
    const waits = unstarted(task);
    if (waits) return button(tr("Show command"), { cls: "sm", key: "open:" + waits.run, onclick: () => openRun(task, waits.run) });
    const asking = (task.runs || []).find((r) => r.kind !== "subagent" && r.active && r.status !== "created" && ["waiting", "asking", "limited", "error", "idle"].includes(r.state));
    if (asking) return [button(tr("Open terminal"), { cls: "sm primary desk", icon: ICON.terminal(), key: "term:" + task.id, onclick: () => focusTerminal({ run: asking.run }, "term:" + task.id) }),
      h("span", { class: "mob-only" }, tr("Answer it in its terminal on your computer"))];
    if (["setup_failed", "agent_error", "agent_unknown", "findings_unattended"].includes(code)) {
      return button(tr("Recover"), { cls: "sm", key: "recover:" + task.id, onclick: () => recoverDialog(task) });
    }
    return null;
  }
  if (["blocked", "paused", "review_stuck"].includes(code)) {  // one way out: talk to the agent, or start a new one
    if (task.lead_run && task.liveness === "alive")
      return button(tr("Open terminal"), { cls: "sm desk", icon: ICON.terminal(), key: "term:" + task.id, onclick: () => focusTerminal({ task: task.id }, "term:" + task.id) });
    return button(tr("Start a new agent"), { cls: "sm", key: "recover:" + task.id, onclick: () => recoverDialog(task) });
  }
  if (code === "category_approval" || code === "approval_expired") {
    const category = pendingApproval(task);
    return category ? button(category.state === "outdated" ? tr("Approve again") : tr("Review & approve"), { cls: "sm", key: `category:${task.id}:${category.category}`,
      onclick: () => approveCategoryDialog(task, category) }) : null;
  }
  if (code === "design_changed") return button(tr("Review design"), { cls: "sm", onclick: () => { switchView("planning"); ui.open.add(task.change); openChange(task.change); } });
  if (code === "design_change_requested") return button(tr("View design"), { cls: "sm", onclick: () => { switchView("planning"); ui.open.add(task.change); openChange(task.change); } });
  const recover = ["agent_closed", "workspace_missing"].includes(code)
    ? button(tr("Recover"), { cls: "sm", key: "recover:" + task.id, onclick: () => recoverDialog(task) }) : null;
  if (code === "agent_closed" && task.can_continue)
    return [button(tr("Resume"), { cls: "sm primary", key: "resume:" + task.id, onclick: () => resumeTask(task, false) }), recover];
  if (recover) return recover;
  if (code === "pr_closed") return [
    button(tr("Publish"), { cls: "sm primary", key: "publish:" + task.id, onclick: () => publishTask(task) }),
    prTag(task) ? h("a", { class: "btn sm", href: safeUrl(task.pull_request.url) || "#",
      target: "_blank", rel: "noopener noreferrer", onclick: (e) => e.stopPropagation() }, tr("Open PR #{number}", { number: task.pull_request.number }), ICON.arrow()) : null,
    button(tr("Request changes"), { cls: "sm", key: "rework:" + task.id, onclick: () => reworkDialog(task) })];
  if (isHeld(task)) {
    if (task.state === "to_merge" && task.unpublished) return button(tr("Publish"), { cls: "sm primary", key: "publish:" + task.id, onclick: () => publishTask(task) });
    if (task.can_continue) return button(tr("Resume"), { cls: "sm primary", key: "resume:" + task.id, onclick: () => resumeTask(task, false) });
    if (task.lead_run && task.liveness === "alive") return button(tr("Open terminal"), { cls: "sm desk", icon: ICON.terminal(), key: "term:" + task.id, onclick: () => focusTerminal({ task: task.id }, "term:" + task.id) });
  }
  return null;
}
function copy(text) {
  (navigator.clipboard ? navigator.clipboard.writeText(text) : Promise.reject()).then(
    () => toast(tr("Copied: {text}", { text })), () => toast(text));
}
// Every alert is on the card of its task, in its column. This bar is only for the one thing that belongs to no card: all the usage limits at once.
function limitBar(tasks) {
  const stopped = canAct() ? tasks.filter((t) => t.why && actionCode(t) === "usage_limit") : [];
  const resumable = stopped.filter((t) => t.can_resume), movable = stopped.filter((t) => t.can_relaunch);
  if (stopped.length < 2) return null;
  return h("section", { class: "limit-bar", "aria-label": tr("Usage limits") },
    h("span", {}, trn("{count} task stopped at a usage limit", stopped.length)), h("span", { class: "spacer" }),
    resumable.length ? button(tr("Resume all"), { cls: "sm", onclick: () => resumeAll(resumable, false) }) : null,
    movable.length ? armedButton("relaunch-all", tr("Relaunch all"), trn("Relaunch {count} task?", movable.length),
      () => resumeAll(movable, true), "sm", true) : null);
}
function column(key, label, color, tasks) {
  let list = tasks.filter((t) => t.column === key);
  let body;
  let extra = null;
  if (key === "in_review") {
    const ready = list.filter((t) => t.state === "to_merge"), reviewing = list.filter((t) => t.state !== "to_merge");
    body = [
      ready.length ? [h("div", { class: "sect" }, h("i", { class: "dot", style: "background:var(--teal-dot)" }),
        h("span", {}, tr("Ready to merge")), h("span", { class: "count" }, ready.length)), ready.map(card)] : null,
      reviewing.length ? [h("div", { class: "sect" + (ready.length ? " sect-line" : "") }, h("i", { class: "dot", style: "background:var(--blue-dot)" }),
        h("span", {}, tr("Reviewing")), h("span", { class: "count" }, reviewing.length)), reviewing.map(card)] : null];
  } else if (key === "done") {
    const recent = list.filter((t) => withinDays(t.merged_at, DONE_DAYS));
    const older = list.length - recent.length;
    body = (ui.showOldDone ? list : recent).map(card);
    if (older && !ui.showOldDone) extra = h("button", { class: "more desk", "data-key": "more", onclick: () => { ui.showOldDone = true; saveUiState(); render(); } }, trn("Show {count} older", older));
  } else body = list.map(card);
  const startable = key === "todo" ? list.filter((t) => t.state === "ready") : [];
  const empty = { todo: tr("Send tasks here from Planning."), in_progress: tr("Nothing being built."), in_review: tr("Nothing to review or merge."),
    done: tr("Nothing merged this week.") }[key];
  const col = h("div", { class: "col", "data-col": key },
    h("div", { class: "col-h" }, h("i", { class: "dot", style: `background:${color}` }), label, h("span", { class: "count" }, list.length),
      canAct() && startable.length > 1 ? button(tr("Start all {count}", { count: startable.length }), { cls: "sm ghost desk", onclick: () => startAll(startable) }) : null),
    key === "in_progress" ? h("div", { class: "drop-hint" }, tr("Drop here to start")) : null,
    list.length ? body : h("div", { class: "empty panel", style: "border-style:dashed" }, empty), extra);
  if (key === "in_progress" && canAct()) {
    col.addEventListener("dragover", (e) => { if (ui.dragging) { e.preventDefault(); col.classList.add("drop"); } });
    col.addEventListener("dragleave", () => col.classList.remove("drop"));
    col.addEventListener("drop", (e) => { e.preventDefault(); col.classList.remove("drop"); document.body.classList.remove("is-dragging");
      const task = taskOf(ui.dragging), off = ui.dragOffset || { x: 0, y: 0 };
      ui.dragging = null; ui.dragOffset = null;
      if (task && Number.isFinite(e.clientX) && Number.isFinite(e.clientY)) {
        ui.dropped = { key: "card:" + task.id, left: e.clientX - off.x, top: e.clientY - off.y };
      }
      if (task) startDialog(task); });
  }
  return col;
}
function startAll(tasks) {
  const values = {};
  openDialog((close) => h("form", { class: "dlg", method: "dialog", onsubmit: (e) => { e.preventDefault(); close();
      runBatch(tasks, (t) => "start:" + t.id, "api/tasks/launch",
        (t) => ({ task: t.id, agent: values.agent, reviewer: values.reviewer }),
        (n) => trn("Started {count} task", n)); } },
    h("h2", {}, trn("Start {count} task", tasks.length)), h("div", { class: "dim" }, tasks.map((t) => shortId(t.id)).join(", ")),
    providerForm(values, true),
    h("div", { class: "actions" }, cancelButton(close),
      h("button", { class: "btn primary", type: "submit" }, tr("Start all")))));
}
// What an agent's run record says it is doing (from swfactory's own hooks).
const AGENT_STATES = { unstarted: tr("waiting for you to start it"), starting: tr("starting"), working: tr("working"), waiting: tr("waiting for you in its terminal"), asking: tr("asks you"), waiting_review: tr("waiting for the review"), idle: tr("finished"), limited: tr("usage limit"),
  error: tr("error"), ended: tr("ended"), stopped: tr("stopped"), launch_failed: tr("did not start"), setup_failed: tr("setup failed") };
// A quiet tag for each sensitive category the task touches and the person has not approved yet (at most 2).
function sensitiveTags(task) {
  const open = (task.sensitive || []).filter((c) => c.state !== "approved");
  if (!open.length) return null;
  return [open.slice(0, 2).map((c) => h("span", { class: "tag", title: c.files.join(", ") }, tr("Approve: {category}", { category: c.category }))),
    open.length > 2 ? h("span", { class: "tag" }, tr("+{count} more", { count: open.length - 2 })) : null];
}
function cardLine(task) {
  const w = task.why;
  const cp = task.last_checkpoint;
  if (w && (w.code === "working" || w.code === "working_quiet")) {
    if (cp) return { text: (cp.done || []).join("; ") || cp.next, at: cp.at };
  }
  if (w && w.code === "changes_requested" && reworkPending(task)) {
    const ciCheck = ciFixingCheck(task);
    const last = task.rework[task.rework.length - 1];
    return { text: ciCheck ? tr("Fixing CI ({check})", { check: ciCheck }) : (last.feedback || msgText(w)), at: last.at };
  }
  if (w && (w.code === "checks_queued" || w.code === "checks_running") && task.verify_lock) {
    return { text: msgText(w) + verifyTimePart(task.verify_lock), at: null };
  }
  return { text: whyText(task), at: null };
}
function card(task) {
  const change = changeOf(task.change) || {};
  const w = task.why;
  const code = (w && w.code) || "";
  const whyTone = whyUi(w).tone;
  const tone = ["amber", "red", "teal"].includes(whyTone) ? " " + whyTone : "";
  const tip = whyTooltip(w);
  const openKey = pressed(() => openTask(task.id));
  const mergeWarns = (task.merge_warnings_msg && task.merge_warnings_msg.length)
    ? task.merge_warnings_msg : (task.merge_warnings || []);
  if (task.state === "done") return h("article", { class: "card quiet", "data-key": "card:" + task.id, role: "button", tabindex: "0", onclick: () => openTask(task.id), onkeydown: openKey },
    h("div", { class: "meta" }, h("span", { class: "mono" }, shortId(task.id)), h("span", { class: "ell" }, change.title || task.change)),
    h("div", { class: "ctitle clamp-2" }, task.title),
    h("div", { class: "meta" }, h("span", { class: "st green", style: "font-size:12px" }, tr("Merged")), h("span", {}, when(task.merged_at))),
    mergeWarns.length ? h("div", { class: "critique-warn" },
      h("ul", {}, mergeWarns.map((warn) => h("li", {}, lineText(warn))))) : null,
    (task.can_cleanup || mergeWarns.length) && canAct() ? h("div", { class: "actions" },
      task.can_cleanup ? button(tr("Clean up"), { cls: "sm", key: "cleanup:" + task.id, onclick: () => cleanupDialog(task) }) : null,
      mergeWarns.length ? button(tr("Dismiss"), { cls: "sm ghost", key: "dismiss-warn:" + task.id,
        onclick: () => dismissMergeWarnings(task) }) : null) : null);
  const line = cardLine(task);
  const draggable = task.column === "todo" && task.state === "ready" && canAct() && !busyWith("start:" + task.id);
  const asking = ["in_progress", "in_review"].includes(task.column) && task.why_needs_you
    ? (task.runs || []).find((r) => r.kind !== "subagent" && r.active && r.status !== "created" && ["waiting", "asking", "limited", "error", "idle"].includes(r.state)) : null;
  const lead = (task.runs || []).find((r) => r.kind !== "subagent" && r.role === "lead");
  const leadTag = task.why_needs_you && ["in_progress", "in_review"].includes(task.column) ? h("span", { class: "tag warn", style: "margin-left:auto", title: asking && asking.state === "asking" ? tr("The agent asked you something") : tr("An agent is waiting for you") },
      asking && asking.state === "asking" ? tr("Asks you") : tr("Needs you"))
    : lead && lead.state === "waiting_review" ? h("span", { class: "tag info", style: "margin-left:auto", title: tr("Its agent waits in the background for the review") }, tr("Waiting for the review"))
    : null;
  const ciMerge = isCiPassedMerge(task);
  const under = actionCode(task);
  const actions = task.column === "todo" ? [] : [
    under === "usage_limit" && canAct() ? limitButtons(task) : null,
    (["agent_asks", "agent_permission", "agent_unstarted", "agent_error", "agent_idle", "agent_unknown", "setup_failed",
     "account_error", "design_changed", "design_change_requested", "agent_closed", "blocked", "paused", "review_stuck",
     "workspace_missing", "category_approval", "approval_expired", "reviewer_ended", "findings_unattended"].includes(under)
      || (isHeld(task) && task.state !== "to_merge" && under !== "usage_limit")) && canAct() ? attentionAction(task) : null,
    under === "ci_failed" && !task.ci_fix && task.ci_fix_mode !== "off" && canAct()
      ? button(tr("Fix CI"), { cls: "sm primary", key: "fix-ci:" + task.id, onclick: () => fixCiTask(task) }) : null,
    checkNowButton(task),
    (task.unpublished || under === "not_published" || under === "pr_closed" || ciMerge) && canAct() ? button(tr("Publish"), { cls: "sm primary", key: "publish:" + task.id, onclick: () => publishTask(task) }) : null,
    task.state === "to_merge" && canAct() ? button(tr("Request changes"), { cls: "sm ghost", key: "rework:" + task.id, onclick: () => reworkDialog(task) }) : null,
    retryButton(task),
  ].flat().filter(Boolean);
  const lineColor = whyTone === "amber" ? "color:var(--amber)" : whyTone === "red" ? "color:var(--red)" : null;
  const node = h("article", { class: "card" + tone, "data-key": "card:" + task.id, role: "button", tabindex: "0", draggable: draggable ? "true" : null, onclick: () => openTask(task.id), onkeydown: openKey },
    h("div", { class: "meta" }, h("span", { class: "mono" }, shortId(task.id)), h("span", { class: "ell" }, change.title || task.change)),
    h("div", { class: "ctitle clamp-2" }, task.title),
    task.column === "todo" ? h("div", { class: "card-foot" },
        code === "start_failed" || isHeld(task) ? h("span", { class: "clamp-2", style: "color:var(--red);font-size:12px", title: tip }, line.text)
          : h("span", { class: "st grey", style: "font-size:12px", title: tip }, line.text),
        h("span", { class: "spacer" }),
        canAct() ? [retryButton(task), code === "start_failed" ? button(tr("Dismiss"), { cls: "sm ghost", key: "dismiss:" + task.id, onclick: () => dismissStart(task) }) : null,
          button(tr("Start"), { cls: "sm", key: "start:" + task.id, disabled: task.state !== "ready", onclick: () => startDialog(task) }),
          button("", { cls: "sm ghost icon desk", aria: tr("Move back to Planning"), title: tr("Move back to Planning"), icon: ICON.close(), key: "todo:" + task.id, onclick: () => sendToDo(task, true) })] : null)
      : [h("div", { class: "activity" }, h("span", { class: "avs" }, avatar(task.agent, { role: tr("lead") }),
            task.state === "in_review" && task.reviewer && task.reviewer !== task.agent ? avatar(task.reviewer, { role: tr("reviewer") }) : null),
          h("span", { class: lineColor ? "ell alert-line" : "clamp-2", title: tip || null, style: lineColor }, line.text),
          line.at ? h("span", { class: "faint", style: "flex:none" }, "· ", when(line.at)) : null,
          leadTag
            || (task.liveness === "alive" && task.state === "in_progress" ? h("i", { class: "dot pulse", title: tr("Agent running"), style: "width:6px;height:6px;background:var(--blue-dot);margin-left:auto" }) : null)),
        mergeWaitLine(task), scanLine(task), reviewAgentLine(task),
        h("div", { class: "card-foot" }, acDots(task), waitsForMerge(task) ? null : task.state === "to_merge" ? prTag(task) : null,
          task.ci && task.ci.status === "failed" ? h("span", { class: "tag bad" }, tr("CI failed")) : null,
          task.ci && task.ci.status === "pending" ? h("span", { class: "tag info" }, tr("Waiting for CI")) : null,
          task.ci && task.ci.status === "passed" ? h("span", { class: "tag" }, tr("CI passed")) : null,
          scanning(task) ? (scanning(task).blocked ? h("span", { class: "tag bad" }, tr("Auto-merge stopped"))
            : h("span", { class: "tag warn" }, trn("{count} scanning alert", scanning(task).count))) : null,
          task.rework && task.rework.length ? h("span", { class: "tag" }, tr("Round {n}", { n: task.rework.length + 1 })) : null,
          task.checks === "failed" ? h("span", { class: "tag bad" }, tr("Checks failed")) : null,
          sensitiveTags(task)),
        actions.length ? h("div", { class: "card-acts" }, actions) : null]);
  if (draggable) {
    node.addEventListener("dragstart", (e) => {
      const r = node.getBoundingClientRect();
      ui.dragging = task.id;
      ui.dragOffset = Number.isFinite(e.clientX) && Number.isFinite(e.clientY) ? { x: e.clientX - r.left, y: e.clientY - r.top } : { x: 0, y: 0 };
      node.classList.add("dragging"); document.body.classList.add("is-dragging"); e.dataTransfer.setData("text/plain", task.id);
    });
    node.addEventListener("dragend", () => { ui.dragging = null; ui.dragOffset = null; node.classList.remove("dragging"); document.body.classList.remove("is-dragging"); });
  }
  return node;
}

