{
const task = { id: "CHG-1.1", notes: [{ text: "use UTC", read: false }, { text: "old", read: true }] };
const working = agent({ state: "working", can_reply: false });
// working: one box that saves a note, and says so before sending
let box = messageLeadBox(working, task);
if (find(box, "TEXTAREA").length !== 1 || !text(box).includes("It is working: it will read this at its next checkpoint")) throw new Error("working: " + text(box));
if (find(box, "TEXTAREA")[0].attrs.placeholder !== "Message the lead…" || "disabled" in find(box, "TEXTAREA")[0].attrs) throw new Error("textarea");
if (!text(box).includes("Waiting for it to read: use UTC") || text(box).includes("old")) throw new Error("pending notes: " + text(box));
// asking or idle: the same box sends a reply
for (const state of ["asking", "idle"]) {
  box = messageLeadBox(agent({ state }), task);
  if (find(box, "TEXTAREA").length !== 1 || text(box).includes("next checkpoint") || !text(box).includes("Ctrl+Enter sends")) throw new Error(state + ": " + text(box));
}
// a permission: the terminal, no box
box = messageLeadBox(agent({ state: "waiting", can_reply: false }), task);
if (find(box, "TEXTAREA").length || !text(box).includes("Answer it there")) throw new Error("permission: " + text(box));
// no lead running, or not a lead: nothing
if (messageLeadBox(agent({ state: "ended", active: false, can_reply: false }), task)) throw new Error("stopped lead");
if (messageLeadBox(agent({ role: "reviewer", state: "working" }), task)) throw new Error("reviewer");
(async () => {
  const calls = [];
  global.fetch = (route, init) => { calls.push([route, JSON.parse(init.body)]); return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ ok: true, data: {} }) }); };
  global.poll = () => {};
  ui.note[task.id] = { text: "   " }; await sendNote(task);
  ui.note[task.id] = { text: "x".repeat(4001) }; await sendNote(task);
  if (calls.length || !ui.note[task.id].error) throw new Error("sent what it should not");
  ui.note[task.id] = { text: "use UTC\nfor dates" }; await sendNote(task);
  const [route, body] = calls[0];
  if (route !== "api/tasks/note" || body.task !== "CHG-1.1" || body.text !== "use UTC\nfor dates" || calls.length !== 1) throw new Error(JSON.stringify(calls));
  const st = ui.note[task.id];
  if (st.text !== "" || st.saved.excerpt !== "use UTC for dates") throw new Error("not saved: " + JSON.stringify(st));
  if (!text(messageLeadBox(working, task)).includes("Note saved · it will read it at its next checkpoint")) throw new Error("saved message");
  // a refusal keeps the text and says why
  global.fetch = () => Promise.resolve({ ok: false, status: 400, json: () => Promise.resolve({ ok: false, error: { code: "usage_error", message: "the text is empty" } }) });
  ui.note[task.id] = { text: "again" }; await sendNote(task);
  if (ui.note[task.id].text !== "again" || ui.note[task.id].error !== "the text is empty") throw new Error("refusal");
})().catch((e) => { console.error(e); process.exit(1); });
}
