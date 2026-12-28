// --- Activity header button and dropdown: latest pilot log facts grouped by day -------------------
const ACTIVITY_SHOWN = 20;
let activityOpen = false, activityKey = "", activityBtnKey = "";

function activityDotTone(entry) {
  const outcome = entry.outcome;
  if (outcome === "held" || outcome === "failed" || outcome === "engine") return "red";
  if (outcome === "done") return entry.action === "merge" ? "green" : "blue";
  if (outcome === "requested") return "blue";
  if (entry.code === "paused") return "amber";
  return "grey";
}

function activityTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return "";
  return d.toLocaleTimeString(LANG, { hour: "2-digit", minute: "2-digit", hour12: false });
}

function activityDayKey(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return "";
  const y = d.getFullYear(), m = String(d.getMonth() + 1).padStart(2, "0"), day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function activityDayLabel(dayKey) {
  if (!dayKey) return "";
  const now = new Date();
  const today = activityDayKey(now.toISOString());
  if (dayKey === today) return tr("Today");
  const yest = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  if (dayKey === activityDayKey(yest.toISOString())) return tr("Yesterday");
  const [y, m, d] = dayKey.split("-").map(Number);
  return new Intl.DateTimeFormat(LANG, { weekday: "short", month: "short", day: "numeric" }).format(new Date(y, m - 1, d));
}

function activityRow(entry) {
  const text = msgText(entry);
  const taskId = entry.task;
  const known = taskId && taskOf(taskId);
  const ref = taskId ? (known
    ? h("button", { type: "button", class: "link aref", onclick: () => { setActivityOpen(false); openTask(taskId); } }, shortId(taskId))
    : h("span", { class: "aref" }, shortId(taskId))) : null;
  return h("div", { class: "arow" },
    h("time", { "data-time": entry.at || "" }, activityTime(entry.at)),
    h("i", { class: "adot " + activityDotTone(entry), "aria-hidden": "true" }),
    h("span", { class: "atext" }, text),
    ref);
}

const activityItems = () => ((data && data.pilot && data.pilot.activity) || []).slice(0, ACTIVITY_SHOWN);
const activityUnread = () => { const newest = activityItems()[0]; return Boolean(newest && newest.at > ui.activitySeen); };

function setActivityOpen(open) {
  activityOpen = open;
  if (open && pilotOpen) setPilotOpen(false);
  if (open && quickOpen) setQuickOpen(false);
  if ($("activity-btn")) $("activity-btn").setAttribute("aria-expanded", String(open));
  if ($("activity-panel")) $("activity-panel").hidden = !open;
  if (open) { activityKey = ""; renderActivity(); }
}

function activityButton(btn) {
  if (!btn) return;
  const unread = activityUnread();
  const key = String(unread);
  if (key === activityBtnKey && btn.children && btn.children.length) return;
  activityBtnKey = key;
  btn.title = tr("Activity");
  const dot = unread ? h("i", { class: "btn-dot blue", "aria-hidden": "true" }) : null;
  btn.replaceChildren(...[ICON.clock(), dot].filter(Boolean));
}

function activityPanel() {
  const items = activityItems();
  if (!items.length) return [h("div", { class: "empty" }, tr("No factory activity yet."))];
  const groups = new Map();
  for (const entry of items) {
    const key = activityDayKey(entry.at);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(entry);
  }
  return [...groups.entries()].map(([dayKey, entries]) =>
    h("div", { class: "act-day" },
      dayKey ? h("h2", {}, activityDayLabel(dayKey)) : null,
      h("div", {}, entries.map(activityRow))));
}

function renderActivity() {
  if (!data || !$("activity-btn")) return;
  // What the open dropdown shows counts as seen.
  if (activityOpen && activityUnread()) { ui.activitySeen = activityItems()[0].at; saveUiState(); }
  activityButton($("activity-btn"));
  if (!activityOpen || !$("activity-panel")) return;
  const key = JSON.stringify([activityItems(), activityDayKey(new Date().toISOString())]);
  if (key !== activityKey) {
    activityKey = key;
    $("activity-panel").replaceChildren(...activityPanel());
  }
}
