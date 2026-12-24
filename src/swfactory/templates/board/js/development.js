// --- Development --------------------------------------------------------------------------------------
const COLUMNS = [["todo", "To do", "var(--n8)"], ["in_progress", "In progress", "var(--blue-dot)"],
  ["in_review", "In review", "var(--blue-dot)"], ["done", "Done", "var(--green-dot)"]];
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
  const subParts = [`${working} active task${working === 1 ? "" : "s"}`,
    agents ? `${agents} agent${agents === 1 ? "" : "s"} running` : null,
    recentDone ? `${recentDone} merged this week` : null].filter(Boolean);
  const emptySearch = ui.query.trim() && !visible.length && !quickItems.length;
  return h("div", { class: "page" },
    h("div", { class: "head" }, h("div", {}, h("h1", {}, "Development"),
      h("div", { class: "sub" }, subParts.join(" · "),
        activeQuick ? [" · ", h("button", { class: "link", onclick: () => {
          const el = $("quick-changes"); if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
        } }, `${activeQuick} quick change${activeQuick === 1 ? "" : "s"}`)] : null)),
      h("div", { class: "spacer" }),
      groups.length ? h("div", { class: "seg", role: "group", "aria-label": "Filter by group" },
        [["", "All"], ...groups.map((g) => [g, g])].map(([value, label]) => h("button", { "aria-pressed": String(ui.group === value), "data-key": "filter:" + value,
          onclick: () => { ui.group = value; saveUiState(); render(); } }, label))) : null),
    limitBar(visible),
    emptySearch ? h("div", { class: "panel" }, h("div", { class: "empty" },
        h("div", {}, "Nothing matches your search."),
        h("div", { style: "margin-top:10px" }, clearSearchButton())))
      : h("div", { class: "columns" }, COLUMNS.map(([key, label, color]) => column(key, label, color, visible))),
    quickBlock(quickItems));
}
function quickRow(q) {
  const stateLabel = { open: "Open", published: "Waiting to merge", merged: "Merged" }[q.state] || q.state;
  const ringKind = q.state === "merged" ? "done" : q.state === "published" ? "waiting" : "working";
  const marks = [];
  if (q.checks && q.checks.status) {
    const ok = q.checks.status === "passed";
    marks.push(h("span", { class: "qmark " + (ok ? "ok" : "bad") }, ok ? "checks passed" : "checks " + q.checks.status));
  }
  if (q.proof && (q.proof.before || q.proof.after)) {
    const ok = Boolean(q.proof.after && q.proof.after.status === "passed");
    marks.push(h("span", { class: "qmark " + (ok ? "ok" : "") }, ok ? "fix proven" : "fix not proven yet"));
  }
  if (q.review === "passed") marks.push(h("span", { class: "qmark ok" }, "reviewed"));
  const pr = q.pull_request && q.pull_request.number ? (safeUrl(q.pull_request.url)
    ? h("a", { class: "tag", href: safeUrl(q.pull_request.url), target: "_blank", rel: "noopener noreferrer" },
        `PR #${q.pull_request.number}`, ICON.arrow())
    : h("span", { class: "tag" }, `PR #${q.pull_request.number}`)) : null;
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
      h("span", { class: "label" }, "Quick changes"),
      h("span", { class: "count" }, items.length)),
    h("div", { class: "panel" },
      active.map(quickRow),
      merged.length ? h("div", { class: "qfold" },
        h("button", { class: "fold", "aria-expanded": String(showMerged), "data-key": "fold:quick-merged",
          onclick: () => { ui.quickMerged = !showMerged; saveUiState(); render(); } },
          ICON.chevron(), h("span", { class: "faint", style: "font-size:12px" },
            `${merged.length} merged`))) : null,
      showMerged ? merged.map(quickRow) : null));
}
const withinDays = (iso, days) => iso && Date.now() - Date.parse(iso) < days * 86400000;
const unstarted = (task) => (task.runs || []).find((r) => r.kind !== "subagent" && r.state === "unstarted");
// Opens a terminal for a run nobody has started; one the person starts shows its command in the task's panel.
const openRun = (task, run) => act("open:" + run, "api/runs/open", { run }, (d) => {
  if (d.command) { ui.commands[run] = d.command; openTask(task.id); }
  toast(d.command ? "Run the command in any terminal" : d.message || "Terminal opened");
});
const SUGGESTION_LABELS = {
  continue: "Continue",
  set_aside: "Set it aside",
  change_design: "Change the design",
};
function attentionText(task) {
  if (!task.attention) return "";
  if (task.attention.kind === "blocked" && task.attention.suggestion) {
    const label = SUGGESTION_LABELS[task.attention.suggestion] || task.attention.suggestion;
    return `${task.attention.text} · Suggests: ${label}`;
  }
  if (task.attention.kind === "needs_you") {
    const asks = (task.runs || []).find((r) => r.kind !== "subagent" && r.state === "asking");
    if (asks && asks.detail) return "Asks you: " + asks.detail;
    const waiting = (task.runs || []).find((r) => r.kind !== "subagent" && r.state === "waiting");
    if (waiting) return "Waits in its terminal for you" + (waiting.detail ? ": " + waiting.detail : "");
    if (unstarted(task)) return `The ${unstarted(task).role || "agent"} waits for you to start it in a terminal`;
  }
  return task.attention.text;
}
function attentionAction(task) {
  const kind = task.attention.kind;
  if (!canAct()) return null;
  if (kind === "usage_limit") return limitButtons(task);
  if (kind === "agent_account") {
    const installed = (data.providers && data.providers.installed) || [];
    const other = installed.find((p) => p !== task.agent);
    return button("Continue with another agent", { cls: "sm", key: "recover:" + task.id,
      onclick: () => recoverDialog(task, other) });
  }
  if (kind === "unpublished") return [button("Publish", { cls: "sm primary", key: "publish:" + task.id, onclick: () => publishTask(task) }),
    button("Request changes", { cls: "sm", key: "rework:" + task.id, onclick: () => reworkDialog(task) })];
  if (["ready_to_merge", "ci_failed", "ci_pending", "code_scanning_blocked"].includes(kind)) return [prTag(task) ? h("a", { class: kind === "ready_to_merge" ? "btn sm primary" : "btn sm", href: safeUrl(task.pull_request.url) || "#",
      target: "_blank", rel: "noopener noreferrer", onclick: (e) => e.stopPropagation() }, `Open PR #${task.pull_request.number}`, ICON.arrow()) : null,
    button("Request changes", { cls: "sm", key: "rework:" + task.id, onclick: () => reworkDialog(task) })];
  if (kind === "needs_you") {
    if (task.can_continue) return button("Resume", { cls: "sm", key: "resume:" + task.id, onclick: () => resumeTask(task, false) });
    const waits = unstarted(task);
    if (waits) return button("Show command", { cls: "sm", key: "open:" + waits.run, onclick: () => openRun(task, waits.run) });
    const asking = (task.runs || []).find((r) => r.kind !== "subagent" && r.active && ["waiting", "asking", "limited", "error"].includes(r.state));
    return asking ? button("Open terminal", { cls: "sm desk", icon: ICON.terminal(), key: "term:" + task.id, onclick: () => focusTerminal({ run: asking.run }, "term:" + task.id) }) : null;
  }
  if (["blocked", "paused", "review_stuck"].includes(kind)) {  // one way out: talk to the agent, or start a new one
    if (task.lead_run && task.liveness === "alive")
      return button("Open terminal", { cls: "sm desk", icon: ICON.terminal(), key: "term:" + task.id, onclick: () => focusTerminal({ task: task.id }, "term:" + task.id) });
    return button("Start a new agent", { cls: "sm", key: "recover:" + task.id, onclick: () => recoverDialog(task) });
  }
  if (kind === "category_approval" || kind === "approval_expired") {
    const category = pendingApproval(task);
    return category ? button(category.state === "outdated" ? "Approve again" : "Review & approve", { cls: "sm", key: `category:${task.id}:${category.category}`,
      onclick: () => approveCategoryDialog(task, category) }) : null;
  }
  if (kind === "design_changed") return button("Review design", { cls: "sm", onclick: () => { switchView("planning"); ui.open.add(task.change); openChange(task.change); } });
  if (kind === "design_change_requested") return button("View design", { cls: "sm", onclick: () => { switchView("planning"); ui.open.add(task.change); openChange(task.change); } });
  const recover = ["lead_closed", "interrupted", "workspace_missing"].includes(kind)
    ? button("Recover", { cls: "sm", key: "recover:" + task.id, onclick: () => recoverDialog(task) }) : null;
  if (["lead_closed", "interrupted"].includes(kind) && task.can_continue)
    return [button("Resume", { cls: "sm", key: "resume:" + task.id, onclick: () => resumeTask(task, false) }), recover];
  if (recover) return recover;
  if (kind === "pr_closed") return prTag(task);
  return null;
}
function copy(text) {
  (navigator.clipboard ? navigator.clipboard.writeText(text) : Promise.reject()).then(
    () => toast(`Copied: ${text}`), () => toast(text));
}
// Every alert is on the card of its task, in its column. This bar is only for the one thing that belongs to no card: all the usage limits at once.
function limitBar(tasks) {
  const stopped = canAct() ? tasks.filter((t) => t.attention && t.attention.kind === "usage_limit") : [];
  const resumable = stopped.filter((t) => t.can_resume), movable = stopped.filter((t) => t.can_relaunch);
  if (stopped.length < 2) return null;
  return h("section", { class: "limit-bar", "aria-label": "Usage limits" },
    h("span", {}, `${stopped.length} tasks stopped at a usage limit`), h("span", { class: "spacer" }),
    resumable.length ? button("Resume all", { cls: "sm", onclick: () => resumeAll(resumable, false) }) : null,
    movable.length ? armedButton("relaunch-all", "Relaunch all", `Relaunch ${movable.length} tasks?`,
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
        h("span", {}, "Ready to merge"), h("span", { class: "count" }, ready.length)), ready.map(card)] : null,
      reviewing.length ? [h("div", { class: "sect" + (ready.length ? " sect-line" : "") }, h("i", { class: "dot", style: "background:var(--blue-dot)" }),
        h("span", {}, "Reviewing"), h("span", { class: "count" }, reviewing.length)), reviewing.map(card)] : null];
  } else if (key === "done") {
    const recent = list.filter((t) => withinDays(t.merged_at, DONE_DAYS));
    const older = list.length - recent.length;
    body = (ui.showOldDone ? list : recent).map(card);
    if (older && !ui.showOldDone) extra = h("button", { class: "more desk", "data-key": "more", onclick: () => { ui.showOldDone = true; saveUiState(); render(); } }, `Show ${older} older`);
  } else body = list.map(card);
  const startable = key === "todo" ? list.filter((t) => t.state === "ready") : [];
  const empty = { todo: "Send tasks here from Planning.", in_progress: "Nothing being built.", in_review: "Nothing to review or merge.",
    done: "Nothing merged this week." }[key];
  const col = h("div", { class: "col", "data-col": key },
    h("div", { class: "col-h" }, h("i", { class: "dot", style: `background:${color}` }), label, h("span", { class: "count" }, list.length),
      canAct() && startable.length > 1 ? button(`Start all ${startable.length}`, { cls: "sm ghost desk", onclick: () => startAll(startable) }) : null),
    key === "in_progress" ? h("div", { class: "drop-hint" }, "Drop here to start") : null,
    list.length ? body : h("div", { class: "empty panel", style: "border-style:dashed" }, empty), extra);
  if (key === "in_progress" && canAct()) {
    col.addEventListener("dragover", (e) => { if (ui.dragging) { e.preventDefault(); col.classList.add("drop"); } });
    col.addEventListener("dragleave", () => col.classList.remove("drop"));
    col.addEventListener("drop", (e) => { e.preventDefault(); col.classList.remove("drop"); document.body.classList.remove("is-dragging");
      const task = taskOf(ui.dragging); ui.dragging = null; if (task) startDialog(task); });
  }
  return col;
}
function startAll(tasks) {
  const values = {};
  openDialog((close) => h("form", { class: "dlg", method: "dialog", onsubmit: (e) => { e.preventDefault(); close();
      runBatch(tasks, (t) => "start:" + t.id, "api/tasks/launch",
        (t) => ({ task: t.id, agent: values.agent, reviewer: values.reviewer }),
        (n) => `Started ${n} task${n === 1 ? "" : "s"}`); } },
    h("h2", {}, `Start ${tasks.length} tasks`), h("div", { class: "dim" }, tasks.map((t) => shortId(t.id)).join(", ")),
    providerForm(values, true),
    h("div", { class: "actions" }, cancelButton(close),
      h("button", { class: "btn primary", type: "submit" }, "Start all"))));
}
// What an agent's run record says it is doing (from swfactory's own hooks).
const AGENT_STATES = { unstarted: "waiting for you to start it", starting: "starting", working: "working", waiting: "waiting for you in its terminal", asking: "asks you", waiting_review: "waiting for the review", idle: "finished", limited: "usage limit",
  error: "error", ended: "ended", stopped: "stopped", launch_failed: "did not start", setup_failed: "setup failed" };
// A quiet tag for each sensitive category the task touches and the person has not approved yet (at most 2).
function sensitiveTags(task) {
  const open = (task.sensitive || []).filter((c) => c.state !== "approved");
  if (!open.length) return null;
  return [open.slice(0, 2).map((c) => h("span", { class: "tag", title: c.files.join(", ") }, "Approve: " + c.category)),
    open.length > 2 ? h("span", { class: "tag" }, `+${open.length - 2} more`) : null];
}
function card(task) {
  const change = changeOf(task.change) || {};
  const stopped = Boolean(task.attention && ["usage_limit", "needs_you", "agent_account", "design_changed", "design_change_requested", "blocked", "category_approval", "approval_expired", "unpublished"].includes(task.attention.kind));
  const tone = stopped ? " amber" : task.attention && task.attention.kind !== "ready_to_merge" ? " red"
    : task.state === "to_merge" && !(task.ci && task.ci.status === "pending") ? " teal" : "";
  const openKey = pressed(() => openTask(task.id));
  if (task.state === "done") return h("article", { class: "card quiet", "data-key": "card:" + task.id, role: "button", tabindex: "0", onclick: () => openTask(task.id), onkeydown: openKey },
    h("div", { class: "meta" }, h("span", { class: "mono" }, shortId(task.id)), h("span", { class: "ell" }, change.title || task.change)),
    h("div", { class: "ctitle clamp-2" }, task.title),
    h("div", { class: "meta" }, h("span", { class: "st green", style: "font-size:12px" }, "Merged"), h("span", {}, when(task.merged_at))),
    (task.merge_warnings || []).length ? h("div", { class: "critique-warn" },
      h("ul", {}, task.merge_warnings.map((w) => h("li", {}, w)))) : null,
    (task.can_cleanup || (task.merge_warnings || []).length) && canAct() ? h("div", { class: "actions" },
      task.can_cleanup ? button("Clean up", { cls: "sm", key: "cleanup:" + task.id, onclick: () => cleanupDialog(task) }) : null,
      (task.merge_warnings || []).length ? button("Dismiss", { cls: "sm ghost", key: "dismiss-warn:" + task.id,
        onclick: () => dismissMergeWarnings(task) }) : null) : null);
  const activity = activityOf(task);
  const draggable = task.column === "todo" && task.state === "ready" && canAct() && !busyWith("start:" + task.id);
  const asking = ["in_progress", "in_review"].includes(task.column) && task.needs_you
    ? (task.runs || []).find((r) => r.kind !== "subagent" && r.active && r.status !== "created" && ["waiting", "asking", "limited", "error"].includes(r.state)) : null;
  const kind = task.attention ? task.attention.kind : "";
  const alert = task.attention && !["ready_to_merge", "ci_pending"].includes(kind) && task.column !== "todo" ? attentionText(task) : null;
  const lead = (task.runs || []).find((r) => r.kind !== "subagent" && r.role === "lead");
  const leadReply = lead && lead.active && !["todo", "planning"].includes(task.column) && ["in_progress", "in_review"].includes(task.state)
    && (lead.state === "asking" || replyState(lead.run).sent || replyState(lead.run).sending)  // a finished turn: in the panel
    ? replyBox(lead, { rows: 2 }) : null;
  const leadTag = task.needs_you ? h("span", { class: "tag warn", style: "margin-left:auto", title: asking && asking.state === "asking" ? "The agent asked you something" : "An agent is waiting for you" },
      asking && asking.state === "asking" ? "Asks you" : "Needs you")
    : lead && lead.state === "waiting_review" ? h("span", { class: "tag info", style: "margin-left:auto", title: "Its agent waits in the background for the review" }, "Waiting for the review")
    : lead && lead.state === "idle" && lead.active && task.state === "in_progress" && !task.verify_lock ? h("span", { class: "tag", style: "margin-left:auto", title: "Its agent ended its turn without asking anything" }, "Finished")
    : null;
  const actions = task.column === "todo" ? [] : [
    asking && kind !== "blocked" && canAct() ? button("Open terminal", { cls: "sm desk", icon: ICON.terminal(), key: "term:" + task.id,
      onclick: () => focusTerminal({ run: asking.run }, "term:" + task.id) }) : null,
    task.attention && task.attention.kind === "usage_limit" && canAct() ? limitButtons(task) : null,
    ["agent_account", "design_changed", "design_change_requested", "lead_closed", "interrupted", "blocked", "paused", "review_stuck", "workspace_missing", "category_approval", "approval_expired"].includes(kind) && canAct() ? attentionAction(task) : null,
    checkNowButton(task),
    task.unpublished && canAct() ? button("Publish", { cls: "sm primary", key: "publish:" + task.id, onclick: () => publishTask(task) }) : null,
    task.state === "to_merge" && canAct() ? button("Request changes", { cls: "sm ghost", key: "rework:" + task.id, onclick: () => reworkDialog(task) }) : null,
  ].flat().filter(Boolean);
  const node = h("article", { class: "card" + tone, "data-key": "card:" + task.id, role: "button", tabindex: "0", draggable: draggable ? "true" : null, onclick: () => openTask(task.id), onkeydown: openKey },
    h("div", { class: "meta" }, h("span", { class: "mono" }, shortId(task.id)), h("span", { class: "ell" }, change.title || task.change)),
    h("div", { class: "ctitle clamp-2" }, task.title),
    task.column === "todo" ? h("div", { class: "card-foot" },
        task.start_failed ? h("span", { class: "clamp-2", style: "color:var(--red);font-size:12px", title: task.start_failed.reason }, attentionText(task))
          : h("span", { class: "st grey", style: "font-size:12px" }, task.state === "ready" ? "Ready to start" : waitWords(task)),
        h("span", { class: "spacer" }),
        canAct() ? [task.start_failed ? button("Dismiss", { cls: "sm ghost", key: "dismiss:" + task.id, onclick: () => dismissStart(task) }) : null,
          button("Start", { cls: "sm", key: "start:" + task.id, disabled: task.state !== "ready", onclick: () => startDialog(task) }),
          button("", { cls: "sm ghost icon desk", aria: "Move back to Planning", title: "Move back to Planning", icon: ICON.close(), key: "todo:" + task.id, onclick: () => sendToDo(task, true) })] : null)
      : [h("div", { class: "activity" }, h("span", { class: "avs" }, avatar(task.agent, { role: "lead" }),
            task.state === "in_review" && task.reviewer && task.reviewer !== task.agent ? avatar(task.reviewer, { role: "reviewer" }) : null),
          h("span", { class: "clamp-2", style: stopped ? "color:var(--amber)" : alert || activity.tone === "red" ? "color:var(--red)" : null }, alert || activity.text),
          activity.at && !alert ? h("span", { class: "faint", style: "flex:none" }, "· ", when(activity.at)) : null,
          leadTag
            || (task.liveness === "alive" && task.state === "in_progress" ? h("i", { class: "dot pulse", title: "Agent running", style: "width:6px;height:6px;background:var(--blue-dot);margin-left:auto" }) : null)),
        mergeWaitLine(task), scanLine(task), reviewAgentLine(task),
        leadReply,
        h("div", { class: "card-foot" }, acDots(task), waitsForMerge(task) ? null : task.state === "to_merge" ? prTag(task) : null,
          task.ci && task.ci.status === "failed" ? h("span", { class: "tag bad" }, "CI failed") : null,
          task.ci && task.ci.status === "pending" ? h("span", { class: "tag info" }, "CI running") : null,
          task.ci && task.ci.status === "passed" ? h("span", { class: "tag" }, "CI passed") : null,
          scanning(task) ? (scanning(task).blocked ? h("span", { class: "tag bad" }, "Auto-merge stopped")
            : h("span", { class: "tag warn" }, plural(scanning(task).count, "scanning alert"))) : null,
          task.rework && task.rework.length ? h("span", { class: "tag" }, `Round ${task.rework.length + 1}`) : null,
          task.checks === "failed" ? h("span", { class: "tag bad" }, "Checks failed") : null,
          sensitiveTags(task),
          task.unread_notes ? h("span", { class: "tag warn" }, `${task.unread_notes} unread note${task.unread_notes > 1 ? "s" : ""}`) : null),
        actions.length ? h("div", { class: "card-acts" }, actions) : null]);
  if (draggable) {
    node.addEventListener("dragstart", (e) => { ui.dragging = task.id; node.classList.add("dragging"); document.body.classList.add("is-dragging"); e.dataTransfer.setData("text/plain", task.id); });
    node.addEventListener("dragend", () => { ui.dragging = null; node.classList.remove("dragging"); document.body.classList.remove("is-dragging"); });
  }
  return node;
}

