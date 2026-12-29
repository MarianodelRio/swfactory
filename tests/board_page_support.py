"""Shared Node.js page harness for board UI tests."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from swfactory.board import page as board_page

# A minimal DOM, to run the page's script in Node.
PAGE_DOM = """
const mkCard = (state, button = null, notify = false) =>
  ({ state, state_msg: null, cause: null, cause_msg: null, button, notify });
class Node {}
class Element extends Node {
  constructor(tag) { super(); this.tag = tag.toUpperCase(); this.attrs = {}; this.style = {}; this.children = []; }
  set className(v) { this.attrs.class = v; }
  get className() { return this.attrs.class || ""; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  append(...nodes) {
    for (const n of nodes.flat(Infinity)) {
      if (n !== null && n !== undefined && n !== false) this.children.push(n);
    }
  }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  get lastChild() { return this.children[this.children.length - 1]; }
  addEventListener() {}
  get textContent() { return this.children.map((c) => typeof c === "string" ? c : c.textContent).join(""); }
}
global.setInterval = () => 1;
global.setTimeout = () => 1;
global.clearTimeout = () => {};
global.window = { matchMedia: () => ({ matches: false, addEventListener: () => {} }), addEventListener: () => {} };
global.document = {
  documentElement: { dataset: { theme: "light" } },
  body: { classList: { toggle: () => {}, add: () => {}, remove: () => {} } },
  getElementById: () => new Element("div"),
  querySelectorAll: () => [],
  createElement: (t) => new Element(t),
  createElementNS: (_ns, t) => new Element(t),
  createTextNode: (t) => String(t),
  addEventListener: () => {},
};
global.SYSTEM_DARK = { matches: false, addEventListener: () => {} };
global.THEME_KEY = "swfactory.theme";
global.savedTheme = () => null;
global.localStorage = { getItem: () => null, setItem: () => {} };
global.location = { hash: "" };
global.history = { replaceState: () => {} };
global.requestAnimationFrame = () => 1;
global.fetch = () => Promise.resolve({ ok: true, status: 304 });
"""

_RUNNER_JS = """
const fs = require("node:fs"), vm = require("node:vm");
const pageScript = new vm.Script(fs.readFileSync(process.argv[2], "utf8"));
const cases = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
(async () => {
  const results = {};
  for (const [name, code] of cases) {
    const sandbox = {
      console, setImmediate, clearImmediate, queueMicrotask, structuredClone,
      AbortController, AbortSignal, atob, btoa, URL, URLSearchParams, TextEncoder, TextDecoder,
      process: { exit: (c = 0) => { if (c) throw new Error("process.exit(" + c + ")"); } },
    };
    sandbox.global = sandbox;
    const ctx = vm.createContext(sandbox);
    try {
      pageScript.runInContext(ctx);
      await new vm.Script("(async () => {\\n" + code + "\\n})()").runInContext(ctx);
      results[name] = null;
    } catch (err) {
      results[name] = String(err && err.stack ? err.stack : err);
    }
  }
  process.stdout.write(JSON.stringify(results));
})();
"""


def run_page_batch(tmp_path: Path, cases: list[tuple[str, str]], token: str = "") -> dict[str, str | None]:
    """Run `cases` (list of (name, js_code)) in one Node process using isolated VM contexts."""
    if not shutil.which("node"):
        pytest.skip("needs node")
    script = board_page.page(token=token).split("<script>")[2].split("</script>")[0]
    page_file = tmp_path / "page_bundle.js"
    page_file.write_text(PAGE_DOM + script, encoding="utf-8")
    cases_file = tmp_path / "cases.json"
    cases_file.write_text(json.dumps(cases), encoding="utf-8")
    runner = tmp_path / "runner.js"
    runner.write_text(_RUNNER_JS, encoding="utf-8")
    done = subprocess.run(
        ["node", str(runner), str(page_file), str(cases_file)],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def run_page(tmp_path: Path, checks: str, token: str = "") -> None:
    """Run `checks` (JavaScript) after the page's script; they throw when something is wrong."""
    if not shutil.which("node"):
        pytest.skip("needs node")
    script = board_page.page(token=token).split("<script>")[2].split("</script>")[0]
    file = tmp_path / "page.js"
    file.write_text(PAGE_DOM + script + checks, encoding="utf-8")
    done = subprocess.run(["node", str(file)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
