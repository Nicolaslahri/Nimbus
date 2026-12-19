// extension/background.js security checks, run against a fake chrome and a tiny fake DOM:
//  - navigate only opens http(s) addresses (no javascript:, data:, file:, chrome:, view-source:, blob:)
//  - the page state sent to the model never carries what is typed in a password / card / code / seed field
//  - typing into a password or card field is refused
const vm = require("vm"), fs = require("fs"), path = require("path"), assert = require("assert");

const calls = [];
const noop = { addListener() {}, removeListener() {}, create() {} };
class El {
  constructor(tag, attrs = {}, rect = [0, 0, 100, 20]) {
    this.tagName = tag.toUpperCase(); this.attrs = attrs; this.rect = rect; this.type = attrs.type || "";
    this.value = attrs.value || ""; this.innerText = attrs.text || ""; this.id = attrs.id || ""; this.disabled = false;
    this.parentElement = null; this.isContentEditable = false; this.removed = [];
  }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  setAttribute(k, v) { this.attrs[k] = v; }
  removeAttribute(k) { delete this.attrs[k]; }
  getBoundingClientRect() { const [l, t, w, h] = this.rect; return { left: l, top: t, width: w, height: h, right: l + w, bottom: t + h }; }
  closest() { return null; }
  querySelector() { return null; }
  scrollIntoView() {}
  focus() {}
  dispatchEvent() { return true; }
}
const SECRET = "hunter2-correct-horse";
const fields = [
  new El("input", { type: "password", "aria-label": "Password", value: SECRET }, [10, 10, 100, 20]),
  new El("input", { type: "text", name: "cardnumber", placeholder: "Card number", value: "4111111111111111" }, [10, 40, 100, 20]),
  new El("input", { type: "text", autocomplete: "one-time-code", value: "834221" }, [10, 70, 100, 20]),
  new El("input", { type: "text", name: "seed_phrase", value: "abandon ability able about" }, [10, 100, 100, 20]),
  new El("input", { type: "password", value: SECRET }, [10, 130, 100, 20]),     // no label at all: the name used to fall back to the value
  new El("input", { type: "text", "aria-label": "Search", value: "cats" }, [10, 160, 100, 20]),
  new El("input", { type: "submit", value: "Send" }, [10, 190, 100, 20]),
];
const doc = {
  documentElement: new El("html"), body: new El("body"), activeElement: null,
  querySelectorAll(sel) { if (sel.startsWith("a[href]")) return fields; return []; },
  querySelector() { return null; },
  createTreeWalker() { return { nextNode() { return null; } }; },
};
const secrets = [SECRET, "4111111111111111", "834221", "abandon ability"];
const chrome = {
  runtime: { getManifest: () => ({ version: "0" }), onStartup: noop, onInstalled: noop, reload() {} },
  alarms: { create() {}, onAlarm: noop },
  windows: { onFocusChanged: noop, onCreated: noop, onRemoved: noop, WINDOW_ID_NONE: -1, getAll: async () => [{ id: 1, focused: true }] },
  tabs: {
    onUpdated: noop, query: async () => [{ id: 9, active: true, windowId: 1, url: "https://x.test/", title: "x" }],
    create: async (o) => { calls.push(["create", o.url]); return { id: 50 }; },
    update: async (id, o) => { calls.push(["update", o.url]); },
    get: async () => ({ status: "complete" }),
  },
  scripting: { executeScript: async ({ func, args }) => [{ result: await func(...args) }] },
};
const ctx = vm.createContext({
  chrome, WebSocket: class { static OPEN = 1; static CONNECTING = 0; }, console, setTimeout, clearTimeout,
  document: doc, location: { href: "https://x.test/" }, innerWidth: 1000, innerHeight: 700, outerWidth: 1000, outerHeight: 800, scrollY: 0, devicePixelRatio: 1,
  getComputedStyle: () => ({ visibility: "visible", display: "block", opacity: "1" }),
  getSelection: () => ({ toString: () => "" }), NodeFilter: { SHOW_TEXT: 4 }, Event: class { constructor(t) { this.type = t; } },
  HTMLInputElement: { prototype: { value: "" } }, HTMLTextAreaElement: { prototype: { value: "" } },
});
vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "extension", "background.js"), "utf8"), ctx);
vm.runInContext('Object.defineProperty(HTMLInputElement.prototype, "value", { set(v) { this._v = v; }, get() { return this._v; } })', ctx);
const handle = vm.runInContext("handle", ctx);

(async () => {
  // ---- navigation
  const bad = ["javascript:alert(1)", "JaVaScRiPt:alert(1)", "  javascript:alert(1)", "data:text/html,<script>1</script>", "file:///etc/passwd",
    "chrome://settings/passwords", "view-source:https://a.test", "blob:https://a.test/x", "ftp://a.test", "about:srcdoc", "", "   ",
    "https://a.test/\u0000x", "chrome-extension://abc/page.html"];
  for (const u of bad) {
    await assert.rejects(handle({ op: "navigate", url: u, newTab: false }), /blocked/, "must refuse " + JSON.stringify(u));
    await assert.rejects(handle({ op: "navigate", url: u, newTab: true, windowId: 1 }), /blocked/, "must refuse (new tab) " + JSON.stringify(u));
  }
  assert.strictEqual(calls.length, 0, "a refused address never reaches chrome.tabs");
  const good = [["youtube.com", "https://youtube.com"], ["https://a.test/x?q=1", "https://a.test/x?q=1"], ["http://a.test", "http://a.test"],
    ["localhost:3000", "https://localhost:3000"], ["a.test:8080/x", "https://a.test:8080/x"], ["about:blank", "about:blank"],
    ["//a.test/x", "https://a.test/x"], ["a.test/path?x=a:b", "https://a.test/path?x=a:b"]];
  for (const [inp, out] of good) {
    calls.length = 0;
    await handle({ op: "navigate", url: inp, newTab: false }).catch(e => { throw new Error(inp + " -> " + e.message); });
    assert.strictEqual(calls[0][1], out, inp);
  }

  // ---- page state never carries a secret
  const r = await handle({ op: "state", max: 50 });
  const dump = JSON.stringify(r);
  for (const s of secrets) assert(!dump.includes(s), "secret leaked into the page state: " + s);
  const els = r.page.elements;
  assert.strictEqual(els.filter(e => e.secret).length >= 4, true, "secret fields are marked");
  const search = els.find(e => e.name === "Search");
  assert.strictEqual(search.value, "cats", "an ordinary field still shows its value");
  assert(els.find(e => e.name === "Send"), "a submit button is still named by its value");

  // ---- highlight / probe never name a field by its secret
  doc.querySelectorAll = (sel) => { const m = /^\[data-ffn="(\d+)"\]$/.exec(sel); return m ? fields.filter(f => f.attrs["data-ffn"] === m[1]) : []; };
  doc.getElementById = () => null; doc.documentElement.appendChild = () => {};
  doc.querySelector = (sel) => doc.querySelectorAll(sel)[0] || null;
  for (const n of [5]) {   // the unlabeled password field
    const p = await handle({ op: "probe", n });
    assert(!JSON.stringify(p).includes(SECRET), "probe leaks the value");
  }

  // ---- typing into a password / card field is refused; a normal field works
  fields.forEach((f, i) => { f.attrs["data-ffn"] = String(i + 1); f.focus = () => {}; f.setAttribute("data-ffn", String(i + 1)); });
  await assert.rejects(handle({ op: "type", n: 1, text: "x" }), /password or card/);
  await assert.rejects(handle({ op: "type", n: 3, text: "123456" }), /password or card/);
  const ok = await handle({ op: "type", n: 6, text: "dogs" });
  assert.strictEqual(ok.typed, 4);
  console.log("ok");
})().catch(e => { console.error(e); process.exit(1); });
