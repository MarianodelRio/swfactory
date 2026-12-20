(async () => {
  const calls = [];
  global.fetch = (route, init) => { calls.push([route, JSON.parse(init.body)]); return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ ok: true, data: {} }) }); };
  global.poll = () => {};
  ui.reply.r1 = { text: "use the second\nplease" };
  await sendReply(agent());
  const [route, body] = calls[0];
  if (route !== "api/runs/reply" || body.run !== "r1" || body.kind !== "answer" || body.text !== "use the second\nplease" || body.expect.event_at !== "T1") throw new Error(JSON.stringify(calls));
  if (ui.reply.r1.text !== "" || ui.reply.r1.sent.excerpt !== "use the second please") throw new Error("not sent: " + JSON.stringify(ui.reply.r1));
  // a refusal keeps the text and says why
  global.fetch = () => Promise.resolve({ ok: false, status: 409, json: () => Promise.resolve({ ok: false, error: { code: "reply_stale", message: "moved on" } }) });
  ui.reply.r1 = { text: "again" };
  await sendReply(agent());
  if (ui.reply.r1.text !== "again" || ui.reply.r1.error.code !== "reply_stale" || ui.reply.r1.sent) throw new Error("refusal: " + JSON.stringify(ui.reply.r1));
  // too long or empty: nothing is sent
  calls.length = 0; global.fetch = () => { calls.push(1); return Promise.resolve({}); };
  ui.reply.r1 = { text: "   " }; await sendReply(agent());
  ui.reply.r1 = { text: "x".repeat(4001) }; await sendReply(agent());
  if (calls.length) throw new Error("sent what it should not");
})().catch((e) => { console.error(e); process.exit(1); });
