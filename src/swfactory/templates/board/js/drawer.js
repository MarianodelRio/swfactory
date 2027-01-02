// --- Drawer -----------------------------------------------------------------------------------------
let drawerKey = "";
// Read `url + key` into `cache[key]`, once at a time per key; the answer, or the reason it is not one.
async function fetchCached(inFlight, cache, url, key, { withToken = true, loading = true, accept = () => true } = {}) {
  if (EMBEDDED || (withToken && !TOKEN) || inFlight.has(key)) return;
  inFlight.add(key);
  const openId = () => ui.drawer && ui.drawer.id;
  if (loading && !cache[key]) { cacheSet(cache, key, { loading: true }, openId()); renderDrawer(); }
  try {
    const reply = await fetch(url + encodeURIComponent(key), {
      cache: "no-store",
      headers: withToken ? { "X-Swfactory-Token": TOKEN } : {},
    });
    const text = await reply.text();
    let answer = null;
    try { answer = JSON.parse(text); } catch (e) { answer = null; }
    const good = reply.ok && answer && accept(answer);
    const refused = reply.status === 403 ? restartedText()
      : (answer && answer.error) || (reply.ok && answer ? tr("not found") : text || `HTTP ${reply.status}`);
    cacheSet(cache, key, good ? answer : { error: refused }, openId());
  } catch (e) {
    cacheSet(cache, key, { error: e.message || String(e) }, openId());
  } finally {
    inFlight.delete(key);
    renderDrawer();
  }
}
const designInFlight = new Set(), tokensInFlight = new Set(), timelineInFlight = new Set();
const fetchDesign = (id) => fetchCached(designInFlight, ui.design, "api/design?change=", id,
  { withToken: false, loading: false, accept: (answer) => answer.markdown !== undefined });
const fetchTokens = (taskId) => fetchCached(tokensInFlight, ui.tokens, "api/tokens?task=", taskId);
const fetchTimeline = (taskId) => fetchCached(timelineInFlight, ui.timelines, "api/timeline?task=", taskId);
function rememberTrigger() {
  const active = document.activeElement;
  if (active && !$("drawer").contains(active) && active.dataset && active.dataset.key) lastTriggerKey = active.dataset.key;
}
function openTask(id) {
  rememberTrigger();
  ui.drawer = { kind: "task", id }; setHash(); renderDrawer();
  const task = taskOf(id);
  if (!EMBEDDED && task) {
    if (!ui.timelines[id] || ui.timelines[id].error) fetchTimeline(id);
    if (ui.open.has("tok:" + id)) fetchTokens(id);
  }
}
function openIdea(id) {
  rememberTrigger();
  ui.drawer = { kind: "idea", id }; ui.ideaEdit = null; setHash(); renderDrawer();
}
function openChange(id, fromTask) {
  rememberTrigger();
  ui.drawer = { kind: "change", id, fromTask: fromTask || null }; setHash(); renderDrawer();
  if (!ui.design[id] || ui.design[id].error) fetchDesign(id);
}
function closeDrawer() {
  resetDrawerState(); setHash();
  if (lastTriggerKey) {
    const key = lastTriggerKey; lastTriggerKey = "";
    const target = [...document.querySelectorAll("[data-key]")].find((el) => el.dataset.key === key);
    if (target) target.focus({ preventScroll: true });
  }
}
function renderDrawer() {
  const drawer = $("drawer");
  if (!ui.drawer) return;  // a late answer: closing here would also hide the Config panel
  if (!data) return closeDrawer();
  const { kind, id } = ui.drawer;
  const item = kind === "task" ? taskOf(id) : kind === "idea" ? (data.ideas || []).find((i) => i.id === id) : changeOf(id);
  const change = item && kind === "task" ? changeOf(item.change) : null;
  const d = ui.design[id], tl = ui.timelines[id], tk = ui.tokens[id];
  const itemKey = !item ? null
    : kind === "change" ? [item.id, item.digest, item.phase, item.title, item.group, item.card, item.critique,
      item.agent && item.agent.state, item.agent && item.agent.subagent_running, item.rejection,
      (item.tasks || []).map((tid) => { const t = taskOf(tid); return t ? [t.id, t.state, t.card && t.card.state] : tid; })]
    : kind === "task" ? [item.id, item.updated_at, item.state, item.card, item.column, item.title,
      item.why && item.why.code, item.why && item.why.text, item.verify_lock && item.verify_lock.state,
      item.pull_request && item.pull_request.number, item.sensitive, item.merge_warnings,
      (item.runs || []).map((r) => [r.role, r.state, r.detail])]
    : [item.id, item.state, item.title, item.text, item.card];
  const designKey = d ? (d.loading ? "L" : d.error ? "E:" + d.error : [d.digest, d.title, d.markdown ? d.markdown.length : 0]) : null;
  const tlKey = tl ? (tl.loading ? "L" : tl.error ? "E:" + tl.error : (tl.rounds || []).map((r) => [r.round, (r.steps || []).length])) : null;
  const tokKey = tk ? (tk.loading ? "L" : tk.error ? "E:" + tk.error : tk.total) : null;
  const key = JSON.stringify([ui.drawer, itemKey, change && change.title, designKey, ui.pending, ui.armed,
    data.approval_categories, tlKey, tokKey, ui.open.has("tok:" + id), Boolean(ui.ideaEdit)]);
  if (key === drawerKey) return;
  const typing = document.activeElement;
  if (drawer.contains(typing) && ["INPUT", "TEXTAREA", "SELECT"].includes(typing.tagName)) return;
  const scroll = drawer.scrollTop;
  const content = !item ? null : kind === "task" ? taskDrawer(item) : kind === "idea" ? ideaDrawer(item) : changeDrawer(item);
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
// An idea: its full text, who saved it, and Design, Edit (in place) and Dismiss.
function ideaDrawer(idea) {
  const top = h("div", { class: "d-top" }, h("span", { class: "mono" }, idea.id),
    button("", { cls: "ghost icon", aria: tr("Close"), icon: ICON.close(), onclick: closeDrawer }));
  if (ui.ideaEdit && ui.ideaEdit.id === idea.id) return h("div", { class: "d-in" }, top, ideaEditor(idea, ui.ideaEdit));
  const origin = idea.origin || {};
  const cause = causeText(idea);
  const actions = canAct() ? [
    idea.card.button === "design" ? designButton(idea, "primary") : null,
    idea.state === "designing" ? null : button(tr("Edit"), { key: "edit:" + idea.id,
      onclick: () => { ui.ideaEdit = { id: idea.id, title: idea.title || "", text: idea.text }; renderDrawer(); } }),
    armedButton("drop:" + idea.id, tr("Dismiss"), tr("Dismiss idea?"), () => act("drop:" + idea.id, "api/ideas/drop", { idea: idea.id }), "ghost reject", true)] : null;
  return h("div", { class: "d-in" }, top,
    h("div", {}, idea.title ? h("h2", { class: "d-title" }, idea.title) : null,
      h("div", { style: "margin-top:4px" }, stateBadge(idea)),
      cause ? h("div", { class: "cause" }, cause) : null),
    h("div", { class: "d-meta" },
      h("span", { class: "meta" }, origin.agent ? [avatar(origin.agent), agentName(origin.agent)] : origin.task ? null : tr("You"),
        h("span", { title: fmtDateTime(idea.created_at) }, when(idea.created_at))),
      origin.task ? h("button", { class: "chip mono", type: "button", onclick: () => openTask(origin.task) }, origin.task) : null,
      origin.file ? h("button", { class: "chip mono", type: "button", title: tr("Copy"), onclick: () => copy(origin.file) }, origin.file) : null),
    h("div", { class: "idea-full" }, idea.text),
    actions ? h("div", { class: "idea-actions" }, actions) : null);
}
function ideaEditor(idea, draft) {
  return h("form", { class: "idea-form", onsubmit: (e) => { e.preventDefault();
      if (!draft.text.trim()) return;
      act("edit:" + idea.id, "api/ideas/edit", { idea: idea.id, title: draft.title, text: draft.text }, () => { ui.ideaEdit = null; }); },
      onkeydown: submitOnCtrlEnter },
    h("input", { class: "field", maxlength: 80, placeholder: tr("Title (optional)"), "aria-label": tr("Idea title"), value: draft.title,
      oninput: (e) => { draft.title = e.target.value; } }),
    h("textarea", { class: "field", maxlength: 1000, required: true, rows: 10, placeholder: tr("Description"), "aria-label": tr("Description"),
      value: draft.text, oninput: (e) => { draft.text = e.target.value; } }),
    h("div", { class: "idea-actions" }, h("button", { class: "btn primary", type: "submit" }, tr("Save")),
      button(tr("Cancel"), { onclick: () => { ui.ideaEdit = null; renderDrawer(); } })));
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
  const cause = causeText(task);
  const critColor = (s) => s === "verified" ? "var(--green)" : s === "failed" ? "var(--red)" : s === "deferred" ? "var(--blue)" : "var(--n8)";
  const critMark = (s) => s === "verified" ? "✓" : s === "failed" ? "✕" : s === "deferred" ? "◔" : "○";
  const critTitle = (s) => s === "verified" ? tr("Verified") : s === "deferred" ? tr("Checked by the PR's CI") : cap(trEnum(s));
  const critHeading = (a) => a && a.deferred
    ? tr("Acceptance criteria · {verified}/{total} · {deferred} in CI", { verified: a.verified, total: a.total, deferred: a.deferred })
    : tr("Acceptance criteria · {verified}/{total}", { verified: a.verified, total: a.total });
  const crits = (task.criteria || []).map((c) => h("div", { class: "crit" },
    h("span", { style: `color:${critColor(c.status)}` }, critMark(c.status)),
    h("span", { class: "mono faint" }, c.id),
    h("span", { class: "how", title: critTitle(c.status) }, howText(c.how))));
  return h("div", { class: "d-in" },
    h("div", { class: "d-top" }, h("span", { class: "mono" }, task.id), "·",
      h("button", { class: "link", onclick: () => openChange(task.change, task.id) }, change.title || task.change),
      button("", { cls: "ghost icon", aria: tr("Close"), icon: ICON.close(), onclick: closeDrawer })),
    h("div", {}, h("h2", { class: "d-title" }, task.title),
      h("div", { style: "margin-top:4px" }, stateBadge(task)),
      phone && cause ? h("div", { class: "cause" }, cause) : null,  // on a wide screen the next step says it just below
      (task.merge_warnings || []).length ? h("div", { class: "critique-warn" }, h("ul", {},
        (task.merge_warnings_msg && task.merge_warnings_msg.length ? task.merge_warnings_msg : task.merge_warnings).map((w) => h("li", {}, lineText(w))))) : null),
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
    task.criteria && task.criteria.length ? (phone ? lazy("crit:" + task.id, critHeading(task.acceptance), () => crits)
      : h("div", { class: "sec" }, h("h3", {}, critHeading(task.acceptance)), crits)) : null,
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
        h("span", {}, tr("Subagents")), h("span", {}, (task.runs || []).filter((r) => r.kind === "subagent").map((r) => r.label || r.type || "subagent").join(", ") || "—"))),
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
            r.since ? ["· ", tr("started"), " ", when(r.since)] : null))),
      r.detail && ["waiting", "asking", "limited", "error", "setup_failed"].includes(r.state)
        ? h("div", { class: "dim ell", style: "font-size:12px", title: r.detail }, r.detail) : null);
  })));
}
const SUGGESTION_LABELS = {
  continue: tr("Continue"),
  set_aside: tr("Set it aside"),
  change_design: tr("Change the design"),
};
// What the task is doing: while it works its latest news says more than `why`.
function whyText(task) {
  const w = task.why, cp = task.last_checkpoint;
  if (!w) return "";
  if (factoryDoes(task)) return causeText(task);
  if (cp && ["working", "working_quiet"].includes(w.code)) return (cp.done || []).join("; ") || cp.next;
  if (w.code === "blocked" && task.blocked_suggestion) {
    const label = SUGGESTION_LABELS[task.blocked_suggestion] || task.blocked_suggestion;
    return tr("{text} · Suggests: {suggestion}", { text: msgText(w), suggestion: label });
  }
  return msgText(w);
}
// The panel's next step: the card's button, Merge again after one that failed, and where the task goes.
function nextBox(task) {
  const w = task.why || { code: "unknown", who: "nobody", text: "", msg: null, next: "", next_msg: null, command: null, since: null };
  const next = factoryDoes(task) ? "" : whyNextText(w);
  const extras = [];
  if (w.code === "design_change_requested" && task.blocked_detail) {
    extras.push(h("div", { class: "dim", style: "margin-top:4px" }, task.blocked_detail));
  }
  if (waitsForMerge(task)) extras.push(h("div", {}, mergeWaitLine(task)));
  if (scanning(task) || scanningPending(task)) extras.push(scanBox(task));
  const actions = canAct() ? [
    cardButton(task),
    w.code === "merge_failed" ? button(tr("Merge"), { cls: "primary", key: "merge:" + task.id, onclick: () => mergeTask(task) }) : null,
    task.column === "todo" ? button(tr("Move back to Planning"), { key: "todo:" + task.id, onclick: () => sendToDo(task, true) }) : null,
    task.column === "planning" && task.state !== "pending" ? button(tr("Send to To do"), { key: "todo:" + task.id, onclick: () => sendToDo(task) }) : null,
  ] : [];
  const pr = task.pull_request && safeUrl(task.pull_request.url);
  if (pr) actions.push(h("a", { class: "btn", href: pr, target: "_blank", rel: "noopener noreferrer" }, tr("Open PR #{number}", { number: task.pull_request.number }), ICON.arrow()));
  const body = h("div", {},
    h("div", {}, whyText(task)),
    next ? h("div", { class: "dim", style: "margin-top:4px" }, h("b", {}, tr("Next:")), " ", next) : null,
    w.who === "person" && w.command && !factoryDoes(task)
      ? h("div", { class: "agent-cmd", style: "margin-top:6px" }, h("code", { class: "mono" }, w.command), button(tr("Copy"), { cls: "sm", onclick: () => copy(w.command) }))
      : null,
    extras);
  const has = actions.filter(Boolean).length > 0;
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
// What an agent's run record says it is doing (from swfactory's own hooks).
const AGENT_STATES = { unstarted: tr("waiting for you to start it"), starting: tr("starting"), working: tr("working"), waiting: tr("waiting for you in its terminal"), asking: tr("asks you"), waiting_review: tr("waiting for the review"), idle: tr("finished"), limited: tr("usage limit"),
  error: tr("error"), ended: tr("ended"), stopped: tr("stopped"), launch_failed: tr("did not start"), setup_failed: tr("setup failed") };
function timeline(task) {
  const data = EMBEDDED ? ((EMBEDDED.timelines || {})[task.id] || null) : ui.timelines[task.id];
  if (!data) return null;
  if (data.loading) return h("div", { class: "sec" }, h("h3", {}, tr("History")), h("div", { class: "faint", style: "font-size:12px" }, tr("Loading…")));
  if (data.error) return h("div", { class: "sec" }, h("h3", {}, tr("History")), h("div", { class: "err" }, String(data.error)));
  const rounds = data.rounds || [];
  if (!rounds.length) return null;
  return h("div", { class: "sec" }, h("h3", {}, tr("History")),
    data.truncated ? h("div", { class: "faint", style: "font-size:11px" }, data.notice_msg ? msgText({ text: data.notice, msg: data.notice_msg }) : (data.notice || tr("Older events not shown"))) : null,
    rounds.map((r) => h("div", {},
      h("div", { class: "tl-round" }, r.msg ? msgText(r) : (r.label || tr("Round {n}", { n: r.round }))),
      h("div", { class: "timeline" }, (r.steps || []).map((s) => {
        const cls = "ev" + (s.stand_out ? (s.tone === "amber" ? " stand-out-amber" : " stand-out-red") : s.folded ? " folded" : "");
        const dur = s.seconds != null ? formatSeconds(s.seconds) : "";
        return h("div", { class: cls },
          h("i", { class: "dot", style: `background:${toneColor(s.tone)}` }),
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
    : tr("Read the design. Approving it makes its tasks ready to plan.");
  const approve = approveControl(change, tr("Approve {id}", { id: change.id }), tr("Confirm: approve {id}", { id: change.id }));
  const lines = critiqueLines(change);
  const note = lines.length ? critiqueWarning(lines) : change.critique && change.critique.status === "reviewed" ? h("div", { class: "faint", style: "font-size:12px" }, tr("✓ Critical review passed")) : null;
  return phone ? [h("div", { class: "callout" }, h("div", {}, text), note), h("div", { class: "pin" }, approve)]
    : [h("div", { class: "callout" }, h("div", {}, text), note, h("div", { class: "actions" }, approve)), null];
}
