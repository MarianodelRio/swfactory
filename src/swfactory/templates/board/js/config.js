// --- Config button and slide-over drawer -----------------------------------------------------------
let configOpen = false, configKey = "", configBtnKey = "";

function configButton(btn) {
  if (!btn) return;
  const info = usageDotInfo();
  const attn = data && data.analysis && data.analysis.attention;
  const title = info.title || (attn ? msgText(attn) || tr("Analysis needs you") : tr("Config"));
  const dotLevel = info.level || (attn ? "amber" : "");
  const key = `${dotLevel}|${title}`;
  if (key === configBtnKey && btn.children && btn.children.length) return;
  configBtnKey = key;
  btn.title = title;
  btn.replaceChildren(
    ICON.gear(),
    dotLevel ? h("i", { class: "btn-dot " + dotLevel, "aria-hidden": "true" }) : null,
  );
}

function setConfigOpen(open) {
  configOpen = open;
  if (open) {
    if (pilotOpen) setPilotOpen(false);
    if (quickOpen) setQuickOpen(false);
    if (activityOpen) setActivityOpen(false);
    if (ui.drawer) {
      ui.drawer = null; drawerKey = "";
      $("drawer").classList.remove("open");
      setHash();
    }
  }
  const drawer = $("config-drawer");
  if (!drawer) return;
  if (drawer.classList) drawer.classList.toggle("open", open);
  document.body.classList.toggle("config-open", open);
  document.body.classList.toggle("drawer-open", open || Boolean(ui.drawer));
  if (open) {
    configKey = "";
    renderConfig();
    if (drawer.focus) drawer.focus({ preventScroll: true });
  } else {
    configKey = "";
  }
}

function chooseTheme(wanted) {
  setTheme(wanted);
  try { localStorage.setItem(THEME_KEY, theme); } catch (e) { /* storage unavailable */ }
  configKey = "";
  if (configOpen) renderConfig();
}

function analyzeSection() {
  if (!canAct()) return null;
  const a = data && data.analysis;
  const active = Boolean(a && a.agent && a.agent.active);
  const attn = a && a.attention;
  let btn;
  if (active && attn) {
    btn = h("button", {
      class: "btn sm analyze-attn", type: "button", id: "analyze",
      title: msgText(attn) || tr("Analysis needs you"),
      onclick: () => focusTerminal({ run: a.agent.run }, "term:" + a.agent.run),
    }, h("i", { class: "dot amber" }), " ", tr("Analysis needs you"));
  } else if (active) {
    btn = h("button", {
      class: "btn sm", type: "button", id: "analyze",
      title: tr("Usage analysis is running"),
      onclick: () => analyzeStatusDialog(a),
    }, h("i", { class: "dot blue" }), " ", tr("Analyzing…"));
  } else {
    btn = h("button", {
      class: "btn sm", type: "button", id: "analyze",
      title: a && a.last_at ? tr("Analyze past sessions (last: {at})", { at: a.last_at }) : tr("Analyze past sessions (/factory-improve)"),
      onclick: () => analyzeDialog(),
    }, tr("Analyze"));
  }
  const hint = a && a.last_at
    ? tr("Last run: {at}", { at: fmtDateTime(a.last_at) || a.last_at })
    : tr("Runs /factory-improve on past sessions");
  return h("div", { class: "d-sec" },
    h("h3", {}, tr("Usage analysis")),
    h("div", { class: "cfg-row" },
      h("div", { class: "cfg-label" },
        h("strong", {}, tr("Analyze past sessions")),
        h("span", {}, hint)),
      btn));
}

// The agents of this computer's task launches; the empty choice leaves it to the repository.
function machineAgentsSection() {
  const providers = data && data.providers;
  if (!providers) return null;
  const machine = providers.machine || {};
  const busy = !canAct() || Boolean(ui.pending["config:agents"]);
  const fromRepo = (name) => tr("From the repository ({agent})", { agent: name ? agentName(name) : tr("not set") });
  const row = (key, label, hint, fallback) => {
    const saved = machine[key] || "";
    const names = saved && !providers.installed.includes(saved) ? [...providers.installed, saved] : providers.installed;
    return h("div", { class: "cfg-row" },
      h("div", { class: "cfg-label" }, h("strong", {}, label), h("span", {}, hint)),
      h("select", { class: "field", "aria-label": label, disabled: busy,
          onchange: (e) => { e.target.blur(); // an open list is not redrawn; a saved one is
            return act("config:agents", "api/config/agents",
              { lead: machine.lead || null, reviewer: machine.reviewer || null, [key]: e.target.value || null }); } },
        h("option", { value: "", selected: saved ? null : true }, fallback),
        names.map((k) => h("option", { value: k, selected: saved === k ? true : null }, agentName(k)))));
  };
  return h("div", { class: "d-sec" },
    h("h3", {}, tr("Agents on this computer")),
    row("lead", tr("Implements"), tr("Starts and carries out tasks"), fromRepo(providers.agent)),
    row("reviewer", tr("Reviews|verb"), tr("Reviews their work"),
      providers.reviewer ? fromRepo(providers.reviewer) : tr("Same as implements")));
}

function configDrawerContent() {
  const p = data && data.pilot;
  const cfg = data && data.config;
  const gitCleanup = cfg && cfg.git ? Boolean(cfg.git.cleanup) : true;
  const cleanupBusy = Boolean(ui.pending["config:cleanup"]);
  const pilotBusy = Boolean(ui.pending["pilot:mode"] || ui.pending["pilot:max"] || ui.pending["pilot:quota"]);
  const usageItems = visibleUsage();

  // A refused number stays in the focused field: forget what was drawn, so it is drawn again.
  const redraw = () => { configKey = ""; };
  const quotaVal = (p && p.quota_threshold) ?? 90;
  const quotaInput = p ? h("input", {
    class: "field num-input", type: "number", min: 50, max: 100, value: quotaVal,
    disabled: !canAct() || pilotBusy, "aria-label": tr("Quota threshold"),
    onchange: () => {
      const n = parseInt(quotaInput.value, 10);
      if (n >= 50 && n <= 100) return act("pilot:quota", "api/pilot/mode", { mode: p.mode, quota_threshold: n }, null, redraw);
      quotaInput.value = quotaVal;
    },
  }) : null;

  const maxInput = p ? h("input", {
    class: "field num-input", type: "number", min: 1, max: 10, value: p.max_running,
    disabled: !canAct() || pilotBusy, "aria-label": tr("Tasks at once"),
    onchange: () => {
      const n = parseInt(maxInput.value, 10);
      if (n >= 1 && n <= 10) return act("pilot:max", "api/pilot/mode", { mode: p.mode, max_running: n }, null, redraw);
      maxInput.value = p.max_running;
    },
  }) : null;

  const notifyDenied = notifySupported() && Notification.permission === "denied";
  const notifyOnNow = notifyActive();

  return h("div", { class: "d-in" },
    h("div", { class: "d-head" },
      h("h2", {}, tr("Config")),
      button("", { cls: "icon ghost", aria: tr("Close"), icon: ICON.close(), onclick: () => setConfigOpen(false) })),

    usageItems.length || p ? h("div", { class: "d-sec" },
      h("h3", {}, tr("Usage & quota")),
      usageItems.length ? usagePanel() : null,
      p ? h("div", { class: "cfg-row" },
        h("div", { class: "cfg-label" },
          h("strong", {}, tr("Don't start above")),
          h("span", {}, tr("Quota limit for starting new tasks"))),
        h("div", { style: "display:flex;align-items:center;gap:6px" },
          quotaInput, h("span", { class: "faint", style: "font-size:12px" }, "%"))) : null) : null,

    machineAgentsSection(),

    h("div", { class: "d-sec" },
      h("h3", {}, tr("Execution")),
      p ? h("div", { class: "cfg-row" },
        h("div", { class: "cfg-label" },
          h("strong", {}, tr("Tasks at once")),
          h("span", {}, p.max_running_source === "override"
            ? tr("Maximum parallel tasks (changed here)")
            : tr("Maximum parallel tasks (from config)"))),
        maxInput) : null,
      h("div", { class: "cfg-row" },
        h("div", { class: "cfg-label" },
          h("strong", {}, tr("Cleanup after merge")),
          h("span", {}, tr("Closes idle agents and removes the workspace and local branch after merge."))),
        h("button", {
          type: "button", class: "switch", role: "switch",
          "aria-checked": String(gitCleanup),
          "aria-label": tr("Cleanup after merge"),
          disabled: !canAct() || cleanupBusy,
          onclick: () => act("config:cleanup", "api/config", { git_cleanup: !gitCleanup }),
        }))),

    h("div", { class: "d-sec" },
      h("h3", {}, tr("Appearance & alerts")),
      h("div", { class: "cfg-row" },
        h("div", { class: "cfg-label" }, h("strong", {}, tr("Theme"))),
        h("div", { class: "seg", role: "group", "aria-label": tr("Theme") },
          h("button", { type: "button", "aria-pressed": String(theme !== "dark"),
            onclick: () => chooseTheme("light") }, tr("Light")),
          h("button", { type: "button", "aria-pressed": String(theme === "dark"),
            onclick: () => chooseTheme("dark") }, tr("Dark")))),
      notifySupported() ? h("div", { class: "cfg-row" },
        h("div", { class: "cfg-label" },
          h("strong", {}, tr("Browser alerts")),
          h("span", {}, notifyDenied
            ? tr("Notifications are blocked in browser settings")
            : tr("Notify when a task needs you or stops"))),
        h("button", {
          type: "button", class: "switch", role: "switch",
          "aria-checked": String(notifyOnNow),
          "aria-label": tr("Browser alerts"),
          disabled: notifyDenied,
          onclick: () => toggleNotify(),
        })) : null),

    analyzeSection(),

    EMBEDDED && data ? h("div", { class: "d-sec" },
      h("div", { class: "d-hint" }, tr("Snapshot · {at}", { at: fmtDateTime(data.generated_at) }))) : null);
}

function renderConfig() {
  const drawer = $("config-drawer");
  if (!configOpen || !drawer || !data) return;
  const typing = document.activeElement && ["INPUT", "SELECT"].includes(document.activeElement.tagName)
    && drawer.contains(document.activeElement);
  if (typing) return;
  const key = JSON.stringify([
    usageStateKey(), data.pilot, data.config, data.analysis, theme,
    notifySupported() ? [Notification.permission, notifyOn] : null,
    ui.pending["config:cleanup"], data.providers, ui.pending["config:agents"], ui.pending["pilot:mode"], ui.pending["pilot:max"], ui.pending["pilot:quota"],
  ]);
  if (key === configKey) return;
  configKey = key;
  keepingFocus(drawer, () => drawer.replaceChildren(configDrawerContent()));
}
