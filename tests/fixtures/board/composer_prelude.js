const agent = (more) => ({ run: "r1", role: "lead", provider: "claude", state: "asking", active: true, can_reply: true,
                           event_at: "T1", ...more });
const text = (node) => node ? node.textContent : "";
const find = (node, tag) => !node || typeof node === "string" ? [] : [node, ...node.children.flatMap((c) => find(c, tag))].filter((n) => n.tag === tag);
