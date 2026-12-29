// --- Execution mode (Pilot): two-click mode pill + Autopilot pause/resume ---------------------
function pilotStopped(p) {
  return Boolean(p && ((p.engine && p.engine.error) || (p.mode !== "copilot" && !(p.engine && p.engine.running))));
}

let pilotBtnKey = "", pauseBtnKey = "";

function pilotButton(btn) {
  const p = data && data.pilot;
  if (!p || !btn) return;
  const eng = p.engine || {};
  const stopped = pilotStopped(p);
  const title = stopped && eng.error ? tr("Engine stopped: {reason}", { reason: eng.error }) : tr("Execution mode");
  const label = stopped ? tr("Engine stopped")
    : p.mode === "copilot" ? tr("Copilot")
    : p.paused ? tr("Autopilot · Paused")
    : tr("Autopilot");
  const cls = "mode-pill " + (stopped ? "stopped" : p.mode + (p.mode === "autopilot" && p.paused ? " paused" : ""));
  const key = `${cls}|${label}|${title}`;
  if (key === pilotBtnKey && btn.children && btn.children.length) return;
  pilotBtnKey = key;
  btn.title = title;
  btn.className = cls;
  btn.replaceChildren(h("i", { class: "mode-dot", "aria-hidden": "true" }), h("span", { class: "mode-label" }, label), ICON.chevron());
}

function pauseButton(btn) {
  if (!btn) return;
  const p = data && data.pilot;
  if (!p || p.mode !== "autopilot") {
    btn.hidden = true;
    pauseBtnKey = "";
    return;
  }
  const busy = Boolean(ui.pending["pilot:pause"]);
  const key = `${Boolean(p.paused)}|${canAct()}|${busy}`;
  if (key === pauseBtnKey && btn.children && btn.children.length) return;
  pauseBtnKey = key;
  btn.hidden = false;
  btn.disabled = !canAct() || busy;
  btn.className = "btn sm" + (p.paused ? " pause-active" : "");
  btn.title = p.paused ? tr("Resume Autopilot automation") : tr("Pause Autopilot automation");
  btn.replaceChildren(p.paused ? ICON.play() : ICON.pause(), h("span", { class: "pause-label" }, p.paused ? tr("Resume") : tr("Pause")));
  btn.onclick = () => act("pilot:pause", "api/pilot/pause", { paused: !p.paused });
}

function pilotPanel() {
  const p = data && data.pilot;
  if (!p) return [];
  const busy = Boolean(ui.pending["pilot:mode"]);
  const choose = (mode) => {
    setPilotOpen(false);
    if (p.mode === mode || !canAct() || busy) return;
    act("pilot:mode", "api/pilot/mode", mode === "autopilot" ? { mode: "autopilot", confirm: true } : { mode: "copilot" });
  };
  const opt = (mode, dotCls, title, desc) => h("button", {
    type: "button", class: "mode-opt", role: "menuitemradio",
    "aria-checked": String(p.mode === mode),
    disabled: !canAct() || busy,
    onclick: () => choose(mode),
  },
  h("i", { class: "m-dot " + dotCls, "aria-hidden": "true" }),
  h("div", {}, h("strong", {}, title), h("small", {}, desc)));
  const eng = p.engine || {};
  const errLine = pilotStopped(p)
    ? h("div", { class: "mode-err" }, eng.error ? tr("Engine stopped: {reason}", { reason: eng.error }) : tr("Engine stopped"))
    : null;
  return [
    opt("copilot", "blue", tr("Copilot"), tr("You start each task and ask to merge each PR.")),
    opt("autopilot", "green", tr("Autopilot"), tr("Starts up to N tasks, fixes CI once, and merges when green.")),
    errLine,
  ].filter(Boolean);
}

let pilotKey = "", pilotOpen = false;
function setPilotOpen(open) {
  pilotOpen = open;
  if (open) closePopovers("pilot");
  if ($("pilot-btn")) $("pilot-btn").setAttribute("aria-expanded", String(open));
  if ($("pilot-panel")) $("pilot-panel").hidden = !open;
  if (open) { pilotKey = ""; renderPilot(); }
}
function renderPilot() {
  if (!data || !data.pilot || !$("pilot-btn")) return;
  pilotButton($("pilot-btn"));
  pauseButton($("pause-btn"));
  if (!pilotOpen || !$("pilot-panel")) return;
  const eng = data.pilot.engine || {};
  const busy = Boolean(ui.pending["pilot:mode"]);
  const key = JSON.stringify([data.pilot.mode, data.pilot.paused, eng.running, eng.error, busy]);
  if (key !== pilotKey) {
    pilotKey = key;
    $("pilot-panel").replaceChildren(...pilotPanel());
  }
}
