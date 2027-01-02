from __future__ import annotations

import pytest
from test_board import run_page


@pytest.mark.integration
def test_card_motion_flip_and_reduced_motion(tmp_path) -> None:
    run_page(tmp_path, r"""(() => {
const assert = (cond, msg) => { if (!cond) throw new Error(msg); };
const assertEq = (got, want, msg) => {
  if (JSON.stringify(got) !== JSON.stringify(want)) {
    throw new Error(`${msg}: expected ${JSON.stringify(want)}, got ${JSON.stringify(got)}`);
  }
};

// Upgrade PAGE_DOM with persistent elements, querySelectorAll, dataset, rects, and animate().
const byId = new Map();
const getEl = (id) => {
  if (!byId.has(id)) {
    const el = new Element("div");
    el.attrs.id = id;
    byId.set(id, el);
  }
  return byId.get(id);
};
document.getElementById = getEl;

const rects = new Map();
let pendingRects = null;
const setNextRects = (entries) => { pendingRects = entries; };
const mainEl = getEl("main");
const origReplace = mainEl.replaceChildren.bind(mainEl);
mainEl.replaceChildren = (...nodes) => {
  if (pendingRects) {
    for (const [k, v] of pendingRects) rects.set(k, v);
    pendingRects = null;
  }
  return origReplace(...nodes);
};
const animations = [];
let reducedMotion = false;
window.matchMedia = (q) => ({
  matches: q.includes("prefers-reduced-motion") ? reducedMotion : false,
  addEventListener: () => {},
});

Object.defineProperty(Element.prototype, "dataset", {
  get() {
    const out = {};
    for (const [k, v] of Object.entries(this.attrs)) {
      if (k.startsWith("data-")) {
        const camel = k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
        out[camel] = v;
      }
    }
    return out;
  },
});
Element.prototype.getAttribute = function (k) {
  return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null;
};
Element.prototype.contains = function (other) {
  if (other === this) return true;
  for (const c of this.children) {
    if (c instanceof Element && c.contains(other)) return true;
  }
  return false;
};
const matchesSelector = (el, sel) => {
  return sel.split(",").some((part) => {
    const m = part.trim().match(/^\[data-key\^="([^"]+)"\]$/);
    if (m) return (el.attrs["data-key"] || "").startsWith(m[1]);
    if (part.trim() === "[data-key]") return "data-key" in el.attrs;
    if (part.trim() === "[id]") return "id" in el.attrs;
    return false;
  });
};
Element.prototype.querySelectorAll = function (sel) {
  const out = [];
  const walk = (node) => {
    for (const c of node.children) {
      if (!(c instanceof Element)) continue;
      if (matchesSelector(c, sel)) out.push(c);
      walk(c);
    }
  };
  walk(this);
  return out;
};
Element.prototype.getBoundingClientRect = function () {
  rectReads += 1;
  const key = this.attrs["data-key"];
  return (key && rects.get(key)) || { left: 0, top: 0, width: 200, height: 100 };
};
let rectReads = 0;
Element.prototype.animate = function (keyframes, options) {
  animations.push({ key: this.attrs["data-key"], keyframes, options });
  return { cancel() {} };
};
Element.prototype.addEventListener = function (type, fn) {
  if (!this._listeners) this._listeners = {};
  (this._listeners[type] = this._listeners[type] || []).push(fn);
};
Element.prototype.dispatch = function (type, event = {}) {
  for (const fn of (this._listeners && this._listeners[type]) || []) fn(event);
};
Element.prototype.showModal = function () { this.open = true; };
Element.prototype.close = function () { this.open = false; };
Element.prototype.querySelector = function () { return null; };
Element.prototype.classList = { add: () => {}, remove: () => {}, toggle: () => {} };
Element.prototype.cloneNode = function () { return new Element(this.tag); };

// Seed board data and render Development view.
const shownCard = { state: "Working", state_msg: null, cause: null, cause_msg: null, button: null, notify: false };
const withCard = (items) => items.map((item) => ({ ...item, card: shownCard }));
const makeData = (tasks, changes = [], rejected = []) => ({
  repo: "demo",
  base: "main",
  counts: { planning: 0, development: 0 },
  providers: { installed: ["claude"], agent: "claude", reviewer: "claude" },
  groups: [],
  ideas: [],
  changes: withCard(changes),
  rejected,
  tasks: withCard(tasks),
  quick: [],
});

use(makeData([
  { id: "T-1", change: "CHG-1", title: "First", column: "todo", state: "ready" },
  { id: "T-2", change: "CHG-1", title: "Second", column: "todo", state: "ready" },
]));
ui.view = "development";
rects.set("card:T-1", { left: 10, top: 20, width: 200, height: 100 });
rects.set("card:T-2", { left: 10, top: 140, width: 200, height: 100 });
renderNow();
assertEq(animations.length, 0, "initial render does not animate");

// 1. Move T-1, keep T-2, add T-3.
use(makeData([
  { id: "T-1", change: "CHG-1", title: "First", column: "in_progress", state: "in_progress" },
  { id: "T-2", change: "CHG-1", title: "Second", column: "todo", state: "ready" },
  { id: "T-3", change: "CHG-1", title: "Third", column: "todo", state: "ready" },
]));
setNextRects([
  ["card:T-1", { left: 260, top: 20, width: 200, height: 100 }],
  ["card:T-3", { left: 10, top: 260, width: 200, height: 100 }],
]);
renderNow();
assertEq(animations.length, 1, "only moved card animates");
assertEq(animations[0].key, "card:T-1", "moved card key");
assertEq(animations[0].keyframes, [{ transform: "translate(-250px, 0px)" }, { transform: "none" }], "FLIP transform");
assertEq(animations[0].options.duration, 300, "duration");
assertEq(animations[0].options.easing, "ease-out", "easing");

// 2. Reduced motion -> no animation.
animations.length = 0;
reducedMotion = true;
setNextRects([["card:T-1", { left: 500, top: 20, width: 200, height: 100 }]]);
renderNow();
assertEq(animations.length, 0, "reduced motion suppresses animation");
reducedMotion = false;

// 3. View change does not animate, unchanged Planning order skips layout flushes, and Planning order change animates.
animations.length = 0;
use(makeData(
  [{ id: "T-1", change: "CHG-1", title: "First", column: "planning", state: "ready" }],
  [{ id: "CHG-1", title: "Feature", phase: "ready", tasks: ["T-1"] }],
  [{ id: "CHG-2", title: "Old", reason: "No", rejected_at: "2026-12-20T00:00:00Z" }],
));
ui.open.add("CHG-1");
ui.open.add("rejected");
ui.view = "planning";
rects.set("feat:CHG-1", { left: 20, top: 50, width: 600, height: 40 });
rects.set("trow:T-1", { left: 40, top: 100, width: 560, height: 32 });
rects.set("rejected:CHG-2", { left: 20, top: 200, width: 600, height: 40 });
renderNow();
assertEq(animations.length, 0, "tab switch does not animate");

rectReads = 0;
renderNow();
assertEq(rectReads, 0, "unchanged Planning order skips getBoundingClientRect");
assertEq(animations.length, 0, "unchanged Planning order does not animate");

use(makeData(
  [{ id: "T-1", change: "CHG-1", title: "First", column: "planning", state: "ready" }],
  [
    { id: "CHG-3", title: "New", phase: "awaiting_approval", tasks: [] },
    { id: "CHG-1", title: "Feature", phase: "approved", tasks: ["T-1"] },
  ],
  [{ id: "CHG-2", title: "Old", reason: "No", rejected_at: "2026-12-20T00:00:00Z" }],
));
setNextRects([
  ["feat:CHG-1", { left: 20, top: 90, width: 600, height: 40 }],
  ["trow:T-1", { left: 40, top: 140, width: 560, height: 32 }],
  ["rejected:CHG-2", { left: 20, top: 240, width: 600, height: 40 }],
]);
renderNow();
assertEq(animations.map((a) => a.key), ["feat:CHG-1", "trow:T-1", "rejected:CHG-2"], "planning cards animate");

// 4. Dropped card animates from where it was dropped, not from its old column.
animations.length = 0;
use(makeData([{ id: "T-1", change: "CHG-1", title: "First", column: "todo", state: "ready" }]));
ui.view = "development";
rects.set("card:T-1", { left: 10, top: 20, width: 200, height: 100 });
renderNow();
const cardEl = getEl("main").querySelectorAll('[data-key^="card:"]')[0];
// Find the in_progress column by walking children.
const findCol = (node, name) => {
  if (node.attrs && node.attrs["data-col"] === name) return node;
  for (const c of node.children || []) {
    if (c instanceof Element) { const hit = findCol(c, name); if (hit) return hit; }
  }
  return null;
};
const col = findCol(getEl("main"), "in_progress");
assert(col, "in_progress column exists");
cardEl.dispatch("dragstart", { clientX: 30, clientY: 40, dataTransfer: { setData: () => {} } });
col.dispatch("drop", { preventDefault: () => {}, clientX: 280, clientY: 100 });
ui.pending["start:T-1"] = true;
renderNow();
assertEq(animations.length, 0, "pending render before move does not animate");
delete ui.pending["start:T-1"];
use(makeData([{ id: "T-1", change: "CHG-1", title: "First", column: "in_progress", state: "in_progress" }]));
setNextRects([["card:T-1", { left: 260, top: 20, width: 200, height: 100 }]]);
renderNow();
assertEq(animations.length, 1, "dropped card animates once moved");
assertEq(
  animations[0].keyframes,
  [{ transform: "translate(0px, 60px)" }, { transform: "none" }],
  "starts from drop position"
);
})();""", token="tok")
