import test from "node:test";
import assert from "node:assert/strict";
import { loadHTML, pageChrome, installChrome, sleep } from "../harness/index.js";
import { register, resolveRef, invalidate, CONTENT_FILES } from "../../src/ops/state.js";

// the service-worker side, driven against a real jsdom page through the harness chrome.scripting bridge
async function boot(html, opts = {}) {
  const page = await loadHTML(html, opts);
  const { chrome, tab } = await pageChrome(page);
  const un = installChrome(chrome);
  const ops = {}, hooks = {};
  register({ registerOp: (n, h, m) => { ops[n] = { h, m }; }, registerHook: (k, f) => { (hooks[k] ||= []).push(f); }, errors: {}, log() {} });
  const call = async (op, args = {}) => JSON.parse(JSON.stringify(await ops[op].h(args, { tabId: tab.id })));
  invalidate(tab.id);
  return { page, chrome, tab, ops, hooks, call, close() { invalidate(tab.id); un(); page.close(); } };
}

const SIMPLE = `<body><button data-rect="10,10,100,30">Alpha</button><a href="/b" data-rect="10,60,100,30">Beta</a><input aria-label="Gamma" data-rect="10,110,100,30"></body>`;

test("registers the five ops as read ops that need a tab and frames", async () => {
  const b = await boot(SIMPLE);
  assert.deepEqual(Object.keys(b.ops).sort(), ["element_info", "extract_text", "find", "read_table", "state"]);
  for (const o of Object.values(b.ops)) { assert.equal(o.m.kind, "read"); assert.equal(o.m.needsTab, true); assert.equal(o.m.frames, true); }
  assert.ok(CONTENT_FILES.every((f) => f.startsWith("src/content/snapshot/") || f.startsWith("wallet/")));   // the wallet helpers (masking) ride along
  b.close();
});

test("state injects the content scripts on demand and returns the v1 shape", async () => {
  const b = await boot(SIMPLE);
  const r = await b.call("state", { max: 150 });
  assert.equal(r.url, b.tab.url);
  assert.ok(Array.isArray(r.tabs) && r.tabs.some((t) => t.active));
  assert.deepEqual(r.page.elements.map((e) => [e.n, e.name]), [[1, "Alpha"], [2, "Beta"], [3, "Gamma"]]);
  for (const k of ["scrollY", "height", "viewport", "chrome", "zoom", "snap", "key", "typed", "selection"]) assert.ok(k in r.page, k);
  assert.ok(r.page.elements.every((e) => !("uid" in e)));
  const inj = b.chrome.scripting.__injections.filter((i) => i.files);
  assert.equal(inj.length, 1);
  assert.deepEqual(inj[0].files, CONTENT_FILES);
  await b.call("state", {});
  assert.equal(b.chrome.scripting.__injections.filter((i) => i.files).length, 1, "scripts are injected once");
  b.close();
});

test("since: unchanged by snap id or key, diff after a change, diff_only", async () => {
  const b = await boot(SIMPLE);
  const a = await b.call("state", {});
  const same = await b.call("state", { since: a.page.snap });
  assert.deepEqual(same.page, { unchanged: true, snap: a.page.snap, key: a.page.key });
  assert.deepEqual((await b.call("state", { since: a.page.key })).page.unchanged, true);
  b.page.document.querySelector("a").textContent = "Beta renamed";
  b.page.document.body.insertAdjacentHTML("beforeend", `<button data-rect="10,160,100,30">Delta</button>`);
  await sleep(5);
  const c = await b.call("state", { since: a.page.snap });
  assert.ok(!c.page.unchanged);
  assert.notEqual(c.page.snap, a.page.snap);
  assert.deepEqual(c.page.diff.added, [4]);
  assert.deepEqual(c.page.diff.changed, [2]);
  assert.deepEqual(c.page.diff.removed, []);
  b.page.document.body.insertAdjacentHTML("beforeend", `<button data-rect="10,200,100,30">Eps</button>`);
  await sleep(5);
  const d = await b.call("state", { since: c.page.snap, diff_only: true });
  assert.deepEqual(d.page.elements.map((e) => e.name), ["Eps"]);
  assert.equal(d.page.diff_only, true);
  b.close();
});

test("lines format", async () => {
  const b = await boot(`<body><input aria-label="Email" value="a@b.c" required data-rect="0,0,100,20"></body>`);
  const r = await b.call("state", { format: "lines" });
  assert.equal(r.page.elements, undefined);
  assert.deepEqual(r.page.lines, ['[1] textbox "Email" value="a@b.c" required']);
  b.close();
});

test("resolveRef maps a number to frame and local id; stale snap and stale ref are errors", async () => {
  const b = await boot(SIMPLE);
  const r = await b.call("state", {});
  const ref = await resolveRef(b.tab.id, 2, r.page.snap);
  assert.equal(ref.frameId, 0); assert.equal(ref.local, 2); assert.equal(ref.globalSnap, r.page.snap);
  await assert.rejects(resolveRef(b.tab.id, 2, "old.snap"), (e) => e.code === "stale_snapshot");
  await assert.rejects(resolveRef(b.tab.id, 77), (e) => e.code === "stale_ref");
  invalidate(b.tab.id);
  await assert.rejects(resolveRef(b.tab.id, 1), (e) => e.code === "stale_snapshot");
  b.close();
});

test("navigation events and tab updates invalidate the numbering", async () => {
  const b = await boot(SIMPLE);
  await b.call("state", {});
  b.hooks.onTabEvent[0]({ type: "nav", tabId: b.tab.id });
  await assert.rejects(resolveRef(b.tab.id, 1), (e) => e.code === "stale_snapshot");
  b.close();
});

test("the snapshot survives a service-worker restart (chrome.storage.session)", async () => {
  const b = await boot(SIMPLE);
  const r = await b.call("state", {});
  await sleep(5);
  const { caches } = (await import("../../src/ops/state.js"))._internal;
  caches.clear();   // what a sleeping service worker loses
  const ref = await resolveRef(b.tab.id, 3, r.page.snap);
  assert.equal(ref.local, 3);
  b.close();
});

test("restricted pages return tabs and a clear page error instead of throwing", async () => {
  const b = await boot(SIMPLE);
  b.chrome.__fake.seed({ url: "https://other.test/" });
  b.chrome.tabs.get = async () => ({ id: b.tab.id, url: "chrome://settings/", title: "Settings", windowId: b.tab.windowId, status: "complete", active: true });
  const r = await b.call("state", {});
  assert.equal(r.page.restricted, true); assert.equal(r.page.code, "restricted_page");
  assert.match(r.page.error, /browser-internal/);
  assert.ok(r.tabs.length >= 1);
  await assert.rejects(b.ops.find.h({ query: "x" }, { tabId: b.tab.id }), (e) => e.code === "restricted_page");
  b.close();
});

test("find assigns numbers other ops can resolve", async () => {
  const b = await boot(`<body><button data-rect="10,10,100,30">Alpha</button><button data-rect="10,3000,100,30">Far away</button></body>`, { height: 600 });
  await b.call("state", {});
  const f = await b.call("find", { query: "far away" });
  assert.equal(f.matches[0].name, "Far away"); assert.equal(f.matches[0].in_view, false);
  const n = f.matches[0].n;
  assert.equal(n, 2);
  assert.equal((await resolveRef(b.tab.id, n, f.snap)).local, 2);
  const info = await b.call("element_info", { n });
  assert.equal(info.name, "Far away"); assert.equal(info.n, n);
  b.close();
});

test("find works before any state call", async () => {
  const b = await boot(SIMPLE);
  const f = await b.call("find", { query: "beta" });
  assert.equal(f.matches[0].name, "Beta"); assert.ok(f.matches[0].n >= 1);
  b.close();
});

test("read_table and extract_text through the service worker", async () => {
  const b = await boot(`<body><main><h1>Report</h1><p>${"Some long enough paragraph text. ".repeat(10)}</p>
    <table data-rect="0,300,400,100"><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>
    <table data-rect="0,500,400,100"><tr><th>C</th></tr><tr><td>3</td></tr><tr><td>4</td></tr></table></main></body>`);
  const t = await b.call("read_table", {});
  assert.equal(t.count, 2);
  assert.deepEqual(t.tables.map((x) => x.index), [1, 2]);
  const t2 = await b.call("read_table", { index: 2 });
  assert.deepEqual(t2.tables[0].headers, ["C"]); assert.equal(t2.tables[0].row_count, 2);
  await assert.rejects(b.ops.read_table.h({ index: 9 }, { tabId: b.tab.id }), (e) => e.code === "bad_args");
  const viaN = await b.call("read_table", { n: t2.tables[0].n });
  assert.equal(viaN.tables[0].headers[0], "C");
  const x = await b.call("extract_text", {});
  assert.match(x.text, /^# Report/);
  b.close();
});

test("stale element number: the frame's map moved on", async () => {
  const b = await boot(SIMPLE);
  const a = await b.call("state", {});
  // someone else (another caller in the page) takes a newer snapshot directly
  await b.page.window.__nimbus.snapshot.run("state", {});
  await assert.rejects(b.ops.element_info.h({ n: 1, snap: a.page.snap }, { tabId: b.tab.id }), (e) => e.code === "stale_snapshot");
  await assert.rejects(b.ops.element_info.h({ n: 1 }, { tabId: b.tab.id }), (e) => e.code === "stale_snapshot");
  b.close();
});

test("frames are merged in reading order and numbered once", async () => {
  const inner = `<body><button data-rect="10,10,80,20">Inside</button><a href="/z" data-rect="10,40,80,20">Inner link</a></body>`;
  const b = await boot(`<body><button data-rect="10,10,100,30">Top A</button>
    <iframe srcdoc='${inner}' data-rect="10,100,400,200"></iframe>
    <button data-rect="10,400,100,30">Top B</button></body>`);
  const r = await b.call("state", {});
  assert.deepEqual(r.page.elements.map((e) => e.name), ["Top A", "Inside", "Inner link", "Top B"]);
  assert.deepEqual(r.page.elements.map((e) => e.n), [1, 2, 3, 4]);
  assert.equal(r.page.elements[1].frame, 1);
  assert.deepEqual(r.page.elements[1].box.slice(0, 2), [20, 110]);
  assert.equal(r.page.frames.length, 2);
  const ref = await resolveRef(b.tab.id, 3, r.page.snap);
  assert.deepEqual([ref.frameId, ref.local], [1, 2]);
  const info = await b.call("element_info", { n: 3 });
  assert.equal(info.name, "Inner link"); assert.equal(info.frame, 1);
  // a change inside the frame only: everything else is reused and numbers stay consistent
  b.page.frames()[0].document.querySelector("a").textContent = "Renamed";
  await sleep(5);
  const c = await b.call("state", { since: r.page.snap });
  assert.ok(!c.page.unchanged);
  assert.equal(c.page.elements[2].name, "Renamed");
  assert.deepEqual(c.page.diff.changed, [3]);
  const f = await b.call("find", { query: "renamed" });
  assert.equal(f.matches[0].n, 3); assert.equal(f.matches[0].frame, 1);
  b.close();
});

test("content-script errors become NimbusErrors with codes", async () => {
  const b = await boot(SIMPLE);
  await b.call("state", {});
  await assert.rejects(b.ops.find.h({}, { tabId: b.tab.id }), (e) => e.code === "bad_args");
  await assert.rejects(b.ops.element_info.h({}, { tabId: b.tab.id }), (e) => e.code === "bad_args");
  await assert.rejects(b.ops.element_info.h({ selector: ".nope" }, { tabId: b.tab.id }), (e) => e.code === "stale_ref");
  b.close();
});

test("a tab that is gone is no_tab", async () => {
  const b = await boot(SIMPLE);
  await assert.rejects(b.ops.state.h({}, { tabId: 987654 }), (e) => e.code === "no_tab");
  b.close();
});

test("stop: an aborted signal ends the read", async () => {
  const b = await boot(SIMPLE);
  const ac = new AbortController(); ac.abort();
  await assert.rejects(b.ops.state.h({}, { tabId: b.tab.id, signal: ac.signal }), (e) => e.code === "stopped");
  b.close();
});

test("a PDF document is flagged so the caller uses pdf_text", async () => {
  const b = await boot(`<body></body>`, { beforeParse(win) { Object.defineProperty(win.Document.prototype, "contentType", { get: () => "application/pdf", configurable: true }); } });
  const r = await b.call("state", {});
  assert.equal(r.page.pdf, true);
  assert.match(r.page.hint, /pdf_text/);
  b.close();
});

test("the snapshot id is also at the top of the result (the router tracks it there) and state tolerates restricted pages", async () => {
  const b = await boot(SIMPLE);
  const r = await b.call("state", {});
  assert.equal(r.snap, r.page.snap);
  assert.equal(b.ops.state.m.allowRestricted, true);
  assert.ok(!b.ops.find.m.allowRestricted);
  b.close();
});
