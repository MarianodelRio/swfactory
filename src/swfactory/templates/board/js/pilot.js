// --- Execution mode (Pilot) -------------------------------------------------------------------------
function pilotStopped(p) {
  return Boolean(p && ((p.engine && p.engine.error) || (p.mode !== "copilot" && !(p.engine && p.engine.running))));
}
function pilotButton(btn) {
  const p = data && data.pilot;
  if (!p) return;
  btn.title = tr("Execution mode");
  // On a narrow screen only the icon or dot (and "1/2" while it runs) stays; the title names it.
  const label = (text) => h("span", { class: "pilot-label" }, text);
  const dot = (color) => h("i", { class: "pilot-dot " + color, "aria-hidden": "true" });
  if (pilotStopped(p)) {
    btn.className = "btn sm ghost pilot-btn bad";
    btn.replaceChildren(dot("red"), label(tr("Pilot stopped")));
    return;
  }
  btn.className = "btn sm ghost pilot-btn";
  if (p.mode === "copilot") {
    btn.replaceChildren(ICON.pilot(), label(tr("Copilot")));
    return;
  }
  if (p.paused) {
    btn.replaceChildren(dot("amber"), label(tr("Paused")));
    return;
  }
  const full = p.mode === "autopilot"
    ? tr("Autopilot · {running}/{max}", { running: p.running, max: p.max_running })
    : tr("Pilot · {running}/{max}", { running: p.running, max: p.max_running });
  btn.replaceChildren(dot("green"), label(full), h("span", { class: "pilot-short num" }, `${p.running}/${p.max_running}`));
}
function pilotPanel() {
  const p = data && data.pilot;
  if (!p) return [];
  const busy = Boolean(ui.pending["pilot:mode"] || ui.pending["pilot:pause"]
    || ui.pending["pilot:max"] || ui.pending["pilot:quota"]);
  const modeDesc = {
    copilot: tr("Copilot: you start and merge"),
    pilot: tr("Pilot: starts tasks from To do; you merge"),
    autopilot: tr("Autopilot: also merges when CI and reviews pass"),
  };
  const seg = h("div", { class: "seg pilot-seg", role: "group", "aria-label": tr("Execution mode") },
    h("button", { type: "button", "aria-pressed": String(p.mode === "copilot"), disabled: !canAct() || busy,
      onclick: () => act("pilot:mode", "api/pilot/mode", { mode: "copilot" }) }, tr("Copilot")),
    h("button", { type: "button", "aria-pressed": String(p.mode === "pilot"), disabled: !canAct() || busy,
      onclick: () => act("pilot:mode", "api/pilot/mode", { mode: "pilot" }) }, tr("Pilot")),
    h("button", { type: "button", "aria-pressed": String(p.mode === "autopilot"), disabled: !canAct() || busy,
      class: ui.armed["pilot:autopilot"] ? "pilot-auto armed" : "pilot-auto",
      onclick: () => {  // it merges on its own: a second click confirms
        if (p.mode === "autopilot") return;
        if (!ui.armed["pilot:autopilot"]) {
          ui.armed["pilot:autopilot"] = true; pilotKey = ""; renderPilot();
          setTimeout(() => { if (ui.armed["pilot:autopilot"]) { delete ui.armed["pilot:autopilot"]; pilotKey = ""; renderPilot(); } }, 4000);
          return;
        }
        delete ui.armed["pilot:autopilot"];
        act("pilot:mode", "api/pilot/mode", { mode: "autopilot", confirm: true });
      } }, tr("Autopilot"),
      ui.armed["pilot:autopilot"] ? h("span", { class: "pilot-soon" }, tr("Click again: it merges")) : null));
  const pauseRow = p.mode !== "copilot"
    ? h("div", { class: "pilot-row" },
        h("button", { type: "button", class: "btn sm", disabled: !canAct() || busy,
          onclick: () => act("pilot:pause", "api/pilot/pause", { paused: !p.paused }) },
          p.paused ? tr("Continue") : tr("Pause")))
    : null;
  const maxInput = h("input", {
    class: "field pilot-num", type: "number", min: 1, max: 10, value: p.max_running,
    disabled: !canAct() || busy, "aria-label": tr("How many at once"),
    onchange: () => {
      const n = parseInt(maxInput.value, 10);
      if (n >= 1 && n <= 10) return act("pilot:max", "api/pilot/mode", { mode: p.mode, max_running: n });
      maxInput.value = p.max_running;
    },
  });
  const maxRow = h("div", { class: "pilot-field" },
    h("span", {}, tr("Up to")), maxInput, h("span", {}, tr("at once")),
    h("span", { class: "pilot-src" }, p.max_running_source === "override" ? tr("changed here") : tr("from config")));
  const quotaVal = p.quota_threshold ?? 90;
  const quotaInput = h("input", {
    class: "field pilot-num", type: "number", min: 50, max: 100, value: quotaVal,
    disabled: !canAct() || busy, "aria-label": tr("Quota threshold"),
    onchange: () => {
      const n = parseInt(quotaInput.value, 10);
      if (n >= 50 && n <= 100) return act("pilot:quota", "api/pilot/mode", { mode: p.mode, quota_threshold: n });
      quotaInput.value = quotaVal;
    },
  });
  const quotaRow = h("div", { class: "pilot-field" },
    h("span", {}, tr("Don't start above")), quotaInput, h("span", {}, tr("% quota")));
  const eng = p.engine || {};
  let engLine;
  if (eng.error) {
    engLine = h("div", { class: "pilot-meta bad" }, tr("Engine stopped: {reason}", { reason: eng.error }));
  } else if (eng.running) {
    engLine = h("div", { class: "pilot-meta" },
      eng.last_tick_at ? tr("Running · checked {ago}", { ago: ago(eng.last_tick_at) }) : tr("Running"));
  } else {
    engLine = h("div", { class: "pilot-meta" + (p.mode !== "copilot" ? " bad" : "") }, tr("Stopped"));
  }
  const nxtText = msgText(p.next);
  const nextLine = nxtText ? h("div", { class: "pilot-meta" }, tr("Next: {text}", { text: nxtText })) : null;
  const recent = [...(p.recent || [])].reverse();
  const logBlock = h("div", { class: "pilot-log" },
    recent.length
      ? recent.map((e) => h("div", { class: "pilot-log-row" },
          h("span", { class: "pilot-log-at num" }, clockOf(e.at) || ""),
          h("span", { class: "pilot-log-text" }, msgText(e))))
      : h("div", { class: "pilot-meta" }, tr("No decisions yet.")));
  return [seg, h("div", { class: "pilot-desc" }, modeDesc[p.mode] || modeDesc.copilot),
          pauseRow, maxRow, quotaRow, engLine, nextLine, logBlock].filter(Boolean);
}
