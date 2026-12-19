// extension/background.js end to end: loaded into a vm with a fake chrome, a fake WebSocket wired to the real daemon
// module (bridge_auth.py, through a peer) and the page-side helpers running in real Chrome.
const vm = require("vm"), fs = require("fs"), path = require("path");
const { test, run, assert } = require("./lib.cjs");
const { Peer } = require("./harness/peer.cjs");
const { setup, FILL } = require("./harness/util.cjs");
const { sleep } = require("./harness/browser.cjs");
const EXT_DIR = path.join(__dirname, "..");
const EXT_ID = "abcdefghijklmnopabcdefghijklmnop";
const ORIGIN = "chrome-extension://" + EXT_ID;

(async () => {
  const env = await setup();
  const peer = new Peer();
  const token = "ab".repeat(32);

  // ---------------- the vm
  const sockets = [], storage = {}, runtimeListeners = [], tabsCalls = [];
  class FakeWS {
    static OPEN = 1; static CONNECTING = 0;
    constructor(url) { this.url = url; this.readyState = 1; this.sent = []; sockets.push(this); }
    send(d) { this.sent.push(JSON.parse(d)); }
    close() { if (this.readyState === 3) return; this.readyState = 3; if (this.onclose) this.onclose(); }
  }
  const real = env.browser.chromeApi();
  const noop = { addListener() {}, removeListener() {}, create() {} };
  const chrome = {
    runtime: { id: EXT_ID, getManifest: () => ({ version: "0.4.0" }), onStartup: noop, onInstalled: noop, reload() {}, onMessage: { addListener: (f) => runtimeListeners.push(f) },
      connectNative: () => { throw new Error("Specified native messaging host not found."); } },
    storage: { local: { get: async (k) => ({ [k]: storage[k] }), set: async (o) => Object.assign(storage, o), remove: async (k) => { delete storage[k]; } } },
    alarms: { create() {}, onAlarm: noop },
    windows: { onFocusChanged: noop, onCreated: noop, onRemoved: noop, WINDOW_ID_NONE: -1, getAll: async () => [], update: async () => {} },
    tabs: { onUpdated: noop, onRemoved: noop,
      query: async () => [{ id: 9, active: true, windowId: 1, url: "https://blinkit.test/", title: "t" }],
      create: async (o) => { tabsCalls.push(["create", o]); return { id: 50 }; },
      update: async (id, o) => { tabsCalls.push(["update", id, o]); }, get: async (id) => (id === 9 ? { status: "complete", url: "https://blinkit.test/" } : real.tabs.get(id)) },
    scripting: real.scripting,
  };
  const sandbox = { chrome, WebSocket: FakeWS, setTimeout, clearTimeout, console, TextEncoder, TextDecoder, URL, crypto: globalThis.crypto, atob, btoa };
  const ctx = vm.createContext(sandbox);
  sandbox.importScripts = (...files) => { for (const f of files) vm.runInContext(fs.readFileSync(path.join(EXT_DIR, f), "utf8"), ctx, { filename: f }); };
  vm.runInContext(fs.readFileSync(path.join(EXT_DIR, "background.js"), "utf8"), ctx, { filename: "background.js" });
  const inCtx = (code) => vm.runInContext(code, ctx);
  const popup = (m, sender) => new Promise((res) => { const r = runtimeListeners[0](m, sender || { id: EXT_ID }, res); if (r === false) res(undefined); });

  // ---------------- play the daemon
  let ws = null, sess = null;
  const deliver = async (obj) => { ws.onmessage({ data: JSON.stringify(obj) }); await sleep(120); };
  async function daemonHandshake() {
    const { msg } = await peer.call("challenge");
    await deliver(msg);
    ws.opened = ws.sent.length;
    const reply = ws.sent[ws.sent.length - 1];
    const r = await peer.call("respond", { origin: ORIGIN, reply });
    if (r.error) return r.error;
    await deliver(r.msg);
    return null;
  }
  // every frame the extension sends must be opened in order, so keep a cursor per socket
  const drain = async () => { const out = []; while (ws.opened < ws.sent.length) { const o = await peer.call("open", { frame: ws.sent[ws.opened++] }); assert.ok(!o.error, o.error); out.push(o.m); } return out; };
  async function daemonOps(m) {   // seal, deliver, return the opened reply
    const f = (await peer.call("seal", { m })).frame;
    await deliver(f); await sleep(250);
    return (await drain()).find((x) => x.id === m.id);
  }

  test("without a token and without a pairing code the extension does not even connect", async () => {
    await peer.call("init", { token });
    inCtx("connect()"); await sleep(100);
    assert.strictEqual(sockets.length, 0);
  });

  test("popup messages from anything but our own pages are ignored; bad codes are ignored", async () => {
    assert.strictEqual(await popup({ type: "nimbus_pair", code: "123456" }, { id: "someoneelse" }), undefined);
    assert.strictEqual((await popup({ type: "nimbus_pair", code: "12345" })).ok, false);
    assert.strictEqual((await popup({ type: "nimbus_pair", code: "abcdef" })).ok, false);
    assert.strictEqual(sockets.length, 0);
  });

  test("pairing with the code from the bar: handshake, token stored, sealed hello", async () => {
    const { code } = await peer.call("pairing_start");
    assert.strictEqual((await popup({ type: "nimbus_pair", code })).ok, true);
    await sleep(100);
    assert.strictEqual(sockets.length, 1); ws = sockets[0];
    assert.strictEqual(await daemonHandshake(), null);
    assert.strictEqual(storage.bridgeToken, token);
    ws.opened = 1;                         // frame 0 of ws.sent is the pair message, not sealed
    const [hello] = await drain();
    assert.strictEqual(hello.hello, "nimbus-hands"); assert.strictEqual(hello.ext_id, EXT_ID);
    assert.strictEqual(JSON.stringify(await popup({ type: "nimbus_status" })), JSON.stringify({ paired: true, connected: true, wallet: false }));
  });

  test("sealed ops work: ping and an ordinary op", async () => {
    const r = await daemonOps({ id: 1, op: "windows" });
    assert.strictEqual(r.ok, true); assert.strictEqual(JSON.stringify(r.data), "[]");
  });

  test("an unsealed op is not executed and the connection is dropped", async () => {
    const n = ws.sent.length;
    await deliver({ id: 2, op: "windows" });
    assert.strictEqual(ws.readyState, 3);
    assert.strictEqual(ws.sent.length, n, "no reply to an unauthenticated op");
  });

  test("hello with the stored token reconnects (the daemon pinned us); a replayed frame drops it", async () => {
    await peer.call("init", { token, pins: [EXT_ID] });
    await sleep(2200);                     // onclose reconnects after 2 s, now with the stored token
    assert.strictEqual(sockets.length, 2); ws = sockets[1];
    assert.strictEqual(await daemonHandshake(), null);
    const f = (await peer.call("seal", { m: { id: 7, op: "windows" } })).frame;
    await deliver(f); await sleep(150);
    assert.strictEqual(ws.readyState, 1);
    await deliver(f);                      // replay
    assert.strictEqual(ws.readyState, 3);
  });

  test("the daemon forgot the pairing (new token): the extension clears its token and does not reconnect blindly", async () => {
    await peer.call("init", { token: "cd".repeat(32), pins: [EXT_ID] });
    await sleep(2200); ws = sockets[sockets.length - 1];
    const { msg } = await peer.call("challenge"); await deliver(msg);
    const r = await peer.call("respond", { origin: ORIGIN, reply: ws.sent[ws.sent.length - 1] });
    assert.ok(/bad proof/.test(r.error));
    await deliver({ auth: "denied", reason: "bad proof" });
    assert.strictEqual(storage.bridgeToken, undefined);
    assert.strictEqual(ws.readyState, 3);
  });

  // re-pair to continue with the ops tests
  async function repair() {
    await peer.call("init", { token });
    const { code } = await peer.call("pairing_start");
    await popup({ type: "nimbus_pair", code }); await sleep(150);
    ws = sockets[sockets.length - 1];
    assert.strictEqual(await daemonHandshake(), null);
  }

  test("model navigation: javascript:, data:, file:, chrome: and blob: are refused; http(s) and bare hosts work", async () => {
    await repair();
    let i = 100;
    for (const u of ["javascript:alert(1)", "JavaScript:alert(1)", "java\nscript:alert(1)", "data:text/html,hi", "file:///etc/passwd", "chrome://settings", "blob:https://x/y", "view-source:https://x.test", "about:blank"]) {
      const r = await daemonOps({ id: ++i, op: "navigate", url: u });
      assert.strictEqual(r.ok, false, u); assert.ok(/navigation refused/.test(r.error), u + " " + r.error);
    }
    tabsCalls.length = 0;
    const r1 = await daemonOps({ id: ++i, op: "navigate", url: "blinkit.com/s?q=milk" });
    assert.strictEqual(r1.ok, true); assert.strictEqual(JSON.stringify(tabsCalls[0]), JSON.stringify(["update", 9, { url: "https://blinkit.com/s?q=milk" }]));
    assert.strictEqual((await daemonOps({ id: ++i, op: "navigate", url: "http://localhost:3000/x" })).ok, true);
    assert.strictEqual((await daemonOps({ id: ++i, op: "navigate", url: "localhost:3000" })).ok, true);
  });

  test("navigate can carry the ticket origins of the user's task; wallet ops refuse a tab without one", async () => {
    let r = await daemonOps({ id: 200, op: "wallet.status" });
    assert.strictEqual(r.data.tickets, 0); assert.strictEqual(r.data.paired, true);
    r = await daemonOps({ id: 201, op: "navigate", url: "https://blinkit.test/", ticket_origins: ["https://blinkit.test"] });
    assert.strictEqual(JSON.stringify(r.data), JSON.stringify({ url: "https://blinkit.test/", tab: 9 }));
    assert.strictEqual((await daemonOps({ id: 202, op: "wallet.status" })).data.tickets, 1);
    r = await daemonOps({ id: 203, op: "wallet.fill", tab: 9, frame: 0, role: "password", nonce: "n".repeat(24) });
    assert.strictEqual(r.data.refused, true); assert.strictEqual(r.data.reason, "wallet_disabled");     // no native host in this vm
    r = await daemonOps({ id: 204, op: "wallet.ticket", tab: 9, origins: ["javascript:alert(1)"] });
    assert.strictEqual(r.ok, false);
    r = await daemonOps({ id: 205, op: "wallet.ticket", tab: 9, origins: ["https://blinkit.test"], ttl_s: 99999 });
    assert.ok(r.data.expires_in_ms <= 30 * 60 * 1000);
    r = await daemonOps({ id: 206, op: "no.such.op" });
    assert.ok(/unknown op/.test(r.error));
  });

  // ---------------- the page-side functions of background.js, in real Chrome
  const fnSrc = (name) => inCtx(`${name}.toString()`);
  const helpers = ["wallet/origin.js", "wallet/mask.js", "wallet/frames.js", "wallet/cart.js"];
  const stateOf = async (t) => t.ext(0, fnSrc("pageState"), 60);
  async function stateTab(p) { const t = await env.browser.newTab(env.shop.url("shop", p)); await t.inject(0, helpers); return t; }

  test("pageState masks passwords, card fields, one-time codes and wallet-filled fields; adds type, autocomplete, href, formAction", async () => {
    const t = await stateTab("/state");
    const s = await stateOf(t);
    const el = (name) => s.elements.find((e) => e.name === name || e.id === name);
    const byVal = (v) => s.elements.filter((e) => e.value === v).length;
    assert.ok(!JSON.stringify(s).includes("hunter2-fake") && !JSON.stringify(s).includes("4111111111111111") && !JSON.stringify(s).includes("123456"), "no secret in the state");
    const pw = s.elements.find((e) => e.type === "password"); assert.strictEqual(pw.value, "••••"); assert.strictEqual(pw.masked, true);
    const cc = s.elements.find((e) => e.autocomplete === "cc-number"); assert.strictEqual(cc.value, "••••");
    assert.strictEqual(s.elements.find((e) => e.type === "textarea").value, "••••");
    assert.ok(s.elements.some((e) => e.value === "visible-name") && s.elements.some((e) => e.value === "hello") && s.elements.some((e) => e.value === "411001"));
    const link = s.elements.find((e) => e.role === "link"); assert.strictEqual(link.href, env.shop.origin("evil") + "/x?…");
    const off = s.elements.find((e) => e.formAction && e.formAction.endsWith("/steal")); assert.ok(off);
    assert.strictEqual(s.elements.find((e) => e.name === "Place order").pay, "final_pay");
    assert.strictEqual(s.elements.find((e) => e.name === "Proceed to checkout").pay, "proceed");
    assert.strictEqual(s.origin, env.shop.origin("shop")); assert.ok(s.url.endsWith("/state"));
    assert.ok(!s.visible_text.includes("123456"), "textarea text is not page text");
  });

  test("a field the wallet filled shows bullets even when it is a plain text field", async () => {
    const t = await env.browser.newTab(env.shop.url("shop", "/login")); await t.inject(0, FILL); await t.inject(0, helpers);
    await t.ext(0, () => globalThis.NimbusWallet.fill.prepare("username"));
    await t.ext(0, (o) => globalThis.NimbusWallet.fill.commit("username", "fake.user@example.test", { origin: o }), env.shop.origin("shop"));
    const s = await stateOf(t);
    assert.ok(!JSON.stringify(s).includes("fake.user@example.test"));
    assert.strictEqual(s.elements.find((e) => e.type === "email" && e.value).value, "••••");
  });

  test("the selection inside a secret field is not reported", async () => {
    const t = await stateTab("/state");
    await t.page("const p=document.querySelector('input[type=password]'); p.focus(); p.select()");
    assert.strictEqual((await stateOf(t)).selection, "");
  });

  test("pageState without the masking helpers fails closed", async () => {
    const t = await env.browser.newTab(env.shop.url("shop", "/state"));
    assert.deepStrictEqual(await stateOf(t), { error: "masking helpers missing" });
  });

  test("typing into a secret field is refused; ordinary fields and search work; Enter in a payment form is refused", async () => {
    const t = await stateTab("/state");
    const type = (sel, text, enter) => t.ext(0, fnSrc("pageType"), 0, text, !!enter, sel);
    await assert.rejects(type("#pw", "x"), /holds a secret/);
    await assert.rejects(type("#cc", "4111"), /holds a secret/);
    await assert.rejects(type("#ta", "1"), /holds a secret/);
    assert.deepStrictEqual(await type("#plain", "abc"), { typed: 3 });
    const t2 = await env.browser.newTab(env.shop.url("shop", "/cart")); await t2.inject(0, helpers);
    await t2.page("document.body.insertAdjacentHTML('afterbegin','<form action=/order><input id=q name=note><button type=submit id=x>Place order</button></form>')");
    await assert.rejects(t2.ext(0, fnSrc("pageType"), 0, "x", true, "#q"), /submit a payment form/);
  });

  test("clicking a pay control by number or selector is refused; other buttons are clicked", async () => {
    const t = await stateTab("/state");
    await t.ext(0, fnSrc("pageState"), 60);   // numbers the elements
    const s = await stateOf(t);
    const place = s.elements.find((e) => e.name === "Place order").n, go = s.elements.find((e) => e.name === "Proceed to checkout").n;
    await assert.rejects(t.ext(0, fnSrc("pageClick"), place), /pay control/);
    assert.ok((await t.ext(0, fnSrc("pageClick"), go)).clicked);
    await assert.rejects(t.ext(0, fnSrc("pageClickSelector"), "#place", 1), /pay control/);
    assert.ok((await t.ext(0, fnSrc("pageClickSelector"), "#go", 1)).clicked);
  });

  const failed = await run("background");
  peer.close(); await env.close();
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
