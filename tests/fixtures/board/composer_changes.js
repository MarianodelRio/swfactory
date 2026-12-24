const change = (more) => ({ id: "CHG-0012", phase: "awaiting_approval", revising: false, agent: agent({ role: "designer", state: "idle" }), ...more });
const buttons = (node) => find(node, "BUTTON").map((b) => text(b));
// Request changes button only while awaiting approval and not revising
let acts = designActions(change());
if (!buttons(acts).includes("Request changes")) throw new Error("buttons: " + buttons(acts));
if (buttons(designActions(change({ phase: "in_design" }))).includes("Request changes")) throw new Error("only when awaiting approval");
if (buttons(designActions(change({ phase: "rejected" }))).includes("Request changes")) throw new Error("not when rejected");
acts = designActions(change({ revising: true }));
if (!text(acts).includes("The designer is revising the design…") || buttons(acts).includes("Request changes")) throw new Error("revising: " + text(acts));
// Awaiting approval without can_reply: active designer -> Open terminal; gone -> Request changes; none -> /factory-design revise
const activeNoReply = designActions(change({ agent: agent({ role: "designer", state: "working", can_reply: false }) }));
if (!buttons(activeNoReply).includes("Open terminal") || !text(activeNoReply).includes("tell the designer in its terminal")) {
  throw new Error("active no reply: " + text(activeNoReply));
}
const goneNoReply = designActions(change({ agent: agent({ role: "designer", state: "ended", active: false, can_reply: false }) }));
if (!buttons(goneNoReply).includes("Request changes")) {
  throw new Error("gone no reply must offer Request changes: " + buttons(goneNoReply));
}
const noAgent = designActions(change({ agent: null }));
if (!text(noAgent).includes("/factory-design revise CHG-0012") || buttons(noAgent).length) {
  throw new Error("no agent: " + text(noAgent));
}
// Approve is disabled while it revises
const approve = approveControl(change({ revising: true }), "Approve", "Confirm");
if (text(approve) !== "Designer is revising…" || !("disabled" in approve.attrs) || approve.attrs.disabled === null) throw new Error("approve: " + JSON.stringify(approve.attrs));
if (text(approveControl(change(), "Approve", "Confirm")) !== "Approve") throw new Error("approve enabled");
// Submitting change request, including fresh retry on session_unknown
(async () => {
  const calls = [];
  let failOnce = true;
  global.fetch = (route, init) => {
    const body = JSON.parse(init.body);
    calls.push([route, body]);
    if (failOnce) {
      failOnce = false;
      return Promise.resolve({ ok: false, status: 409, json: () => Promise.resolve({ ok: false, error: { code: "session_unknown", message: "no session" } }) });
    }
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ ok: true, data: {} }) });
  };
  global.poll = () => {};
  const ch = change();
  const res = await submitChangeRequest(ch, "fewer tasks\nplease");
  if (!res.ok) throw new Error("expected ok after fresh retry: " + JSON.stringify(res));
  if (calls.length !== 2) throw new Error("expected 2 calls (initial + fresh retry): " + JSON.stringify(calls));
  if (calls[0][1].fresh || !calls[1][1].fresh) throw new Error("expected fresh: true on retry: " + JSON.stringify(calls));
  if (calls[1][0] !== "api/changes/request-changes" || calls[1][1].change !== "CHG-0012" || calls[1][1].text !== "fewer tasks\nplease") {
    throw new Error(JSON.stringify(calls[1]));
  }
  if (!ui.changes["CHG-0012"] || !ui.changes["CHG-0012"].sent) throw new Error("not marked sent");
})().catch((e) => { console.error(e); process.exit(1); });
