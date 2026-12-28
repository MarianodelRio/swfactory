// --- The design's summary and the requests built from it. Requests are only this page's text until "Request
// changes" sends them, numbered and in plain words, to the designer; nothing changes the design but the designer.
const reqState = (id) => ui.requests[id] || (ui.requests[id] = { items: [], draft: null });
function clearRequests(change) { const st = reqState(change.id); st.items = []; st.draft = null; }
function requestLine(item) {
  return item.kind === "drop" ? tr("Drop {ref}", { ref: item.ref }) : item.kind === "change" ? `${item.ref}: ${item.text}`
    : item.kind === "add_task" ? tr("Add a task: {text}", { text: item.text }) : tr("Add a criterion: {text}", { text: item.text });
}
// The text "Request changes" sends: the requests as a numbered list, then the free text of the box.
function composeRequest(change, free) {
  const items = reqState(change.id).items.filter((i) => i.kind === "drop" || String(i.text || "").trim());
  if (!items.length) return free;
  const head = tr("Please change the design in these ways:") + "\n" + items.map((i, n) => `${n + 1}. ${requestLine({ ...i, text: String(i.text || "").trim() })}`).join("\n");
  return String(free).trim() ? head + "\n\n" + free : head;
}
// Whether "Request changes" is offered here, and so the request buttons.
const changesState = (id) => ui.changes[id] || (ui.changes[id] = {});
function canRequest(change) {
  const agent = change.agent;
  if (EMBEDDED || !canAct() || !agent || !agent.role || !["lead", "designer"].includes(agent.role)) return false;
  if (change.phase !== "awaiting_approval" || change.revising || (agent.active && !agent.can_reply)) return false;
  const st = changesState(change.id);
  if (st.sending || (st.sent && st.sent.at === agent.event_at)) return false;
  return agent.state !== "waiting" && (["asking", "idle"].includes(agent.state) || !agent.active);
}
function reqRefresh() { render(); if (ui.drawer) renderDrawer(); }
function reqDraft(change, kind, ref) {
  const st = reqState(change.id);
  const old = st.items.find((i) => i.kind === kind && i.ref === ref);
  st.draft = { kind, ref, text: old ? old.text : "" };
  reqRefresh();
  const box = document.querySelector && document.querySelector('[data-key="reqdraft"]');
  if (box && box.focus) box.focus();
}
function reqCommit(change) {
  const st = reqState(change.id), d = st.draft;
  if (!d) return;
  const text = String(d.text || "").trim();
  const typing = document.activeElement;
  if (typing && typing.tagName === "INPUT" && typing.blur) typing.blur();
  st.draft = null;
  if (text) {
    const old = st.items.find((i) => i.kind === d.kind && i.ref === d.ref && d.kind === "change");
    if (old) old.text = text; else st.items.push({ kind: d.kind, ref: d.ref, text });
  }
  reqRefresh();
}
function reqDrop(change, ref) {
  const st = reqState(change.id);
  if (st.items.some((i) => i.kind === "drop" && i.ref === ref)) return;
  st.items = st.items.filter((i) => !(i.kind === "change" && i.ref === ref));
  st.items.push({ kind: "drop", ref });
  reqRefresh();
}
function reqRemove(change, item) { const st = reqState(change.id); st.items = st.items.filter((i) => i !== item); reqRefresh(); }
// The line where a request is typed.
function reqEditor(change, label) {
  const st = reqState(change.id);
  return h("div", { class: "sum-edit", onclick: (e) => e.stopPropagation() },
    h("input", { class: "field", type: "text", maxlength: 300, "data-key": "reqdraft", "aria-label": label, placeholder: label, value: st.draft.text,
      oninput: (e) => { st.draft.text = e.target.value; },
      onkeydown: (e) => { e.stopPropagation(); if (e.key === "Enter") { e.preventDefault(); reqCommit(change); }
        else if (e.key === "Escape") { st.draft = null; reqRefresh(); } } }),
    button(tr("Add"), { cls: "sm primary", key: "reqadd:" + change.id, onclick: () => reqCommit(change) }),
    button(tr("Cancel"), { cls: "sm ghost", key: "reqcancel:" + change.id, onclick: () => { st.draft = null; reqRefresh(); } }));
}
function requestsList(change) {
  const items = reqState(change.id).items;
  if (!items.length) return null;
  return h("div", { class: "req", "data-key": "requests:" + change.id },
    h("h3", {}, tr("Your requests ({count}) — sent with Request changes", { count: items.length })),
    h("ol", {}, items.map((item, n) => h("li", {},
      item.kind === "drop" ? h("span", {}, requestLine(item))
        : [h("span", { class: "mono" }, item.kind === "change" ? item.ref + ":" : item.kind === "add_task" ? tr("Add a task:") : tr("Add a criterion:")),
          h("input", { class: "field", type: "text", maxlength: 300, "aria-label": tr("Request {n}", { n: n + 1 }), value: item.text,
            oninput: (e) => { item.text = e.target.value; }, onkeydown: (e) => { e.stopPropagation(); } })],
      button(tr("Remove"), { cls: "sm ghost", key: `reqrm:${change.id}:${n}`, aria: tr("Remove request {n}", { n: n + 1 }), onclick: () => reqRemove(change, item) })))));
}
function reqLink(label, key, disabled, onclick) {
  return h("button", { class: "link", type: "button", "data-key": key, disabled: disabled || null, style: "font-size:12px",
    onclick: stop(onclick) }, label);
}
function designSummary(change, summary, offered) {
  const st = reqState(change.id);
  const dropped = new Set(st.items.filter((i) => i.kind === "drop").map((i) => i.ref));
  const editing = (kind, ref) => st.draft && st.draft.kind === kind && st.draft.ref === ref;
  const crit = change.critique || {};
  const chips = [];
  if (change.revising) chips.push(h("span", { class: "tag info" }, tr("Designer is revising")));
  else if (designerBusy(change)) chips.push(h("span", { class: "tag info" }, tr("Designing")));
  else if (change.phase === "awaiting_approval" && !reviewing(change)) chips.push(h("span", { class: "tag" }, tr("Awaiting your approval")));
  if (change.phase === "awaiting_approval") {
    if (crit.status === "running") chips.push(h("span", { class: "tag info" }, tr("Critical review running")));
    else if (crit.status === "reviewed" && (crit.blockers || []).length) chips.push(h("span", { class: "tag warn" }, trn("{count} blocker open", crit.blockers.length)));
    else if (crit.status === "reviewed") chips.push(h("span", { class: "tag" }, tr("✓ Critical review passed")));
  }
  const tasks = summary.tasks || [], criteria = summary.criteria || [];
  return h("div", { class: "sum", "data-key": "summary:" + change.id },
    chips.length ? h("div", { class: "sum-status" }, chips) : null,
    summary.goal ? h("div", {}, h("h3", {}, tr("Goal")), h("div", { class: "sum-goal" }, summary.goal)) : null,
    tasks.length || offered ? h("div", {}, h("h3", {}, tr("What will be done")),
      h("ul", { class: "sum-list" }, tasks.map((t) => h("li", { class: "sum-item" + (dropped.has(t.id) ? " dropped" : "") },
        h("div", { class: "sum-title" }, h("span", { class: "mono" }, t.id), " ", t.title),
        t.brief ? h("div", { class: "faint", style: "font-size:12px" }, t.brief) : null,
        h("div", { class: "sum-meta" }, t.complexity ? h("span", {}, trEnum(t.complexity)) : null,
          t.review === null || t.review === undefined ? null : h("span", {}, t.review ? tr("review: yes") : tr("review: no")),
          (t.depends_on || []).length ? h("span", {}, tr("depends on {deps}", { deps: t.depends_on.join(", ") })) : null,
          offered ? reqLink(tr("Drop"), "reqdrop:" + t.id, dropped.has(t.id), () => reqDrop(change, t.id)) : null,
          offered ? reqLink(tr("Change…"), "reqchg:" + t.id, false, () => reqDraft(change, "change", t.id)) : null),
        editing("change", t.id) ? reqEditor(change, tr("Change to {id}…", { id: t.id })) : null))),
        offered ? (editing("add_task", "") ? reqEditor(change, tr("A task to add…"))
          : reqLink(tr("Add a task…"), "reqaddtask:" + change.id, false, () => reqDraft(change, "add_task", ""))) : null) : null,
    criteria.length || offered ? h("div", {}, h("h3", {}, tr("How it will be checked")),
      h("ul", { class: "sum-list" }, criteria.map((c) => h("li", { class: "sum-item" },
        h("div", { class: "sum-title" }, h("span", { class: "mono" }, c.id), " ", c.text, " ",
          offered ? reqLink(tr("Change…"), "reqchg:" + c.id, false, () => reqDraft(change, "change", c.id)) : null),
        editing("change", c.id) ? reqEditor(change, tr("Change to {id}…", { id: c.id })) : null))),
        offered ? (editing("add_ac", "") ? reqEditor(change, tr("A criterion to add…"))
          : reqLink(tr("Add a criterion…"), "reqaddac:" + change.id, false, () => reqDraft(change, "add_ac", ""))) : null) : null);
}
// A <details> whose content is built only when it is open.
function lazy(key, title, build) {
  const box = h("details", { open: ui.open.has(key) ? true : null, ontoggle: () => {
    if (box.open) { ui.open.add(key); fill(); } else ui.open.delete(key); } }, h("summary", {}, title));
  const fill = () => { if (!box.dataset.built) { box.dataset.built = "1"; box.append(...[].concat(build())); } };
  if (ui.open.has(key)) fill();
  return box;
}
// The design's sections: the Goal (or summary) open, the others folded.
function foldedDesign(id, text) {
  const parts = String(text || "").split(/^(?=##\s)/m);
  const heads = parts.map((part) => (part.match(/^##\s+(.*)/) || [])[1]);
  const first = heads.findIndex((t) => t && /goal|summary/i.test(t));
  const shown = first >= 0 ? first : heads.findIndex(Boolean);
  return parts.map((part, i) => !heads[i] || i === shown ? h("div", {}, markdown(part))
    : lazy(`sec:${id}:${i}`, heads[i], () => markdown(part.replace(/^##.*\n/, ""))));
}
async function submitChangeRequest(change, free) {
  const agent = change.agent;
  const text = composeRequest(change, free);
  if (!text.trim()) return { ok: false, error: tr("Write what should change or add a request first.") };
  if (text.length > CHANGES_LIMIT) return { ok: false, error: tr("The text has {count} characters; the limit is {limit}", { count: text.length, limit: CHANGES_LIMIT }) };
  const st = changesState(change.id);
  if (st.sending) return { ok: false };
  st.sending = true;
  const expect = { event_at: agent.event_at };
  try {
    try {
      await postAction("api/changes/request-changes", { change: change.id, text, expect }, CHANGES_TIMEOUT_MS);
    } catch (error) {
      if (error.code === "session_unknown") {
        await postAction("api/changes/request-changes", { change: change.id, text, expect, fresh: true }, CHANGES_TIMEOUT_MS);
      } else {
        throw error;
      }
    }
    st.sent = { at: agent.event_at };
    clearRequests(change);
    poll(true);
    return { ok: true };
  } catch (error) {
    if (error.timedOut) {
      st.sent = { at: agent.event_at };
      clearRequests(change);
      poll(true);
      return { ok: true };
    }
    const msg = error.code === "reply_stale" || error.code === "agent_busy"
      ? tr("The designer moved on — try again when it has finished")
      : error.code === "needs_terminal"
        ? tr("The designer is waiting in its terminal: answer it there")
        : (error.message || String(error));
    return { ok: false, error: msg };
  } finally {
    st.sending = false;
    render();
    if (ui.drawer) renderDrawer();
  }
}
function requestChangesDialog(change) {
  const items = reqState(change.id).items.filter((i) => i.kind === "drop" || String(i.text || "").trim());
  const values = { text: "" };
  const errBox = h("div", { class: "err", role: "alert", hidden: true });
  openDialog((close) => {
    const sendBtn = h("button", { class: "btn primary", type: "submit" }, tr("Send"));
    return h("form", { class: "dlg", method: "dialog", onsubmit: async (e) => {
        e.preventDefault();
        if (sendBtn.disabled) return;
        errBox.hidden = true;
        sendBtn.disabled = true;
        const res = await submitChangeRequest(change, values.text);
        sendBtn.disabled = false;
        if (res.ok) close();
        else if (res.error) { errBox.textContent = res.error; errBox.hidden = false; }
      } },
      h("h2", {}, tr("Request changes on {id}", { id: change.id })),
      h("div", { class: "dim" }, change.title),
      items.length ? h("ol", {}, items.map((item) => h("li", {}, requestLine({ ...item, text: String(item.text || "").trim() })))) : null,
      errBox,
      h("textarea", { class: "field", rows: 3, maxlength: CHANGES_LIMIT, required: !items.length || null,
        placeholder: tr("What should change?"), "aria-label": tr("What should change?"),
        oninput: (e) => { values.text = e.target.value; } }),
      h("div", { class: "actions" }, cancelButton(close), sendBtn));
  });
}
function designActions(change) {
  if (change.revising) {
    return h("div", { class: "sec" }, h("div", { class: "busy-note", role: "status" },
      h("i", { class: "dot pulse", style: "background:var(--blue-dot)" }), tr("The designer is revising the design…")));
  }
  if (canRequest(change)) {
    return h("div", { class: "sec" },
      h("div", { class: "actions", style: "justify-content:flex-start" },
        button(tr("Request changes"), { key: "changes:" + change.id, onclick: () => requestChangesDialog(change) })));
  }
  if (!EMBEDDED && canAct() && change.phase === "awaiting_approval") {
    if (change.agent && change.agent.active) {
      return h("div", { class: "sec" },
        h("div", { class: "dim", style: "font-size:13px" }, tr("To change it, tell the designer in its terminal.")),
        h("div", { class: "actions", style: "justify-content:flex-start" },
          button(tr("Open terminal"), { cls: "sm desk", icon: ICON.terminal(), key: "term:" + change.id,
            onclick: () => focusTerminal({ run: change.agent.run }, "term:" + change.id) })));
    }
    return h("div", { class: "sec" },
      h("div", { class: "dim", style: "font-size:13px" }, tr("To change it, ask your agent:"), " ",
        h("code", { class: "mono" }, `/factory-design revise ${change.id}`)));
  }
  return null;
}
function changeDrawer(change) {
  if (!change) return null;
  const approval = canAct() && change.phase === "awaiting_approval" ? approveBox(change) : null;
  const phase = PHASES[change.phase] || PHASES.in_design;
  const loaded = ui.design[change.id];
  const embeddedDesign = EMBEDDED && (EMBEDDED.designs || {})[change.id];
  const show = phone ? (text) => foldedDesign(change.id, text) : markdown;
  const body = embeddedDesign ? show(embeddedDesign.markdown)
    : EMBEDDED ? h("div", { class: "dim" }, tr("The design is in the repository:"), " ", h("span", { class: "mono" }, change.path || ".factory/changes"))
    : !loaded ? h("div", { class: "faint" }, tr("Loading the design…"))
    : loaded.error ? h("div", { class: "err" }, String(loaded.error)) : show(loaded.markdown);
  const summary = (embeddedDesign || loaded || {}).summary || null;
  const fromTask = ui.drawer && ui.drawer.fromTask ? taskOf(ui.drawer.fromTask) : null;
  const ownTasks = (change.tasks || []).map(taskOf).filter(Boolean);
  const merged = ownTasks.filter((t) => t.state === "done").length;
  const metaBar = (change.group || ownTasks.length) ? h("div", { class: "d-meta" },
    change.group ? h("span", { class: "tag" }, change.group) : null,
    ownTasks.length ? h("span", { class: "faint num" }, tr("{merged}/{total} merged", { merged, total: ownTasks.length })) : null,
    ownTasks.map((t) => h("button", { class: "chip", type: "button", onclick: () => openTask(t.id) },
      h("i", { class: "dot", style: `background:${toneColor(phaseOf(t).tone)}` }),
      h("span", { class: "mono" }, shortId(t.id))))) : null;
  return h("div", { class: "d-in" },
    h("div", { class: "d-top" },
      fromTask ? button(tr("← Back"), { cls: "sm ghost", style: "margin-left:0", onclick: () => openTask(fromTask.id) }) : null,
      h("span", { class: "mono" }, change.id), change.group ? ["·", h("span", {}, change.group)] : null,
      button("", { cls: "ghost icon", aria: tr("Close"), icon: ICON.close(), onclick: closeDrawer })),
    h("div", {}, h("h2", { class: "d-title" }, change.title),
      h("div", { class: `st ${phase.tone}`, style: "margin-top:4px" }, ring(phase.ring), phase.label)),
    metaBar,
    change.phase === "rejected" && change.rejection ? h("div", { class: "callout" },
      h("div", {}, tr("Rejected"), change.rejection.at ? [" · ", when(change.rejection.at)] : null),
      change.rejection.reason ? h("div", { class: "dim" }, change.rejection.reason) : null) : null,
    approval && approval[0],
    summary ? designSummary(change, summary, canRequest(change)) : null,
    summary && canRequest(change) ? requestsList(change) : null,
    designActions(change),
    summary ? h("details", { class: "full", open: ui.open.has("full:" + change.id) ? true : null, ontoggle: (e) => {
      if (e.target.open) ui.open.add("full:" + change.id); else ui.open.delete("full:" + change.id); } },
      h("summary", {}, tr("Read the full design")), h("div", { class: "md" }, body))
      : h("div", { class: "md" }, body),
    approval && approval[1]);
}
// Markdown to DOM nodes (headings, paragraphs, lists, tables, blockquotes, hr, code, links, italic), never through innerHTML.
function splitTableRow(line) {
  return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
}
function isTableSep(line) {
  return /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$/.test(line) || /^\s*\|?\s*:?-{3,}:?\s*\|?\s*$/.test(line) && line.includes("|");
}
function markdown(text) {
  const out = [];
  const lines = String(text || "").replace(/<!--[\s\S]*?-->/g, "").split("\n");
  let list = null, listTag = "", para = [], code = null, quote = [], i = 0;
  const flushPara = () => { if (para.length) { out.push(h("p", {}, inline(para.join(" ")))); para = []; } };
  const flushList = () => { if (list) { out.push(list); list = null; listTag = ""; } };
  const flushQuote = () => { if (quote.length) { out.push(h("blockquote", {}, inline(quote.join(" ")))); quote = []; } };
  const flush = () => { flushPara(); flushList(); flushQuote(); };
  for (; i < lines.length; i++) {
    const line = lines[i];
    if (code) { if (/^```/.test(line)) { out.push(h("pre", {}, h("code", {}, code.join("\n")))); code = null; } else code.push(line); continue; }
    if (/^```/.test(line)) { flush(); code = []; continue; }
    if (/^\s*(?:---+|===+|\*\*\*+|___+)\s*$/.test(line) && !/^\s*===+/.test(line)) { flush(); out.push(h("hr", {})); continue; }
    const head = line.match(/^(#{1,4})\s+(.*)$/);
    if (head) { flush(); out.push(h("h" + Math.min(head[1].length, 3), {}, inline(head[2]))); continue; }
    if (line.includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1])) {
      flush();
      const heads = splitTableRow(line);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes("|")) { rows.push(splitTableRow(lines[i])); i++; }
      i--;
      out.push(h("table", {},
        h("thead", {}, h("tr", {}, heads.map((c) => h("th", {}, inline(c))))),
        h("tbody", {}, rows.map((r) => h("tr", {}, heads.map((_, ci) => h("td", {}, inline(r[ci] || ""))))))));
      continue;
    }
    const qm = line.match(/^\s*>\s?(.*)$/);
    if (qm) { flushPara(); flushList(); quote.push(qm[1].trim()); continue; }
    flushQuote();
    const ul = line.match(/^\s*[-*]\s+(.*)$/);
    const ol = line.match(/^\s*(\d+)\.\s+(.*)$/);
    if (ul || ol) {
      flushPara();
      const tag = ol ? "ol" : "ul";
      if (!list || listTag !== tag) { flushList(); list = h(tag, ol && ol[1] !== "1" ? { start: ol[1] } : {}); listTag = tag; }
      list.append(h("li", {}, inline(ul ? ul[1] : ol[2])));
      continue;
    }
    if (!line.trim()) { flush(); continue; }
    if (list && /^\s+/.test(line)) { list.lastChild.append(" ", ...inline(line.trim())); continue; }
    flushList();
    para.push(line.trim());
  }
  if (code) out.push(h("pre", {}, h("code", {}, code.join("\n"))));
  flush();
  return out;
}
function inline(text) {
  const parts = [];
  const re = /(`[^`]+`|\[([^\]]+)\]\(([^)\s]+)\)|\*\*[^*]+\*\*|\*(?=[\p{L}\p{N}"'(])[^*\n]*[^*\s]\*(?![\p{L}\p{N}*]))/gu;
  let last = 0, m;
  while ((m = re.exec(text))) {
    if (m.index > last) parts.push(text.slice(last, m.index));
    if (m[0][0] === "`") parts.push(h("code", {}, m[0].slice(1, -1)));
    else if (m[0][0] === "[") {
      const url = safeUrl(m[3]);
      parts.push(url ? h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, m[2]) : m[2]);
    } else if (m[0].startsWith("**")) parts.push(h("strong", {}, m[0].slice(2, -2)));
    else parts.push(h("em", {}, m[0].slice(1, -1)));
    last = m.index + m[0].length;
  }
  if (last < text.length) parts.push(text.slice(last));
  return parts;
}

