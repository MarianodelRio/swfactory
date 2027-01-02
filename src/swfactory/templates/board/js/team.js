// --- Team view and Director -------------------------------------------------------------------------
const RECEIPT_LABELS = {
  session_resumed: () => tr("Session resumed"),
  starting_in_new_terminal: () => tr("Starting in a new terminal"),
  run_manually: () => tr("Run manually"),
  queued_for_checkpoint: () => tr("Queued for checkpoint"),
  handed_over: () => tr("Handed over"),
  could_not_confirm: () => tr("Could not confirm"),
  director_starting: () => tr("Starting Director"),
};
const trReceipt = (code) => (RECEIPT_LABELS[code] ? RECEIPT_LABELS[code]() : code || "");

let teamDetailAbort = null, teamDetailReqId = 0;

function teamRosterRuns() {
  return (data && data.team && Array.isArray(data.team.runs)) ? data.team.runs : [];
}
function findTeamRun(subjectKind, subjectId, role, fallbackId) {
  const roster = teamRosterRuns();
  const bySubject = roster.find((r) => r.subject && r.subject.kind === subjectKind && r.subject.id === subjectId && (!role || r.role === role));
  if (bySubject) return bySubject.id;
  if (fallbackId) {
    const byIdMatch = roster.find((r) => r.id === fallbackId);
    return byIdMatch ? byIdMatch.id : fallbackId;
  }
  return null;
}
function teamHash() {
  if (ui.teamDirectorNew) return "team/director";
  if (ui.teamRun) return "team/" + encodeURIComponent(ui.teamRun);
  return "team";
}
function pushTeamHash() {
  const hash = teamHash();
  if (location.hash.slice(1) !== hash) history.pushState(null, "", "#" + hash);
}
function selectTeamRun(runId) {
  ui.view = "team";
  ui.teamRun = runId;
  ui.teamDirectorNew = false;
  ui.teamFocus = "detail";
  pushTeamHash();
  render();
  if (!EMBEDDED) fetchTeamRun(runId);
}
function openDirectorComposer() {
  const existing = teamRosterRuns().find((r) => r.role === "director");
  if (existing) { selectTeamRun(existing.id); return; }
  ui.view = "team";
  ui.teamRun = null;
  ui.teamDirectorNew = true;
  ui.teamFocus = "detail";
  pushTeamHash();
  render();
}
function backToTeam() {
  const prev = ui.teamRun;
  ui.view = "team";
  ui.teamRun = null;
  ui.teamDirectorNew = false;
  ui.teamFocus = prev ? "list:" + prev : "list";
  pushTeamHash();
  render();
}
function openInTeam(runId) {
  if (!runId) return;
  resetDrawerState();
  ui.view = "team";
  ui.teamRun = runId;
  ui.teamDirectorNew = false;
  ui.teamFocus = "detail";
  pushTeamHash();
  render();
  if (!EMBEDDED) fetchTeamRun(runId);
}
async function fetchTeamRun(runId) {
  if (!runId || EMBEDDED || !TOKEN) return;
  if (teamDetailAbort) { try { teamDetailAbort.abort(); } catch (e) { /* ignore */ } }
  const abort = new AbortController();
  teamDetailAbort = abort;
  const reqId = ++teamDetailReqId;
  if (!ui.teamDetails[runId]) {
    cacheSet(ui.teamDetails, runId, { loading: true }, runId);
    render();
  }
  try {
    const reply = await fetch("api/team/run?run=" + encodeURIComponent(runId), {
      cache: "no-store", signal: abort.signal, headers: { "X-Swfactory-Token": TOKEN },
    });
    if (reqId !== teamDetailReqId || ui.teamRun !== runId) return;
    const text = await reply.text();
    let parsed = null;
    try { parsed = JSON.parse(text); } catch (e) { parsed = null; }
    if (reply.status === 403) {
      cacheSet(ui.teamDetails, runId, { error: restartedText(), status: 403 }, runId);
    } else if (!reply.ok || !parsed || !parsed.run) {
      const msg = (parsed && parsed.error) || tr("This run is unavailable");
      cacheSet(ui.teamDetails, runId, { error: msg, code: parsed && parsed.code, status: reply.status }, runId);
    } else {
      cacheSet(ui.teamDetails, runId, parsed, runId);
    }
  } catch (e) {
    if (abort.signal.aborted || reqId !== teamDetailReqId || ui.teamRun !== runId) return;
    cacheSet(ui.teamDetails, runId, { error: e.message || String(e) }, runId);
  } finally {
    if (reqId === teamDetailReqId && ui.teamRun === runId) {
      for (const prefix of ["reply:", "note:", "director:"]) {
        const comp = ui.teamComposer[prefix + runId];
        if (comp) comp.refreshRequired = false;
      }
      render();
    }
  }
}
async function submitTeamMessage(mode, runId, expect) {
  const draftKey = mode === "director" && !runId ? "director:new" : `${mode}:${runId}`;
  const comp = (ui.teamComposer[draftKey] ||= {});
  if (comp.inFlight || comp.refreshRequired) return;
  const submittedText = ui.teamDrafts[draftKey] || "";
  if (!submittedText.trim()) return;
  const route = mode === "reply" ? "api/team/reply" : mode === "note" ? "api/team/note" : "api/team/director";
  const body = mode === "director"
    ? { run: runId || null, text: submittedText }
    : { run: runId, expect: expect || "", text: submittedText };
  comp.inFlight = true;
  comp.error = null;
  comp.receipt = null;
  render();
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), ACTION_TIMEOUT_MS);
  try {
    const reply = await fetch(route, {
      method: "POST", cache: "no-store", signal: abort.signal,
      headers: { "Content-Type": "application/json", "X-Swfactory-Token": TOKEN },
      body: JSON.stringify(body),
    });
    if (reply.status === 403) {
      comp.error = restartedText();
    } else {
      let answer = null;
      try { answer = await reply.json(); } catch (e) { answer = null; }
      if (reply.ok && answer && answer.ok && answer.data) {
        const d = answer.data;
        comp.receipt = d.receipt || null;
        if (d.receipt === "could_not_confirm") {
          comp.error = trErr("could_not_confirm", tr("Could not confirm"));
          comp.refreshRequired = true;
        } else {
          if ((ui.teamDrafts[draftKey] || "") === submittedText) delete ui.teamDrafts[draftKey];
          if (d.receipt === "run_manually" && d.command && d.new_run) {
            ui.teamManual[d.new_run] = { command: d.command, run: d.new_run };
          }
          if (d.new_run && ["starting_in_new_terminal", "run_manually", "director_starting"].includes(d.receipt)) {
            ui.teamLastReceipt = { run: d.new_run, receipt: d.receipt };
            ui.teamRun = d.new_run;
            ui.teamDirectorNew = false;
            ui.teamFocus = "detail";
            pushTeamHash();
          }
        }
      } else if (answer && !answer.ok && answer.error) {
        const code = answer.error.code;
        comp.error = trErr(code, answer.error.message || `HTTP ${reply.status}`);
        if (["reply_stale", "director_stale", "could_not_confirm"].includes(code)) comp.refreshRequired = true;
      } else {
        comp.receipt = "could_not_confirm";
        comp.error = trErr("could_not_confirm", tr("Could not confirm"));
        comp.refreshRequired = true;
      }
    }
  } catch (e) {
    comp.receipt = "could_not_confirm";
    comp.error = trErr("could_not_confirm", tr("Could not confirm"));
    comp.refreshRequired = true;
  } finally {
    clearTimeout(timer);
    comp.inFlight = false;
    await poll(true);
    if (ui.view === "team" && ui.teamRun) await fetchTeamRun(ui.teamRun);
    comp.refreshRequired = false;
    render();
  }
}
function teamKpis(kpis) {
  const prs = (kpis && kpis.prs_merged_7d) || { value: null, as_of: null, status: "unavailable" };
  const running = kpis ? kpis.agents_running_now : null;
  const prsUnavailable = prs.status === "unavailable" || prs.value === null || prs.value === undefined;
  const prsValue = prsUnavailable ? "—" : fmtNumber(prs.value);
  const prsSub = prs.status === "current" && prs.as_of
    ? h("div", { class: "kpi-sub faint" }, tr("Last checked {time}", { time: fmtDateTime(prs.as_of) }))
    : prs.status === "stale" && prs.as_of
      ? h("div", { class: "kpi-sub warn" }, tr("Stale"), " · ", tr("Last checked {time}", { time: fmtDateTime(prs.as_of) }))
      : h("div", { class: "kpi-sub faint" }, tr("Unavailable"));
  const runningUnavailable = running === null || running === undefined;
  return h("div", { class: "team-kpis" },
    h("div", { class: "kpi-card" },
      h("div", { class: "kpi-label" }, tr("Pull requests merged (last 7 days)")),
      h("div", { class: "kpi-val num", "aria-label": prsUnavailable ? tr("Unavailable") : null }, prsValue),
      prsSub),
    h("div", { class: "kpi-card" },
      h("div", { class: "kpi-label" }, tr("Agents running now")),
      h("div", { class: "kpi-val num", "aria-label": runningUnavailable ? tr("Unavailable") : null },
        runningUnavailable ? "—" : fmtNumber(running))));
}
function teamRunRow(r) {
  const selected = ui.teamRun === r.id;
  const stateLabel = AGENT_STATES[r.state] || r.state;
  const tone = agentTone(r.state);
  const since = r.attention && r.attention.since;
  return h("button", {
    type: "button",
    class: "team-row" + (selected ? " selected" : ""),
    "data-key": "team-run:" + r.id,
    "aria-current": selected ? "true" : null,
    onclick: () => selectTeamRun(r.id),
  },
  avatar(r.provider, { role: trRole(r.role) }),
  h("div", { class: "team-row-body" },
    h("div", { class: "team-row-top" },
      h("span", { class: "team-row-title ell" }, r.title || r.id),
      r.subject && r.subject.kind !== "director" && r.subject.id !== "repo"
        ? h("span", { class: "mono faint" }, shortId(r.subject.id)) : null),
    h("div", { class: "team-row-meta" },
      h("span", {}, cap(trRole(r.role))),
      h("span", {}, agentName(r.provider)),
      r.model ? h("span", { class: "mono faint" }, r.model) : null,
      h("span", { class: `st ${tone}` }, h("i", { class: "dot", style: `background:${toneColor(tone)}` }), stateLabel),
      since ? h("span", { class: "faint" }, when(since)) : null)));
}
function teamSubjectLink(subject) {
  if (!subject || subject.kind === "director" || subject.id === "repo") return null;
  if (subject.kind === "task" && taskOf(subject.id)) {
    return h("button", { type: "button", class: "link", onclick: () => openTask(subject.id) }, subject.id);
  }
  if (subject.kind === "change" && changeOf(subject.id)) {
    return h("button", { type: "button", class: "link", onclick: () => openChange(subject.id) }, subject.id);
  }
  if (subject.kind === "idea" && (data.ideas || []).some((i) => i.id === subject.id)) {
    return h("button", { type: "button", class: "link", onclick: () => openIdea(subject.id) }, subject.id);
  }
  return null;
}
function teamComposerBox(mode, runId, expect) {
  const draftKey = mode === "director" && !runId ? "director:new" : `${mode}:${runId}`;
  const comp = ui.teamComposer[draftKey] || {};
  const draft = ui.teamDrafts[draftKey] || "";
  const label = mode === "reply" ? tr("Reply") : mode === "note" ? tr("Leave a note") : tr("Ask Director");
  const placeholder = mode === "reply" ? tr("Write your reply…")
    : mode === "note" ? tr("Write a note for the task lead…")
      : tr("Ask the Director about this repository…");
  const lastRec = ui.teamLastReceipt && ui.teamLastReceipt.run === runId ? ui.teamLastReceipt.receipt : null;
  const receiptCode = comp.receipt || lastRec;
  const disabled = Boolean(comp.inFlight || comp.refreshRequired);
  return h("div", { class: "team-compose" },
    h("label", { class: "label", for: "team-input-" + draftKey }, label),
    h("textarea", {
      id: "team-input-" + draftKey,
      class: "field",
      rows: 3,
      "data-key": "team-compose:" + draftKey,
      placeholder,
      value: draft,
      oninput: (e) => { ui.teamDrafts[draftKey] = e.target.value; },
    }),
    h("div", { class: "team-compose-actions" },
      h("button", {
        type: "button",
        class: "btn primary",
        "data-key": "team-send:" + draftKey,
        disabled,
        onclick: () => submitTeamMessage(mode, runId, expect),
      }, comp.inFlight ? tr("Sending…") : (mode === "director" ? tr("Ask Director") : tr("Send"))),
      comp.refreshRequired ? h("span", { class: "faint", style: "font-size:12px" }, tr("Refresh needed before retrying.")) : null),
    h("div", { class: "team-receipt", role: "status", "aria-live": "polite" },
      comp.error ? h("div", { class: "err" }, comp.error)
        : receiptCode ? h("div", { class: "dim" }, trReceipt(receiptCode)) : null));
}
function teamDetailPane() {
  if (ui.teamDirectorNew) {
    return h("section", { class: "team-detail", "aria-label": tr("Director") },
      h("div", { class: "team-detail-top" },
        button(tr("Back to Team"), { cls: "sm ghost", onclick: backToTeam })),
      h("h2", { id: "team-detail-heading", tabindex: "-1" }, tr("Director")),
      EMBEDDED ? h("div", { class: "dim" }, tr("Unavailable in snapshot"))
        : canAct() ? teamComposerBox("director", null, null) : h("div", { class: "dim" }, tr("Unavailable")));
  }
  if (!ui.teamRun) {
    return h("section", { class: "team-detail team-detail-empty" },
      h("div", { class: "empty" }, tr("Select a run")));
  }
  const runId = ui.teamRun;
  const detail = ui.teamDetails[runId];
  const rosterRun = teamRosterRuns().find((r) => r.id === runId);
  if (EMBEDDED) {
    return h("section", { class: "team-detail" },
      h("div", { class: "team-detail-top" },
        button(tr("Back to Team"), { cls: "sm ghost", onclick: backToTeam })),
      h("h2", { id: "team-detail-heading", tabindex: "-1" }, (rosterRun && rosterRun.title) || runId),
      h("div", { class: "dim" }, tr("Unavailable in snapshot")));
  }
  if (detail && detail.error) {
    return h("section", { class: "team-detail" },
      h("div", { class: "team-detail-top" },
        button(tr("Back to Team"), { cls: "sm ghost", onclick: backToTeam })),
      h("h2", { id: "team-detail-heading", tabindex: "-1" }, tr("This run is unavailable")),
      h("div", { class: "err" }, String(detail.error)));
  }
  const run = (detail && detail.run) || rosterRun;
  if (!run) {
    return h("section", { class: "team-detail" },
      h("div", { class: "team-detail-top" },
        button(tr("Back to Team"), { cls: "sm ghost", onclick: backToTeam })),
      h("div", { class: "faint" }, tr("Loading…")));
  }
  const subjectBtn = teamSubjectLink(run.subject);
  const manualInfo = ui.teamManual[run.id];
  const stateLabel = AGENT_STATES[run.state] || run.state;
  const tone = agentTone(run.state);
  const since = run.attention && run.attention.since;
  const excerpts = (detail && detail.reply_excerpts) || [];
  const notes = (detail && detail.task_notes) || [];
  return h("section", { class: "team-detail" },
    h("div", { class: "team-detail-top" },
      button(tr("Back to Team"), { cls: "sm ghost", onclick: backToTeam }),
      h("span", { class: "mono faint" }, run.id),
      subjectBtn),
    h("div", { class: "team-detail-head" },
      avatar(run.provider, { lg: true, role: trRole(run.role) }),
      h("div", {},
        h("h2", { id: "team-detail-heading", tabindex: "-1" }, run.title || run.id),
        h("div", { class: "team-row-meta" },
          h("span", {}, cap(trRole(run.role))),
          h("span", {}, agentName(run.provider)),
          run.model ? h("span", { class: "mono faint" }, run.model) : null,
          h("span", { class: `st ${tone}` }, h("i", { class: "dot", style: `background:${toneColor(tone)}` }), stateLabel),
          since ? h("span", { class: "faint" }, when(since)) : null))),
    canAct() && run.terminal === "focus"
      ? h("div", { class: "team-detail-actions" },
          button(tr("Open terminal"), { key: "term:" + run.id, icon: ICON.terminal(), onclick: () => focusTerminal({ run: run.id }, "term:" + run.id) }))
      : run.terminal === "manual"
        ? h("div", { class: "dim", style: "font-size:12px" }, tr("Opened manually — locate its terminal window yourself.")) : null,
    manualInfo ? h("div", { class: "callout" },
      h("div", { class: "label" }, tr("Run this command in a terminal:")),
      h("div", { class: "agent-cmd" },
        h("code", { class: "mono" }, manualInfo.command),
        button(tr("Copy"), { cls: "sm", onclick: () => copy(manualInfo.command) }),
        manualInfo.run && manualInfo.run !== run.id
          ? button(tr("Open run"), { cls: "sm", onclick: () => selectTeamRun(manualInfo.run) }) : null)) : null,
    detail && detail.loading ? h("div", { class: "faint" }, tr("Loading…")) : null,
    detail && detail.question ? h("div", { class: "team-box" },
      h("div", { class: "label" }, tr("Question")),
      h("div", { class: "team-excerpt" }, detail.question)) : null,
    detail && detail.latest_excerpt ? h("div", { class: "team-box" },
      h("div", { class: "label" }, tr("Latest excerpt")),
      h("div", { class: "team-excerpt" }, detail.latest_excerpt)) : null,
    excerpts.length ? h("div", { class: "team-sec" },
      h("h3", {}, tr("Reply excerpt")),
      excerpts.map((item) => h("div", { class: "team-entry" },
        h("span", { class: "faint", title: fmtDateTime(item.at) }, when(item.at)),
        h("div", { class: "team-excerpt" }, item.text)))) : null,
    notes.length ? h("div", { class: "team-sec" },
      h("h3", {}, tr("Task note")),
      notes.map((item) => h("div", { class: "team-entry" },
        h("div", { class: "team-entry-head" },
          h("span", { class: "faint", title: fmtDateTime(item.at) }, when(item.at)),
          h("span", { class: "tag" }, item.receipt === "handed_over" ? tr("Handed over") : tr("Queued for checkpoint"))),
        h("div", { class: "team-excerpt" }, item.text)))) : null,
    canAct() && run.message_mode ? teamComposerBox(run.message_mode, run.id, detail && detail.expect)
      : run.role === "director" && run.liveness === "alive"
        ? h("div", { class: "dim" }, tr("Director is working…")) : null);
}
function teamView() {
  if (!data || !data.team) {
    return h("div", { class: "page" },
      h("div", { class: "head" }, h("h1", { id: "team-heading", tabindex: "-1" }, tr("Team"))),
      h("div", { class: "empty" }, tr("Unavailable")));
  }
  const runs = teamRosterRuns();
  const needsYou = runs.filter((r) => Boolean(r.attention));
  const otherRaw = runs.filter((r) => !r.attention);
  const directorOther = otherRaw.filter((r) => r.role === "director");
  const otherRuns = [...directorOther, ...otherRaw.filter((r) => r.role !== "director")];
  const showDetailOnly = phone && (Boolean(ui.teamRun) || ui.teamDirectorNew);
  const showListOnly = phone && !showDetailOnly;
  const rosterPane = h("div", { class: "team-roster" },
    needsYou.length ? h("div", { class: "team-group" },
      h("div", { class: "team-group-head" }, tr("Needs you"), h("span", { class: "count attn" }, needsYou.length)),
      needsYou.map(teamRunRow)) : null,
    h("div", { class: "team-group" },
      h("div", { class: "team-group-head" }, tr("Other runs"), h("span", { class: "count" }, otherRuns.length)),
      otherRuns.length ? otherRuns.map(teamRunRow) : h("div", { class: "empty" }, tr("No runs yet"))));
  return h("div", { class: "page" },
    h("div", { class: "head team-head" },
      h("div", {}, h("h1", { id: "team-heading", tabindex: "-1" }, tr("Team"))),
      canAct() ? button(tr("Ask Director"), { cls: "primary", key: "ask-director", onclick: openDirectorComposer }) : null),
    teamKpis(data.team.kpis),
    h("div", { class: "team-grid" + (phone ? " phone-one" : "") },
      showDetailOnly ? null : rosterPane,
      showListOnly ? null : teamDetailPane()));
}
