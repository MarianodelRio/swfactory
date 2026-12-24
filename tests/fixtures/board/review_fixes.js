Element.prototype.cloneNode = function () { return new Element(this.tag); };
data = { providers: { installed: ["claude"], configured: {} }, changes: [], tasks: [] };
const buttons = (n) => find(n, "BUTTON");
const primaries = (n) => buttons(n).filter((b) => (b.className || "").includes("primary"));

const createdIdea = ideasBlock([{
  id: "I-1", text: "Waitlist", state: "designing",
  designing: { agent: "claude", run: "r-des", started_at: "2026-12-20T10:00:00Z" },
  agent: { run: "r-des", role: "designer", provider: "claude", state: "idle", status: "created", active: true },
  attention: { kind: "agent_stopped", text: "The designer is waiting for you" },
}]);
if (buttons(createdIdea).some((b) => text(b) === "Open terminal")) {
  throw new Error("created idea designer must not offer Open terminal");
}

const createdFeat = featureRow({
  id: "CHG-1", title: "Waitlist", phase: "in_design", tasks: [],
  agent: { run: "r-des", role: "designer", provider: "claude", state: "idle", status: "created", active: true },
  attention: { kind: "agent_stopped", text: "The designer is waiting for you" },
});
if (buttons(createdFeat).some((b) => text(b) === "Open terminal")) {
  throw new Error("created change designer must not offer Open terminal");
}

const pausedCard = card({
  id: "CHG-7.1", change: "CHG-7", title: "T", state: "blocked", column: "in_progress",
  agent: "claude", checks_failed: [], acceptance: {}, liveness: "alive", lead_run: "r1",
  attention: { kind: "paused", text: "Paused by you: continue in its terminal" }, runs: [],
});
if (!pausedCard.className.includes("amber") || pausedCard.className.includes("red")) {
  throw new Error("paused card must be amber, got: " + pausedCard.className);
}

const interruptedCard = card({
  id: "CHG-7.2", change: "CHG-7", title: "T", state: "interrupted", column: "in_progress",
  agent: "claude", checks_failed: [], acceptance: {}, liveness: "finished", can_continue: true,
  attention: { kind: "interrupted", text: "Its lead agent stopped before finishing" }, runs: [],
});
if (primaries(interruptedCard).length !== 1 || text(primaries(interruptedCard)[0]) !== "Resume") {
  throw new Error("expected Resume to be primary, got: " + primaries(interruptedCard).map(text));
}
