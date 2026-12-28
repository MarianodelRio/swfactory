// --- Quick changes header button and dropdown -----------------------------------------------------
let quickOpen = false, quickKey = "", quickBtnKey = "";

function setQuickOpen(open) {
  quickOpen = open;
  if (open && pilotOpen) setPilotOpen(false);
  if (open && activityOpen) setActivityOpen(false);
  if ($("quick-btn")) $("quick-btn").setAttribute("aria-expanded", String(open));
  if ($("quick-panel")) $("quick-panel").hidden = !open;
  if (open) { quickKey = ""; renderQuick(); }
}

function quickButton(btn) {
  if (!btn) return;
  const items = (data && data.quick) || [];
  const activeCount = items.filter((q) => q.state === "open" || q.state === "published").length;
  const key = String(activeCount);
  if (key === quickBtnKey && btn.children && btn.children.length) return;
  quickBtnKey = key;
  btn.title = tr("Quick changes");
  btn.replaceChildren(
    ICON.quick(),
    h("span", { class: "quick-label" }, tr("Quick changes")),
    activeCount ? h("span", { class: "count" }, activeCount) : null,
    ICON.chevron(),
  );
}

function quickItemRow(q) {
  const stateLabel = { open: tr("Open"), published: tr("Waiting to merge"), merged: tr("Merged|quick") }[q.state] || q.state;
  const ringKind = q.state === "merged" ? "done" : q.state === "published" ? "waiting" : "working";
  const pr = q.pull_request && q.pull_request.number ? (safeUrl(q.pull_request.url)
    ? h("a", { class: "tag", href: safeUrl(q.pull_request.url), target: "_blank", rel: "noopener noreferrer",
        onclick: (e) => e.stopPropagation() }, tr("PR #{number}", { number: q.pull_request.number }), ICON.arrow())
    : h("span", { class: "tag" }, tr("PR #{number}", { number: q.pull_request.number }))) : null;
  return h("div", { class: "quick-item" },
    ring(ringKind),
    h("div", { class: "quick-item-main" },
      h("div", { class: "quick-item-title ell", title: q.why ? `${q.what} — ${q.why}` : q.what }, q.what),
      h("div", { class: "quick-item-meta" },
        h("span", {}, stateLabel),
        q.finished_at || q.started_at ? [" · ", when(q.finished_at || q.started_at)] : null)),
    pr);
}

function quickPanel() {
  const items = (data && data.quick) || [];
  const active = items.filter((q) => q.state !== "merged");
  const merged = items.filter((q) => q.state === "merged");
  const showMerged = Boolean(ui.quickMerged) || !active.length;
  return [
    active.length ? h("div", { class: "quick-list" }, active.map(quickItemRow)) : null,
    active.length && merged.length ? h("div", { class: "quick-fold" },
      h("button", {
        type: "button", class: "fold", "aria-expanded": String(showMerged), "data-key": "fold:quick-merged",
        onclick: () => { ui.quickMerged = !ui.quickMerged; saveUiState(); quickKey = ""; renderQuick(); },
      }, ICON.chevron(), h("span", { class: "faint", style: "font-size:12px" }, trn("{count} merged", merged.length)))) : null,
    showMerged && merged.length ? h("div", { class: "quick-list" }, merged.map(quickItemRow)) : null,
  ].filter(Boolean);
}

function renderQuick() {
  if (!data || !$("quick-btn")) return;
  quickButton($("quick-btn"));
  if (!quickOpen || !$("quick-panel")) return;
  const key = JSON.stringify([data.quick, Boolean(ui.quickMerged)]);
  if (key !== quickKey) {
    quickKey = key;
    $("quick-panel").replaceChildren(...quickPanel());
  }
}
