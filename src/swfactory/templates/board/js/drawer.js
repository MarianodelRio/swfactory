// --- Drawer -----------------------------------------------------------------------------------------
let drawerKey = "";
function fetchDesign(id) {
  if (EMBEDDED) return;
  const openId = () => ui.drawer && ui.drawer.id;
  fetch("api/design?change=" + encodeURIComponent(id), { cache: "no-store" }).then((r) => r.json()).then((answer) => {
    cacheSet(ui.design, id, answer.markdown !== undefined ? answer : { error: answer.error || tr("not found") }, openId()); renderDrawer();
  }).catch((e) => { cacheSet(ui.design, id, { error: e.message }, openId()); renderDrawer(); });
}
const tokensInFlight = new Set();
async function fetchTokens(taskId) {
  if (EMBEDDED || !TOKEN || tokensInFlight.has(taskId)) return;
  tokensInFlight.add(taskId);
  const openId = () => ui.drawer && ui.drawer.id;
  if (!ui.tokens[taskId]) { cacheSet(ui.tokens, taskId, { loading: true }, openId()); renderDrawer(); }
  try {
    const reply = await fetch("api/tokens?task=" + encodeURIComponent(taskId), {
      cache: "no-store",
      headers: { "X-Swfactory-Token": TOKEN },
    });
    const text = await reply.text();
    let answer = null;
    try { answer = JSON.parse(text); } catch (e) { answer = null; }
    cacheSet(ui.tokens, taskId, reply.ok && answer ? answer : { error: (answer && answer.error) || text || `HTTP ${reply.status}` }, openId());
  } catch (e) {
    cacheSet(ui.tokens, taskId, { error: e.message || String(e) }, openId());
  } finally {
    tokensInFlight.delete(taskId);
    renderDrawer();
  }
}
const timelineInFlight = new Set();
async function fetchTimeline(taskId) {
  if (EMBEDDED || !TOKEN || timelineInFlight.has(taskId)) return;
  timelineInFlight.add(taskId);
  const openId = () => ui.drawer && ui.drawer.id;
  if (!ui.timelines[taskId]) { cacheSet(ui.timelines, taskId, { loading: true }, openId()); renderDrawer(); }
  try {
    const reply = await fetch("api/timeline?task=" + encodeURIComponent(taskId), {
      cache: "no-store",
      headers: { "X-Swfactory-Token": TOKEN },
    });
    const text = await reply.text();
    let answer = null;
    try { answer = JSON.parse(text); } catch (e) { answer = null; }
    cacheSet(ui.timelines, taskId, reply.ok && answer ? answer : { error: (answer && answer.error) || text || `HTTP ${reply.status}` }, openId());
  } catch (e) {
    cacheSet(ui.timelines, taskId, { error: e.message || String(e) }, openId());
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
    ui.changes[ui.drawer.id], runIds.map((id) => ui.commands[id]), ui.pending, ui.armed, data.approval_categories,
    ui.timelines[ui.drawer.id], ui.tokens[ui.drawer.id], ui.open.has("tok:" + ui.drawer.id)]);
  if (key === drawerKey) return;
  const typing = document.activeElement;
  if (drawer.contains(typing) && ["INPUT", "TEXTAREA", "SELECT"].includes(typing.tagName)) return;
  const scroll = drawer.scrollTop;
  const content = ui.drawer.kind === "task" ? taskDrawer(item) : changeDrawer(item);
  if (!content) return closeDrawer();
  const wasOpen = document.body.classList.contains("drawer-open");
  keepingFocus(drawer, () => drawer.replaceChildren(content));
  drawerKey = key;
  drawer.scrollTop = scroll;
  document.body.classList.add("drawer-open");
  // Only when it opens (a later redraw never takes focus from elsewhere): the panel itself, so Tab
  // starts inside it without drawing a focus ring on a button for mouse and touch users.
  if (!wasOpen) drawer.focus({ preventScroll: true });
}
// A criterion checked by a project check or a named verification: "check:test" -> "Check: test".
function howText(how) {
  const named = String(how).match(/^(check|verification):\s*(.+)$/);
  if (!named) return how;
  const names = named[2].split(/\s*,\s*/);
  return named[1] === "check"
    ? trn("Check: {names}", names.length, { names: names.join(", ") })
    : trn("Verification: {names}", names.length, { names: names.join(", ") });
}
// The task's introduction: its brief (or the change's goal), what it touches and what it depends on.
function taskIntro(task) {
  const scope = task.scope || [], needs = task.needs || [];
  if (!task.intro && !scope.length && !needs.length) return null;
  return h("div", { class: "sec" }, h("h3", {}, task.intro_source === "brief" ? tr("Brief") : tr("About")),
    task.intro ? h("div", { class: "intro" }, task.intro) : null,
    scope.length ? h("div", { class: "intro-kv" }, tr("Touches"), scope.map((g) => h("span", { class: "mono" }, g))) : null,
    needs.length ? h("div", { class: "intro-kv" }, tr("Depends on"), needs.map((id) => taskOf(id)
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
    h("span", { class: "how", title: c.status === "verified" ? tr("Verified") : cap(trEnum(c.status)) }, howText(c.how))));
  return h("div", { class: "d-in" },
    h("div", { class: "d-top" }, h("span", { class: "mono" }, task.id), "·",
      h("button", { class: "link", onclick: () => openChange(task.change, task.id) }, change.title || task.change),
      button("", { cls: "ghost icon", aria: tr("Close"), icon: ICON.close(), onclick: closeDrawer })),
    h("div", {}, h("h2", { class: "d-title" }, task.title),
      h("div", { class: `st ${phase.tone}`, style: "margin-top:4px" }, h("i", { class: "dot", style: `background:${toneColor(phase.tone)}` }), phase.text)),
    taskIntro(task),
    task.agent ? h("div", { class: "people" },
      h("div", { class: "person" }, avatar(task.agent, { lg: true }), h("div", {}, h("small", {}, tr("Builds")), [agentName(task.agent), task.model].filter(Boolean).join(" · "))),
      (() => {
        const rev = (task.review_agent && task.review_agent.agent) || task.reviewer;
        if (!rev) return null;
        const why = reviewerWhy(task);
        return h("div", { class: "person" }, avatar(rev, { lg: true }), h("div", {}, h("small", {}, tr("Reviews|verb")),
          [agentName(rev), task.reviewer_model].filter(Boolean).join(" · "),
          why ? h("div", { class: "faint", style: "font-size:12px" }, `(${why})`) : null));
      })()) : null,
    phone ? null : nextBox(task),
    agentsSection(task),
    tokensSection(task),
    task.criteria && task.criteria.length ? (phone ? lazy("crit:" + task.id, tr("Acceptance criteria · {verified}/{total}", { verified: task.acceptance.verified, total: task.acceptance.total }), () => crits)
      : h("div", { class: "sec" }, h("h3", {}, tr("Acceptance criteria · {verified}/{total}", { verified: task.acceptance.verified, total: task.acceptance.total })), crits)) : null,
    !phone && task.review_diagnosis ? h("div", { class: "sec" }, h("h3", {}, tr("Review diagnosis")),
      h("div", { class: "callout" }, h("div", {}, tr("{failed}/{limit} failed review rounds", { failed: task.review_diagnosis.failed_rounds, limit: task.review_diagnosis.limit })),
        h("div", { class: "dim" }, task.review_diagnosis.explanation))) : null,
    categoriesSection(task),
    phone ? lazy("hist:" + task.id, tr("History"), () => timeline(task) || []) : timeline(task),
    h("details", { class: "tech" }, h("summary", {}, tr("Technical details")),
      h("div", { class: "kv" },
        h("span", {}, tr("Branch")), h("span", { class: "mono" }, task.branch || "—"),
        h("span", {}, tr("Attempts")), h("span", { class: "num" }, task.attempts ? fmtNumber(task.attempts) : "—"),
        h("span", {}, tr("Complexity")), h("span", {}, task.complexity ? trEnum(task.complexity) : "—"),
        h("span", {}, tr("Review|noun")), h("span", {}, (task.review_status || {}).review ? trEnum(task.review_status.review, "review") : ((task.required_reviews || []).length ? tr("required") : tr("none"))),
        h("span", {}, tr("Next step")), h("span", { class: "mono", style: "word-break:break-word" }, task.next_step || "—"),
        h("span", {}, tr("Subagents")), h("span", {}, (task.runs || []).filter((r) => r.kind === "subagent").map((r) => r.label || r.type || "subagent").join(", ") || "—")),
      canAct() && task.state === "blocked" ? h("div", { class: "actions", style: "margin-top:8px" },
        button(tr("Unblock"), { cls: "sm", key: "tech-unblock:" + task.id, onclick: () => unblockDialog(task) }),
        button(tr("Recover"), { cls: "sm", key: "tech-recover:" + task.id, onclick: () => recoverDialog(task) }),
        task.can_continue ? button(tr("Resume"), { cls: "sm", key: "tech-resume:" + task.id, onclick: () => resumeTask(task, false) }) : null) : null),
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
  if (!data || data.loading) return h("div", { class: "faint", style: "font-size:12px;padding:6px 0" }, tr("Loading…"));
  if (data.error) return h("div", { class: "err", style: "padding:6px 0" }, String(data.error));
  const rows = [[tr("Lead"), data.roles.lead], [tr("Helpers"), data.roles.helpers], [tr("Reviewers"), data.roles.reviewers], [tr("Total"), data.total]];
  const notes = [];
  const body = rows.map(([label, row], i) => {
    const total = i === rows.length - 1;
    const unknown = (row.unknown || []).length;
    if (unknown) notes.push(
      row.tokens
        ? trn("{label}: {count} session unknown ({reasons}), not counted", unknown, { label, reasons: [...new Set(row.unknown)].join("; ") })
        : trn("{label}: {count} session unknown ({reasons})", unknown, { label, reasons: [...new Set(row.unknown)].join("; ") })
    );
    const cells = row.tokens
      ? ["new", "cached", "written", "output"].map((k) => h("td", { title: fmtNumber(row.tokens[k]) }, tokenCount(row.tokens[k])))
      : [h("td", { colspan: 4, class: "faint" }, unknown ? tr("unknown") : "—")];
    return h("tr", { class: total ? "tok-total" : "" }, h("td", {}, label), cells);
  });
  return h("div", {},
    h("table", { class: "tok" },
      h("thead", {}, h("tr", {}, ["", tr("New"), tr("Cached"), tr("Written"), tr("Output")].map((c) => h("th", {}, c)))),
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
  } }, h("summary", {}, tr("Tokens")), isOpen ? tokensBody(task.id) : null);
}
function agentsSection(task) {
  const agents = (task.runs || []).filter((r) => r.kind !== "subagent");
  if (!agents.length) return null;
  return h("div", { class: "sec" }, h("h3", {}, tr("Agents")), h("div", { class: "agent-list" }, agents.map((r) => {
    const verifying = Boolean(task.verify_lock && r.role === "lead" && r.state === "idle");
    const stateLabel = verifying
      ? (task.verify_lock.state === "queued" ? tr("waiting for local checks") : tr("running local checks"))
      : AGENT_STATES[r.state] || r.state;
    const tone = verifying ? "blue" : agentTone(r.state);
    const cmd = r.status === "created" ? ui.commands[r.run] : null;
    const actions = [];
    if (canAct()) {
      if (r.active) {
        if (r.status !== "created") actions.push(button(tr("Open terminal"), { cls: "sm desk", icon: ICON.terminal(), key: "term:" + r.run,
          onclick: () => focusTerminal({ run: r.run }, "term:" + r.run) }));
        actions.push(armedButton("stop:" + r.run, tr("Stop"), tr("Stop agent?"),
          () => act("stop:" + r.run, "api/runs/stop", { run: r.run }, () => toast(tr("{role} stopped", { role: cap(trRole(r.role)) }))), "sm", true));
      }
      if (r.status === "created") {
        actions.push(button(r.state === "unstarted" ? tr("Show command") : tr("Open again"), { cls: "sm", key: "open:" + r.run,
          onclick: () => openRun(task, r.run) }));
      }
      if (r.role === "lead" && !r.active && task.can_continue) {
        actions.push(button(tr("Resume"), { cls: "sm", key: "resume:" + task.id, onclick: () => resumeTask(task, false) }));
      }
    }
    return h("div", { class: "agent-card" },
      h("div", { class: "agent-top" },
        avatar(r.provider, { role: r.role ? trRole(r.role) : "" }),
        h("div", { class: "agent-info" },
          h("div", { class: "agent-head" },
            h("span", {}, cap(trRole(r.role))),
            r.model ? h("span", { class: "faint mono" }, r.model) : null),
          h("div", { class: "agent-meta" },
            h("span", { class: `st ${tone}`, style: "font-size:12px" },
              h("i", { class: "dot", style: `background:${toneColor(tone)}` }), stateLabel),
            r.since ? ["· ", tr("started"), " ", when(r.since)] : null)),
        actions.length ? h("div", { class: "agent-acts" }, actions) : null),
      r.detail && ["waiting", "asking", "limited", "error", "setup_failed"].includes(r.state)
        ? h("div", { class: "dim ell", style: "font-size:12px", title: r.detail }, r.detail) : null,
      cmd ? h("div", { class: "agent-cmd" }, h("code", { class: "mono" }, cmd), button(tr("Copy"), { cls: "sm", onclick: () => copy(cmd) })) : null);
  })));
}
function nextBox(task) {
  const w = task.why || { code: "unknown", who: "nobody", text: "", msg: null, next: "", next_msg: null, command: null, since: null };
  const mainText = ["working", "working_quiet"].includes(w.code) && task.last_checkpoint
    ? activityOf(task).text : whyText(task);  // while it works, its latest news says more
  const next = factoryDoes(task) ? "" : whyNextText(w);
  const extras = [];
  if (w.code === "design_change_requested" && task.blocked_detail) {
    extras.push(h("div", { class: "dim", style: "margin-top:4px" }, task.blocked_detail));
  }
  if (waitsForMerge(task)) extras.push(h("div", {}, mergeWaitLine(task)));
  if (scanning(task) || scanningPending(task)) extras.push(scanBox(task));
  let actions = [];
  if (canAct()) {
    if (task.column === "todo") {
      actions = [
        w.code === "start_failed" ? button(tr("Dismiss"), { key: "dismiss:" + task.id, onclick: () => dismissStart(task) }) : null,
        button(tr("Start"), { cls: "primary", disabled: task.state !== "ready", key: "start:" + task.id, onclick: () => startDialog(task) }),
        button(tr("Move back to Planning"), { key: "todo:" + task.id, onclick: () => sendToDo(task, true) }),
        retryButton(task),
      ];
    } else if (task.column === "planning") {
      if (task.state !== "pending") actions = [button(tr("Send to To do"), { cls: "primary", key: "todo:" + task.id, onclick: () => sendToDo(task) })];
    } else if (task.state === "to_merge") {
      const prClosed = Boolean(task.pull_request && task.pull_request.closed);
      actions = [
        task.card.button === "merge" ? cardButton(task) : null,
        actionCode(task) === "merge_failed"  // tried and failed: the person asks again once it is fixed
          ? button(tr("Merge"), { cls: "primary", key: "merge:" + task.id, onclick: () => mergeTask(task) }) : null,
        !prClosed && actionCode(task) === "ci_failed" && !task.ci_fix && task.ci_fix_mode !== "off"
          ? button(tr("Fix CI"), { cls: "primary", key: "fix-ci:" + task.id, onclick: () => fixCiTask(task) }) : null,
        (task.unpublished || actionCode(task) === "not_published" || prClosed) ? button(tr("Publish"), { cls: "primary", key: "publish:" + task.id, onclick: () => publishTask(task) }) : null,
        task.pull_request && safeUrl(task.pull_request.url) ? h("a", { class: prClosed ? "btn" : "btn primary", href: safeUrl(task.pull_request.url), target: "_blank", rel: "noopener noreferrer" }, tr("Open PR #{number}", { number: task.pull_request.number }), ICON.arrow()) : null,
        checkNowButton(task),
        button(tr("Request changes"), { key: "rework:" + task.id, onclick: () => reworkDialog(task) }),
      ];
    } else {
      actions = [attentionAction(task)];
    }
    if (isHeld(task) && task.column !== "todo") actions.push(retryButton(task));
  }
  const body = h("div", {},
    h("div", {}, mainText),
    next ? h("div", { class: "dim", style: "margin-top:4px" }, h("b", {}, tr("Next:")), " ", next) : null,
    w.who === "person" && w.command && !factoryDoes(task)
      ? h("div", { class: "agent-cmd", style: "margin-top:6px" }, h("code", { class: "mono" }, w.command), button(tr("Copy"), { cls: "sm", onclick: () => copy(w.command) }))
      : null,
    extras);
  const has = actions.flat().filter(Boolean).length > 0;
  if (phone) return [h("div", { class: "callout" }, body), has ? h("div", { class: "pin" }, actions) : null];  // the action stays at the bottom
  return h("div", { class: "callout" }, body, has ? h("div", { class: "actions" }, actions) : null);
}
const sensitiveState = (state) => ({
  needed: [tr("Approval needed"), "amber"],
  outdated: [tr("Approval expired"), "red"],
  approved: [tr("Approved"), "green"],
}[state] || [tr("Approval needed"), "amber"]);
// The category the person is asked about first: an expired approval, then one not given yet.
const pendingApproval = (task) => (task.sensitive || []).find((c) => c.state === "outdated") || (task.sensitive || []).find((c) => c.state === "needed");
function approveCategoryDialog(task, category) {
  const values = {};
  const key = `category:${task.id}:${category.category}`;
  const commit = (category.approval && category.approval.commit) ? category.approval.commit.slice(0, 7) : null;
  openDialog((close) => h("form", { class: "dlg", method: "dialog", onsubmit: (e) => { e.preventDefault();
      if (!(values.note || "").trim()) return toast(tr("Write why you approve it"), true); close();
      act(key, "api/tasks/approve-category", { task: task.id, category: category.category, note: values.note.trim() },
        () => toast(tr("{category} approved for {id}", { category: category.category, id: shortId(task.id) }))); } },
    h("h2", {}, tr("Approve {category} for {id}", { category: category.category, id: shortId(task.id) })),
    category.description ? h("div", { class: "dim" }, category.description) : null,
    category.state === "outdated" ? h("div", { class: "warn-line" },
      commit
        ? tr("Your approval at {commit} expired: {files} changed since.", { commit, files: (category.changed || []).join(", ") || tr("its files") })
        : tr("Your approval expired: {files} changed since.", { files: (category.changed || []).join(", ") || tr("its files") })) : null,
    h("div", { class: "faint", style: "font-size:12px" }, tr("You approve the changes to these files, as they are now. The approval ends if one of them changes; other files do not matter.")),
    h("ul", { class: "mono", style: "margin:0;padding-left:18px;font-size:12px" }, category.files.map((f) => h("li", {}, f))),
    h("textarea", { class: "field", required: true, "data-key": key, placeholder: tr("Why you approve these changes (required)"), oninput: (e) => { values.note = e.target.value; } }),
    h("div", { class: "actions" }, cancelButton(close),
      h("button", { class: "btn primary", type: "submit" }, tr("Approve {category}", { category: category.category })))));
}
function categoriesSection(task) {
  const found = task.sensitive || [];
  if (!found.length || !["in_progress", "in_review", "blocked", "interrupted"].includes(task.state)) return null;
  return h("div", { class: "sec" }, h("h3", {}, tr("Sensitive approvals")), found.map((category) => {
    const [label, tone] = sensitiveState(category.state);
    const done = category.approval;
    return h("div", { class: "callout" },
      h("div", { class: "meta" }, h("span", { class: "mono", style: "color:var(--n12)" }, category.category),
        h("span", { class: `st ${tone}`, style: "font-size:12px" }, done && category.state === "approved" && done.legacy ? tr("Approved (earlier version)") : label)),
      category.description ? h("div", { class: "dim", style: "font-size:13px" }, category.description) : null,
      h("div", { class: "mono dim", style: "font-size:12px" }, category.files.join(", ")),
      done && category.state === "approved" ? h("div", { class: "dim", style: "font-size:13px" }, tr("Note: {note}", { note: done.note }), done.commit ? [" · ", tr("commit {hash}", { hash: done.commit.slice(0, 7) })] : "", " · ", when(done.approved_at)) : null,
      category.state !== "approved" && canAct() ? h("div", { class: "actions" },
        button(category.state === "outdated" ? tr("Approve again") : tr("Review & approve"), { cls: "sm", key: `category:${task.id}:${category.category}`, onclick: () => approveCategoryDialog(task, category) })) : null);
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
  if (data.loading) return h("div", { class: "sec" }, h("h3", {}, tr("History")), h("div", { class: "faint", style: "font-size:12px" }, tr("Loading…")));
  if (data.error) return h("div", { class: "sec" }, h("h3", {}, tr("History")), h("div", { class: "err" }, String(data.error)));
  const rounds = data.rounds || [];
  if (!rounds.length) return null;
  const dotColor = (s) => s.tone === "red" ? "var(--red-dot)" : s.tone === "amber" ? "var(--amber-dot)"
    : s.tone === "green" ? "var(--green-dot)" : "var(--n8)";
  return h("div", { class: "sec" }, h("h3", {}, tr("History")),
    data.truncated ? h("div", { class: "faint", style: "font-size:11px" }, data.notice_msg ? msgText({ text: data.notice, msg: data.notice_msg }) : (data.notice || tr("Older events not shown"))) : null,
    rounds.map((r) => h("div", {},
      h("div", { class: "tl-round" }, r.msg ? msgText(r) : (r.label || tr("Round {n}", { n: r.round }))),
      h("div", { class: "timeline" }, (r.steps || []).map((s) => {
        const cls = "ev" + (s.stand_out ? (s.tone === "amber" ? " stand-out-amber" : " stand-out-red") : s.folded ? " folded" : "");
        const dur = s.seconds != null ? formatSeconds(s.seconds) : "";
        return h("div", { class: cls },
          h("i", { class: "dot", style: `background:${dotColor(s)}` }),
          h("div", {}, h("div", { class: "what" }, msgText({ text: s.what, msg: s.msg }),
            s.via === "board" ? h("span", { class: "faint" }, " · ", tr("from board")) : null,
            s.via === "pilot" ? h("span", { class: "faint" }, " · ", tr("by the pilot")) : null)),
          h("time", { datetime: s.when || "", title: s.when ? fmtDateTime(s.when) : "" },
            dur, dur && s.when ? " · " : "", s.when ? when(s.when) : null));
      })))));
}
// [what to read, the button]: on the phone the button comes after the design and stays at the bottom
function approveBox(change) {
  const text = change.reapproval ? tr("The design changed after it was approved: its tasks in progress wait until you approve it again.")
    : tr("Read the design. Approving it makes its tasks ready to plan. Or reject it, with a reason.");
  const approve = approveControl(change, tr("Approve {id}", { id: change.id }), tr("Confirm: approve {id}", { id: change.id }));
  const reject = button(tr("Reject"), { cls: "ghost reject", key: "reject:" + change.id, onclick: () => rejectDialog(change) });
  const lines = critiqueLines(change);
  const note = lines.length ? critiqueWarning(lines) : change.critique && change.critique.status === "reviewed" ? h("div", { class: "faint", style: "font-size:12px" }, tr("✓ Critical review passed")) : null;
  return phone ? [h("div", { class: "callout" }, h("div", {}, text), note), h("div", { class: "pin" }, approve, reject)]
    : [h("div", { class: "callout" }, h("div", {}, text), note, h("div", { class: "actions" }, approve, reject)), null];
}
