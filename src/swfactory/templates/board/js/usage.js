// --- Usage limits -----------------------------------------------------------------------------------
function clockOf(iso) {
  if (!iso) return null;
  const at = new Date(iso);
  const time = at.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
  return at.toDateString() === new Date().toDateString() ? time : `${at.toLocaleDateString([], { month: "short", day: "numeric" })} ${time}`;
}
// A window whose reset has passed is empty again, whatever the last reading said.
const percentOf = (window) => !window || (window.resets_at && Date.parse(window.resets_at) <= Date.now()) ? 0 : window.used_percent;
const levelOf = (percent) => percent >= 100 ? "red" : percent >= 80 ? "amber" : "";
function usageWarning(provider) {
  const usage = (data.usage || []).find((u) => u.provider === provider);
  if (!usage) return "";
  const full = [usage.session, usage.weekly].filter(Boolean).sort((a, b) => percentOf(b) - percentOf(a))[0];
  if (percentOf(full) < 90) return "";
  const until = clockOf(full.resets_at);
  return `${agentName(provider)} at ${Math.round(percentOf(full))} %${until ? `, resets ${until}` : ""}: the lead may stop soon`;
}
const planLabel = (plan) => !plan ? "" : String(plan).replace(/\b\w/g, (c) => c.toUpperCase());
function visibleUsage() {
  const installed = (data && data.providers && data.providers.installed) || [];
  return ((data && data.usage) || []).filter((u) => u.usage_status !== "not_available" || installed.includes(u.provider));
}
function usageButton(btn) {
  let best = null;
  for (const u of visibleUsage()) {
    if (u.usage_status === "not_available" || (!u.session && !u.weekly)) continue;
    for (const [label, win] of [["5 h", u.session], ["Week", u.weekly]]) {
      if (!win) continue;
      const pct = Math.round(percentOf(win));
      if (!best || pct > best.pct) best = { provider: u.provider, label, pct };
    }
  }
  const level = best ? levelOf(best.pct) : "";
  btn.title = best ? `${agentName(best.provider)} ${best.label} at ${best.pct} %` : "Usage";
  btn.replaceChildren(level ? h("i", { class: "usage-dot " + level, "aria-hidden": "true" }) : null, "Usage");
}
function usagePanel() {
  return visibleUsage().map((u) => {
    const plan = planLabel(u.plan);
    const head = h("div", { class: "usage-agent-h" },
      h("span", { class: "usage-name" }, agentName(u.provider)),
      plan ? h("span", { class: "usage-plan" }, plan) : null);
    if (u.usage_status === "not_available" || (!u.session && !u.weekly)) {
      const reason = u.provider === "claude"
        ? "Claude Code has no local quota command; shown only when Orca is running"
        : u.provider === "codex"
        ? "Codex quota is shown only when Orca is running"
        : "Antigravity quota unavailable (agy usage failed or not installed)";
      return h("div", { class: "usage-agent" }, head, h("div", { class: "usage-reason" }, reason));
    }
    const rows = [["5 h", u.session], ["Week", u.weekly]].filter(([, win]) => Boolean(win)).map(([label, win]) => {
      const pct = Math.round(percentOf(win));
      const level = levelOf(pct);
      const until = clockOf(win.resets_at);
      return h("div", { class: "usage-row" + (level ? " " + level : "") },
        h("span", { class: "usage-win" }, label),
        h("span", { class: "usage-bar" }, h("i", { style: `width:${Math.min(100, Math.max(0, pct))}%` })),
        h("span", { class: "usage-pct num" }, `${pct} %`),
        h("span", { class: "usage-reset" }, until ? `resets ${until}` : ""));
    });
    return h("div", { class: "usage-agent" }, head, ...rows);
  });
}
const resumeTask = (task, relaunch) => act((relaunch ? "relaunch:" : "resume:") + task.id, "api/tasks/resume",
  { task: task.id, relaunch }, (result) => { if (result.state !== "blocked") toast(`${shortId(task.id)} ${relaunch ? "relaunched" : "resumed"}`); });
const resumeAll = (tasks, relaunch) => runBatch(tasks, (t) => (relaunch ? "relaunch:" : "resume:") + t.id,
  "api/tasks/resume", (t) => ({ task: t.id, relaunch }),
  (n) => `${relaunch ? "Relaunched" : "Resumed"} ${n} task${n === 1 ? "" : "s"}`);
function limitButtons(task) {
  return [button("Resume", { cls: "sm", key: "resume:" + task.id, disabled: !task.can_resume,
      title: task.can_resume ? "Continue in the same session" : "Available after the reset", onclick: () => resumeTask(task, false) }),
    task.can_relaunch ? armedButton("relaunch:" + task.id, "Relaunch on the active account", "Close its agents and relaunch?",
      () => resumeTask(task, true), "sm", true) : null];
}

