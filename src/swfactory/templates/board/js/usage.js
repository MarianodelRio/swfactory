// --- Usage limits -----------------------------------------------------------------------------------
function clockOf(iso) {
  if (!iso) return null;
  const at = new Date(iso);
  const time = at.toLocaleTimeString(LANG, { hour: "2-digit", minute: "2-digit", hour12: false });
  return at.toDateString() === new Date().toDateString() ? time : `${at.toLocaleDateString(LANG, { month: "short", day: "numeric" })} ${time}`;
}
// A window whose reset has passed is empty again, whatever the last reading said.
const percentOf = (window) => !window || (window.resets_at && Date.parse(window.resets_at) <= Date.now()) ? 0 : window.used_percent;
const levelOf = (percent) => percent >= 100 ? "red" : percent >= 80 ? "amber" : "";
function usageWarning(provider) {
  const usage = (data.usage || []).find((u) => u.provider === provider);
  if (!usage) return "";
  const full = [usage.session, usage.weekly].filter(Boolean).sort((a, b) => percentOf(b) - percentOf(a))[0];
  if (percentOf(full) < ((data.pilot && data.pilot.quota_threshold) ?? 90)) return "";
  const until = clockOf(full.resets_at);
  return until
    ? tr("{agent} at {percent} %, resets {until}: the lead may stop soon", { agent: agentName(provider), percent: Math.round(percentOf(full)), until })
    : tr("{agent} at {percent} %: the lead may stop soon", { agent: agentName(provider), percent: Math.round(percentOf(full)) });
}
const planLabel = (plan) => !plan ? "" : String(plan).replace(/\b\w/g, (c) => c.toUpperCase());
function visibleUsage() {
  const installed = (data && data.providers && data.providers.installed) || [];
  return ((data && data.usage) || []).filter((u) => u.usage_status !== "not_available" || installed.includes(u.provider));
}
function usageStateKey() {
  return visibleUsage().map((u) => {
    const avail = u.usage_status !== "not_available" && (u.session || u.weekly);
    const wins = avail ? [u.session, u.weekly].map((w) => w ? `${Math.round(percentOf(w))}@${w.resets_at || ""}` : "") : [u.usage_status || ""];
    return `${u.provider}:${u.plan || ""}:${wins.join(",")}`;
  }).join("|");
}
function usageButton(btn) {
  let best = null;
  for (const u of visibleUsage()) {
    if (u.usage_status === "not_available" || (!u.session && !u.weekly)) continue;
    for (const [label, win] of [[tr("5 h"), u.session], [tr("Week"), u.weekly]]) {
      if (!win) continue;
      const pct = Math.round(percentOf(win));
      if (!best || pct > best.pct) best = { provider: u.provider, label, pct };
    }
  }
  const level = best ? levelOf(best.pct) : "";
  btn.title = best ? tr("{agent} {window} at {percent} %", { agent: agentName(best.provider), window: best.label, percent: best.pct }) : tr("Usage");
  btn.replaceChildren(...(level ? [h("i", { class: "usage-dot " + level, "aria-hidden": "true" })] : []),
    ICON.usage(), h("span", { class: "usage-label" }, tr("Usage")));  // on a phone: the icon and the dot only  // never a null child: the DOM writes it as "null"
}
function usagePanel() {
  return visibleUsage().map((u) => {
    const plan = planLabel(u.plan);
    const head = h("div", { class: "usage-agent-h" },
      h("span", { class: "usage-name" }, agentName(u.provider)),
      plan ? h("span", { class: "usage-plan" }, plan) : null);
    if (u.usage_status === "not_available" || (!u.session && !u.weekly)) {
      const reason = u.provider === "claude"
        ? tr("Claude Code has no local quota command; shown only when Orca is running")
        : u.provider === "codex"
        ? tr("Codex quota is shown only when Orca is running")
        : tr("Antigravity quota unavailable (agy usage failed or not installed)");
      return h("div", { class: "usage-agent" }, head, h("div", { class: "usage-reason" }, reason));
    }
    const rows = [[tr("5 h"), u.session], [tr("Week"), u.weekly]].filter(([, win]) => Boolean(win)).map(([label, win]) => {
      const pct = Math.round(percentOf(win));
      const level = levelOf(pct);
      const until = clockOf(win.resets_at);
      return h("div", { class: "usage-row" + (level ? " " + level : "") },
        h("span", { class: "usage-win" }, label),
        h("span", { class: "usage-bar" }, h("i", { style: `width:${Math.min(100, Math.max(0, pct))}%` })),
        h("span", { class: "usage-pct num" }, `${pct} %`),
        h("span", { class: "usage-reset" }, until ? tr("resets {until}", { until }) : ""));
    });
    return h("div", { class: "usage-agent" }, head, ...rows);
  });
}
const resumeTask = (task, relaunch) => act((relaunch ? "relaunch:" : "resume:") + task.id, "api/tasks/resume",
  { task: task.id, relaunch }, (result) => {
    if (result.state !== "blocked") toast(relaunch ? tr("{id} relaunched", { id: shortId(task.id) }) : tr("{id} resumed", { id: shortId(task.id) }));
  });
const resumeAll = (tasks, relaunch) => runBatch(tasks, (t) => (relaunch ? "relaunch:" : "resume:") + t.id,
  "api/tasks/resume", (t) => ({ task: t.id, relaunch }),
  (n) => relaunch ? trn("Relaunched {count} task", n) : trn("Resumed {count} task", n));
function limitButtons(task) {
  return [button(tr("Resume"), { cls: "sm", key: "resume:" + task.id, disabled: !task.can_resume,
      title: task.can_resume ? tr("Continue in the same session") : tr("Available after the reset"), onclick: () => resumeTask(task, false) }),
    task.can_relaunch ? armedButton("relaunch:" + task.id, tr("Relaunch on the active account"), tr("Close its agents and relaunch?"),
      () => resumeTask(task, true), "sm", true) : null];
}

