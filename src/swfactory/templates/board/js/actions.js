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
      const failure = new Error(problem ? [problem.message, ...(problem.details || [])].join("; ") : `HTTP ${reply.status}`);
      failure.code = problem && problem.code; failure.details = (problem && problem.details) || [];
      throw failure;
    }
    return answer;
  } catch (error) {
    if (abort.signal.aborted) throw Object.assign(new Error("No answer from the board: the action may still be running."), { timedOut: true });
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
    if (blocked) toast(`${blocked} task${blocked === 1 ? " is" : "s are"} still blocked`);
    for (const w of warnings) toast(w);
    if (errors.length) toast(errors[0] + (errors.length > 1 ? ` (+${errors.length - 1} more)` : ""), true);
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
    onclick: stop(() => opts.onclick && opts.onclick()) }, opts.icon || null, busy ? "Working…" : label);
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
  confirm ? { change: change.id, confirm: true } : { change: change.id }, () => toast(`${change.id} approved`),
  (error) => { if (error.code !== "critique_unconfirmed") return false; critiqueDialog(change, error.details); return true; });
function critiqueWarning(lines) {
  const [head, ...blockers] = lines;
  return h("div", { class: "critique-warn", role: "status" }, h("b", {}, head),
    blockers.length ? h("ul", {}, blockers.map((b) => h("li", {}, b.replace(/^blocker: /, "")))) : null);
}
function critiqueDialog(change, lines) {
  const otherVersion = change.critique && change.critique.status === "other_version";
  const note = (otherVersion ? "The design changed after its last critique. " : "")
    + "This is a warning, not a block. You can still approve now, or request changes first.";
  openDialog((close) => h("form", { class: "dlg", method: "dialog", onsubmit: (e) => { e.preventDefault(); close();
      approveRequest(change, true); } },
    h("h2", {}, `Approve ${change.id} anyway?`),
    critiqueWarning(lines),
    h("div", { class: "dim", style: "font-size:13px" }, note),
    h("div", { class: "actions" }, cancelButton(close), h("button", { class: "btn primary", type: "submit" }, "Approve anyway"))));
}
// Rejecting is final and needs the person's own words: the reason is required, as in `design reject`.
function rejectDialog(change) {
  openDialog((close) => h("form", { class: "dlg", method: "dialog", onsubmit: (e) => { e.preventDefault();
      const reason = ($("reject-reason").value || "").trim(); if (!reason) return; close();
      act("reject:" + change.id, "api/changes/reject", { change: change.id, reason }, (d) => {
        toast(`${change.id} rejected`); if (d && d.designer_stopped) toast("Its designer was stopped"); }); } },
    h("h2", {}, `Reject ${change.id}?`),
    h("div", { class: "dim", style: "font-size:13px" }, change.title),
    h("label", { class: "sr", for: "reject-reason" }, "Reason for rejecting"),
    h("textarea", { class: "field", id: "reject-reason", rows: 2, required: true, placeholder: "Reason for rejecting (required)" }),
    h("div", { class: "faint", style: "font-size:12px" }, "Marks this design as rejected and moves it to Rejected, at the bottom of Planning. Files stay in .factory/changes/ and no code is deleted. A designer still working on it is stopped. This cannot be undone."),
    h("div", { class: "actions" }, cancelButton(close), h("button", { class: "btn danger", type: "submit" }, "Reject design"))));
}
function approveControl(change, label, confirmLabel, cls) {
  if (change.revising) return button("Designer is revising…", { key: "approve:" + change.id, cls, disabled: true, title: "Approve it when the designer has finished" });
  const lines = change.critique_warnings || [];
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
  values.agent = values.agent || agent || installed[0];
  const warning = h("div", { class: "warn-line", role: "status" });
  const warn = () => { warning.textContent = usageWarning(values.agent); };
  warn();
  // With no reviewer configured it follows the lead until the person picks one.
  let follows = !reviewer && !values.reviewer;
  values.reviewer = values.reviewer || reviewer || values.agent;
  const reviews = h("div", { class: "form" });
  const showReviewer = () => reviews.replaceChildren(...providerPick("f-reviewer", "Reviews", values, "reviewer",
    () => { follows = false; }));
  if (withReviewer) showReviewer();
  return [h("div", { class: "form" }, providerPick("f-agent", withReviewer ? "Implements" : "Agent", values, "agent",
    () => { warn(); if (follows) { values.reviewer = values.agent; if (withReviewer) showReviewer(); } })),
    withReviewer ? reviews : null, warning];
}
const dismissStart = (task) => act("dismiss:" + task.id, "api/tasks/dismiss-start", { task: task.id });
const dismissMergeWarnings = (task) => act("dismiss-warn:" + task.id, "api/tasks/dismiss-merge-warnings", { task: task.id });
function startDialog(task) {
  const values = {};
  openDialog((close) => h("form", { class: "dlg", method: "dialog", onsubmit: (e) => { e.preventDefault(); close();
      act("start:" + task.id, "api/tasks/launch", { task: task.id, agent: values.agent, reviewer: values.reviewer },
        () => toast(`${shortId(task.id)} started`)); } },
    h("h2", {}, `Start ${shortId(task.id)}`),
    h("div", { class: "dim" }, task.title),
    providerForm(values, true),
    h("div", { class: "faint", style: "font-size:12px" }, "Creates the task's workspace and starts its lead agent, like /factory-build."),
    h("div", { class: "actions" }, cancelButton(close),
      h("button", { class: "btn primary", type: "submit" }, "Start"))));
}
const cancelButton = (close) => h("button", { class: "btn", type: "button", onclick: close }, "Cancel");
function designDialog(idea) {
  const values = {};
  openDialog((close) => h("form", { class: "dlg", method: "dialog", onsubmit: (e) => { e.preventDefault(); close();
      act("idea:" + idea.id, "api/ideas/design", { idea: idea.id, agent: values.agent },
        (d) => toast(d.message ? d.message.charAt(0).toUpperCase() + d.message.slice(1) : "Design started")); } },
    h("h2", {}, "Design this idea"),
    idea.title ? h("div", { style: "font-weight:500" }, idea.title) : null,
    h("div", { class: "dim" }, idea.text),
    providerForm(values, false),
    h("div", { class: "faint", style: "font-size:12px" }, "Opens an agent with /factory-design in the main checkout. It asks you its questions in its terminal."),
    h("div", { class: "actions" }, cancelButton(close),
      h("button", { class: "btn primary", type: "submit" }, "Start design"))));
}
function editIdeaDialog(idea) {
  const values = { title: idea.title || "", text: idea.text || "" };
  openDialog((close) => h("form", { class: "dlg", method: "dialog", onsubmit: (e) => { e.preventDefault();
      const text = (values.text || "").trim(); if (!text) return; close();
      act("edit:" + idea.id, "api/ideas/edit", { idea: idea.id, title: values.title, text }); } },
    h("h2", {}, "Edit idea"),
    h("input", { class: "field", maxlength: 120, placeholder: "Title (optional)", value: values.title,
      oninput: (e) => { values.title = e.target.value; } }),
    h("textarea", { class: "field", maxlength: 300, required: true, placeholder: "Description", value: values.text,
      oninput: (e) => { values.text = e.target.value; } }),
    h("div", { class: "actions" }, cancelButton(close),
      h("button", { class: "btn primary", type: "submit" }, "Save"))));
}
function reworkDialog(task) {
  const values = {};
  openDialog((close) => h("form", { class: "dlg", method: "dialog", onsubmit: (e) => { e.preventDefault();
      if (!(values.feedback || "").trim()) return; close();
      act("rework:" + task.id, "api/tasks/rework", { task: task.id, feedback: values.feedback.trim() },
        () => toast(`${shortId(task.id)} is back in progress`)); } },
    h("h2", {}, `Request changes on ${shortId(task.id)}`),
    h("div", { class: "dim" }, task.title),
    h("textarea", { class: "field", required: true, placeholder: "What should change? Be as specific as in a pull request review.",
      oninput: (e) => { values.feedback = e.target.value; } }),
    h("div", { class: "faint", style: "font-size:12px" },
      `The task goes back to In progress and a new ${agentName(task.agent) || "lead"} agent works on your feedback in the same branch; checks and reviews run again and the same pull request is updated.`),
    h("div", { class: "actions" }, cancelButton(close),
      h("button", { class: "btn primary", type: "submit" }, "Request changes"))));
}
// Recover and Unblock say what will happen first: the board answers a preview (it changes nothing), and the button comes after it.
function explainDialog(task, o) {
  const st = { data: null, replace: false };
  const values = o.values ? o.values(task) : {};
  const fields = o.fields ? o.fields(values) : null;
  const payload = (base) => (o.payload ? { ...base, ...o.payload(values) } : base);
  const box = h("div", { class: "explain" }, h("div", { class: "dim" }, "Checking what will happen…"));
  const ok = h("button", { class: "btn primary", type: "submit", disabled: true }, o.confirm);
  const sync = () => { ok.disabled = !st.data || Boolean(st.data.refusal) || Boolean(o.needsReplace && o.needsReplace(st.data) && !st.replace); };
  openDialog((close) => {
    postAction(o.route, payload({ task: task.id, preview: true })).then((answer) => {
      st.data = answer.data || {};
      box.replaceChildren(...[o.body(st.data),  // replaceChildren writes null and arrays as text
        st.data.refusal ? h("div", { class: "critique-warn", role: "alert" }, st.data.refusal.message) : null,
        o.needsReplace && o.needsReplace(st.data) ? h("label", { class: "check" },
          h("input", { type: "checkbox", onchange: (e) => { st.replace = e.target.checked; sync(); } }),
          " It is still running. Stop it and replace it.") : null].flat(Infinity).filter(Boolean));
      sync();
    }, (error) => box.replaceChildren(h("div", { class: "critique-warn", role: "alert" }, error.message || String(error))));
    return h("form", { class: "dlg", method: "dialog", onsubmit: (e) => { e.preventDefault(); if (ok.disabled) return; close();
        act(o.key + ":" + task.id, o.route, payload({ task: task.id, replace: st.replace }), o.done, o.failed); } },
      h("h2", {}, `${o.title} ${shortId(task.id)}`), h("div", { class: "dim" }, task.title), fields, box,
      h("div", { class: "actions" }, cancelButton(close), ok));
  });
}
const stepList = (steps) => [h("div", { class: "faint", style: "font-size:12px" }, "What will happen:"),
  h("ol", { class: "steps" }, (steps || []).map((step) => h("li", {}, step)))];
const recoverDialog = (task, preferredAgent) => explainDialog(task, { title: "Recover", confirm: "Recover task", key: "recover", route: "api/tasks/recover",
  values: (t) => { const installed = (data.providers && data.providers.installed) || [];
    if (preferredAgent && installed.includes(preferredAgent)) return { agent: preferredAgent };
    return { agent: installed.includes(t.agent) ? t.agent : undefined }; },
  fields: (values) => providerForm(values, false),
  payload: (values) => ({ agent: values.agent }),
  needsReplace: (d) => d.needs_replace,
  body: (d) => [h("div", {}, h("span", { class: "mono" }, d.branch || ""), d.git_status && d.git_status.length ? ` · ${d.git_status.length} uncommitted file${d.git_status.length === 1 ? "" : "s"} kept` : " · no uncommitted files"),
    stepList(d.steps), h("div", { class: "faint", style: "font-size:12px" }, "The new agent cannot be given extra instructions here: it continues from the last checkpoint.")],
  done: (r) => toast(`${shortId(task.id)} recovered`) });
const unblockDialog = (task) => explainDialog(task, { title: "Unblock", confirm: "Unblock task", key: "unblock", route: "api/tasks/unblock",
  body: (d) => [h("div", {}, d.blocked_reason ? `Blocked: ${d.blocked_reason}` : "Blocked"), stepList(d.steps)],
  done: (r) => toast(`${shortId(task.id)} unblocked` + (r.state ? ` (${String(r.state).replace(/_/g, " ")})` : "")) });
const cleanupDialog = (task) => explainDialog(task, { title: "Clean up", confirm: "Remove workspace", key: "cleanup", route: "api/tasks/cleanup",
  body: (d) => [h("div", {}, h("span", { class: "mono" }, d.branch || ""), d.uncommitted_count ? ` · ${d.uncommitted_count} uncommitted file${d.uncommitted_count === 1 ? "" : "s"}` : " · no uncommitted files"),
    stepList(d.steps),
    d.refusal && d.refusal.details && d.refusal.code === "workspace_not_clean" ? h("div", { class: "mono faint", style: "font-size:12px" }, d.refusal.details.join(", ")) : null,
    d.ignored_count ? h("div", { class: "critique-warn" },
      `These ignored files will be deleted: ${d.ignored.join(", ")}` + (d.ignored_count > d.ignored.length ? ` (+${d.ignored_count - d.ignored.length})` : "")) : null],
  done: (r) => toast(`${shortId(task.id)}: workspace removed`) });
function groupDialog(change) {
  const values = { name: "" };
  openDialog((close) => h("form", { class: "dlg", method: "dialog", onsubmit: (e) => { e.preventDefault();
      const name = values.name.trim(); if (!name) return; close();
      act("group:" + change.id, "api/changes/group", { change: change.id, group: name }); } },
    h("h2", {}, `New group for ${change.id}`),
    h("input", { class: "field", required: true, maxlength: 60, placeholder: "Group name (e.g. Phase 2)",
      oninput: (e) => { values.name = e.target.value; } }),
    h("div", { class: "actions" }, h("button", { class: "btn", type: "button", onclick: () => { close(); render(); } }, "Cancel"),
      h("button", { class: "btn primary", type: "submit" }, "Save"))));
}
const sendToDo = (task, remove) => act("todo:" + task.id, "api/tasks/todo", { task: task.id, remove: Boolean(remove) },
  () => toast(remove ? `${shortId(task.id)} moved back to Planning` : `${shortId(task.id)} added to To do`));
const focusTerminal = (body, key) => act(key, "api/terminal", body, (d) => toast(d.message || "Terminal brought to the front"));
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
      ? `${n} task${n === 1 ? "" : "s"} in this period — under ~8 tasks it is hard to tell a pattern from one bad task.`
      : `${n} tasks in this period.`;
  };
  const choices = [lastAt ? ["last", "Since last analysis"] : null, ["7d", "Last 7 days"], ["30d", "Last 30 days"],
    ["date", "Since a date"], ["all", "All sessions"]].filter(Boolean);
  const pick = h("select", { class: "field", id: "analyze-period", onchange: (e) => { values.period = e.target.value; sync(); } },
    choices.map(([v, label]) => h("option", { value: v, selected: values.period === v ? true : null }, label)));
  sync();
  openDialog((close) => h("form", { class: "dlg", method: "dialog", onsubmit: (e) => { e.preventDefault();
      const s = scopeOf(); if (!s.all && !s.since) return; close();
      act("improve:start", "api/improve/start", { ...s, agent: values.agent },
        (d) => toast(d.message ? d.message.charAt(0).toUpperCase() + d.message.slice(1) : "Analysis started")); } },
    h("h2", {}, "Analyze usage"),
    h("label", { for: "analyze-period" }, "Period"), pick, dateInput, hint,
    providerForm(values, false),
    h("div", { class: "faint", style: "font-size:12px" },
      "Opens /factory-improve in the main checkout; findings and questions appear in its terminal."),
    h("div", { class: "actions" }, cancelButton(close),
      h("button", { class: "btn primary", type: "submit" }, "Start analysis"))));
}
function analyzeStatusDialog(analysis) {
  const a = analysis.agent;
  openDialog((close) => h("div", { class: "dlg" },
    h("h2", {}, "Usage analysis"),
    h("div", { class: "st blue" }, avatar(a.provider), agentName(a.provider), " · Analyzing… ", a.last_activity ? when(a.last_activity) : null),
    a.detail ? h("div", { class: "dim", style: "font-size:13px" }, a.detail) : null,
    h("div", { class: "actions" }, cancelButton(close),
      button("Stop", { cls: "danger", key: "stop:" + a.run, onclick: () => { close();
        act("stop:" + a.run, "api/runs/stop", { run: a.run }, () => toast("Analysis stopped")); } }),
      button("Open terminal", { cls: "primary", icon: ICON.terminal(), key: "term:" + a.run, onclick: () => { close();
        focusTerminal({ run: a.run }, "term:" + a.run); } }))));
}

