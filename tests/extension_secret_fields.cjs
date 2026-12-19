// Runs extension/background.js pageState against a fake page: what is typed into a password, card or one-time-code field
// must not appear in the state the AI (or an MCP client) is given, as a value or as the field's name.
const vm = require("vm"), fs = require("fs"), path = require("path"), assert = require("assert");
const noop = { addListener() {}, removeListener() {}, create() {} };
const chrome = {
  runtime: { getManifest: () => ({ version: "0" }), onStartup: noop, onInstalled: noop, reload() {} },
  alarms: { create() {}, onAlarm: noop },
  windows: { onFocusChanged: noop, onCreated: noop, onRemoved: noop, WINDOW_ID_NONE: -1 },
  tabs: { onUpdated: noop },
};
function field(attrs, value) {
  const a = Object.assign({}, attrs);
  return {
    tagName: "INPUT", type: a.type || "text", name: a.name || "", id: a.id || "", value, innerText: "", disabled: false, parentElement: null,
    getAttribute: k => (k in a ? a[k] : null), setAttribute() {}, closest: () => null, querySelector: () => null,
    getBoundingClientRect: () => ({ left: 10, top: 10, width: 100, height: 20, bottom: 30, right: 110 }),
  };
}
const els = [
  field({ type: "password" }, "Tr0ub4dor&3"),                                  // no label at all: used to be named by its value
  field({ type: "text", autocomplete: "cc-number", placeholder: "Card" }, "4111111111111111"),
  field({ type: "text", autocomplete: "one-time-code" }, "482913"),
  field({ type: "text", name: "cvv" }, "123"),
  field({ type: "search", placeholder: "Search" }, "cats"),
];
const document = {
  querySelectorAll: sel => (sel.startsWith("a[href]") ? els : []),
  querySelector: () => null, body: null, activeElement: null, title: "t", documentElement: { scrollHeight: 100 },
  createTreeWalker: () => ({ nextNode: () => null }),
};
const ctx = vm.createContext({ chrome, WebSocket: class { static OPEN = 1; static CONNECTING = 0; }, setTimeout, clearTimeout, console,
  document, getComputedStyle: () => ({ visibility: "visible", display: "block", opacity: "1" }), innerWidth: 1000, innerHeight: 800,
  outerWidth: 1000, outerHeight: 900, scrollY: 0, devicePixelRatio: 1, getSelection: () => ({ toString: () => "" }), NodeFilter: { SHOW_TEXT: 4 } });
vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "extension", "background.js"), "utf8"), ctx);
const state = vm.runInContext("pageState", ctx)(50);
const blob = JSON.stringify(state);
for (const leak of ["Tr0ub4dor", "4111111111111111", "482913", '"123"']) assert(!blob.includes(leak), "leaked " + leak + ": " + blob);
const by = n => state.elements.find(e => e.n === n);
assert.strictEqual(by(1).secret, true);
assert.strictEqual(by(1).value, "");
assert.strictEqual(by(1).name, "secret field");
assert(by(2).secret && by(3).secret && by(4).secret, "card, code and cvv fields are marked");
assert.strictEqual(by(5).value, "cats", "an ordinary field still reports its value");
assert(!by(5).secret);
console.log("ok");
