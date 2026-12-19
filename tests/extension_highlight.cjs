// Runs extension/background.js against a fake chrome and a tiny fake DOM and checks the review-pause ops:
// highlight draws one overlay, unhighlight removes it, a timer removes it by itself, probe only reads,
// and none of them dispatches an event to the page.
const vm = require("vm"), fs = require("fs"), path = require("path"), assert = require("assert");

const timers = [], rafs = [];
let dispatched = 0, scrolled = [];
class El {
  constructor(tag, attrs = {}, rect = [0, 0, 0, 0]) {
    this.tagName = tag.toUpperCase(); this.attrs = attrs; this.rect = rect; this.children = []; this.parent = null;
    this.style = { cssText: "" }; this.innerText = attrs.text || ""; this.id = attrs.id || ""; this.disabled = !!attrs.disabled; this.value = "";
    this.textContent = "";
  }
  get isConnected() { let e = this; while (e.parent) e = e.parent; return e === doc.documentElement; }
  appendChild(c) { c.parent = this; this.children.push(c); return c; }
  remove() { if (this.parent) { this.parent.children = this.parent.children.filter(x => x !== this); this.parent = null; } }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  getBoundingClientRect() { const [l, t, w, h] = this.rect; return { left: l, top: t, width: w, height: h, right: l + w, bottom: t + h }; }
  scrollIntoView(o) { scrolled.push(o); }
  dispatchEvent() { dispatched++; return true; }
  click() { dispatched++; }
  all() { return this.children.flatMap(c => [c, ...c.all()]); }
}
const doc = { documentElement: new El("html") };
doc.createElement = (t) => new El(t);
doc.getElementById = (id) => doc.documentElement.all().find(e => e.id === id) || null;
doc.querySelector = (sel) => doc.querySelectorAll(sel)[0] || null;
doc.querySelectorAll = (sel) => {
  const m = /^\[data-ffn="(\d+)"\]$/.exec(sel);
  if (m) return doc.documentElement.all().filter(e => e.attrs["data-ffn"] === m[1]);
  if (sel.startsWith(".")) return doc.documentElement.all().filter(e => (e.attrs.class || "") === sel.slice(1));
  return [];
};
const send = new El("button", { "data-ffn": "7", text: "Send", class: "sendbtn" }, [300, 400, 100, 40]);
const gone = new El("button", { "data-ffn": "9", text: "Discard", disabled: true, "aria-label": "Discard" }, [300, 460, 100, 40]);
doc.documentElement.appendChild(send); doc.documentElement.appendChild(gone);

const noop = { addListener() {}, removeListener() {}, create() {} };
const chrome = {
  runtime: { getManifest: () => ({ version: "0" }), onStartup: noop, onInstalled: noop, reload() {} },
  alarms: { create() {}, onAlarm: noop },
  windows: { onFocusChanged: noop, onCreated: noop, onRemoved: noop, WINDOW_ID_NONE: -1, getAll: async () => [] },
  tabs: { onUpdated: noop, query: async () => [{ id: 9, active: true, windowId: 1 }], get: async () => ({ status: "complete" }) },
  scripting: { executeScript: async ({ func, args }) => [{ result: await func(...args) }] },
};
const ctx = vm.createContext({
  chrome, WebSocket: class { static OPEN = 1; static CONNECTING = 0; }, console,
  setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; }, clearTimeout() {},
  requestAnimationFrame: (fn) => { rafs.push(fn); return rafs.length; },
  document: doc, innerWidth: 1000, innerHeight: 700, location: { href: "https://mail.example.com/compose" },
});
vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "extension", "background.js"), "utf8"), ctx);
const handle = vm.runInContext("handle", ctx);
const overlays = () => doc.documentElement.all().filter(e => e.id === "__nimbus_review");

(async () => {
  // highlight by number
  let r = await handle({ op: "highlight", n: 7, seconds: 5 });
  assert.strictEqual(r.exists, true);
  assert.deepStrictEqual(Array.from(r.rect), [300, 400, 100, 40]);
  assert.strictEqual(r.name, "Send");
  assert.deepStrictEqual(Array.from(r.viewport), [1000, 700]);
  assert.strictEqual(overlays().length, 1, "exactly one overlay");
  const ov = overlays()[0];
  assert(/pointer-events:none/.test(ov.style.cssText), "overlay must not take clicks");
  assert(/z-index:2147483647/.test(ov.style.cssText));
  assert(/#83e4fa/.test(ov.style.cssText), "design token cyan");
  assert(/border-radius:10px/.test(ov.style.cssText));
  assert.strictEqual(ov.children[0].textContent, "Nimbus is about to click this");
  assert.strictEqual(JSON.stringify(scrolled[0]), JSON.stringify({ block: "center", inline: "center" }));
  assert.strictEqual(ov.style.left, "296px", "ring sits 4 px outside the control");
  assert.strictEqual(dispatched, 0, "the ring never dispatches an event");

  // it follows the element
  send.rect = [300, 300, 100, 40];
  rafs.splice(0).forEach(f => f());
  assert.strictEqual(ov.style.top, "296px");
  send.rect = [300, 660, 100, 40];     // near the bottom: the caption goes above
  rafs.splice(0).forEach(f => f());
  assert(ov.children[0].style.bottom.includes("100%"));

  // a second highlight replaces the first
  await handle({ op: "highlight", selector: ".sendbtn", seconds: 3, label: "Sending to Rahul" });
  assert.strictEqual(overlays().length, 1);
  assert.strictEqual(overlays()[0].children[0].textContent, "Sending to Rahul");

  // auto-removal timer (seconds + 2) so a crash cannot leave it stuck
  const t = timers[timers.length - 1];
  assert.strictEqual(t.ms, 5000);
  t.fn();
  assert.strictEqual(overlays().length, 0, "timer removes the ring");

  // unhighlight
  await handle({ op: "highlight", n: 7, seconds: 5 });
  assert.strictEqual((await handle({ op: "unhighlight" })).removed, true);
  assert.strictEqual(overlays().length, 0);
  assert.strictEqual((await handle({ op: "unhighlight" })).removed, false, "second call is harmless");

  // missing element
  r = await handle({ op: "highlight", n: 99, seconds: 5 });
  assert.strictEqual(r.exists, false);
  assert.strictEqual(overlays().length, 0);

  // probe reads only
  scrolled = [];
  r = await handle({ op: "probe", n: 7 });
  assert.deepStrictEqual({ exists: r.exists, name: r.name, disabled: r.disabled }, { exists: true, name: "Send", disabled: false });
  assert.deepStrictEqual(Array.from(r.rect), [300, 660, 100, 40]);
  assert.strictEqual(r.url, "https://mail.example.com/compose");
  assert.strictEqual((await handle({ op: "probe", n: 9 })).disabled, true);
  assert.strictEqual((await handle({ op: "probe", n: 123 })).exists, false);
  assert.strictEqual((await handle({ op: "probe", selector: ".sendbtn" })).exists, true);
  assert.strictEqual(scrolled.length, 0, "probe never scrolls");
  assert.strictEqual(overlays().length, 0, "probe never draws");
  assert.strictEqual(dispatched, 0, "no op dispatched an event or clicked");
  console.log("ok");
})().catch(e => { console.error(e); process.exit(1); });
