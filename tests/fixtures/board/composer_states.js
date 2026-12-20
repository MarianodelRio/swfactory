const box = replyBox(agent());
if (!find(box, "TEXTAREA").length || !text(box).includes("Ctrl+Enter sends · Enter adds a line")) throw new Error("no composer: " + text(box));
if (find(box, "TEXTAREA")[0].attrs.placeholder !== "Reply to Claude…") throw new Error("placeholder");
if (!replyBox(agent({ state: "idle" })) ) throw new Error("idle lead gets one");
if (replyBox(agent({ can_reply: false }))) throw new Error("no composer when it cannot be answered");
if (replyBox(agent({ role: "reviewer" }))) throw new Error("reviewers are not answered");
if (replyBox(agent({ state: "working", can_reply: false }))) throw new Error("a card has no box for a working agent");
const busy = replyBox(agent({ state: "working", can_reply: false }), { busy: true });
if (!("disabled" in find(busy, "TEXTAREA")[0].attrs) || !find(busy, "TEXTAREA")[0].attrs.placeholder.includes("Claude is working — wait until it finishes its turn")) throw new Error("busy box");
const permission = replyBox(agent({ state: "waiting", can_reply: false }));
if (!text(permission).includes("the board cannot approve permissions") || find(permission, "TEXTAREA").length) throw new Error("permission: " + text(permission));
// sent: the excerpt stays while the question is the same, then a new turn clears it
ui.reply.r1 = { text: "", sent: { at: "T1", excerpt: "the second one" } };
let sent = replyBox(agent({ state: "starting", can_reply: false }));
if (!text(sent).includes("Sent · Claude is reading") || !text(sent).includes("the second one")) throw new Error("sent: " + text(sent));
if (!text(replyBox(agent())).includes("Sent · Claude is reading")) throw new Error("same question still shows sent");
if (find(replyBox(agent({ event_at: "T2" })), "TEXTAREA").length !== 1 || ui.reply.r1.sent) throw new Error("new turn, new composer");
// an old question
ui.reply.r1 = { text: "x", error: { at: "T1", code: "reply_stale", message: "m" } };
if (!text(replyBox(agent())).includes("This question is no longer open — the agent already moved on")) throw new Error("stale");
if (text(replyBox(agent({ event_at: "T2" }))).includes("no longer open")) throw new Error("stale shown for a newer question");
ui.reply.r1 = { text: "x", error: { at: "T1", code: "reply_unsafe", message: "this text cannot be passed" } };
if (!text(replyBox(agent())).includes("this text cannot be passed")) throw new Error("server message");
// an ended designer: only where the caller offers it
const ended = agent({ role: "designer", state: "ended", active: false });
if (replyBox(ended)) throw new Error("ended: not offered by default");
if (!find(replyBox(ended, { any: true }), "TEXTAREA").length) throw new Error("ended designer can be messaged");
