"use strict";
const EMBEDDED = __BOARD_DATA__;
const TOKEN = __BOARD_TOKEN__;  // this board process's action token; empty in a snapshot
const LANG = __BOARD_LANG_JSON__;
const I18N = __BOARD_I18N__;

const PLURAL = new Intl.PluralRules(LANG);
const DTF = new Intl.DateTimeFormat(LANG, {
  year: "numeric", month: "numeric", day: "numeric", hour: "numeric", minute: "numeric", second: "numeric",
});
const NF = new Intl.NumberFormat(LANG);
const _plainKey = (s) => { const i = s.indexOf("|"); return i === -1 ? s : s.slice(0, i); };
const _formatParams = (text, params) => !params ? text : text.replace(/\{([a-zA-Z0-9_]+)\}/g,
  (m, k) => (Object.prototype.hasOwnProperty.call(params, k) && params[k] !== undefined && params[k] !== null
    ? String(params[k]) : m));
function tr(key, params) {
  const raw = LANG === "en" ? _plainKey(key) : (typeof I18N[key] === "string" ? I18N[key] : _plainKey(key));
  return _formatParams(raw, params);
}
function trn(key, count, params) {
  const forms = I18N[key];
  let raw;
  if (forms && typeof forms === "object") raw = forms[PLURAL.select(count)] ?? forms.other ?? _plainKey(key);
  else if (typeof forms === "string") raw = forms;
  else raw = _plainKey(key);
  return _formatParams(raw, params ? { count, ...params } : { count });
}
function trErr(code, fallback) {
  const key = code ? `error:${code}` : "";
  if (key && LANG !== "en" && typeof I18N[key] === "string") {
    return fallback && fallback !== I18N[key] ? `${I18N[key]}: ${fallback}` : I18N[key];
  }
  return fallback || code || "";
}
function msgText(obj) {
  if (!obj) return "";
  const m = obj.msg;
  if (!m || !m.key) return obj.text || "";
  // A param can be a message itself (`{text, msg}`): it is translated too, never left in English.
  const params = m.params && Object.fromEntries(Object.entries(m.params).map(
    ([k, v]) => [k, v && typeof v === "object" && v.msg ? msgText(v) : v]));
  return typeof m.count === "number" ? trn(m.key, m.count, params) : tr(m.key, params);
}
const ROLE_LABELS = {
  lead: tr("lead"),
  reviewer: tr("reviewer"),
  agent: tr("agent"),
  designer: tr("designer"),
  analyst: tr("analyst"),
  director: tr("director"),
  subagent: tr("subagent"),
  validation: tr("validation"),
  review: tr("review"),
};
const trRole = (role) => ROLE_LABELS[role] || role || tr("agent");
const ENUM_LABELS = {
  pending: tr("pending"),
  deferred: tr("deferred"),
  failed: tr("failed"),
  not_run: tr("not run"),
  stale: tr("stale"),
  trivial: tr("trivial"),
  normal: tr("normal"),
  complex: tr("complex"),
  unknown: tr("unknown"),
  missing: tr("missing"),
  running: tr("running"),
  reserved: tr("reserved"),
  launch_unknown: tr("launch unknown"),
  reviewer_ended: tr("reviewer ended"),
  evidence_missing: tr("evidence missing"),
  passed: tr("passed"),
  ready: tr("ready"),
  in_progress: tr("in progress"),
  in_review: tr("in review"),
  blocked: tr("blocked"),
  interrupted: tr("interrupted"),
  to_merge: tr("to merge"),
  done: tr("done"),
};
const ENUM_CONTEXTS = {
  "passed|checks": tr("passed|checks"),
  "failed|checks": tr("failed|checks"),
  "not_run|checks": tr("not run|checks"),
  "pending|checks": tr("pending|checks"),
  "running|checks": tr("running|checks"),
  "passed|review": tr("passed|review"),
  "failed|review": tr("failed|review"),
  "missing|review": tr("missing|review"),
  "stale|review": tr("stale|review"),
  "running|review": tr("running|review"),
  "pending|review": tr("pending|review"),
  "unknown|review": tr("unknown|review"),
};
function trEnum(value, context) {
  if (!value) return "";
  if (context) {
    const key = `${value}|${context}`;
    if (Object.prototype.hasOwnProperty.call(ENUM_CONTEXTS, key)) return ENUM_CONTEXTS[key];
  }
  if (Object.prototype.hasOwnProperty.call(ENUM_LABELS, value)) return ENUM_LABELS[value];
  return String(value).replaceAll("_", " ");
}
const fmtDateTime = (iso) => {
  const d = iso instanceof Date ? iso : new Date(iso);
  return isNaN(d.getTime()) ? "" : DTF.format(d);
};
const fmtNumber = (n) => NF.format(n);
const BUSY_MS = 2000;     // while Pilot is active, an agent works, or a review runs
const QUIET_MS = 15000;   // otherwise
const SOON_MS = 2500;     // after opening, coming back or acting: the server may still be recomputing
const POLL_TIMEOUT_MS = 60000;
const ACTION_TIMEOUT_MS = 180000;  // starting a task creates its workspace
const DONE_DAYS = 7;
const UI_CACHE_LIMIT = 50;
function trimMap(map, limit, keepKey) {
  const keys = Object.keys(map);
  if (keys.length <= limit) return;
  let excess = keys.length - limit;
  for (const k of keys) {
    if (excess <= 0) break;
    if (k === keepKey) continue;
    delete map[k];
    excess -= 1;
  }
}
function cacheSet(map, key, value, keepKey) {
  if (Object.prototype.hasOwnProperty.call(map, key)) delete map[key];
  map[key] = value;
  trimMap(map, UI_CACHE_LIMIT, keepKey);
}

// Who builds a task: one entry per agent. A new agent is one more entry; an unknown one gets its initial.
const AGENTS = {
  claude: { name: "Claude", color: "#D97757", bg: "rgba(217, 119, 87, .14)", viewBox: "0 0 24 24",
    path: "m4.7144 15.9555 4.7174-2.6471.079-.2307-.079-.1275h-.2307l-.7893-.0486-2.6956-.0729-2.3375-.0971-2.2646-.1214-.5707-.1215-.5343-.7042.0546-.3522.4797-.3218.686.0608 1.5179.1032 2.2767.1578 1.6514.0972 2.4468.255h.3886l.0546-.1579-.1336-.0971-.1032-.0972L6.973 9.8356l-2.55-1.6879-1.3356-.9714-.7225-.4918-.3643-.4614-.1578-1.0078.6557-.7225.8803.0607.2246.0607.8925.686 1.9064 1.4754 2.4893 1.8336.3643.3035.1457-.1032.0182-.0728-.164-.2733-1.3539-2.4467-1.445-2.4893-.6435-1.032-.17-.6194c-.0607-.255-.1032-.4674-.1032-.7285L6.287.1335 6.6997 0l.9957.1336.419.3642.6192 1.4147 1.0018 2.2282 1.5543 3.0296.4553.8985.2429.8318.091.255h.1579v-.1457l.1275-1.706.2368-2.0947.2307-2.6957.0789-.7589.3764-.9107.7468-.4918.5828.2793.4797.686-.0668.4433-.2853 1.8517-.5586 2.9021-.3643 1.9429h.2125l.2429-.2429.9835-1.3053 1.6514-2.0643.7286-.8196.85-.9046.5464-.4311h1.0321l.759 1.1293-.34 1.1657-1.0625 1.3478-.8804 1.1414-1.2628 1.7-.7893 1.36.0729.1093.1882-.0183 2.8535-.607 1.5421-.2794 1.8396-.3157.8318.3886.091.3946-.3278.8075-1.967.4857-2.3072.4614-3.4364.8136-.0425.0304.0486.0607 1.5482.1457.6618.0364h1.621l3.0175.2247.7892.522.4736.6376-.079.4857-1.2142.6193-1.6393-.3886-3.825-.9107-1.3113-.3279h-.1822v.1093l1.0929 1.0686 2.0035 1.8092 2.5075 2.3314.1275.5768-.3218.4554-.34-.0486-2.2039-1.6575-.85-.7468-1.9246-1.621h-.1275v.17l.4432.6496 2.3436 3.5214.1214 1.0807-.17.3521-.6071.2125-.6679-.1214-1.3721-1.9246L14.38 17.959l-1.1414-1.9428-.1397.079-.674 7.2552-.3156.3703-.7286.2793-.6071-.4614-.3218-.7468.3218-1.4753.3886-1.9246.3157-1.53.2853-1.9004.17-.6314-.0121-.0425-.1397.0182-1.4328 1.9672-2.1796 2.9446-1.7243 1.8456-.4128.164-.7164-.3704.0667-.6618.4008-.5889 2.386-3.0357 1.4389-1.882.929-1.0868-.0062-.1579h-.0546l-6.3385 4.1164-1.1293.1457-.4857-.4554.0608-.7467.2307-.2429 1.9064-1.3114Z" },
  codex: { name: "Codex", color: "var(--n1)", bg: "var(--n12)", viewBox: "0 0 16 16", stroke: true,
    path: "M4.5 5.5 7 8l-2.5 2.5M8.5 10.5h3" },
  antigravity: { name: "Antigravity", color: "#4285F4", bg: "rgba(66, 133, 244, .14)", viewBox: "0 0 24 24",
    path: "M21.751 22.607c1.34 1.005 3.35.335 1.508-1.508C17.73 15.74 18.904 1 12.037 1 5.17 1 6.342 15.74.815 21.1c-2.01 2.009.167 2.511 1.507 1.506 5.192-3.517 4.857-9.714 9.715-9.714 4.857 0 4.522 6.197 9.714 9.715z" },
  grok: { name: "Grok", color: "var(--n12)", bg: "var(--n4)", viewBox: "0 0 24 24",
    path: "M9.27 15.29l7.978-5.897c.391-.29.95-.177 1.137.272.98 2.369.542 5.215-1.41 7.169-1.951 1.954-4.667 2.382-7.149 1.406l-2.711 1.257c3.889 2.661 8.611 2.003 11.562-.953 2.341-2.344 3.066-5.539 2.388-8.42l.006.007c-.983-4.232.242-5.924 2.75-9.383.06-.082.12-.164.179-.248l-3.301 3.305v-.01L9.267 15.292M7.623 16.723c-2.792-2.67-2.31-6.801.071-9.184 1.761-1.763 4.647-2.483 7.166-1.425l2.705-1.25a7.808 7.808 0 00-1.829-1A8.975 8.975 0 005.984 5.83c-2.533 2.536-3.33 6.436-1.962 9.764 1.022 2.487-.653 4.246-2.34 6.022-.599.63-1.199 1.259-1.682 1.925l7.62-6.815" },
};

let data = null, lastKey = "", etag = "", failing = false;
let tasksById = new Map(), changesById = new Map();
const phoneQuery = window.matchMedia("(max-width: 600px)");
let phone = phoneQuery.matches;
const ui = { view: "planning", drawer: null, open: new Set(), folded: new Set(), showOldDone: false,
             quickMerged: false, activitySeen: "", group: "", query: "", pending: {}, armed: {}, design: {}, tokens: {}, timelines: {},
             teamRun: null, teamDirectorNew: false, teamFocus: null, teamDetails: {}, teamDrafts: {}, teamComposer: {}, teamManual: {} };
let uiLoadedRepo = "", lastTriggerKey = "";
const uiKey = (repo) => `swfactory.ui.${repo}`;
function loadUiState(repo) {
  if (!repo || repo === uiLoadedRepo) return;
  uiLoadedRepo = repo;
  try {
    const saved = JSON.parse(localStorage.getItem(uiKey(repo)) || "null");
    if (!saved || typeof saved !== "object") return;
    if (Array.isArray(saved.open)) ui.open = new Set(saved.open.map(String));
    if (Array.isArray(saved.folded)) ui.folded = new Set(saved.folded.map(String));
    if (typeof saved.group === "string") ui.group = saved.group;
    if (typeof saved.showOldDone === "boolean") ui.showOldDone = saved.showOldDone;
    if (typeof saved.quickMerged === "boolean") ui.quickMerged = saved.quickMerged;
    if (typeof saved.activitySeen === "string") ui.activitySeen = saved.activitySeen;
  } catch (e) { /* storage unavailable */ }
}
function saveUiState() {
  if (!data || !data.repo) return;
  try {
    localStorage.setItem(uiKey(data.repo), JSON.stringify({
      open: [...ui.open], folded: [...ui.folded], group: ui.group,
      showOldDone: ui.showOldDone, quickMerged: ui.quickMerged, activitySeen: ui.activitySeen,
    }));
  } catch (e) { /* storage unavailable */ }
}
function toggleSet(set, key) { if (set.has(key)) set.delete(key); else set.add(key); saveUiState(); }

// --- DOM helpers ----------------------------------------------------------------------------------
const $ = (id) => document.getElementById(id);
const SVGNS = "http://www.w3.org/2000/svg";
// A relative time that `tick` keeps current without a re-render.
const when = (iso) => iso ? h("span", { "data-at": iso }, ago(iso)) : null;
function h(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "value") node.value = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}
// A colour that is a CSS variable has to be a style; the attribute does not resolve `var()`.
function paint(el, prop, value) { if (String(value).startsWith("var(")) el.style[prop] = value; else el.setAttribute(prop, value); }
function svg(viewBox, paths, opts = {}) {
  const node = document.createElementNS(SVGNS, "svg");
  node.setAttribute("viewBox", viewBox);
  node.setAttribute("width", opts.size || 16); node.setAttribute("height", opts.size || 16);
  node.setAttribute("aria-hidden", "true");
  for (const d of [].concat(paths)) {
    const p = document.createElementNS(SVGNS, "path");
    p.setAttribute("d", d);
    if (opts.stroke) { p.setAttribute("fill", "none"); paint(p, "stroke", opts.color || "currentColor");
      p.setAttribute("stroke-width", opts.width || 1.5); p.setAttribute("stroke-linecap", "round");
      p.setAttribute("stroke-linejoin", "round"); }
    else paint(p, "fill", opts.color || "currentColor");
    node.append(p);
  }
  return node;
}
const ICON = {
  chevron: () => svg("0 0 16 16", "m4 6 4 4 4-4", { stroke: true, size: 14 }),
  close: () => svg("0 0 16 16", "m4.5 4.5 7 7m0-7-7 7", { stroke: true, size: 14 }),
  arrow: () => svg("0 0 16 16", "M6 4h6v6M12 4l-8 8", { stroke: true, size: 12 }),
  plus: () => svg("0 0 16 16", "M8 3.5v9M3.5 8h9", { stroke: true, size: 14 }),
  terminal: () => svg("0 0 16 16", ["M4.5 6 7 8l-2.5 2", "M8.5 10.5h3"], { stroke: true, size: 14 }),
  gear: () => svg("0 0 16 16", [
    "M8 10.2a2.2 2.2 0 1 0 0-4.4 2.2 2.2 0 0 0 0 4.4Z",
    "m13.2 8-.9-.5.1-1 .6-.9-1.1-1.1-.9.6-1 .1-.5-.9h-1.5l-.5.9-1-.1-.9-.6-1.1 1.1.6.9.1 1-.9.5v1.5l.9.5-.1 1-.6.9 1.1 1.1.9-.6 1-.1.5.9h1.5l.5-.9 1 .1.9.6 1.1-1.1-.6-.9-.1-1 .9-.5V8Z",
  ], { stroke: true, width: 1.3, size: 16 }),
  clock: () => svg("0 0 16 16", ["M8 2a6 6 0 1 0 0 12A6 6 0 0 0 8 2Z", "M8 4.8V8l2.2 1.5"], { stroke: true, width: 1.3, size: 16 }),
  pause: () => svg("0 0 16 16", "M5.5 3.5v9M10.5 3.5v9", { stroke: true, width: 1.8, size: 13 }),
  play: () => svg("0 0 16 16", "m5 3.5 7 4.5-7 4.5V3.5Z", { size: 13 }),
  quick: () => svg("0 0 16 16", "M9.2 2 4.5 8.5H8L6.8 14l4.7-6.5H8L9.2 2Z", { stroke: true, width: 1.35, size: 14 }),
  copilot: () => svg("0 0 16 16", [
    "M8 2.8a2.2 2.2 0 1 1 0 4.4 2.2 2.2 0 0 1 0-4.4Z",
    "M3.8 13.2c0-2.1 1.9-3.6 4.2-3.6s4.2 1.5 4.2 3.6",
  ], { stroke: true, width: 1.4, size: 13 }),
  autopilot: () => svg("0 0 16 16", ["M8 2a6 6 0 1 0 0 12A6 6 0 0 0 8 2Z", "M8 8l3-3"], { stroke: true, width: 1.4, size: 13 }),
};
// A status ring: empty (to do), half (working), full with a check (done), dashed (being designed).
function ring(kind) {
  const node = document.createElementNS(SVGNS, "svg");
  node.setAttribute("viewBox", "0 0 16 16"); node.setAttribute("width", 14); node.setAttribute("height", 14);
  node.setAttribute("aria-hidden", "true"); node.style.flex = "none";
  const color = { design: "var(--n9)", waiting: "var(--amber-dot)", ready: "var(--n11)", working: "var(--blue-dot)",
                  done: "var(--green-dot)", rejected: "var(--n8)" }[kind] || "var(--n9)";
  const add = (tag, attrs) => { const el = document.createElementNS(SVGNS, tag);
    for (const [k, v] of Object.entries(attrs)) { if (k === "fill" || k === "stroke") paint(el, k, v); else el.setAttribute(k, v); }
    node.append(el); };
  if (kind === "done") {
    add("circle", { cx: 8, cy: 8, r: 6.5, fill: color });
    add("path", { d: "m5.3 8.2 1.8 1.8 3.6-3.8", fill: "none", stroke: "var(--surface)", "stroke-width": 1.6,
                  "stroke-linecap": "round", "stroke-linejoin": "round" });
  } else {
    add("circle", { cx: 8, cy: 8, r: 6, fill: "none", stroke: color, "stroke-width": 1.5,
                    ...(kind === "design" ? { "stroke-dasharray": "2.4 2.2" } : {}) });
    if (kind === "working") add("path", { d: "M8 4.5a3.5 3.5 0 0 1 0 7z", fill: color });
    if (kind === "waiting") add("path", { d: "M8 4.5a3.5 3.5 0 1 1-3.5 3.5H8z", fill: color });
  }
  return node;
}
const marks = new Map();  // one SVG per agent, cloned
function avatar(agent, opts = {}) {
  if (!agent) return null;
  const known = AGENTS[agent];
  const label = (known ? known.name : agent) + (opts.role ? ` · ${opts.role}` : "");
  if (!known) return h("span", { class: "av" + (opts.lg ? " lg" : ""), title: label, role: "img", "aria-label": label },
    agent.slice(0, 1).toUpperCase());
  if (!marks.has(agent)) marks.set(agent, svg(known.viewBox, known.path, { stroke: known.stroke, color: known.color, width: 1.6 }));
  const mark = marks.get(agent).cloneNode(true);
  return h("span", { class: "av" + (opts.lg ? " lg" : ""), style: `background:${known.bg}`, title: label,
    role: "img", "aria-label": label }, mark);
}
const agentName = (agent) => (AGENTS[agent] || { name: agent || "" }).name;
function ago(iso) {
  if (!iso) return "";
  const s = Math.max(0, (Date.now() - Date.parse(iso)) / 1000);
  if (isNaN(s)) return "";
  if (s < 45) return tr("just now");
  if (s < 3600) return tr("{n}m ago", { n: Math.round(s / 60) });
  if (s < 86400) return tr("{n}h ago", { n: Math.round(s / 3600) });
  const d = Math.round(s / 86400);
  return d === 1 ? tr("yesterday") : tr("{n}d ago", { n: d });
}
const shortId = (id) => String(id).replace(/^CHG-/, "");
const changeOf = (id) => changesById.get(id);
const taskOf = (id) => tasksById.get(id);
const canAct = () => !EMBEDDED && Boolean(TOKEN);
function safeUrl(url) {
  try { return url && ["https:", "http:"].includes(new URL(url).protocol) ? url : null; } catch (e) { return null; }
}
const cap = (s) => s ? s[0].toUpperCase() + s.slice(1) : s;
function copy(text) {
  (navigator.clipboard ? navigator.clipboard.writeText(text) : Promise.reject()).then(
    () => toast(tr("Copied: {text}", { text })), () => toast(text));
}
function closePopovers(except) {
  if (except !== "pilot" && pilotOpen) setPilotOpen(false);
  if (except !== "quick" && quickOpen) setQuickOpen(false);
  if (except !== "activity" && activityOpen) setActivityOpen(false);
}
function resetDrawerState() {
  ui.drawer = null;
  ui.ideaEdit = null;
  drawerKey = "";
  document.body.classList.remove("drawer-open");
}
function stop(fn) { return (event) => { event.stopPropagation(); fn(event); }; }
// Enter or Space on a row or a card itself; on a button inside it, the key is that button's.
function pressed(fn) { return (event) => { if (event.target !== event.currentTarget || !["Enter", " "].includes(event.key)) return;
  event.preventDefault(); fn(event); }; }

