import test from "node:test";
import assert from "node:assert/strict";
import { parseHash, buildHash, Router } from "../../phone/web/router.js";
import { deriveIsland, stepGlyph, deviceNameGuess, ICONS, MODULE_LIST, app } from "../../phone/web/app.js";

// minimal window with a history stack, hashchange and popstate
function fakeWin(hash = "") {
  const listeners = {};
  const w = {
    stack: [{ hash, state: null }], i: 0,
    addEventListener(t, f) { (listeners[t] ||= new Set()).add(f); },
    removeEventListener(t, f) { listeners[t]?.delete(f); },
    fire(t, e = {}) { for (const f of [...(listeners[t] || [])]) f(e); },
  };
  w.location = { get hash() { return w.stack[w.i].hash; }, set hash(v) { w.stack.splice(w.i + 1); w.stack.push({ hash: v, state: null }); w.i++; w.fire("popstate", { state: null }); w.fire("hashchange"); } };
  w.history = {
    get state() { return w.stack[w.i].state; },
    pushState(s, _t, url) { w.stack.splice(w.i + 1); w.stack.push({ hash: url ?? w.stack[w.i].hash, state: s }); w.i++; },
    replaceState(s, _t, url) { w.stack[w.i] = { hash: url ?? w.stack[w.i].hash, state: s }; },
    back() { if (w.i > 0) { w.i--; queueMicrotask(() => w.fire("popstate", { state: w.stack[w.i].state })); } },
  };
  return w;
}
const tick = () => new Promise((r) => setTimeout(r, 0));

test("parseHash / buildHash", () => {
  assert.deepEqual(parseHash("#/settings/devices?x=1&y=a%20b"), { tab: "settings", sub: "devices", query: { x: "1", y: "a b" }, raw: "settings/devices?x=1&y=a%20b" });
  assert.equal(parseHash("").tab, "home");
  assert.equal(parseHash("#/").tab, "home");
  assert.equal(parseHash("#/%E0%A4%A4").tab, "त");
  assert.equal(buildHash("talk"), "#/talk");
  assert.equal(buildHash("settings", "devices", { x: "1 2" }), "#/settings/devices?x=1+2");
  assert.equal(parseHash(buildHash("a", "b/c", { q: "z" })).sub, "b/c");
});

test("router: route events, unknown tab falls back, same route is not re-emitted", () => {
  const w = fakeWin("#/talk");
  const r = new Router({ win: w, known: (t) => ["home", "talk"].includes(t) });
  const seen = []; r.on("route", (x) => seen.push(x.tab));
  r.start();
  r.go("home"); r.go("home");
  w.location.hash = "#/nope";
  assert.deepEqual(seen, ["talk", "home"]);
  assert.equal(r.current.tab, "home");
  assert.equal(w.location.hash, "#/home", "unknown route is rewritten to the fallback");
  r.stop();
});

test("router layers: back closes the top sheet before leaving the tab", async () => {
  const w = fakeWin("#/home");
  const r = new Router({ win: w });
  r.start();
  const popped = []; r.on("layer-pop", (k) => popped.push(k));
  r.pushLayer("sheet:a");
  assert.equal(r.layers.length, 1);
  w.history.back(); await tick();
  assert.deepEqual(popped, ["sheet:a"]);
  assert.equal(r.layers.length, 0);
  assert.equal(r.current.tab, "home");
});

test("router layers: closing in code walks history back silently, no double pop", async () => {
  const w = fakeWin("#/home");
  const r = new Router({ win: w });
  r.start();
  const popped = []; r.on("layer-pop", (k) => popped.push(k));
  r.pushLayer("sheet:a");
  r.closeLayer("sheet:a"); await tick();
  assert.deepEqual(popped, []);
  assert.equal(w.i, 0);
  // a sheet replacing a sheet
  r.pushLayer("sheet:a"); r.dropLayer("sheet:a"); r.pushLayer("sheet:b");
  assert.deepEqual(r.layers, ["sheet:b"]);
});

test("router layers: navigating to another tab closes open sheets", () => {
  const w = fakeWin("#/home");
  const r = new Router({ win: w, known: () => true });
  r.start();
  const popped = []; r.on("layer-pop", (k) => popped.push(k));
  r.pushLayer("sheet:a");
  r.go("talk");
  assert.deepEqual(popped, ["sheet:a"]);
});

test("island language: words, ellipsis, no emoji, no exclamation marks", () => {
  assert.equal(deriveIsland({ conn: "open", state: "listening" }).line, "Listening…");
  assert.equal(deriveIsland({ conn: "open", state: "thinking" }).line, "Thinking…");
  const acting = deriveIsland({ conn: "open", state: "acting", step: "Opening mail" });
  assert.equal(acting.line, "Working…"); assert.equal(acting.sub, "Opening mail"); assert.equal(acting.dot, "busy");
  assert.equal(deriveIsland({ conn: "open", state: "error" }).line, "Something went wrong");
  assert.equal(deriveIsland({ conn: "open", state: "idle", host: "pc.ts.net" }).sub, "Connected  ·  pc.ts.net");
  const off = deriveIsland({ conn: "offline", retryIn: 4200 });
  assert.equal(off.line, "PC not reachable"); assert.equal(off.sub, "Trying again in 4 s. Is Tailscale on?"); assert.equal(off.dot, "bad");
  assert.equal(deriveIsland({ conn: "connecting" }).line, "Connecting…");
  assert.equal(deriveIsland({ conn: "revoked" }).line, "Removed from your PC");
  assert.equal(deriveIsland({ conn: "unpaired" }).hideConn, true);
  const un = deriveIsland({ conn: "unauthorized" });
  assert.match(un.line, /did not accept/); assert.match(un.sub, /clock/); assert.equal(un.dot, "bad");
  for (const c of ["connecting", "offline", "revoked", "unauthorized", "open", "unpaired"]) for (const s of ["idle", "listening", "thinking", "acting", "done", "error"]) {
    const d = deriveIsland({ conn: c, state: s });
    assert.doesNotMatch(d.line + d.sub, /[!\u{1F300}-\u{1FAFF}]/u);
  }
});

test("step glyphs and device names", () => {
  assert.deepEqual(["done", "error", "running", "skipped"].map(stepGlyph), ["✓", "×", "◌", "–"]);
  assert.equal(deviceNameGuess("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)"), "iPhone");
  assert.equal(deviceNameGuess("Mozilla/5.0 (Linux; Android 14; Pixel 8 Build/UP1A) Chrome/120"), "Pixel 8");
  assert.equal(deviceNameGuess("Mozilla/5.0 (Linux; Android 10; K) Chrome/120"), "Android phone");
  assert.equal(deviceNameGuess("whatever"), "Phone");
});

test("icons: every glyph is a non-empty path set", () => {
  for (const k of ["cloud", "mic", "monitor", "bolt", "sliders", "home", "send", "stop", "qr", "shield", "bell", "share"]) assert.ok(ICONS[k] && ICONS[k].startsWith("M"), k);
});

test("extension registry: tabs and sheets validate, replace-before-mount, module list is local only", () => {
  assert.throws(() => app.registerTab({ id: "x" }));
  assert.throws(() => app.registerSheet({ mount() {} }));
  app.registerTab({ id: "talk", label: "Talk", icon: "mic", order: 1, mount() {} });
  app.registerTab({ id: "talk", label: "Talk 2", icon: "mic", order: 1, mount() {} });
  assert.equal(app.tabs.get("talk").label, "Talk 2");
  assert.deepEqual(app.sortedTabs().map((t) => t.id), ["talk"]);
  for (const m of MODULE_LIST) assert.match(m, /^\.\/[\w-]+\.js$/);
});
