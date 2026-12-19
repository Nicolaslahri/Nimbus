// pageState (extension/background.js) against a stub DOM: the change tracker, "unchanged" replies and settle.
const fs = require("fs"), path = require("path"), assert = require("assert");
const src = fs.readFileSync(path.join(__dirname, "..", "extension", "background.js"), "utf8");
const start = src.indexOf("async function pageState("), end = src.indexOf("function pageClick(");
assert(start > 0 && end > start, "pageState not found");

function makeEnv() {
  const listeners = {}, attrs = new Map();
  const el = { tagName: "A", disabled: false, getAttribute: (k) => ({ "aria-label": "Home" }[k] || null),
    setAttribute: (k, v) => attrs.set(k, v), removeAttribute: () => {}, innerText: "Home", value: "", parentElement: null, closest: () => null, querySelector: () => null,
    getBoundingClientRect: () => ({ left: 1, top: 2, width: 50, height: 20, bottom: 22, right: 51 }) };
  const env = {
    scans: 0, el, listeners, obsCb: null,
    document: { documentElement: { scrollHeight: 999 }, activeElement: null, body: {}, querySelector: () => null,
      createTreeWalker: () => ({ nextNode: () => null }),
      querySelectorAll(sel) { if (sel.startsWith("[data-ffn]") || sel === "video" || sel.startsWith("textarea")) return []; env.scans++; return [el]; } },
    NodeFilter: { SHOW_TEXT: 4 }, getSelection: () => ({ toString: () => "" }),
    MutationObserver: class { constructor(cb) { env.obsCb = cb; } observe() {} takeRecords() { return []; } },
    addEventListener: (ev, fn) => { listeners[ev] = fn; },
    getComputedStyle: () => ({ visibility: "visible", display: "block", opacity: "1" }),
    performance, setTimeout, Math, scrollX: 0, scrollY: 0, innerWidth: 1280, innerHeight: 800, outerWidth: 1280, outerHeight: 880,
    devicePixelRatio: 1, location: { href: "https://x.test/" }, globalThis: null,
  };
  env.globalThis = env;
  return env;
}
function load(env) {
  const names = Object.keys(env);
  return new Function(...names, src.slice(start, end) + "\nreturn pageState;")(...names.map(k => env[k]));
}

(async () => {
  const env = makeEnv(), pageState = load(env);
  const a = await pageState(120, null, 0);
  assert(a.key && a.elements.length === 1 && a.elements[0].name === "Home", "first read is full");
  const b = await pageState(120, a.key, 0);
  assert.deepStrictEqual(b, { unchanged: true, key: a.key }, "same key -> unchanged");
  assert.strictEqual(env.scans, 1, "no rescan when unchanged");
  env.obsCb();                                  // a DOM mutation
  const c = await pageState(120, a.key, 0);
  assert(c.elements && c.key !== a.key && env.scans === 2, "mutation -> full read, new key");
  env.scrollY = 300; env.listeners.scroll();     // scroll
  const d = await pageState(120, c.key, 0);
  assert(d.elements && d.key !== c.key, "scroll -> full read");
  const e = await pageState(50, d.key, 0);
  assert(e.elements, "different max -> full read");
  // settle: waits until the DOM has been quiet for `settle` ms
  await new Promise(r => setTimeout(r, 80));
  const t0 = performance.now();
  const f = await pageState(50, e.key, 60);
  assert(f.unchanged && performance.now() - t0 < 40, "already quiet -> no wait");
  env.obsCb();
  const t1 = performance.now();
  await pageState(50, e.key, 60);
  const waited = performance.now() - t1;
  assert(waited >= 50 && waited < 400, "settle waits for quiet: " + waited);
  console.log("bridge_page_state ok");
})().catch(e => { console.error(e); process.exit(1); });
