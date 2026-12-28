// --- Planning -----------------------------------------------------------------------------------------
// Its critical review has not answered: it cannot be approved yet.
function reviewing(change) { return Boolean(change.critique && change.critique.status === "running"); }
function designerBusy(change) {
  const a = change.agent;
  return Boolean(a && a.active && (a.state === "starting" || a.state === "working" || a.subagent_running));
}
const PHASES = {
  awaiting_approval: { label: tr("Awaiting approval"), tone: "amber", ring: "waiting", order: 0 },
  in_development: { label: tr("In development"), tone: "blue", ring: "working", order: 3 },
  approved: { label: tr("Approved"), tone: "grey", ring: "ready", order: 2 },
  in_design: { label: tr("In design"), tone: "grey", ring: "design", order: 1 },
  done: { label: tr("Done"), tone: "green", ring: "done", order: 4 },
  rejected: { label: tr("Rejected"), tone: "grey", ring: "rejected", order: 5 },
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
  const awaiting = changes.filter((c) => c.phase === "awaiting_approval" && !reviewing(c) && !c.revising && !designerBusy(c)).length;
  const ideas = (data.ideas || []).filter((i) => matches(i.title, i.text));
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
        if (ui.folded.has("ideas")) { ui.folded.delete("ideas"); saveUiState(); render(); }
        requestAnimationFrame(() => { const input = $("idea-input"); if (input) input.focus(); });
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
const designerWords = (item) => item.why ? msgText(item.why) : msgText(item.attention);
const designerTerminal = (item, key, primary) => canAct() && item.attention && ["needs_you", "agent_stopped"].includes(item.attention.kind) && item.agent && item.agent.active && item.agent.status !== "created"
  ? [button(tr("Open terminal"), { cls: primary ? "sm primary desk" : "sm desk", icon: ICON.terminal(), key, onclick: () => focusTerminal({ run: item.agent.run }, key) }),
     h("span", { class: "mob-only" }, tr("Answer it in its terminal on your computer"))] : null;
function ideaOriginTag(origin) {
  if (!origin || (!origin.task && !origin.file)) return null;
  return h("span", { class: "tag", style: "margin-top:4px" },
    tr("from"), " ",
    origin.task ? h("button", { class: "link mono", style: "font-size:inherit",
      onclick: stop(() => openTask(origin.task)) }, origin.task) : null,
    origin.task && origin.file ? " · " : null,
    origin.file ? h("span", { class: "mono" }, origin.file) : null);
}
function ideasBlock(ideas) {
  if (!canAct() && !ideas.length) return null;
  const folded = ui.folded.has("ideas");
  const rows = ideas.map((idea) => {
    const designing = idea.state === "designing";
    const ended = designing && (!idea.agent || !idea.agent.active);  // its designer's terminal is closed: it does not run
    const w = idea.why;
    const needsYou = w ? Boolean(idea.why_needs_you && w.code !== "idea_new") : Boolean(idea.attention);
    return h("div", { class: "row" + (needsYou ? " amber" : "") },
      ring(needsYou ? "waiting" : designing ? "design" : "rejected"),
      h("div", { class: "grow" }, h("div", { class: "clamp-2", title: idea.text }, idea.title || idea.text),
        ideaOriginTag(idea.origin),
        needsYou ? h("div", { class: "alert-line ell", title: w ? whyTooltip(w) : designerWords(idea) }, designerWords(idea)) : null),
      ended ? h("span", { class: "st grey" }, avatar(idea.designing && idea.designing.agent), tr("Designer ended"))
      : needsYou ? h("span", { class: "st amber" }, avatar(idea.designing && idea.designing.agent), tr("Needs you"))
      : designing ? h("span", { class: "st grey" }, avatar(idea.designing && idea.designing.agent),
        tr("Designing"), " · ", when(idea.designing && idea.designing.started_at)) : h("span", { class: "faint", style: "font-size:12px" }, when(idea.created_at)),
      canAct() ? (designing
        ? (ended
          ? [button(tr("Start a new agent"), { cls: "sm", key: "idea:" + idea.id, onclick: () => designDialog(idea) }),
             armedButton("drop:" + idea.id, tr("Dismiss"), tr("Dismiss idea?"), () => act("drop:" + idea.id, "api/ideas/drop", { idea: idea.id }), "sm ghost", true)]
          : [idea.designing && (idea.designing.run || idea.designing.terminal) && idea.agent.status !== "created"
               ? button(tr("Open terminal"), { cls: idea.attention ? "sm primary desk" : "sm desk", icon: ICON.terminal(), key: "term:" + idea.id,
                   onclick: () => focusTerminal({ idea: idea.id }, "term:" + idea.id) }) : null,
             idea.attention ? h("span", { class: "mob-only" }, tr("Answer it in its terminal on your computer")) : null,
             armedButton("drop:" + idea.id, tr("Dismiss"), tr("Dismiss idea?"), () => act("drop:" + idea.id, "api/ideas/drop", { idea: idea.id }), "sm ghost", true)])
        : [button(tr("Edit"), { cls: "sm ghost", key: "edit:" + idea.id, onclick: () => editIdeaDialog(idea) }),
           button(tr("Design"), { cls: "sm", key: "idea:" + idea.id, onclick: () => designDialog(idea) }),
           armedButton("drop:" + idea.id, tr("Dismiss"), tr("Dismiss idea?"), () => act("drop:" + idea.id, "api/ideas/drop", { idea: idea.id }), "sm ghost", true)]) : null);
  });
  const add = canAct() ? h("form", { class: "row add", onsubmit: (e) => { e.preventDefault();
      const text = ($("idea-input").value || "").trim(); if (!text) return;
      const title = ($("idea-title-input").value || "").trim();
      act("idea:add", "api/ideas/add", { text, title: title || null }, () => { ui.ideaDraft = ""; ui.ideaTitleDraft = ""; }); } },
    ICON.plus(),
    h("label", { class: "sr", for: "idea-title-input" }, tr("Idea title")),
    h("input", { id: "idea-title-input", maxlength: 120, placeholder: tr("Title (optional)"), style: "flex:0 1 220px",
      value: ui.ideaTitleDraft || "", oninput: (e) => { ui.ideaTitleDraft = e.target.value; } }),
    h("label", { class: "sr", for: "idea-input" }, tr("New idea")),
    h("input", { id: "idea-input", maxlength: 300, placeholder: tr("Write down an idea and press Enter"), value: ui.ideaDraft || "",
      oninput: (e) => { ui.ideaDraft = e.target.value; } }),
    h("button", { class: "sr", type: "submit" }, tr("Add idea"))) : null;
  return h("section", { class: "block" },
    h("div", { class: "block-h" }, h("button", { class: "fold", "aria-expanded": String(!folded), "data-key": "fold:ideas",
      onclick: () => { toggleSet(ui.folded, "ideas"); render(); } },
      ICON.chevron(), h("span", { class: "label" }, tr("Ideas"))), ideas.length ? h("span", { class: "count" }, ideas.length) : null,
      h("span", { class: "faint", style: "font-size:12px" }, tr("Not designed yet"))),
    folded ? null : h("div", { class: "panel" }, rows, add));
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
  const color = (t) => {
    const tone = whyUi(t.why).tone;
    return tone === "grey" ? null : toneColor(tone);
  };
  return h("span", { class: "progress", title: tasks.map((t) => `${shortId(t.id)} ${phaseOf(t).text}`).join("\n") },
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
  if (canAct() && change.phase === "awaiting_approval") {
    actions = [button(tr("Read design"), { cls: "sm", onclick: () => openChange(change.id) }),
      approveControl(change, tr("Approve"), tr("Approve {id}?", { id: change.id }), "sm")];
  } else if (canAct() && sendable.length) {
    actions = button(sendable.length === 1 ? tr("Send to To do") : tr("Send {count} to To do", { count: sendable.length }), { cls: "sm", key: "send:" + change.id,
      onclick: () => sendable.length === 1 ? sendToDo(sendable[0]) : runBatch(sendable, (t) => "todo:" + t.id, "api/tasks/todo",
        (t) => ({ task: t.id, remove: false }), (n) => trn("Sent {count} task to To do", n)) });
  }
  const w = change.why;
  const needsYou = w ? Boolean(change.why_needs_you && !["tasks_waiting", "tasks_need_you"].includes(w.code)) : Boolean(change.attention);
  const designerNeeds = w
    ? ["designer_asks", "designer_permission", "designer_unstarted", "designer_error", "designer_limit", "designer_idle"].includes(w.code)
    : Boolean(change.attention && ["needs_you", "agent_stopped"].includes(change.attention.kind));
  const header = h("div", { class: "feat-row", "data-key": "feat:" + change.id, role: "button", tabindex: "0", "aria-expanded": String(open),
      onclick: () => { toggleSet(ui.open, change.id); render(); },
      onkeydown: pressed((e) => e.currentTarget.click()) },
    ring(needsYou ? "waiting" : phase.ring), h("span", { class: "mono id" }, change.id),
    h("span", { class: "titlebox" }, h("span", { class: "ell title" }, change.title,
      blockers ? [" ", h("span", { class: "tag warn", title: tr("The critical review left open blockers") }, trn("{count} blocker", blockers))] : null),
      needsYou ? h("span", { class: "ell alert-line", title: w ? whyTooltip(w) : designerWords(change) }, designerWords(change)) : null),
    h("span", { class: `st ${needsYou ? "amber" : phase.tone} who` }, designerNeeds ? tr("Designer needs you")
      : reviewing(change) ? tr("Critical review running")
      : change.revising ? tr("Designer is revising")
      : designerBusy(change) ? tr("Designing")
      : change.reapproval && change.phase === "awaiting_approval" ? tr("Changed, awaiting approval") : phase.label,
      change.phase === "in_design" && change.designer ? avatar(change.designer) : null),
    progress(tasks) || h("span", { class: "progress" }), h("span", { class: "mono faint num n", style: "text-align:right" }, tasks.length ? `${merged}/${tasks.length}` : ""),
    h("span", { class: "acts" }, designerTerminal(change, "term:" + change.id, !actions), actions),
    h("span", { class: "fold", "aria-hidden": "true", "aria-expanded": String(open) }, ICON.chevron()));
  return h("div", { class: "feat" + (needsYou ? " amber" : "") + (change.phase === "done" ? " done" : "") },
    header, open ? featureBody(change, tasks) : null);
}
function featureBody(change, tasks) {
  const rows = tasks.map((task) => {
    const phase = phaseOf(task);
    let action = null;
    if (canAct() && !task.todo && task.state === "ready") action = button(tr("Send to To do"), { cls: "sm desk", key: "todo:" + task.id, onclick: () => sendToDo(task) });
    else if (canAct() && task.todo && task.column === "todo") action = button(tr("In To do"), { cls: "sm ghost desk", icon: ICON.close(), title: tr("Remove from To do (move back to Planning)"), key: "todo:" + task.id, onclick: () => sendToDo(task, true) });
    else if (canAct() && !task.todo && task.state === "pending" && change.phase !== "awaiting_approval") action = button(tr("Send to To do"), { cls: "sm ghost desk", key: "todo:" + task.id, onclick: () => sendToDo(task) });
    return h("div", { class: "trow", "data-key": "trow:" + task.id, role: "button", tabindex: "0", onclick: () => openTask(task.id),
        onkeydown: pressed(() => openTask(task.id)) },
      h("span", { class: "mono faint" }, shortId(task.id)), h("span", { class: "ell" }, task.title),
      h("span", { class: `st ${phase.tone} ell` }, h("i", { class: "dot", style: `background:${toneColor(phase.tone)}` }), phase.text),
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

