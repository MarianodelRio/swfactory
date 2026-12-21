const change = (more) => ({ id: "CHG-0012", phase: "awaiting_approval", revising: false, agent: agent({ role: "designer", state: "idle" }), ...more });
const buttons = (node) => find(node, "BUTTON").map((b) => text(b));
// the button sits next to Send only while the design waits for approval and nobody is revising it
let talk = designerTalk(change());
if (!buttons(talk).includes("Ask for changes") || !buttons(talk).includes("Send")) throw new Error("buttons: " + buttons(talk));
if (buttons(designerTalk(change({ phase: "in_design" }))).includes("Ask for changes")) throw new Error("only when awaiting approval");
if (buttons(designerTalk(change({ phase: "rejected" }))).includes("Ask for changes")) throw new Error("not when rejected");
talk = designerTalk(change({ revising: true }));
if (!text(talk).includes("Designer is revising…") || buttons(talk).includes("Ask for changes") || find(talk, "TEXTAREA").length) throw new Error("revising: " + text(talk));
// Approve is disabled while it revises
const approve = approveControl(change({ revising: true }), "Approve", "Confirm");
if (text(approve) !== "Designer is revising…" || !("disabled" in approve.attrs) || approve.attrs.disabled === null) throw new Error("approve: " + JSON.stringify(approve.attrs));
if (text(approveControl(change(), "Approve", "Confirm")) !== "Approve") throw new Error("approve enabled");
(async () => {
  const calls = [];
  global.fetch = (route, init) => { calls.push([route, JSON.parse(init.body)]); return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ ok: true, data: {} }) }); };
  global.poll = () => {};
  ui.reply.r1 = { text: "fewer tasks\nplease" };
  await sendReply(change().agent, change());
  const [route, body] = calls[0];
  if (route !== "api/changes/request-changes" || body.change !== "CHG-0012" || body.text !== "fewer tasks\nplease" || body.expect.event_at !== "T1" || "kind" in body) throw new Error(JSON.stringify(calls));
  if (ui.reply.r1.text !== "" || !ui.reply.r1.sent) throw new Error("not sent");
})().catch((e) => { console.error(e); process.exit(1); });
