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
const mergeTask = (task) => act("merge:" + task.id, "api/tasks/merge", { task: task.id }, (d) =>
  toast(d.merge_requested ? tr("Merge of {id} requested", { id: shortId(task.id) })
    : tr("{id} was merged: it is Done", { id: shortId(task.id) })));
// The one button of a task's card, when the board can do what it waits for.
function cardButton(task) {
  if (!canAct()) return null;
  const wanted = task.card.button;
  if (wanted === "start") return button(tr("Start"), { cls: "sm", key: "start:" + task.id, onclick: () => startDialog(task) });
  if (wanted === "merge") return button(tr("Merge"), { cls: "sm primary", key: "merge:" + task.id, onclick: () => mergeTask(task) });
  const category = wanted === "approve_category" ? pendingApproval(task) : null;
  return category ? button(tr("Approve category"), { cls: "sm primary", key: `category:${task.id}:${category.category}`,
    onclick: () => approveCategoryDialog(task, category) }) : null;
}
const readyToMerge = (task) => task.card.state === "Ready to merge";
function copy(text) {
  (navigator.clipboard ? navigator.clipboard.writeText(text) : Promise.reject()).then(
    () => toast(tr("Copied: {text}", { text })), () => toast(text));
}
function column(key, label, color, tasks) {
  let list = tasks.filter((t) => t.column === key);
  let body;
  let extra = null;
  if (key === "in_review") {
    const ready = list.filter(readyToMerge), reviewing = list.filter((t) => !readyToMerge(t));
    body = [
      ready.length ? [h("div", { class: "sect" }, h("i", { class: "dot", style: "background:var(--teal-dot)" }),
        h("span", {}, tr("Ready to merge")), h("span", { class: "count" }, ready.length)), ready.map(card)] : null,
      reviewing.length ? [h("div", { class: "sect" + (ready.length ? " sect-line" : "") }, h("i", { class: "dot", style: "background:var(--blue-dot)" }),
        h("span", {}, tr("In review")), h("span", { class: "count" }, reviewing.length)), reviewing.map(card)] : null];
  } else if (key === "done") {
    const recent = list.filter((t) => withinDays(t.merged_at, DONE_DAYS));
    const older = list.length - recent.length;
    body = (ui.showOldDone ? list : recent).map(card);
    if (older && !ui.showOldDone) extra = h("button", { class: "more desk", "data-key": "more", onclick: () => { ui.showOldDone = true; saveUiState(); render(); } }, trn("Show {count} older", older));
  } else body = list.map(card);
  const startable = key === "todo" ? list.filter((t) => t.card.button === "start") : [];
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
// A task's card: id, title, its one state word, a short cause when useful and at most one button.
function card(task) {
  const change = changeOf(task.change) || {};
  const cause = causeText(task);
  const action = cardButton(task);
  const open = () => openTask(task.id);
  const draggable = task.column === "todo" && task.state === "ready" && canAct() && !busyWith("start:" + task.id);
  const node = h("article", { class: "card " + cardTone(task.card) + (task.state === "done" ? " quiet" : ""), "data-key": "card:" + task.id,
      role: "button", tabindex: "0", draggable: draggable ? "true" : null, onclick: open, onkeydown: pressed(open) },
    h("div", { class: "meta" }, h("span", { class: "mono" }, shortId(task.id)), h("span", { class: "ell" }, change.title || task.change)),
    h("div", { class: "ctitle clamp-2" }, task.title),
    cause ? h("div", { class: "cause clamp-2", title: whyTooltip(task.why) }, cause) : null,
    h("div", { class: "card-foot" }, stateBadge(task), action ? [h("span", { class: "spacer" }), action] : null));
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
