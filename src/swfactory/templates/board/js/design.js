// Its critical review has not answered: it cannot be approved yet.
function reviewing(change) { return Boolean(change.critique && change.critique.status === "running"); }
function designerBusy(change) {
  const a = change.agent;
  return Boolean(a && a.active && (a.state === "starting" || a.state === "working" || a.subagent_running));
}
// --- The design's summary: what will be done and how it will be checked. Only the designer changes it, in its terminal.
function designSummary(change, summary) {
  const crit = change.critique || {};
  const chips = [];
  if (designerBusy(change)) chips.push(h("span", { class: "tag info" }, tr("Designing")));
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
    tasks.length ? h("div", {}, h("h3", {}, tr("What will be done")),
      h("ul", { class: "sum-list" }, tasks.map((t) => h("li", { class: "sum-item" },
        h("div", { class: "sum-title" }, h("span", { class: "mono" }, t.id), " ", t.title),
        t.brief ? h("div", { class: "faint", style: "font-size:12px" }, t.brief) : null,
        h("div", { class: "sum-meta" }, t.complexity ? h("span", {}, trEnum(t.complexity)) : null,
          t.review === null || t.review === undefined ? null : h("span", {}, t.review ? tr("review: yes") : tr("review: no")),
          (t.depends_on || []).length ? h("span", {}, tr("depends on {deps}", { deps: t.depends_on.join(", ") })) : null))))) : null,
    criteria.length ? h("div", {}, h("h3", {}, tr("How it will be checked")),
      h("ul", { class: "sum-list" }, criteria.map((c) => h("li", { class: "sum-item" },
        h("div", { class: "sum-title" }, h("span", { class: "mono" }, c.id), " ", c.text))))) : null);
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
function designActions(change) {
  if (EMBEDDED || !canAct() || change.phase !== "awaiting_approval") return null;
  return h("div", { class: "sec" }, h("div", { class: "dim", style: "font-size:13px" },
    change.agent && change.agent.active ? tr("To change or reject it, tell the designer in its terminal.")
      : [tr("To change it, ask your agent:"), " ", h("code", { class: "mono" }, `/factory-design revise ${change.id}`)]));
}
function changeDrawer(change) {
  if (!change) return null;
  const approval = canAct() && change.phase === "awaiting_approval" ? approveBox(change) : null;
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
  const designerRunId = findTeamRun("change", change.id, "designer", null)
    || (change.idea ? findTeamRun("idea", change.idea, "designer", null) : null)
    || (change.agent && change.agent.run_id)
    || null;
  const metaBar = (change.group || ownTasks.length || designerRunId) ? h("div", { class: "d-meta" },
    change.group ? h("span", { class: "tag" }, change.group) : null,
    ownTasks.length ? h("span", { class: "faint num" }, tr("{merged}/{total} merged", { merged, total: ownTasks.length })) : null,
    ownTasks.map((t) => h("button", { class: "chip", type: "button", onclick: () => openTask(t.id) },
      h("i", { class: "dot", style: `background:${toneColor(cardTone(t.card))}` }),
      h("span", { class: "mono" }, shortId(t.id)))),
    designerRunId ? button(tr("Open in Team"), { cls: "sm ghost", key: "team-change:" + change.id, onclick: () => openInTeam(designerRunId) }) : null) : null;
  return h("div", { class: "d-in" },
    h("div", { class: "d-top" },
      fromTask ? button(tr("← Back"), { cls: "sm ghost", style: "margin-left:0", onclick: () => openTask(fromTask.id) }) : null,
      h("span", { class: "mono" }, change.id), change.group ? ["·", h("span", {}, change.group)] : null,
      button("", { cls: "ghost icon", aria: tr("Close"), icon: ICON.close(), onclick: closeDrawer })),
    h("div", {}, h("h2", { class: "d-title" }, change.title),
      h("div", { style: "margin-top:4px" }, stateBadge(change))),
    metaBar,
    change.phase === "rejected" && change.rejection ? h("div", { class: "callout" },
      h("div", {}, tr("Rejected"), change.rejection.at ? [" · ", when(change.rejection.at)] : null),
      change.rejection.reason ? h("div", { class: "dim" }, change.rejection.reason) : null) : null,
    approval && approval[0],
    summary ? designSummary(change, summary) : null,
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
// HTML comments are hidden; repeat until none is left, since removing one can join the halves of another.
function stripComments(text) {
  let before;
  do { before = text; text = text.replace(/<!--[\s\S]*?-->/g, ""); } while (text !== before);
  return text;
}
function markdown(text) {
  const out = [];
  const lines = stripComments(String(text || "")).split("\n");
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

