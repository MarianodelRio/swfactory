// --- Actions: one POST each; the next poll shows the real state -----------------------------------
function toast(text, bad) {
  const node = h("div", { class: "toast" + (bad ? " bad" : ""), role: bad ? "alert" : "status" }, text);
  $("toasts").append(node);
  setTimeout(() => node.remove(), bad ? 8000 : 3500);
}
async function postAction(route, body, timeoutMs) {
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), timeoutMs || ACTION_TIMEOUT_MS);
  try {
    const reply = await fetch(route, { method: "POST", cache: "no-store", signal: abort.signal,
      headers: { "Content-Type": "application/json", "X-Swfactory-Token": TOKEN }, body: JSON.stringify(body) });
    let answer = null;
    try { answer = await reply.json(); } catch (e) { answer = null; }
    if (!reply.ok || !answer || !answer.ok) {
      const problem = answer && answer.error;
      const fallback = problem ? [problem.message, ...(problem.details || [])].join("; ") : `HTTP ${reply.status}`;
      const failure = new Error(trErr(problem && problem.code, fallback));
      failure.code = problem && problem.code; failure.details = (problem && problem.details) || [];
      throw failure;
    }
    return answer;
  } catch (error) {
    if (abort.signal.aborted) throw Object.assign(new Error(tr("No answer from the board: the action may still be running.")), { timedOut: true });
    throw error;
  } finally {
    clearTimeout(timer);
  }
}
async function act(key, route, body, done, failed) {
  ui.pending[key] = true; render();
  try {
    const answer = await postAction(route, body);
    if (done) done(answer.data || {});
    for (const w of answer.warnings || []) toast(w);
  } catch (error) {
    if (!(failed && failed(error))) toast(error.message || String(error), true);
  } finally {
    await poll(true);  // the buttons stay disabled until the board shows what the action changed
    delete ui.pending[key];
    render();
  }
}
// The same action on several tasks, with one message at the end instead of one per task.
async function runBatch(items, keyOf, route, bodyOf, summary) {
  if (!items.length) return;
  for (const item of items) ui.pending[keyOf(item)] = true;
  render();
  let ok = 0, blocked = 0;
  const warnings = [], errors = [];
  try {
    for (const item of items) {
      try {
        const answer = await postAction(route, bodyOf(item));
        if ((answer.data || {}).state === "blocked") blocked++; else ok++;
        for (const w of answer.warnings || []) if (!warnings.includes(w)) warnings.push(w);
      } catch (error) {
        errors.push(error.message || String(error));
      }
    }
    if (ok) toast(summary(ok));
    if (blocked) toast(trn("{count} task is still blocked", blocked));
    for (const w of warnings) toast(w);
    if (errors.length) toast(errors.length > 1 ? tr("{error} (+{n} more)", { error: errors[0], n: errors.length - 1 }) : errors[0], true);
  } finally {
    await poll(true);  // as in `act`: the buttons wait until the board shows what changed
    for (const item of items) delete ui.pending[keyOf(item)];
    render();
  }
}
// A key is "verb:subject": while one action of a task (or change, or idea) runs, all of its buttons wait.
const busyWith = (key) => { const subject = key.split(":")[1]; return Object.keys(ui.pending).some((k) => k.split(":")[1] === subject); };
function button(label, opts = {}) {
  const busy = opts.key && ui.pending[opts.key];
  return h("button", { class: "btn" + (opts.cls ? " " + opts.cls : ""), type: "button", title: opts.title,
    disabled: Boolean(opts.key && busyWith(opts.key)) || opts.disabled, "aria-label": opts.aria,
    "data-key": opts.key || opts.aria || label,  // not the label: arming a button changes it
    onclick: stop(() => opts.onclick && opts.onclick()) }, opts.icon || null, busy ? tr("Working…") : label);
}
// A destructive or weighty click asks for a second one.
function armedButton(key, label, confirmLabel, onconfirm, cls, danger) {
  return button(ui.armed[key] ? confirmLabel : label, { key, cls: (cls || "") + (ui.armed[key] ? (danger ? " danger" : " primary") : ""),
    onclick: () => { if (!ui.armed[key]) { ui.armed[key] = true; render(); setTimeout(() => {
      if (ui.armed[key]) { delete ui.armed[key]; render(); } }, 4000); return; }
      delete ui.armed[key]; onconfirm(); } });
}
function openDialog(build) {
  const dialog = $("dialog");
  dialog.replaceChildren(build(() => dialog.close()));
  dialog.showModal();
  const first = dialog.querySelector("select, input, textarea");
  if (first) first.focus();
}
// Approving: a critical review that is running, has blockers or saw another version asks first (a warning, never a block).
const approveRequest = (change, confirm) => act("approve:" + change.id, "api/changes/approve",
  confirm ? { change: change.id, confirm: true } : { change: change.id }, () => toast(tr("{id} approved", { id: change.id })),
  (error) => { if (error.code !== "critique_unconfirmed") return false; critiqueDialog(change, error.details); return true; });
const lineText = (line) => (line && typeof line === "object" ? msgText(line) : String(line || ""));
const critiqueLines = (change, fallback) => (change.critique_warnings_msg && change.critique_warnings_msg.length
  ? change.critique_warnings_msg : (fallback && fallback.length ? fallback : change.critique_warnings || []));
function critiqueWarning(lines) {
  const [head, ...blockers] = lines;
  return h("div", { class: "critique-warn", role: "status" }, h("b", {}, lineText(head)),
    blockers.length ? h("ul", {}, blockers.map((b) => h("li", {}, lineText(b).replace(/^blocker: /, "")))) : null);
}
function critiqueDialog(change, lines) {
  const otherVersion = change.critique && change.critique.status === "other_version";
  const note = otherVersion
    ? tr("The design changed after its last critique. This is a warning, not a block. You can still approve now, or request changes first.")
    : tr("This is a warning, not a block. You can still approve now, or request changes first.");
  openDialog((close) => h("form", { class: "dlg", method: "dialog", onsubmit: (e) => { e.preventDefault(); close();
      approveRequest(change, true); } },
    h("h2", {}, tr("Approve {id} anyway?", { id: change.id })),
    critiqueWarning(critiqueLines(change, lines)),
    h("div", { class: "dim", style: "font-size:13px" }, note),
    h("div", { class: "actions" }, cancelButton(close), h("button", { class: "btn primary", type: "submit" }, tr("Approve anyway")))));
}
// Rejecting is final and needs the person's own words: the reason is required, as in `design reject`.
function rejectDialog(change) {
  openDialog((close) => h("form", { class: "dlg", method: "dialog", onsubmit: (e) => { e.preventDefault();
      const reason = ($("reject-reason").value || "").trim(); if (!reason) return; close();
      act("reject:" + change.id, "api/changes/reject", { change: change.id, reason }, (d) => {
        toast(tr("{id} rejected", { id: change.id })); if (d && d.designer_stopped) toast(tr("Its designer was stopped")); }); } },
    h("h2", {}, tr("Reject {id}?", { id: change.id })),
    h("div", { class: "dim", style: "font-size:13px" }, change.title),
    h("label", { class: "sr", for: "reject-reason" }, tr("Reason for rejecting")),
    h("textarea", { class: "field", id: "reject-reason", rows: 2, required: true, placeholder: tr("Reason for rejecting (required)") }),
    h("div", { class: "faint", style: "font-size:12px" }, tr("Marks this design as rejected and moves it to Rejected, at the bottom of Planning. Files stay in .factory/changes/ and no code is deleted. A designer still working on it is stopped. This cannot be undone.")),
    h("div", { class: "actions" }, cancelButton(close), h("button", { class: "btn danger", type: "submit" }, tr("Reject design")))));
}
function approveControl(change, label, confirmLabel, cls) {
  if (change.revising) return button(tr("Designer is revising…"), { key: "approve:" + change.id, cls, disabled: true, title: tr("Approve it when the designer has finished") });
  if (reviewing(change)) return button(tr("Critical review running"), { key: "approve:" + change.id, cls, disabled: true, title: tr("You can approve after it.") });
  if (designerBusy(change)) return button(tr("Designing…"), { key: "approve:" + change.id, cls, disabled: true, title: tr("Approve it when the designer has finished") });
  const lines = critiqueLines(change);
  return lines.length ? button(label, { key: "approve:" + change.id, cls, onclick: () => critiqueDialog(change, lines) })
    : armedButton("approve:" + change.id, label, confirmLabel, () => approveRequest(change, false), cls);
}
// The providers of a launch, prefilled from `[agents]`; models come from the repository's config.
function providerPick(id, label, values, name, onchange) {
  const icon = h("span", {}, avatar(values[name]));
  const pick = h("select", { class: "field", id, onchange: (e) => { values[name] = e.target.value;
      icon.replaceChildren(avatar(values[name])); if (onchange) onchange(values[name]); } },
    (data.providers.installed).map((k) => h("option", { value: k, selected: values[name] === k ? true : null }, agentName(k))));
  return [h("label", { for: id }, label), h("div", { class: "pick" }, icon, pick)];
}
function providerForm(values, withReviewer) {
  const { installed, agent, reviewer } = data.providers;
  const pickInstalled = (wanted, fallback) => (!installed.length || installed.includes(wanted)) ? wanted : fallback;
  values.agent = pickInstalled(values.agent || agent, installed[0]);
  const warning = h("div", { class: "warn-line", role: "status" });
  const warn = () => { warning.textContent = usageWarning(values.agent); };
  warn();
  // With no reviewer configured it follows the lead until the person picks one.
  let follows = !reviewer && !values.reviewer;
  values.reviewer = pickInstalled(values.reviewer || reviewer, values.agent);
  const reviews = h("div", { class: "form" });
  const showReviewer = () => reviews.replaceChildren(...providerPick("f-reviewer", tr("Reviews|verb"), values, "reviewer",
    () => { follows = false; }));
  if (withReviewer) showReviewer();
  return [h("div", { class: "form" }, providerPick("f-agent", withReviewer ? tr("Implements") : tr("Agent"), values, "agent",
    () => { warn(); if (follows) { values.reviewer = values.agent; if (withReviewer) showReviewer(); } })),
    withReviewer ? reviews : null, warning];
}
const dismissStart = (task) => act("dismiss:" + task.id, "api/tasks/dismiss-start", { task: task.id });
const dismissMergeWarnings = (task) => act("dismiss-warn:" + task.id, "api/tasks/dismiss-merge-warnings", { task: task.id });
function startDialog(task) {
  const values = {};
  openDialog((close) => h("form", { class: "dlg", method: "dialog", onsubmit: (e) => { e.preventDefault(); close();
      act("start:" + task.id, "api/tasks/launch", { task: task.id, agent: values.agent, reviewer: values.reviewer },
        () => toast(tr("{id} started", { id: shortId(task.id) }))); } },
    h("h2", {}, tr("Start {id}", { id: shortId(task.id) })),
    h("div", { class: "dim" }, task.title),
    providerForm(values, true),
    h("div", { class: "faint", style: "font-size:12px" }, tr("Creates the task's workspace and starts its lead agent, like /factory-build.")),
    h("div", { class: "actions" }, cancelButton(close),
      h("button", { class: "btn primary", type: "submit" }, tr("Start")))));
}
const cancelButton = (close) => h("button", { class: "btn", type: "button", onclick: close }, tr("Cancel"));
function designDialog(idea) {
  const values = {};
  openDialog((close) => h("form", { class: "dlg", method: "dialog", onsubmit: (e) => { e.preventDefault(); close();
      act("idea:" + idea.id, "api/ideas/design", { idea: idea.id, agent: values.agent },
        (d) => toast(d.message ? d.message.charAt(0).toUpperCase() + d.message.slice(1) : tr("Design started"))); } },
    h("h2", {}, tr("Design this idea")),
    idea.title ? h("div", { style: "font-weight:500" }, idea.title) : null,
    h("div", { class: "dim" }, idea.text),
    providerForm(values, false),
    h("div", { class: "faint", style: "font-size:12px" }, tr("Opens an agent with /factory-design in the main checkout. It asks you its questions in its terminal.")),
    h("div", { class: "actions" }, cancelButton(close),
      h("button", { class: "btn primary", type: "submit" }, tr("Start design")))));
}
function editIdeaDialog(idea) {
  const values = { title: idea.title || "", text: idea.text || "" };
  openDialog((close) => h("form", { class: "dlg", method: "dialog", onsubmit: (e) => { e.preventDefault();
      const text = (values.text || "").trim(); if (!text) return; close();
      act("edit:" + idea.id, "api/ideas/edit", { idea: idea.id, title: values.title, text }); } },
    h("h2", {}, tr("Edit idea")),
    h("input", { class: "field", maxlength: 120, placeholder: tr("Title (optional)"), value: values.title,
      oninput: (e) => { values.title = e.target.value; } }),
    h("textarea", { class: "field", maxlength: 300, required: true, placeholder: tr("Description"), value: values.text,
      oninput: (e) => { values.text = e.target.value; } }),
    h("div", { class: "actions" }, cancelButton(close),
      h("button", { class: "btn primary", type: "submit" }, tr("Save")))));
}
function fixCiTask(task) {
  act("fix-ci:" + task.id, "api/tasks/rework", { task: task.id, ci: true },
    () => toast(tr("{id} is back in progress", { id: shortId(task.id) })));
}
function reworkDialog(task) {
  const values = {};
  openDialog((close) => h("form", { class: "dlg", method: "dialog", onsubmit: (e) => { e.preventDefault();
      if (!(values.feedback || "").trim()) return; close();
      act("rework:" + task.id, "api/tasks/rework", { task: task.id, feedback: values.feedback.trim() },
        () => toast(tr("{id} is back in progress", { id: shortId(task.id) }))); } },
    h("h2", {}, tr("Request changes on {id}", { id: shortId(task.id) })),
    h("div", { class: "dim" }, task.title),
    h("textarea", { class: "field", required: true, placeholder: tr("What should change? Be as specific as in a pull request review."),
      oninput: (e) => { values.feedback = e.target.value; } }),
    h("div", { class: "faint", style: "font-size:12px" },
      tr("The task goes back to In progress and a new {agent} agent works on your feedback in the same branch; checks and reviews run again and the same pull request is updated.", { agent: agentName(task.agent) || tr("lead") })),
    h("div", { class: "actions" }, cancelButton(close),
      h("button", { class: "btn primary", type: "submit" }, tr("Request changes")))));
}
// Recover and Unblock say what will happen first: the board answers a preview (it changes nothing), and the button comes after it.
function explainDialog(task, o) {
  const st = { data: null, replace: false };
  const values = o.values ? o.values(task) : {};
  const fields = o.fields ? o.fields(values) : null;
  const payload = (base) => (o.payload ? { ...base, ...o.payload(values) } : base);
  const box = h("div", { class: "explain" }, h("div", { class: "dim" }, tr("Checking what will happen…")));
  const ok = h("button", { class: "btn primary", type: "submit", disabled: true }, o.confirm);
  const sync = () => { ok.disabled = !st.data || Boolean(st.data.refusal) || Boolean(o.needsReplace && o.needsReplace(st.data) && !st.replace); };
  openDialog((close) => {
    postAction(o.route, payload({ task: task.id, preview: true })).then((answer) => {
      st.data = answer.data || {};
      box.replaceChildren(...[o.body(st.data),  // replaceChildren writes null and arrays as text
        st.data.refusal ? h("div", { class: "critique-warn", role: "alert" }, st.data.refusal.message) : null,
        o.needsReplace && o.needsReplace(st.data) ? h("label", { class: "check" },
          h("input", { type: "checkbox", onchange: (e) => { st.replace = e.target.checked; sync(); } }),
          " ", tr("It is still running. Stop it and replace it.")) : null].flat(Infinity).filter(Boolean));
      sync();
    }, (error) => box.replaceChildren(h("div", { class: "critique-warn", role: "alert" }, error.message || String(error))));
    return h("form", { class: "dlg", method: "dialog", onsubmit: (e) => { e.preventDefault(); if (ok.disabled) return; close();
        act(o.key + ":" + task.id, o.route, payload({ task: task.id, replace: st.replace }), o.done, o.failed); } },
      h("h2", {}, o.heading(shortId(task.id))), h("div", { class: "dim" }, task.title), fields, box,
      h("div", { class: "actions" }, cancelButton(close), ok));
  });
}
const stepList = (steps) => [h("div", { class: "faint", style: "font-size:12px" }, tr("What will happen:")),
  h("ol", { class: "steps" }, (steps || []).map((step) => h("li", {}, step)))];
const recoverDialog = (task, preferredAgent) => explainDialog(task, { heading: (id) => tr("Recover {id}", { id }), confirm: tr("Recover task"), key: "recover", route: "api/tasks/recover",
  values: (t) => { const installed = (data.providers && data.providers.installed) || [];
    if (preferredAgent && installed.includes(preferredAgent)) return { agent: preferredAgent };
    return { agent: installed.includes(t.agent) ? t.agent : undefined }; },
  fields: (values) => providerForm(values, false),
  payload: (values) => ({ agent: values.agent }),
  needsReplace: (d) => d.needs_replace,
  body: (d) => [h("div", {}, h("span", { class: "mono" }, d.branch || ""), " · ", d.git_status && d.git_status.length ? trn("{count} uncommitted file kept", d.git_status.length) : tr("no uncommitted files")),
    stepList(d.steps), h("div", { class: "faint", style: "font-size:12px" }, tr("The new agent cannot be given extra instructions here: it continues from the last checkpoint."))],
  done: (r) => toast(tr("{id} recovered", { id: shortId(task.id) })) });
const unblockDialog = (task) => explainDialog(task, { heading: (id) => tr("Unblock {id}", { id }), confirm: tr("Unblock task"), key: "unblock", route: "api/tasks/unblock",
  body: (d) => [h("div", {}, d.blocked_reason ? tr("Blocked: {reason}", { reason: d.blocked_reason }) : tr("Blocked")), stepList(d.steps)],
  done: (r) => toast(r.state ? tr("{id} unblocked ({state})", { id: shortId(task.id), state: trEnum(r.state) }) : tr("{id} unblocked", { id: shortId(task.id) })) });
const cleanupDialog = (task) => explainDialog(task, { heading: (id) => tr("Clean up {id}", { id }), confirm: tr("Remove workspace"), key: "cleanup", route: "api/tasks/cleanup",
  body: (d) => [h("div", {}, h("span", { class: "mono" }, d.branch || ""), " · ", d.uncommitted_count ? trn("{count} uncommitted file", d.uncommitted_count) : tr("no uncommitted files")),
    stepList(d.steps),
    d.refusal && d.refusal.details && d.refusal.code === "workspace_not_clean" ? h("div", { class: "mono faint", style: "font-size:12px" }, d.refusal.details.join(", ")) : null,
    d.ignored_count ? h("div", { class: "critique-warn" },
      d.ignored_count > d.ignored.length
        ? tr("These ignored files will be deleted: {files} (+{n})", { files: d.ignored.join(", "), n: d.ignored_count - d.ignored.length })
        : tr("These ignored files will be deleted: {files}", { files: d.ignored.join(", ") })) : null],
  done: (r) => toast(tr("{id}: workspace removed", { id: shortId(task.id) })) });
function groupDialog(change) {
  const values = { name: "" };
  openDialog((close) => h("form", { class: "dlg", method: "dialog", onsubmit: (e) => { e.preventDefault();
      const name = values.name.trim(); if (!name) return; close();
      act("group:" + change.id, "api/changes/group", { change: change.id, group: name }); } },
    h("h2", {}, tr("New group for {id}", { id: change.id })),
    h("input", { class: "field", required: true, maxlength: 60, placeholder: tr("Group name (e.g. Phase 2)"),
      oninput: (e) => { values.name = e.target.value; } }),
    h("div", { class: "actions" }, h("button", { class: "btn", type: "button", onclick: () => { close(); render(); } }, tr("Cancel")),
      h("button", { class: "btn primary", type: "submit" }, tr("Save")))));
}
const sendToDo = (task, remove) => act("todo:" + task.id, "api/tasks/todo", { task: task.id, remove: Boolean(remove) },
  () => toast(remove ? tr("{id} moved back to Planning", { id: shortId(task.id) }) : tr("{id} added to To do", { id: shortId(task.id) })));
const focusTerminal = (body, key) => act(key, "api/terminal", body, (d) => toast(d.message || tr("Terminal brought to the front")));
function analyzeDialog() {
  const daysAgo = (n) => new Date(Date.now() - n * 86400e3).toISOString().slice(0, 10);
  const lastAt = data && data.analysis && data.analysis.last_at;
  const values = { period: lastAt ? "last" : "7d", date: daysAgo(14) };
  const dateInput = h("input", { class: "field", type: "date", value: values.date, hidden: true,
    oninput: (e) => { values.date = e.target.value; sync(); } });
  const hint = h("div", { class: "faint", style: "font-size:12px" });
  const scopeOf = () => values.period === "all" ? { all: true }
    : { since: values.period === "last" ? lastAt : values.period === "7d" ? daysAgo(7) : values.period === "30d" ? daysAgo(30) : values.date };
  const sync = () => {
    dateInput.hidden = values.period !== "date";
    const s = scopeOf();
    const n = (data.tasks || []).filter((t) => s.all || ((t.started_at || t.created_at || "") >= (s.since || ""))).length;
    hint.textContent = n < 8
      ? trn("{count} task in this period — under ~8 tasks it is hard to tell a pattern from one bad task.", n)
      : trn("{count} task in this period.", n);
  };
  const choices = [lastAt ? ["last", tr("Since last analysis")] : null, ["7d", tr("Last 7 days")], ["30d", tr("Last 30 days")],
    ["date", tr("Since a date")], ["all", tr("All sessions")]].filter(Boolean);
  const pick = h("select", { class: "field", id: "analyze-period", onchange: (e) => { values.period = e.target.value; sync(); } },
    choices.map(([v, label]) => h("option", { value: v, selected: values.period === v ? true : null }, label)));
  sync();
  openDialog((close) => h("form", { class: "dlg", method: "dialog", onsubmit: (e) => { e.preventDefault();
      const s = scopeOf(); if (!s.all && !s.since) return; close();
      act("improve:start", "api/improve/start", { ...s, agent: values.agent },
        (d) => toast(d.message ? d.message.charAt(0).toUpperCase() + d.message.slice(1) : tr("Analysis started"))); } },
    h("h2", {}, tr("Analyze usage")),
    h("label", { for: "analyze-period" }, tr("Period")), pick, dateInput, hint,
    providerForm(values, false),
    h("div", { class: "faint", style: "font-size:12px" },
      tr("Opens /factory-improve in the main checkout; findings and questions appear in its terminal.")),
    h("div", { class: "actions" }, cancelButton(close),
      h("button", { class: "btn primary", type: "submit" }, tr("Start analysis")))));
}
function analyzeStatusDialog(analysis) {
  const a = analysis.agent;
  openDialog((close) => h("div", { class: "dlg" },
    h("h2", {}, tr("Usage analysis")),
    h("div", { class: "st blue" }, avatar(a.provider), agentName(a.provider), " · ", tr("Analyzing…"), " ", a.last_activity ? when(a.last_activity) : null),
    a.detail ? h("div", { class: "dim", style: "font-size:13px" }, a.detail) : null,
    h("div", { class: "actions" }, cancelButton(close),
      button(tr("Stop"), { cls: "danger", key: "stop:" + a.run, onclick: () => { close();
        act("stop:" + a.run, "api/runs/stop", { run: a.run }, () => toast(tr("Analysis stopped"))); } }),
      button(tr("Open terminal"), { cls: "primary", icon: ICON.terminal(), key: "term:" + a.run, onclick: () => { close();
        focusTerminal({ run: a.run }, "term:" + a.run); } }))));
}

