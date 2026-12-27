// --- Render, routing and polling --------------------------------------------------------------------
function switchView(view) { ui.view = view; setHash(); render(); window.scrollTo(0, 0); }
function setHash() {
  const hash = ui.drawer ? ui.drawer.id : ui.view;
  if (location.hash.slice(1) !== hash) history.replaceState(null, "", "#" + hash);
}
// What the page shows of a value: without the moments and counters that change on every read and are
// never printed (relative times are live labels, so they need no re-render).
const VOLATILE = new Set([
  "generated_at", "minutes_since_checkpoint", "last_activity", "active", "checked_at", "as_of", "last_tick_at",
]);
const semantic = (value) => JSON.stringify(value, (key, v) => VOLATILE.has(key) ? undefined : v);
// Run `replace` and give the focus (and cursor) back to the element with the same keys under `root`.
function keepingFocus(root, replace) {
  const keysOf = (node) => {
    const keys = [];
    for (; node && node !== root; node = node.parentElement) {
      const key = node.dataset.key || node.id;
      if (key) keys.push(key);
    }
    return keys.join(">");
  };
  const active = document.activeElement;
  const wanted = active && root.contains(active) ? keysOf(active) : "";
  const cursor = wanted && active.selectionStart;
  replace();
  if (!wanted) return;
  const found = [...root.querySelectorAll("[data-key], [id]")].find((node) => keysOf(node) === wanted);
  if (!found) return;
  found.focus({ preventScroll: true });
  try { found.setSelectionRange(cursor, cursor); } catch (e) { /* not a text field */ }
}
let frame = 0, renderedView = "", renderedDevOrder = "";
const CARD_KEYS = '[data-key^="card:"], [data-key^="feat:"], [data-key^="trow:"], [data-key^="rejected:"]';
const prefersReducedMotion = () => Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
function devOrderKey() {
  if (!data) return "";
  const list = (data.tasks || []).filter((t) => t.column !== "planning"
    && (!ui.group || ((changeOf(t.change) || {}).group || "") === ui.group)
    && matches(t.id, t.title, (changeOf(t.change) || {}).title));
  return ["todo", "in_progress", "in_review", "done"].map((c) => {
    let items = list.filter((t) => t.column === c);
    if (c === "in_review") {
      items = [...items.filter((t) => t.state === "to_merge"), ...items.filter((t) => t.state !== "to_merge")];
    } else if (c === "done" && !ui.showOldDone) {
      items = items.filter((t) => withinDays(t.merged_at, DONE_DAYS));
    }
    return c + ":" + items.map((t) => t.id).join(",");
  }).join("|");
}
function clearStaleDrop() {
  if (!ui.dropped) return;
  const taskId = ui.dropped.key.slice(5);
  const dlg = $("dialog");
  if (!ui.pending["start:" + taskId] && !(dlg && dlg.open)) ui.dropped = null;
}
function flipCards(root, enabled, replace) {
  if (!enabled || prefersReducedMotion()) { replace(); clearStaleDrop(); return; }
  const before = new Map();
  for (const node of root.querySelectorAll(CARD_KEYS)) {
    const key = node.dataset.key;
    if (!key) continue;
    const r = node.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) continue;
    before.set(key, { left: r.left, top: r.top });
  }
  replace();
  for (const node of root.querySelectorAll(CARD_KEYS)) {
    const key = node.dataset.key;
    const prev = key && before.get(key);
    if (!prev) continue;
    const next = node.getBoundingClientRect();
    if (next.width === 0 && next.height === 0) continue;
    let dx = prev.left - next.left, dy = prev.top - next.top;
    if (Math.abs(dx) <= 1 && Math.abs(dy) <= 1) continue;
    if (ui.dropped && ui.dropped.key === key) {
      dx = ui.dropped.left - next.left; dy = ui.dropped.top - next.top;
      ui.dropped = null;
      if (Math.abs(dx) <= 1 && Math.abs(dy) <= 1) continue;
    }
    if (typeof node.animate === "function") {
      node.animate([{ transform: `translate(${dx}px, ${dy}px)` }, { transform: "none" }], { duration: 300, easing: "ease-out" });
    }
  }
  clearStaleDrop();
}
function render() {  // however many times it is asked for, once per frame
  if (!frame) frame = requestAnimationFrame(renderNow);
}
function updateTitle() {
  if (!data) return;
  const n = alertItems(data).filter((a) => a.attention).length;
  document.title = n ? `(${n}) swfactory` : "swfactory";
}
function renderNow() {
  frame = 0;
  if (!data) return;
  $("repo").textContent = data.repo;
  if ($("pilot")) {
    $("pilot").hidden = !(data && data.pilot);
    if ($("pilot").hidden && pilotOpen) setPilotOpen(false);
  }
  $("usage").hidden = !visibleUsage().length;
  if ($("usage").hidden && usageOpen) setUsageOpen(false);
  $("base").hidden = !data.base; $("base").textContent = data.base || "";
  for (const view of ["planning", "development"]) {
    $("tab-" + view).setAttribute("aria-selected", String(ui.view === view));
    const n = (data.counts || {})[view] || 0;
    $("count-" + view).hidden = !n; $("count-" + view).textContent = n;
    $("count-" + view).className = "count attn";
  }
  updateTitle();
  renderAnalyze();
  const sameView = ui.view === renderedView;
  const nextDevOrder = ui.view === "development" ? devOrderKey() : "";
  const shouldFlip = sameView && (ui.view !== "development" || nextDevOrder !== renderedDevOrder);
  renderedView = ui.view;
  renderedDevOrder = nextDevOrder;
  flipCards($("main"), shouldFlip, () =>
    keepingFocus($("main"), () => $("main").replaceChildren(ui.view === "planning" ? planningView() : developmentView())));
  if (ui.drawer) renderDrawer();
  tick();
}
function renderAnalyze() {
  const btn = $("analyze");
  if (!btn) return;
  if (!canAct()) { btn.hidden = true; return; }
  btn.hidden = false;
  const a = data && data.analysis;
  const active = Boolean(a && a.agent && a.agent.active);
  const attn = a && a.attention;
  if (active && attn) {
    btn.className = "btn sm desk analyze-attn";
    btn.title = msgText(attn) || tr("Analysis needs you");
    btn.replaceChildren(h("i", { class: "dot amber" }), " ", tr("Analysis needs you"));
    btn.onclick = () => focusTerminal({ run: a.agent.run }, "term:" + a.agent.run);
  } else if (active) {
    btn.className = "btn sm ghost desk";
    btn.title = tr("Usage analysis is running");
    btn.replaceChildren(h("i", { class: "dot blue" }), " ", tr("Analyzing…"));
    btn.onclick = () => analyzeStatusDialog(a);
  } else {
    btn.className = "btn sm ghost desk";
    btn.title = a && a.last_at ? tr("Analyze past sessions (last: {at})", { at: a.last_at }) : tr("Analyze past sessions (/factory-improve)");
    btn.replaceChildren(tr("Analyze"));
    btn.onclick = () => analyzeDialog();
  }
}
let pilotKey = "", pilotOpen = false;
function setPilotOpen(open) {
  pilotOpen = open;
  if (open && usageOpen) setUsageOpen(false);
  $("pilot-btn").setAttribute("aria-expanded", String(open));
  $("pilot-panel").hidden = !open;
  if (open) { pilotKey = ""; renderPilot(); }
}
function renderPilot() {
  if (!data || !data.pilot || !$("pilot-btn")) return;
  pilotButton($("pilot-btn"));
  if (!pilotOpen) return;
  const eng = data.pilot.engine || {};
  const busy = [ui.pending["pilot:mode"], ui.pending["pilot:pause"], ui.pending["pilot:max"], ui.pending["pilot:quota"]].join(",");
  const key = JSON.stringify([data.pilot, busy, Boolean(ui.armed["pilot:autopilot"]), eng.last_tick_at ? ago(eng.last_tick_at) : ""]);
  const typing = document.activeElement && document.activeElement.tagName === "INPUT"
    && $("pilot-panel").contains(document.activeElement);  // never rebuild a field the person is typing in
  if (key !== pilotKey && !typing) {
    pilotKey = key;
    $("pilot-panel").replaceChildren(...pilotPanel());
  }
}
let usageKey = "", usageOpen = false;
function setUsageOpen(open) {
  usageOpen = open;
  if (open && pilotOpen) setPilotOpen(false);
  $("usage-btn").setAttribute("aria-expanded", String(open));
  $("usage-panel").hidden = !open;
  if (open) { usageKey = ""; renderUsage(); }
}
function renderUsage() {
  if (!data) return;
  const key = usageStateKey();
  if (key !== usageKey) {
    usageKey = key;
    usageButton($("usage-btn"));
    if (usageOpen) $("usage-panel").replaceChildren(...usagePanel());
  }
}
let lastAtTick = 0;
function tick() {
  if (data) {
    const now = Date.now();
    if (now - lastAtTick >= 10000) {
      lastAtTick = now;
      for (const node of document.querySelectorAll("[data-at]")) {
        const text = ago(node.dataset.at);
        if (node.textContent !== text) node.textContent = text;
      }
    }
    renderUsage();  // a window that resets empties without new data
    renderPilot();
  }
  const live = $("live");
  if (EMBEDDED) {
    if (!data) return;
    live.className = "live snapshot"; live.title = "";
    $("updated").textContent = tr("Snapshot · {at}", { at: fmtDateTime(data.generated_at) });
    return;
  }
  if (!data && !failing) return;
  live.className = "live" + (failing ? " stale" : "");
  $("updated").textContent = failing ? tr("Board unreachable") : tr("Live");
  live.title = failing ? tr("Board unreachable") : tr("Updated {ago}", { ago: ago(new Date(fetchedAt).toISOString()) });
}
// The button names the theme it switches to. Until the person chooses, the page follows the system.
let theme = document.documentElement.dataset.theme;
function setTheme(wanted) {
  theme = wanted;
  document.documentElement.dataset.theme = theme;
  const other = theme === "dark" ? tr("Light") : tr("Dark");
  $("theme").title = theme === "dark" ? tr("Switch to light") : tr("Switch to dark");
  $("theme").replaceChildren(theme === "dark" ? ICON.sun() : ICON.moon(), h("span", {}, other));
}
function toggleTheme() {
  setTheme(theme === "dark" ? "light" : "dark");
  try { localStorage.setItem(THEME_KEY, theme); } catch (e) { /* storage unavailable: until the page closes */ }
}
SYSTEM_DARK.addEventListener("change", () => { if (!savedTheme()) setTheme(SYSTEM_DARK.matches ? "dark" : "light"); });
const NOTIFY_KEY = "swfactory.notify";
let notifyOn = false;
try { notifyOn = localStorage.getItem(NOTIFY_KEY) === "1"; } catch (e) { notifyOn = false; }
const notifySupported = () => !EMBEDDED && typeof Notification !== "undefined";
const notifyActive = () => notifySupported() && notifyOn && Notification.permission === "granted";
function saveNotify(on) {
  notifyOn = on;
  try { localStorage.setItem(NOTIFY_KEY, on ? "1" : "0"); } catch (e) { /* storage unavailable */ }
  renderNotify();
}
function renderNotify() {
  const btn = $("notify");
  if (!btn) return;
  if (!notifySupported()) { btn.hidden = true; return; }
  btn.hidden = false;
  if (Notification.permission === "denied") {
    btn.disabled = true;
    btn.removeAttribute("aria-pressed");
    btn.title = tr("Notifications are blocked in browser settings");
    btn.replaceChildren(ICON.bell(), h("span", {}, tr("Alerts blocked")));
    return;
  }
  const active = notifyActive();
  btn.disabled = false;
  btn.setAttribute("aria-pressed", String(active));
  btn.title = active ? tr("Turn off notifications for tasks that need you") : tr("Notify when a task starts to need you");
  btn.replaceChildren(ICON.bell(), h("span", {}, active ? tr("Alerts on") : tr("Alerts")));
}
function toggleNotify() {
  if (!notifySupported() || Notification.permission === "denied") return;
  if (notifyActive()) { saveNotify(false); return; }
  if (Notification.permission === "granted") { saveNotify(true); return; }
  Notification.requestPermission().then((perm) => saveNotify(perm === "granted"));
}
// Everything that can need the person: tasks, designs (a design to approve, a designer that asks) and ideas being designed.
function alertItems(d) {
  return [...(d.tasks || []).map((t) => ({ key: "task:" + t.id, id: t.id, title: t.title, attention: t.attention, planning: t.column === "planning",
      words: () => t.why ? msgText(t.why) : msgText(t.attention), open: () => openTask(t.id) })),
    ...(d.changes || []).map((c) => ({ key: "change:" + c.id, id: c.id, title: c.title, attention: c.attention, planning: true,
      words: () => c.why ? msgText(c.why) : msgText(c.attention), open: () => openChange(c.id) })),
    ...(d.ideas || []).map((i) => ({ key: "idea:" + i.id, id: i.id, title: i.text, attention: i.attention, planning: true,
      words: () => i.why ? msgText(i.why) : msgText(i.attention), open: () => {} })),
    ...(d.analysis && d.analysis.attention ? [{ key: "analysis:repo", id: "Analyze", title: tr("Usage analysis"),
      attention: d.analysis.attention, planning: true, words: () => msgText(d.analysis.attention), open: () => {} }] : [])];
}
function notifyNeeded(prevAlerts) {
  if (!notifyActive()) return;
  for (const item of alertItems(data)) {
    const kind = item.attention && item.attention.kind;
    if (!kind || kind === "ci_pending") continue;  // nothing to do yet
    if (kind === prevAlerts.get(item.key)) continue;
    let note;
    try { note = new Notification(`${shortId(item.id)}: ${item.title}`, { body: item.words(), tag: `${item.key}:${kind}` }); }
    catch (e) { return; }  // some mobile browsers only notify from a service worker
    note.onclick = () => {
      window.focus();
      ui.view = item.planning ? "planning" : "development";
      item.open();
      render();
      note.close();
    };
  }
}
function use(next) {
  const hadData = Boolean(data);
  const before = changesById;
  const prevAlerts = new Map(hadData ? alertItems(data).map((a) => [a.key, a.attention && a.attention.kind]) : []);
  data = next;
  loadUiState(data.repo);
  tasksById = new Map(data.tasks.map((t) => [t.id, t]));
  changesById = new Map((data.changes || []).map((c) => [c.id, c]));
  updateTitle();
  if (hadData) notifyNeeded(prevAlerts);
  const openId = ui.drawer ? ui.drawer.id : null;
  for (const id of Object.keys(ui.design)) {
    if (!changesById.has(id) && id !== openId) { delete ui.design[id]; continue; }
    if (semantic(before.get(id)) === semantic(changesById.get(id))) continue;
    // The open design stays on screen until its new text arrives.
    if (ui.drawer && ui.drawer.id === id) fetchDesign(id); else delete ui.design[id];
  }
  for (const id of Object.keys(ui.tokens)) {
    if (!tasksById.has(id) && id !== openId) delete ui.tokens[id];
  }
  for (const id of Object.keys(ui.timelines)) {
    if (!tasksById.has(id) && id !== openId) delete ui.timelines[id];
  }
  const liveRuns = new Set();
  for (const t of data.tasks || []) for (const r of t.runs || []) if (r.run) liveRuns.add(r.run);
  for (const c of data.changes || []) if (c.agent && c.agent.run) liveRuns.add(c.agent.run);
  for (const id of Object.keys(ui.commands)) {
    if (!liveRuns.has(id)) delete ui.commands[id];
  }
  trimMap(ui.design, UI_CACHE_LIMIT, openId);
  trimMap(ui.tokens, UI_CACHE_LIMIT, openId);
  trimMap(ui.timelines, UI_CACHE_LIMIT, openId);
  trimMap(ui.commands, UI_CACHE_LIMIT, null);
}
function banner(parsed) {
  const problems = [parsed.planning_error ? tr("Ideas, groups and To do are unreadable: {error}", { error: parsed.planning_error }) : "",
    parsed.refresh_error ? tr("The board could not be refreshed and shows what it read before ({error}).", { error: parsed.refresh_error }) : ""].filter(Boolean);
  $("banner").hidden = !problems.length;
  $("banner").textContent = problems.join(" ");
}
async function fetchBoard() {
  if ((document.hidden && !notifyActive()) || EMBEDDED) return;
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), POLL_TIMEOUT_MS);
  try {
    const reply = await fetch("api/board", { cache: "no-store", signal: abort.signal,
      headers: etag ? { "If-None-Match": etag } : {} });
    if (reply.status === 304) {  // nothing changed: nothing to parse or render
      if (failing) banner(data);
      failing = false; fetchedAt = Date.now(); tick(); return;
    }
    const parsed = JSON.parse(await reply.text());
    if (!reply.ok) throw new Error(parsed.error || reply.statusText);
    failing = false; fetchedAt = Date.now(); etag = reply.headers.get("ETag") || "";
    banner(parsed);
    const key = semantic(parsed);
    use(parsed);
    if (key !== lastKey) { lastKey = key; render(); } else tick();
  } catch (error) {
    failing = true; etag = ""; tick();
    $("banner").hidden = false;
    $("banner").textContent = tr("Could not refresh the board: {error}. Is it still running? (swfactory board status)", { error: error.message });
  } finally {
    clearTimeout(timer);
  }
}
const working = () => Boolean(data) && ((data.pilot && data.pilot.mode !== "copilot" && !data.pilot.paused)
  || (data.ideas || []).some((i) => i.state === "designing")
  || Boolean(data.analysis && data.analysis.agent && data.analysis.agent.active)
  || data.tasks.some((t) =>
  waitsForMerge(t)  // a merge on GitHub shows within seconds
  || (t.liveness === "alive" && (t.state === "in_progress" || t.state === "in_review"))
  || Object.values(t.review_status || {}).some((s) => s === "running" || s === "pending")));
// One chain of polls: the next one is set when the last ends, and none while the page is hidden.
let polling = null, pollTimer = 0;
function poll(soon) {
  clearTimeout(pollTimer);
  const run = (polling || Promise.resolve()).then(fetchBoard);
  polling = run;
  return run.finally(() => {
    if (polling !== run) return;
    polling = null;
    if (!EMBEDDED && (!document.hidden || notifyActive())) {
      pollTimer = setTimeout(poll, document.hidden ? QUIET_MS : soon === true ? SOON_MS : working() ? BUSY_MS : QUIET_MS);
    }
  });
}
function route() {
  let wanted = "";
  try { wanted = decodeURIComponent(location.hash.slice(1)); } catch (e) { wanted = ""; }
  if (wanted === "planning" || wanted === "development") { ui.view = wanted; return; }
  if (!wanted || !data) return;
  if (taskOf(wanted)) { const t = taskOf(wanted); ui.view = t.column === "planning" ? "planning" : "development"; openTask(wanted); }
  else if (changeOf(wanted)) { ui.view = "planning"; openChange(wanted); }
}

for (const tab of document.querySelectorAll(".tab")) tab.addEventListener("click", () => switchView(tab.dataset.view));
$("scrim").addEventListener("click", closeDrawer);
let searching = 0;
function syncSearchIcons() {
  const has = Boolean($("search").value);
  if ($("search-kbd")) $("search-kbd").hidden = has;
  if ($("search-clear")) $("search-clear").hidden = !has;
}
$("search").addEventListener("input", (e) => { ui.query = e.target.value; syncSearchIcons(); clearTimeout(searching); searching = setTimeout(render, 100); });
if ($("search-clear")) $("search-clear").addEventListener("click", (e) => {
  e.preventDefault(); ui.query = ""; $("search").value = ""; syncSearchIcons(); $("search").focus(); render();
});
if ($("pilot-btn")) $("pilot-btn").addEventListener("click", (e) => { e.stopPropagation(); setPilotOpen(!pilotOpen); });
$("usage-btn").addEventListener("click", (e) => { e.stopPropagation(); setUsageOpen(!usageOpen); });
document.addEventListener("click", (e) => {
  if (usageOpen && !$("usage").contains(e.target)) setUsageOpen(false);
  if (pilotOpen && $("pilot") && !$("pilot").contains(e.target)) setPilotOpen(false);
});
document.addEventListener("keydown", (event) => {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k" && !phone) {
    event.preventDefault(); $("search").focus(); return;
  }
  const typing = ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement && document.activeElement.tagName);
  if (event.key === "Escape") {
    if ($("dialog").open) return;
    if (pilotOpen) { setPilotOpen(false); $("pilot-btn").focus(); return; }
    if (usageOpen) { setUsageOpen(false); $("usage-btn").focus(); return; }
    if (typing) document.activeElement.blur(); else closeDrawer();
    return;
  }
  if (phone || typing || event.metaKey || event.ctrlKey || event.altKey) return;
  if (event.key === "/") { event.preventDefault(); $("search").focus(); }
  else if (event.key === "1") switchView("planning");
  else if (event.key === "2") switchView("development");
});
window.addEventListener("hashchange", () => {  // the hash was edited by hand; setHash() uses replaceState, which never fires this
  if (!data) return;
  ui.drawer = null; drawerKey = ""; document.body.classList.remove("drawer-open");
  route(); render();
});
// Crossing 600 px (rotating, resizing) switches the layout and rebuilds the open sheet.
function setPhone() { phone = phoneQuery.matches; document.body.classList.toggle("phone", phone); drawerKey = ""; if (data) render(); }
phoneQuery.addEventListener("change", setPhone);
document.body.classList.toggle("phone", phone);
function applyStaticI18n() {
  if (LANG === "en") return;
  for (const el of document.querySelectorAll("[data-i18n]")) el.textContent = tr(el.dataset.i18n);
  for (const el of document.querySelectorAll("[data-i18n-placeholder]")) el.placeholder = tr(el.dataset.i18nPlaceholder);
  for (const el of document.querySelectorAll("[data-i18n-aria-label]")) el.setAttribute("aria-label", tr(el.dataset.i18nAriaLabel));
}
applyStaticI18n();
setTheme(theme);
$("theme").addEventListener("click", toggleTheme);
$("notify").addEventListener("click", toggleNotify);
renderNotify();
if (EMBEDDED) { use(EMBEDDED); route(); render(); setInterval(tick, 1000); }
else {
  poll(true).then(() => { route(); render(); });
  setInterval(tick, 1000);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      clearTimeout(pollTimer);
      if (notifyActive() && !polling) pollTimer = setTimeout(poll, QUIET_MS);
    } else poll(true);
  });
}
