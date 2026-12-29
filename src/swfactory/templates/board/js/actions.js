// --- Actions: one POST each; the next poll shows the real state -----------------------------------
function toast(text, bad) {
  const node = h("div", { class: "toast" + (bad ? " bad" : ""), role: bad ? "alert" : "status" }, text);
  $("toasts").append(node);
  setTimeout(() => node.remove(), bad ? 8000 : 3500);
}
// Each board process has its own action token, so a tab left open across a restart is refused.
const restartedText = () => tr("The board restarted: reload the page");
async function postAction(route, body, timeoutMs) {
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), timeoutMs || ACTION_TIMEOUT_MS);
  try {
    const reply = await fetch(route, { method: "POST", cache: "no-store", signal: abort.signal,
      headers: { "Content-Type": "application/json", "X-Swfactory-Token": TOKEN }, body: JSON.stringify(body) });
    if (reply.status === 403) throw new Error(restartedText());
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
  let ok = 0;
  const warnings = [], errors = [];
  try {
    for (const item of items) {
      try {
        const answer = await postAction(route, bodyOf(item));
        ok++;
        for (const w of answer.warnings || []) if (!warnings.includes(w)) warnings.push(w);
      } catch (error) {
        errors.push(error.message || String(error));
      }
    }
    if (ok) toast(summary(ok));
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
// The digest of the design the person saw: the open viewer's, else the card's.
function seenDigest(change) {
  const loaded = ui.drawer && ui.drawer.id === change.id ? ui.design[change.id] : null;
  return (loaded && loaded.digest) || change.digest;
}
const approveRequest = (change, confirm, digest = seenDigest(change)) => act("approve:" + change.id, "api/changes/approve",
  confirm ? { change: change.id, digest, confirm: true } : { change: change.id, digest },
  () => toast(tr("{id} approved", { id: change.id })),
  (error) => { if (error.code !== "critique_unconfirmed") return false; critiqueDialog(change, error.details, digest); return true; });
const lineText = (line) => (line && typeof line === "object" ? msgText(line) : String(line || ""));
const critiqueLines = (change, fallback) => (change.critique_warnings_msg && change.critique_warnings_msg.length
  ? change.critique_warnings_msg : (fallback && fallback.length ? fallback : change.critique_warnings || []));
function critiqueWarning(lines) {
  const [head, ...blockers] = lines;
  return h("div", { class: "critique-warn", role: "status" }, h("b", {}, lineText(head)),
    blockers.length ? h("ul", {}, blockers.map((b) => h("li", {}, lineText(b).replace(/^blocker: /, "")))) : null);
}
function critiqueDialog(change, lines, digest = seenDigest(change)) {
  const otherVersion = change.critique && change.critique.status === "other_version";
  const note = otherVersion
    ? tr("The design changed after its last critique. This is a warning, not a block. You can still approve now, or request changes first.")
    : tr("This is a warning, not a block. You can still approve now, or request changes first.");
  openDialog((close) => h("form", { class: "dlg", method: "dialog", onsubmit: (e) => { e.preventDefault(); close();
      approveRequest(change, true, digest); } },
    h("h2", {}, tr("Approve {id} anyway?", { id: change.id })),
    critiqueWarning(critiqueLines(change, lines)),
    h("div", { class: "dim", style: "font-size:13px" }, note),
    h("div", { class: "actions" }, cancelButton(close), h("button", { class: "btn primary", type: "submit" }, tr("Approve anyway")))));
}
function approveControl(change, label, confirmLabel, cls) {
  if (reviewing(change)) return button(tr("Critical review running"), { key: "approve:" + change.id, cls, disabled: true, title: tr("You can approve after it.") });
  const lines = critiqueLines(change);
  return lines.length ? button(label, { key: "approve:" + change.id, cls, onclick: () => critiqueDialog(change, lines) })
    : armedButton("approve:" + change.id, label, confirmLabel, () => approveRequest(change, false), cls);
}
// The providers of a launch, prefilled from `[agents]` (a task's: from ⚙ Config first); models come from the
// repository's config.
function providerPick(id, label, values, name, onchange) {
  const icon = h("span", {}, avatar(values[name]));
  const pick = h("select", { class: "field", id, onchange: (e) => { values[name] = e.target.value;
      icon.replaceChildren(avatar(values[name])); if (onchange) onchange(values[name]); } },
    (data.providers.installed).map((k) => h("option", { value: k, selected: values[name] === k ? true : null }, agentName(k))));
  return [h("label", { for: id }, label), h("div", { class: "pick" }, icon, pick)];
}
function providerForm(values, withReviewer) {
  const { installed } = data.providers;
  const machine = (withReviewer && data.providers.machine) || {};
  const agent = machine.lead || data.providers.agent, reviewer = machine.reviewer || data.providers.reviewer;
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
    h("div", { class: "dim idea-full" }, idea.text),
    providerForm(values, false),
    h("div", { class: "faint", style: "font-size:12px" }, tr("Opens an agent with /factory-design in the main checkout. It asks you its questions in its terminal.")),
    h("div", { class: "actions" }, cancelButton(close),
      h("button", { class: "btn primary", type: "submit" }, tr("Start design")))));
}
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

