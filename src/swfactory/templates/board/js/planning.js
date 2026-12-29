// --- Planning -----------------------------------------------------------------------------------------
// Its critical review has not answered: it cannot be approved yet.
function reviewing(change) { return Boolean(change.critique && change.critique.status === "running"); }
function designerBusy(change) {
  const a = change.agent;
  return Boolean(a && a.active && (a.state === "starting" || a.state === "working" || a.subagent_running));
}
// A design's phase: only the order of its row and the ring before it. Its state word comes from its card.
const PHASES = {
  awaiting_approval: { ring: "waiting", order: 0 },
  in_design: { ring: "design", order: 1 },
  approved: { ring: "ready", order: 2 },
  in_development: { ring: "working", order: 3 },
  done: { ring: "done", order: 4 },
  rejected: { ring: "rejected", order: 5 },
};
function clearSearchButton() {
  return ui.query.trim() ? button(tr("Clear search"), { cls: "sm", onclick: () => {
    ui.query = ""; if ($("search")) $("search").value = ""; if ($("search-kbd")) $("search-kbd").hidden = false;
    if ($("search-clear")) $("search-clear").hidden = true; render();
  } }) : null;
}
function planningView() {
  const changes = (data.changes || []).filter((c) => c.phase !== "rejected")
    .filter((c) => matches(c.id, c.title, c.group, ...(c.tasks || []).map((id) => (taskOf(id) || {}).title)));
  const awaiting = changes.filter((c) => c.card.state === "Design ready").length;
  const ideas = (data.ideas || []).filter((i) => matches(i.id, i.title, i.text));
  const sub = [trn("{count} feature", changes.length),
    awaiting ? tr("{count} awaiting approval", { count: awaiting }) : null,
    ideas.length ? trn("{count} idea", ideas.length) : null]
    .filter(Boolean).join(" · ");
  const groups = new Map();
  for (const name of data.groups || []) groups.set(name, []);
  for (const change of changes) {
    const key = change.group || "";
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(change);
  }
  const sections = [...groups.entries()].filter(([, list]) => list.length)
    .sort(([a], [b]) => (a === "") - (b === ""))
    .map(([name, list]) => groupBlock(name, list, groups.size > 1 || name !== ""));
  const hasAny = Boolean((data.changes || []).some((c) => c.phase !== "rejected"));
  const emptyNode = hasAny ? h("div", { class: "panel" }, h("div", { class: "empty" },
      h("div", {}, tr("Nothing matches your search.")),
      h("div", { style: "margin-top:10px" }, clearSearchButton())))
    : h("div", { class: "panel" },
      h("div", { class: "empty", style: "padding-bottom:8px" }, tr("No features yet. How work moves from idea to code:")),
      h("div", { class: "onboard" },
        h("div", { class: "onboard-step" }, h("b", {}, tr("1. Idea")), h("span", {}, tr("Write down an idea above or run /factory-design."))),
        h("div", { class: "onboard-step" }, h("b", {}, tr("2. Design & approve")), h("span", {}, tr("Review the design and approve it here."))),
        h("div", { class: "onboard-step" }, h("b", {}, tr("3. Send to Development")), h("span", {}, tr("Move ready tasks to To do when you are ready.")))));
  return h("div", { class: "page" },
    h("div", { class: "head" }, h("div", {}, h("h1", {}, tr("Planning")), h("div", { class: "sub" }, sub)),
      h("div", { class: "spacer" }),
      canAct() ? button(tr("New idea"), { icon: ICON.plus(), onclick: () => {
        openComposer();
      } }) : null),
    ideasBlock(ideas),
    sections.length ? sections : emptyNode,
    rejectedBlock());
}
// Rejected designs, read-only, folded at the bottom of Planning (a search opens it).
function rejectedBlock() {
  const list = (data.rejected || []).filter((r) => matches(r.id, r.title, r.reason));
  if (!list.length) return null;
  const open = ui.open.has("rejected") || Boolean(ui.query.trim());
  return h("section", { class: "block" },
    h("div", { class: "block-h" }, h("button", { class: "fold", "aria-expanded": String(open), "data-key": "fold:rejected",
      onclick: () => { toggleSet(ui.open, "rejected"); render(); } },
      ICON.chevron(), h("span", { class: "label" }, tr("Rejected · {count}", { count: list.length })))),
    open ? h("div", { class: "panel" }, list.map((r) => h("div", { class: "row", tabindex: 0, role: "button", "data-key": "rejected:" + r.id,
      onclick: () => openChange(r.id), onkeydown: (e) => { if (e.key === "Enter") openChange(r.id); } },
      ring("rejected"),
      h("span", { class: "mono" }, r.id),
      h("div", { class: "grow" }, h("div", { class: "clamp-2" }, r.title),
        r.reason ? h("div", { class: "rej-reason clamp-2", title: r.reason }, r.reason) : null),
      h("span", { class: "faint", style: "font-size:12px" }, when(r.rejected_at))))) : null);
}
// Who saved an idea: the person, or an agent and the task it was working on.
function ideaSource(origin) {
  const { agent, task, file } = origin || {};
  return h("span", { class: "meta idea-source" },
    agent ? [avatar(agent), agentName(agent)] : task ? null : tr("You"),
    task ? h("span", { class: "mono" }, task) : null,
    file ? h("span", { class: "mono ell", title: file }, file.split(/[\\/]/).pop()) : null);
}
function ideaCard(idea) {
  const cause = causeText(idea);
  const open = () => openIdea(idea.id);
  return h("article", { class: "card idea-card " + cardTone(idea.card), "data-key": "card:" + idea.id, role: "button", tabindex: "0",
      onclick: open, onkeydown: pressed(open) },
    h("div", { class: "meta" }, h("span", { class: "mono" }, idea.id), h("span", { class: "spacer" }), stateBadge(idea)),
    idea.title ? h("div", { class: "ctitle clamp-2" }, idea.title) : null,
    h("div", { class: "idea-text " + (idea.title ? "clamp-3" : "clamp-4") }, idea.text),
    cause ? h("div", { class: "cause clamp-2", title: whyTooltip(idea.why) }, cause) : null,
    h("div", { class: "card-foot" }, ideaSource(idea.origin), h("span", { class: "spacer" }),
      canAct() && idea.card.button === "design" ? designButton(idea) : null));
}
const designButton = (idea, cls) => button(tr("Design"), { cls: cls || "sm", key: "idea:" + idea.id, onclick: () => designDialog(idea) });
function openComposer() {
  ui.ideaOpen = true;
  if (ui.folded.has("ideas")) { ui.folded.delete("ideas"); saveUiState(); }
  render();
  requestAnimationFrame(() => { const input = $("idea-title-input"); if (input) input.focus(); });
}
// A person may fill only one of the two fields: it is saved as a note with no title.
function addIdea() {
  const title = (ui.ideaTitleDraft || "").trim(), text = (ui.ideaDraft || "").trim();
  if ((!title && !text) || ui.pending["idea:add"]) return;
  act("idea:add", "api/ideas/add", { text: text || title, title: text && title ? title : null },
    () => { ui.ideaDraft = ""; ui.ideaTitleDraft = ""; ui.ideaOpen = false; });
}
function submitOnCtrlEnter(e) {
  if (e.key !== "Enter" || !(e.ctrlKey || e.metaKey)) return;
  e.preventDefault(); e.target.blur(); e.target.form.requestSubmit();
}
function ideaComposer() {
  if (!ui.ideaOpen) return h("button", { class: "more idea-add", type: "button", "data-key": "idea:new", onclick: openComposer }, tr("+ Write down an idea…"));
  return h("form", { class: "card idea-composer", onsubmit: (e) => { e.preventDefault(); addIdea(); }, onkeydown: submitOnCtrlEnter },
    h("input", { class: "field", id: "idea-title-input", maxlength: 80, placeholder: tr("Title (optional)"), "aria-label": tr("Idea title"),
      value: ui.ideaTitleDraft || "", oninput: (e) => { ui.ideaTitleDraft = e.target.value; } }),
    h("textarea", { class: "field", id: "idea-input", maxlength: 1000, placeholder: tr("Description"), "aria-label": tr("Description"),
      value: ui.ideaDraft || "", oninput: (e) => { ui.ideaDraft = e.target.value; } }),
    h("div", { class: "card-foot" }, h("span", { class: "spacer" }),
      button(tr("Cancel"), { cls: "sm ghost", onclick: () => { ui.ideaOpen = false; render(); } }),
      h("button", { class: "btn sm primary", type: "submit", disabled: Boolean(ui.pending["idea:add"]) }, tr("Add idea"))));
}
function ideasBlock(ideas) {
  if (!canAct() && !ideas.length) return null;
  const folded = ui.folded.has("ideas");
  return h("section", { class: "block" },
    h("div", { class: "block-h" }, h("button", { class: "fold", "aria-expanded": String(!folded), "data-key": "fold:ideas",
      onclick: () => { toggleSet(ui.folded, "ideas"); render(); } },
      ICON.chevron(), h("span", { class: "label" }, tr("Ideas"))), ideas.length ? h("span", { class: "count" }, ideas.length) : null,
      h("span", { class: "faint", style: "font-size:12px" }, tr("Not designed yet"))),
    folded ? null : [ideas.length ? h("div", { class: "ideas-grid" }, ideas.map(ideaCard)) : null, canAct() ? ideaComposer() : null]);
}
function groupBlock(name, changes, titled) {
  const key = "group:" + name;
  const folded = titled && ui.folded.has(key);
  changes.sort((a, b) => PHASES[a.phase].order - PHASES[b.phase].order || numId(b.id) - numId(a.id));
  const own = changes.flatMap((c) => c.tasks || []).map(taskOf).filter(Boolean);
  const merged = own.filter((t) => t.state === "done").length;
  const active = changes.filter((c) => c.phase !== "done");
  const done = changes.filter((c) => c.phase === "done");
  const doneKey = "done:" + (name || "_");
  const showDone = ui.open.has(doneKey) || Boolean(ui.query.trim());  // a search shows what it finds
  const summary = own.length
    ? tr("{features} · {merged} of {total} tasks merged", { features: trn("{count} feature", changes.length), merged, total: own.length })
    : trn("{count} feature", changes.length);
  return h("section", { class: "block" },
    h("div", { class: "block-h" },
      titled ? h("button", { class: "fold", "aria-expanded": String(!folded), "data-key": "fold:" + key,
          onclick: () => { toggleSet(ui.folded, key); render(); } },
          ICON.chevron(), h("span", { class: "label" }, name || tr("No group")))
        : h("span", { class: "label" }, tr("Features")),
      h("span", { class: "faint num", style: "font-size:12px" }, summary)),
    folded ? null : h("div", { class: "panel" },
      active.map(featureRow),
      done.length ? h("div", { class: "qfold" },
        h("button", { class: "fold", "aria-expanded": String(showDone), "data-key": "fold:" + doneKey,
          onclick: () => { toggleSet(ui.open, doneKey); render(); } },
          ICON.chevron(), h("span", { class: "faint", style: "font-size:12px" }, trn("{count} completed", done.length)))) : null,
      showDone ? done.map(featureRow) : null));
}
const numId = (id) => Number((String(id).match(/\d+/) || [0])[0]);
function progress(tasks) {
  if (!tasks.length) return null;
  const color = (t) => cardTone(t.card) === "grey" ? null : toneColor(cardTone(t.card));
  return h("span", { class: "progress", title: tasks.map((t) => `${shortId(t.id)} ${cardText(t)}`).join("\n") },
    tasks.map((t) => h("i", { style: color(t) ? `background:${color(t)}` : null })));
}
function featureRow(change) {
  const phase = PHASES[change.phase] || PHASES.in_design;
  const open = ui.open.has(change.id);
  const tasks = (change.tasks || []).map(taskOf).filter(Boolean);
  const merged = tasks.filter((t) => t.state === "done").length;
  const sendable = tasks.filter((t) => !t.todo && t.state === "ready");
  let actions = null;
  const blockers = change.critique && change.critique.status === "reviewed" ? change.critique.blockers.length : 0;
  if (canAct() && change.card.button === "approve") {
    actions = approveControl(change, tr("Approve"), tr("Approve {id}?", { id: change.id }), "sm");
  } else if (canAct() && sendable.length) {
    actions = button(sendable.length === 1 ? tr("Send to To do") : tr("Send {count} to To do", { count: sendable.length }), { cls: "sm", key: "send:" + change.id,
      onclick: () => sendable.length === 1 ? sendToDo(sendable[0]) : runBatch(sendable, (t) => "todo:" + t.id, "api/tasks/todo",
        (t) => ({ task: t.id, remove: false }), (n) => trn("Sent {count} task to To do", n)) });
  }
  const lit = cardLit(change.card);
  const cause = causeText(change);
  const header = h("div", { class: "feat-row", "data-key": "feat:" + change.id, role: "button", tabindex: "0", "aria-expanded": String(open),
      onclick: () => { toggleSet(ui.open, change.id); render(); },
      onkeydown: pressed((e) => e.currentTarget.click()) },
    ring(lit ? "waiting" : phase.ring), h("span", { class: "mono id" }, change.id),
    h("span", { class: "titlebox" }, h("span", { class: "ell title" }, change.title,
      blockers ? [" ", h("span", { class: "tag warn", title: tr("The critical review left open blockers") }, trn("{count} blocker", blockers))] : null),
      cause ? h("span", { class: "ell alert-line", title: whyTooltip(change.why) }, cause) : null),
    h("span", { class: `st ${cardTone(change.card)} who` }, cardText(change),
      change.phase === "in_design" && change.designer ? avatar(change.designer) : null),
    progress(tasks) || h("span", { class: "progress" }), h("span", { class: "mono faint num n", style: "text-align:right" }, tasks.length ? `${merged}/${tasks.length}` : ""),
    h("span", { class: "acts" }, actions),
    h("span", { class: "fold", "aria-hidden": "true", "aria-expanded": String(open) }, ICON.chevron()));
  return h("div", { class: "feat" + (lit ? " " + cardTone(change.card) : "") + (change.phase === "done" ? " done" : "") },
    header, open ? featureBody(change, tasks) : null);
}
function featureBody(change, tasks) {
  const rows = tasks.map((task) => {
    const tone = cardTone(task.card);
    let action = null;
    if (canAct() && !task.todo && task.state === "ready") action = button(tr("Send to To do"), { cls: "sm desk", key: "todo:" + task.id, onclick: () => sendToDo(task) });
    else if (canAct() && task.todo && task.column === "todo") action = button(tr("In To do"), { cls: "sm ghost desk", icon: ICON.close(), title: tr("Remove from To do (move back to Planning)"), key: "todo:" + task.id, onclick: () => sendToDo(task, true) });
    else if (canAct() && !task.todo && task.state === "pending" && change.phase !== "awaiting_approval") action = button(tr("Send to To do"), { cls: "sm ghost desk", key: "todo:" + task.id, onclick: () => sendToDo(task) });
    return h("div", { class: "trow", "data-key": "trow:" + task.id, role: "button", tabindex: "0", onclick: () => openTask(task.id),
        onkeydown: pressed(() => openTask(task.id)) },
      h("span", { class: "mono faint" }, shortId(task.id)), h("span", { class: "ell" }, task.title),
      h("span", { class: `st ${tone} ell`, title: causeText(task) || null }, h("i", { class: "dot", style: `background:${toneColor(tone)}` }), cardText(task)),
      h("span", { class: "avs" }, avatar(task.agent, { role: tr("lead") }), task.reviewer && task.reviewer !== task.agent ? avatar(task.reviewer, { role: tr("reviewer") }) : null),
      h("span", { class: "act" }, action || h("span", { class: "faint", style: "font-size:12px" }, when(task.merged_at || task.updated_at))));
  });
  const proposed = (change.proposed || []).map((task) => h("div", { class: "trow static" },
    h("span", { class: "mono faint" }, shortId(task.id)), h("span", { class: "ell" }, task.title),
    h("span", { class: "st grey" }, tr("Proposed")), h("span", {}), h("span", {})));
  const groups = data.groups || [];
  const groupPicker = canAct() ? h("label", { class: "meta desk" }, tr("Group"),
    h("select", { class: "field group-select", "data-key": "group:" + change.id, disabled: busyWith("group:" + change.id), onclick: (e) => e.stopPropagation(), onchange: (e) => {
        const value = e.target.value;
        if (value === "__new") { e.target.value = change.group || ""; groupDialog(change); return; }
        act("group:" + change.id, "api/changes/group", { change: change.id, group: value || null }); } },
      h("option", { value: "", selected: !change.group ? true : null }, tr("None")),
      groups.map((g) => h("option", { value: g, selected: change.group === g ? true : null }, g)),
      h("option", { value: "__new" }, tr("New group…")))) : null;
  return h("div", { class: "feat-body" },
    change.summary ? h("div", { class: "summary" }, change.summary) : null,
    h("div", { class: "summary-links" },
      h("button", { class: "link", "data-key": "design:" + change.id, onclick: stop(() => openChange(change.id)) }, tr("Read the design")),
      change.criteria_count ? h("span", { class: "faint" }, trn("{count} acceptance criteria", change.criteria_count)) : null,
      change.problems_count ? h("span", { class: "st amber" }, trn("{count} problem in the design", change.problems_count)) : null,
      h("span", { class: "spacer" }), groupPicker),
    rows.length || proposed.length ? h("div", { class: "tasks" }, rows, proposed)
      : h("div", { class: "faint", style: "font-size:13px" }, change.phase === "in_design" ? tr("The tasks appear once the design is written.") : tr("No tasks.")));
}
const toneColor = (tone) => ({ blue: "var(--blue-dot)", teal: "var(--teal-dot)", green: "var(--green-dot)", amber: "var(--amber-dot)",
  red: "var(--red-dot)", grey: "var(--n8)" })[tone];

