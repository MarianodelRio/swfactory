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
let frame = 0, renderedView = "", renderedOrder = "";
const CARD_KEYS = '[data-key^="card:"], [data-key^="feat:"], [data-key^="trow:"], [data-key^="rejected:"]';
const prefersReducedMotion = () => Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
function devOrderKey() {
  if (!data) return "";
  const list = visibleDevTasks();
  return COLUMNS.map(([c]) => c + ":" + columnTasks(list, c).map((t) => t.id).join(",")).join("|");
}
function planOrderKey() {
  if (!data) return "";
  const parts = [];
  if (!ui.folded.has("ideas")) {
    for (const i of data.ideas || []) {
      if (matches(i.id, i.title, i.text)) parts.push("card:" + i.id);
    }
  }
  const changes = (data.changes || []).filter((c) => c.phase !== "rejected")
    .filter((c) => matches(c.id, c.title, c.group, ...(c.tasks || []).map((id) => (taskOf(id) || {}).title)));
  const groups = new Map();
  for (const name of data.groups || []) groups.set(name, []);
  for (const change of changes) {
    const key = change.group || "";
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(change);
  }
  const sections = [...groups.entries()].filter(([, list]) => list.length)
    .sort(([a], [b]) => (a === "") - (b === ""));
  for (const [name, list] of sections) {
    const titled = groups.size > 1 || name !== "";
    if (titled && ui.folded.has("group:" + name)) continue;
    list.sort((a, b) => (PHASES[a.phase] || PHASES.in_design).order - (PHASES[b.phase] || PHASES.in_design).order || numId(b.id) - numId(a.id));
    const doneKey = "done:" + (name || "_");
    const showDone = ui.open.has(doneKey) || Boolean(ui.query.trim());
    for (const c of list) {
      if (c.phase === "done" && !showDone) continue;
      parts.push("feat:" + c.id);
      if (ui.open.has(c.id)) {
        for (const id of c.tasks || []) if (taskOf(id)) parts.push("trow:" + id);
      }
    }
  }
  if (ui.open.has("rejected") || Boolean(ui.query.trim())) {
    for (const r of data.rejected || []) {
      if (matches(r.id, r.title, r.reason)) parts.push("rejected:" + r.id);
    }
  }
  return parts.join("|");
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
  const n = alertItems(data).filter((a) => a.card.notify).length;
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
  if ($("quick")) {
    const hasQuick = Boolean(data && data.quick && data.quick.length);
    $("quick").hidden = !hasQuick;
    if (!hasQuick && quickOpen) setQuickOpen(false);
  }
  if ($("activity")) {
    $("activity").hidden = !(data && data.pilot);
    if ($("activity").hidden && activityOpen) setActivityOpen(false);
  }
  for (const view of ["planning", "development"]) {
    if ($("tab-" + view)) {
      $("tab-"+view).setAttribute("aria-selected", String(ui.view===view));
      $("tab-"+view).setAttribute("tabindex", ui.view===view ? "0" : "-1");
    }
    if ($("count-" + view)) {
      const n = (data.counts || {})[view] || 0;
      $("count-" + view).hidden = !n; $("count-" + view).textContent = n;
      $("count-" + view).className = "count attn";
    }
  }
  if (ui.drawer && configOpen) setConfigOpen(false);
  updateTitle();
  syncSearchBar();
  const sameView = ui.view === renderedView;
  const nextOrder = ui.view === "development" ? devOrderKey() : planOrderKey();
  const shouldFlip = sameView && nextOrder !== renderedOrder;
  renderedView = ui.view;
  renderedOrder = nextOrder;
  flipCards($("main"), shouldFlip, () =>
    keepingFocus($("main"), () => $("main").replaceChildren(
      ui.view === "planning" ? planningView() : developmentView())));
  if (ui.drawer) renderDrawer();
  if (configOpen) renderConfig();
  tick();
}
function syncSearchBar() {
  const bar = $("search-bar"), input = $("search");
  if (!bar || !input) return;
  const active = Boolean(ui.query.trim()) || document.activeElement === input;
  bar.hidden = !active;
  syncSearchIcons();
}
let lastAtTick = 0;
function tick() {
  if (document.hidden) return;
  if (data) {
    const now = Date.now();
    if (now - lastAtTick >= 10000) {
      lastAtTick = now;
      for (const node of document.querySelectorAll("[data-at]")) {
        const text = ago(node.dataset.at);
        if (node.textContent !== text) node.textContent = text;
      }
    }
    renderPilot();
    renderQuick();
    renderActivity();
    configButton($("config-btn"));
    if (configOpen) renderConfig();
  }
}
// The theme follows the system until the person chooses in Config.
let theme = document.documentElement.dataset.theme;
function setTheme(wanted) {
  theme = wanted;
  document.documentElement.dataset.theme = theme;
}
SYSTEM_DARK.addEventListener("change", () => { if (!savedTheme()) { setTheme(SYSTEM_DARK.matches ? "dark" : "light"); if (configOpen) renderConfig(); } });
const NOTIFY_KEY = "swfactory.notify";
let notifyOn = false;
try { notifyOn = localStorage.getItem(NOTIFY_KEY) === "1"; } catch (e) { notifyOn = false; }
const notifySupported = () => !EMBEDDED && typeof Notification !== "undefined";
const notifyActive = () => notifySupported() && notifyOn && Notification.permission === "granted";
function saveNotify(on) {
  notifyOn = on;
  try { localStorage.setItem(NOTIFY_KEY, on ? "1" : "0"); } catch (e) { /* storage unavailable */ }
  if (configOpen) renderConfig();
}
function toggleNotify() {
  if (!notifySupported() || Notification.permission === "denied") return;
  if (notifyActive()) { saveNotify(false); return; }
  if (Notification.permission === "granted") { saveNotify(true); return; }
  Notification.requestPermission().then((perm) => saveNotify(perm === "granted")).catch(() => {});
}
// Every card (tasks, designs and ideas; its `notify` says when the person must hear of it) and the analyst.
function alertItems(d) {
  const item = (key, title, card, planning, open) => ({ key, id: card.id, title, card: card.card, planning, open,
    words: () => causeText(card) || msgText(card.why) });
  return [...(d.tasks || []).map((t) => item("task:" + t.id, t.title, t, t.column === "planning", () => openTask(t.id))),
    ...(d.changes || []).map((c) => item("change:" + c.id, c.title, c, true, () => openChange(c.id))),
    ...(d.ideas || []).map((i) => item("idea:" + i.id, i.title || i.text, i, true, () => openIdea(i.id))),
    ...(d.analysis && d.analysis.attention ? [{ key: "analysis:repo", id: "Analyze", title: tr("Usage analysis"),
      card: { state: d.analysis.attention.kind, notify: true }, planning: true,
      words: () => msgText(d.analysis.attention), open: () => {} }] : [])];
}
// One notice per change of state: none while the same card asks the same.
const noticed = (item) => item.card.notify ? item.card.state : "";
function notifyNeeded(prevNotices) {
  if (!notifyActive()) return;
  for (const item of alertItems(data)) {
    const state = noticed(item);
    if (!state || state === prevNotices.get(item.key)) continue;
    let note;
    try { note = new Notification(`${shortId(item.id)}: ${item.title}`, { body: item.words(), tag: `${item.key}:${state}` }); }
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
  const before = changesById, tasksBefore = tasksById;
  const prevNotices = new Map(hadData ? alertItems(data).map((a) => [a.key, noticed(a)]) : []);
  data = next;
  loadUiState(data.repo);
  tasksById = new Map(data.tasks.map((t) => [t.id, t]));
  changesById = new Map((data.changes || []).map((c) => [c.id, c]));
  updateTitle();
  if (hadData) notifyNeeded(prevNotices);
  const sameChange = (a, b) => a === b || (Boolean(a && b)
    && (a.digest !== undefined || b.digest !== undefined ? a.digest === b.digest : a.phase === b.phase && a.title === b.title));
  const sameTask = (a, b) => a === b || (Boolean(a && b) && a.updated_at === b.updated_at
    && a.state === b.state && (a.card && a.card.state) === (b.card && b.card.state));
  const openId = ui.drawer ? ui.drawer.id : null;
  for (const id of Object.keys(ui.design)) {
    if (!changesById.has(id) && id !== openId) { delete ui.design[id]; continue; }
    if (sameChange(before.get(id), changesById.get(id))) continue;
    // The open design stays on screen until its new text arrives.
    if (ui.drawer && ui.drawer.id === id) fetchDesign(id); else delete ui.design[id];
  }
  for (const id of Object.keys(ui.timelines)) {
    if (!tasksById.has(id) && id !== openId) { delete ui.timelines[id]; continue; }
    if (sameTask(tasksBefore.get(id), tasksById.get(id))) continue;
    if (ui.drawer && ui.drawer.kind === "task" && ui.drawer.id === id) fetchTimeline(id); else delete ui.timelines[id];
  }
  for (const id of Object.keys(ui.tokens)) {
    if (!tasksById.has(id) && id !== openId) delete ui.tokens[id];
  }
  for (const id of Object.keys(ui.timelines)) {
    if (!tasksById.has(id) && id !== openId) delete ui.timelines[id];
  }
  trimMap(ui.design, UI_CACHE_LIMIT, openId);
  trimMap(ui.tokens, UI_CACHE_LIMIT, openId);
  trimMap(ui.timelines, UI_CACHE_LIMIT, openId);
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
      failing = false; tick(); return;
    }
    let parsed = null;
    try { parsed = JSON.parse(await reply.text()); } catch (e) { parsed = null; }
    if (!reply.ok || !parsed) throw new Error((parsed && parsed.error) || reply.statusText || `HTTP ${reply.status}`);
    const prevEtag = etag, nextEtag = (reply.headers && reply.headers.get("ETag")) || "";
    failing = false; etag = nextEtag;
    banner(parsed);
    const first = !data;
    use(parsed);
    if (first) route();  // the link's #id, even when the polls before this one failed
    if (prevEtag && nextEtag) {
      if (nextEtag !== prevEtag) render(); else tick();
    } else {
      const key = semantic(parsed);
      if (key !== lastKey) { lastKey = key; render(); } else tick();
    }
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
  else if ((data.ideas || []).some((i) => i.id === wanted)) { ui.view = "planning"; openIdea(wanted); }
}

function openSearch() {
  if ($("search-bar")) $("search-bar").hidden = false;
  if ($("search")) $("search").focus();
}

for (const tab of document.querySelectorAll(".tab")) tab.addEventListener("click", () => switchView(tab.dataset.view));
const TAB_VIEWS = ["planning", "development"];
function tabKeydown(event) {
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
  const at = TAB_VIEWS.indexOf(event.target.dataset.view);
  if (at < 0) return;
  const count = TAB_VIEWS.length;
  const next = { ArrowLeft: (at + count - 1) % count, ArrowRight: (at + 1) % count,
    Home: 0, End: count - 1 }[event.key];
  if (next === undefined) return;
  event.preventDefault();
  $("tab-" + TAB_VIEWS[next]).focus();
  switchView(TAB_VIEWS[next]);
}
if ($("tabs")) $("tabs").addEventListener("keydown", tabKeydown);
$("scrim").addEventListener("click", () => { if (configOpen) setConfigOpen(false); if (ui.drawer) closeDrawer(); });
let searching = 0;
function syncSearchIcons() {
  const has = Boolean($("search") && $("search").value);
  if ($("search-clear")) $("search-clear").hidden = !has;
}
$("search").addEventListener("input", (e) => { ui.query = e.target.value; syncSearchIcons(); clearTimeout(searching); searching = setTimeout(render, 100); });
$("search").addEventListener("blur", () => { if (!ui.query.trim() && $("search-bar")) $("search-bar").hidden = true; });
if ($("search-clear")) $("search-clear").addEventListener("click", (e) => {
  e.preventDefault(); ui.query = ""; $("search").value = ""; syncSearchIcons(); $("search").focus(); render();
});
if ($("pilot-btn")) $("pilot-btn").addEventListener("click", (e) => { e.stopPropagation(); setPilotOpen(!pilotOpen); });
if ($("quick-btn")) $("quick-btn").addEventListener("click", (e) => { e.stopPropagation(); setQuickOpen(!quickOpen); });
if ($("activity-btn")) $("activity-btn").addEventListener("click", (e) => { e.stopPropagation(); setActivityOpen(!activityOpen); });
if ($("config-btn")) $("config-btn").addEventListener("click", () => setConfigOpen(!configOpen));
document.addEventListener("click", (e) => {
  const inside = (id) => e.composedPath ? e.composedPath().includes($(id)) : $(id).contains(e.target);
  if (quickOpen && $("quick") && !inside("quick")) setQuickOpen(false);
  if (activityOpen && $("activity") && !inside("activity")) setActivityOpen(false);
  if (pilotOpen && $("pilot") && !inside("pilot")) setPilotOpen(false);
});
document.addEventListener("keydown", (event) => {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k" && !phone) {
    event.preventDefault(); openSearch(); return;
  }
  const typing = ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement && document.activeElement.tagName);
  if (event.key === "Escape") {
    if ($("dialog").open) return;
    if (pilotOpen) { setPilotOpen(false); $("pilot-btn").focus(); return; }
    if (quickOpen) { setQuickOpen(false); $("quick-btn").focus(); return; }
    if (activityOpen) { setActivityOpen(false); $("activity-btn").focus(); return; }
    if (typing) {
      if (document.activeElement === $("search") && !ui.query.trim() && $("search-bar")) $("search-bar").hidden = true;
      document.activeElement.blur();
    } else {
      if (configOpen) setConfigOpen(false);
      if (ui.drawer) closeDrawer();
    }
    return;
  }
  if (phone || typing || event.metaKey || event.ctrlKey || event.altKey) return;
  if (event.key === "/") { event.preventDefault(); openSearch(); }
  else if (event.key === "1") switchView("planning");
  else if (event.key === "2") switchView("development");
});
window.addEventListener("hashchange", () => {  // the hash was edited by hand; setHash() uses replaceState, which never fires this
  if (!data) return;
  if (configOpen) setConfigOpen(false);
  resetDrawerState();
  route(); render();
});
// Crossing 600 px (rotating, resizing) switches the layout and rebuilds the open sheet.
function setPhone() { phone = phoneQuery.matches; document.body.classList.toggle("phone", phone); drawerKey = ""; configKey = ""; if (data) render(); }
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
if (EMBEDDED) {
  use(EMBEDDED); route(); render(); setInterval(tick, 1000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) tick(); });
} else {
  poll(true);
  setInterval(tick, 1000);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      clearTimeout(pollTimer);
      if (notifyActive() && !polling) pollTimer = setTimeout(poll, QUIET_MS);
    } else { tick(); poll(true); }
  });
}
