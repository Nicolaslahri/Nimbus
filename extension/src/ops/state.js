// Ops: state, find, read_table, extract_text, element_info. Owned by the page-snapshot part.
//
// The service worker side of the page reader. The reading itself happens in the content scripts under
// src/content/snapshot/ (one copy per frame, injected on demand with allFrames). This file
//   - injects them when a frame does not have them yet and runs an op in every frame (or one),
//   - merges the frames into one numbered list (reading order across frames) and remembers which number is which
//     (frame, local number) so other ops can resolve a number: see resolveRef(),
//   - keeps the last snapshot per tab (also in chrome.storage.session, so a sleeping service worker does not lose
//     the numbering), answers `since` with {unchanged:true} or a diff, and invalidates on navigation.
//
// v1 compatible: returns {url, title, windowId, tabs, page:{elements,[n,role,name,box,value,focused,result],scrollY,
// height,viewport,chrome,zoom,typed,selection,visible_text,video,key}}; `since` takes a snap id or a key.

import { make, fromChrome } from "../core/errors.js";
import { classifyUrl, restrictedMessage, tabUrl } from "../core/restricted.js";

export const CONTENT_FILES = [
  "wallet/origin.js", "wallet/mask.js", "wallet/frames.js", "wallet/cart.js",   // masking of secret fields in what the model sees
  "src/content/snapshot/a11y.js",
  "src/content/snapshot/extract.js",
  "src/content/snapshot/snapshot.js",
];

const HARD_MAX = 400;
const DEFAULT_TIMEOUT = 8000;
const SESSION_KEY = (id) => "nimbus.snap." + id;
const NONCE = Math.random().toString(36).slice(2, 6);

/** Fields of each result that hold text written by the page (the safety part fences these). */
export const TEXT_FIELDS = [
  "page.elements[].name", "page.elements[].value", "page.elements[].desc", "page.elements[].href", "page.lines[]", "page.visible_text",
  "page.selection", "page.headings[].text", "page.landmarks[]", "page.tables[].caption", "page.tables[].headers[]", "page.video.title",
  "page.modal.name", "page.scrollers[].name", "page.diff.removed[].name", "tabs[].title",
  "matches[].name", "matches[].value", "text", "tables[].rows", "tables[].headers", "tables[].caption", "name", "description", "value", "html", "attrs",
];

// ------------------------------------------------------------------------------------------------ per-tab cache
/** @type {Map<number, any>} */
const caches = new Map();
let seq = 0;
const newSnapId = () => NONCE + "." + (++seq);

function emptyCache() {
  return { snap: newSnapId(), refs: new Map(), rev: new Map(), frames: new Map(), nextN: 1, items: [], url: "", ts: Date.now() };
}
const rk = (f, l) => f + ":" + l;

async function persist(tabId, c) {
  const s = globalThis.chrome && chrome.storage && chrome.storage.session;
  if (!s) return;
  try {
    const refs = [];
    for (const [n, r] of c.refs) refs.push([n, r.frameId, r.local, r.snap]);
    await s.set({ [SESSION_KEY(tabId)]: { snap: c.snap, refs, nextN: c.nextN, url: c.url, ts: c.ts } });
  } catch (e) { /* quota or no session storage: the in-memory copy still works */ }
}
async function restore(tabId) {
  const s = globalThis.chrome && chrome.storage && chrome.storage.session;
  if (!s) return null;
  try {
    const o = (await s.get(SESSION_KEY(tabId)))[SESSION_KEY(tabId)];
    if (!o || !Array.isArray(o.refs)) return null;
    const c = emptyCache();
    c.snap = o.snap; c.nextN = o.nextN || o.refs.length + 1; c.url = o.url || ""; c.ts = o.ts || 0;
    for (const [n, frameId, local, snap] of o.refs) { c.refs.set(n, { frameId, local, snap }); c.rev.set(rk(frameId, local), n); }
    return c;
  } catch (e) { return null; }
}
async function getCache(tabId) {
  let c = caches.get(tabId);
  if (!c) { c = await restore(tabId); if (c) caches.set(tabId, c); }
  return c || null;
}
export function invalidate(tabId) {
  if (tabId == null) { caches.clear(); return; }
  caches.delete(tabId);
  const s = globalThis.chrome && chrome.storage && chrome.storage.session;
  if (s) s.remove(SESSION_KEY(tabId)).catch(() => {});
}

/**
 * For other ops (clicks, typing...): which frame and in-frame number is element `n` of the last snapshot of this tab.
 * Throws stale_snapshot / stale_ref NimbusErrors. `snap` is optional: pass the snap the caller was given.
 * @returns {Promise<{frameId:number, local:number, snap:string, globalSnap:string}>} `snap` is the frame's own snapshot id
 *   (hand it to __nimbus.resolve(local, snap) in that frame).
 */
export async function resolveRef(tabId, n, snap) {
  const c = await getCache(tabId);
  if (!c) throw make("stale_snapshot", "No page snapshot for this tab yet.", { hint: "Read the page (state) first." });
  if (snap && snap !== c.snap) throw make("stale_snapshot", `Snapshot ${snap} is not current (now ${c.snap}).`);
  const r = c.refs.get(+n);
  if (!r) throw make("stale_ref", `Element ${n} is not in the last snapshot.`);
  return { frameId: r.frameId, local: r.local, snap: r.snap, globalSnap: c.snap };
}
export function currentSnap(tabId) { const c = caches.get(tabId); return c ? c.snap : null; }

// ------------------------------------------------------------------------------------------------ helpers
function fail(code, message, opts) { return make(code, message, opts); }

function timeoutOf(args, ctx) {
  const t = +(args && args.timeout) || +(ctx && ctx.timeout) || DEFAULT_TIMEOUT;
  return Math.max(1000, Math.min(t, 60000));
}
function aborted(ctx) {
  if (ctx && ctx.signal && ctx.signal.aborted) throw fail("stopped", "Stopped by the user.");
}
function withTimeout(p, ms, what) {
  let t;
  return Promise.race([p.finally(() => clearTimeout(t)), new Promise((_, rej) => { t = setTimeout(() => rej(fail("timeout", `${what} timed out after ${ms} ms.`)), ms); })]);
}

async function getTab(args, ctx) {
  let id = ctx && (ctx.tabId != null ? ctx.tabId : ctx.tab && ctx.tab.id != null ? ctx.tab.id : null);
  if (id == null && args) id = args.tabId != null ? args.tabId : args.tab != null && typeof args.tab !== "object" ? args.tab : null;
  try {
    if (id != null) return await chrome.tabs.get(+id);
    const wid = (args && args.windowId) || (ctx && ctx.windowId);
    const [t] = await chrome.tabs.query(wid ? { active: true, windowId: wid } : { active: true, lastFocusedWindow: true });
    if (!t) throw fail("no_tab", "No active tab.");
    return t;
  } catch (e) { throw fromChrome(e); }
}

function guard(tab) {
  const url = tabUrl(tab);
  const c = classifyUrl(url);
  if (c.restricted) throw fail("restricted_page", restrictedMessage(url, c.reason));
  return url;
}

function waitComplete(tabId, ms) {
  return new Promise((resolve) => {
    let done = false;
    const fin = () => { if (done) return; done = true; chrome.tabs.onUpdated.removeListener(on); clearTimeout(t); resolve(); };
    const on = (id, info) => { if (id === tabId && info.status === "complete") fin(); };
    const t = setTimeout(fin, ms);
    chrome.tabs.onUpdated.addListener(on);
    chrome.tabs.get(tabId).then((tab) => { if (tab.status === "complete") fin(); }).catch(fin);
  });
}

// injected into each frame: self-contained
function pageRun(op, args) {
  const s = globalThis.__nimbus && globalThis.__nimbus.snapshot;
  if (!s || s.v !== 2) return { __missing: true };
  return s.run(op, args);
}

/**
 * Run `op` in all frames of the tab (or the listed ones), injecting the content scripts where missing.
 * @returns {Promise<Array<{frameId:number, result:any}>>} frames that answered (restricted frames are simply absent)
 */
async function runFrames(tab, op, args, frameIds, ms) {
  const tabId = tab.id;
  const target = frameIds ? { tabId, frameIds } : { tabId, allFrames: true };
  const url = tabUrl(tab);
  let res;
  try {
    res = await withTimeout(chrome.scripting.executeScript({ target, func: pageRun, args: [op, args || {}] }), ms, op);
  } catch (e) { throw fromChrome(e, { url, tabId }); }
  res = (res || []).filter((r) => r && r.result !== undefined);
  const missing = res.filter((r) => r.result && r.result.__missing).map((r) => r.frameId);
  if (missing.length) {
    try {
      await withTimeout(chrome.scripting.executeScript({ target: { tabId, frameIds: missing }, files: CONTENT_FILES }), ms, "inject");
    } catch (e) {
      if (missing.includes(0) && missing.length === res.length) throw fromChrome(e, { url, tabId });
      // a sub-frame that refuses injection is skipped
    }
    let again = [];
    try { again = await withTimeout(chrome.scripting.executeScript({ target: { tabId, frameIds: missing }, func: pageRun, args: [op, args || {}] }), ms, op); }
    catch (e) { if (missing.includes(0)) throw fromChrome(e, { url, tabId }); }
    const byId = new Map((again || []).map((r) => [r.frameId, r]));
    res = res.filter((r) => !(r.result && r.result.__missing)).concat(missing.map((f) => byId.get(f)).filter((r) => r && r.result && !r.result.__missing));
  }
  return res.sort((a, b) => a.frameId - b.frameId);
}

function unwrap(r) {
  const x = r && r.result;
  if (x && x.__err) throw fail(x.__err.code || "internal", x.__err.message || "failed", x.__err.hint ? { hint: x.__err.hint } : undefined);
  return x;
}

async function listTabs(tab, args) {
  const q = (args && args.windowId) || tab.windowId;
  const all = await chrome.tabs.query(q ? { windowId: q } : { lastFocusedWindow: true });
  return all.map((t) => {
    const o = { id: t.id, title: (t.title || "").slice(0, 60), url: (t.url || "").slice(0, 120), active: !!t.active };
    if (t.audible) o.audible = true;
    if (t.pinned) o.pinned = true;
    return o;
  });
}

// ------------------------------------------------------------------------------------------------ merge
const order = (a, b) => (a.offscreen ? 1 : 0) - (b.offscreen ? 1 : 0) || Math.round(a.box[1] / 8) - Math.round(b.box[1] / 8) || a.box[0] - b.box[0] || a._f - b._f;
const lineOf = (e) => {
  let s = `[${e.n}] ${e.role}${e.name ? ` "${e.name}"` : ""}`;
  if (e.hint && !e.name) s += ` (${e.hint})`;
  if (e.value !== undefined) s += ` value="${e.value}"`;
  if (e.state) s += " " + e.state.join(",");
  if (e.focused) s += " focused";
  if (e.in) s += ` in:${e.in}`;
  if (e.result) s += ` result#${e.result}`;
  if (e.frame) s += ` frame:${e.frame}`;
  if (e.href) s += ` -> ${e.href}`;
  return s;
};

function merge(frames, max, cache) {
  const top = frames.find((f) => f.frameId === 0) || frames[0];
  const tp = top.result;
  const page = {};
  const items = [];
  for (const f of frames) for (const e of f.result.elements || []) items.push({ ...e, _f: f.frameId, _l: e.n, _s: f.result.snap });
  items.sort(order);
  const dropped = Math.max(0, items.length - max);
  items.length = Math.min(items.length, max);
  const refs = new Map(), rev = new Map();
  let nextN = 1;
  const resultMap = new Map();
  const out = items.map((e) => {
    const n = nextN++;
    refs.set(n, { frameId: e._f, local: e._l, snap: e._s });
    rev.set(rk(e._f, e._l), n);
    const o = { ...e, n };
    if (e.result) { const k = e._f + ":" + e.result; if (!resultMap.has(k)) resultMap.set(k, resultMap.size + 1); o.result = resultMap.get(k); }
    if (e._f) o.frame = e._f;
    return o;
  });
  const uidKey = new Map();
  for (const o of out) { const it = items[o.n - 1]; uidKey.set(it._f + ":" + it.uid, o); }
  for (const o of out) { delete o._f; delete o._l; delete o._s; delete o.uid; }
  const gref = (f, l, s) => {
    let n = rev.get(rk(f, l));
    if (!n) { n = nextN++; refs.set(n, { frameId: f, local: l, snap: s }); rev.set(rk(f, l), n); }
    return n;
  };
  for (const k of ["snap", "key", "url", "scrollX", "scrollY", "height", "width", "viewport", "chrome", "zoom", "content_type"]) if (tp[k] !== undefined) page[k] = tp[k];
  page.elements = out;
  page.typed = frames.some((f) => f.result.typed);
  page.selection = (frames.map((f) => f.result.selection).find(Boolean)) || "";
  const vt = frames.map((f, i) => (f.result.visible_text ? (i ? `[frame ${f.frameId}] ` : "") + f.result.visible_text : "")).filter(Boolean).join(" ");
  if (frames.some((f) => f.result.visible_text !== undefined)) page.visible_text = vt.slice(0, 20000);
  page.video = (frames.map((f) => f.result.video).find(Boolean)) || null;
  if (tp.more || dropped) { page.more = { ...(tp.more || {}) }; if (dropped) page.more.in_view_unlisted = (page.more.in_view_unlisted || 0) + dropped; }
  if (resultMap.size) page.results = resultMap.size;
  const occ = frames.reduce((a, f) => a + (f.result.occluded || 0), 0);
  if (occ) { page.occluded = occ; const cb = frames.map((f) => f.result.covered_by).find(Boolean); if (cb) page.covered_by = cb; }
  const heads = [];
  for (const f of frames) for (const h of f.result.headings || []) heads.push(h);
  if (heads.length) page.headings = heads.slice(0, 40);
  const lms = []; for (const f of frames) for (const l of f.result.landmarks || []) lms.push(l);
  if (lms.length) page.landmarks = lms.slice(0, 14);
  const forms = [];
  for (const f of frames) for (const fm of f.result.forms || []) {
    const map = (l) => { const n = rev.get(rk(f.frameId, l)); return n; };
    const o = { ...fm, fields: (fm.fields || []).map(map).filter(Boolean) };
    if (fm.submit) { const s = map(fm.submit); if (s) o.submit = s; else delete o.submit; }
    if (f.frameId) o.frame = f.frameId;
    if (o.fields.length || o.submit) forms.push(o);
  }
  if (forms.length) page.forms = forms.slice(0, 8);
  const tables = [];
  for (const f of frames) for (const t of f.result.tables || []) tables.push({ ...t, n: gref(f.frameId, t.n, f.result.snap), ...(f.frameId ? { frame: f.frameId } : {}) });
  if (tables.length) page.tables = tables.slice(0, 8);
  const sc = [];
  for (const f of frames) for (const s of f.result.scrollers || []) sc.push({ ...s, n: gref(f.frameId, s.n, f.result.snap), ...(f.frameId ? { frame: f.frameId } : {}) });
  if (sc.length) page.scrollers = sc.sort((a, b) => b.box[2] * b.box[3] - a.box[2] * a.box[3]).slice(0, 5);
  for (const f of frames) if (f.result.modal) { page.modal = { ...f.result.modal, n: gref(f.frameId, f.result.modal.n, f.result.snap), ...(f.frameId ? { frame: f.frameId } : {}) }; break; }
  if (frames.length > 1) page.frames = frames.slice(0, 9).map((f) => ({ frame: f.frameId, url: String(f.result.url || "").slice(0, 100), elements: (f.result.elements || []).length }));
  if (frames.some((f) => f.result.frame && f.result.frame.approx)) page.frames_approx = true;
  return { page, refs, rev, nextN, uidKey };
}

function diffOf(prev, uidKey) {
  const added = [], changed = [], removed = [];
  const sig = (o) => JSON.stringify([o.name, o.value, o.state, o.role]);
  for (const [k, o] of uidKey) {
    const p = prev.get(k);
    if (!p) added.push(o.n);
    else if (sig(p) !== sig(o)) changed.push(o.n);
  }
  for (const [k, p] of prev) if (!uidKey.has(k)) removed.push({ role: p.role, name: p.name });
  return { added, changed, removed: removed.slice(0, 15), removed_count: removed.length };
}

// ------------------------------------------------------------------------------------------------ state
async function readPage(tab, args, ctx) {
  const tabId = tab.id;
  const max = Math.max(1, Math.min(+args.max || 120, HARD_MAX));
  const ms = timeoutOf(args, ctx);
  const cache = await getCache(tabId);
  const since = args.since ? String(args.since) : "";
  let sinceKeys = null;
  if (since && cache && since === cache.snap && cache.frames.size) sinceKeys = [...cache.frames.values()].map((f) => f.key);
  else if (since.includes("|")) sinceKeys = [since];
  const fargs = { max, settle: args.settle, offscreen: !!args.offscreen, text: args.text === false ? false : undefined, text_chars: args.text_chars,
    outline: !!args.outline, scrollers: args.scrollers === false ? false : undefined, since_keys: sinceKeys };
  let res = await runFrames(tab, "state", fargs, null, ms);
  aborted(ctx);
  if (!res.length) throw fail("frame_gone", "The page did not answer; it may be loading or navigating.");
  // frames that report "unchanged" reuse their last payload; if we lost it, ask that frame again in full
  const redo = [];
  const frames = [];
  for (const r of res) {
    const x = unwrap(r);
    if (x.unchanged) {
      const old = cache && cache.frames.get(r.frameId);
      if (old && old.key === x.key) frames.push({ frameId: r.frameId, result: old.payload, reused: true });
      else redo.push(r.frameId);
    } else frames.push({ frameId: r.frameId, result: x });
  }
  if (redo.length) {
    const again = await runFrames(tab, "state", { ...fargs, since_keys: null }, redo, ms);
    for (const r of again) frames.push({ frameId: r.frameId, result: unwrap(r) });
  }
  frames.sort((a, b) => a.frameId - b.frameId);
  if (!frames.length) throw fail("frame_gone", "The page did not answer; it may be loading or navigating.");
  const allReused = frames.every((f) => f.reused) && cache && cache.frames.size === frames.length;
  if (since && allReused) {
    const top = frames.find((f) => f.frameId === 0) || frames[0];
    return { unchanged: true, snap: cache.snap, key: top.result.key };
  }
  const m = merge(frames, max, cache);
  const snap = newSnapId();
  m.page.snap = snap;
  // diff against the previous snapshot of this tab
  if (since && cache && cache.items) {
    const d = diffOf(cache.items, m.uidKey);
    m.page.diff = d;
    if (args.diff_only) {
      const keep = new Set([...d.added, ...d.changed]);
      m.page.elements = m.page.elements.filter((e) => keep.has(e.n));
      m.page.diff_only = true;
    }
  }
  const items = new Map();
  for (const [k, o] of m.uidKey) items.set(k, { role: o.role, name: o.name, value: o.value, state: o.state, n: o.n });
  const next = { snap, refs: m.refs, rev: m.rev, frames: new Map(frames.map((f) => [f.frameId, { key: f.result.key, payload: f.result }])), nextN: m.nextN, items, url: tab.url || "", ts: Date.now() };
  caches.set(tabId, next);
  persist(tabId, next);
  if (args.format === "lines" || args.lines) {
    m.page.lines = m.page.elements.map(lineOf);
    delete m.page.elements;
  }
  return m.page;
}

async function stateOp(args, ctx) {
  args = args || {};
  const tab = await getTab(args, ctx);
  aborted(ctx);
  const url = tabUrl(tab);
  const cls = classifyUrl(url);
  if (tab.discarded) {
    try { await chrome.tabs.reload(tab.id); await waitComplete(tab.id, 8000); } catch (e) { /* tab may be gone */ }
  }
  if ((args.settle || tab.status === "loading") && tab.status === "loading") await waitComplete(tab.id, 3000);
  const tabsP = listTabs(tab, args).catch(() => []);
  let page;
  if (cls.restricted) {
    page = { error: restrictedMessage(url, cls.reason), code: "restricted_page", restricted: true };
  } else {
    try { page = await readPage(tab, args, ctx); }
    catch (e) {
      if (e && e.code === "stopped") throw e;
      const w = fromChrome(e, { url, tabId: tab.id });
      page = { error: w.message, code: w.code, ...(w.hint ? { hint: w.hint } : {}) };
      if (w.code === "restricted_page") page.restricted = true;
    }
  }
  if (page && page.content_type === "application/pdf") { page.pdf = true; page.hint = "This is a PDF. Use pdf_text to read it."; }
  const fresh = (await chrome.tabs.get(tab.id).catch(() => tab)) || tab;
  // `snap` also at the top: the router remembers the last snapshot id of a tab from there
  return { url: fresh.url || url, title: fresh.title || tab.title || "", windowId: fresh.windowId, ...(page && page.snap ? { snap: page.snap } : {}), tabs: await tabsP, page };
}

// ------------------------------------------------------------------------------------------------ find
async function cacheFor(tab, create) {
  let c = await getCache(tab.id);
  if (!c && create) { c = emptyCache(); c.url = tab.url || ""; caches.set(tab.id, c); }
  return c;
}
function assign(c, frameId, local, snap) {
  let n = c.rev.get(rk(frameId, local));
  if (!n) { n = c.nextN++; c.refs.set(n, { frameId, local, snap }); c.rev.set(rk(frameId, local), n); }
  else { const r = c.refs.get(n); if (r && snap) r.snap = snap; }
  return n;
}

async function findOp(args, ctx) {
  args = args || {};
  const tab = await getTab(args, ctx);
  guard(tab);
  const limit = Math.max(1, Math.min(+args.limit || 12, 60));
  const fargs = { query: args.query, text: args.text, name: args.name, role: args.role, selector: args.selector, limit, hidden: !!args.hidden, text_nodes: !!args.text_nodes, any: !!args.any };
  const c = await cacheFor(tab, true);
  const only = args.frame != null ? [+args.frame] : null;
  const res = await runFrames(tab, "find", fargs, only, timeoutOf(args, ctx));
  aborted(ctx);
  const matches = [];
  let total = 0;
  let firstErr = null;
  for (const r of res) {
    let x;
    try { x = unwrap(r); } catch (e) { firstErr = firstErr || e; continue; }
    total += x.total || 0;
    for (const m of x.matches || []) {
      const n = assign(c, r.frameId, m.local, x.snap);
      const { local, ...rest } = m;
      matches.push({ n, ...rest, ...(r.frameId ? { frame: r.frameId } : {}) });
    }
  }
  if (!matches.length && firstErr && res.length === 1) throw firstErr;
  matches.sort((a, b) => (b.score - a.score) || ((b.in_view ? 1 : 0) - (a.in_view ? 1 : 0)));
  c.ts = Date.now();
  persist(tab.id, c);
  return { matches: matches.slice(0, limit), total, snap: c.snap, query: args.query || args.text || args.selector || args.role || "" };
}

// ------------------------------------------------------------------------------------------------ n-scoped ops
async function runOnRef(tab, op, args, ctx) {
  const ref = await resolveRef(tab.id, args.n, args.snap !== undefined ? args.snap : ctx && ctx.snap);
  const x = unwrap((await runFrames(tab, op, { ...args, n: ref.local, snap_local: ref.snap }, [ref.frameId], timeoutOf(args, ctx)))[0] || {});
  if (x === undefined) throw fail("frame_gone", "The frame that held element " + args.n + " is gone.");
  return { x, ref };
}

async function readTableOp(args, ctx) {
  args = args || {};
  const tab = await getTab(args, ctx);
  guard(tab);
  const c = await cacheFor(tab, true);
  const fargs = { max_rows: args.max_rows || (args.index ? 200 : 50), max_cols: args.max_cols, as: args.as, links: args.links, selector: args.selector, layout: args.layout };
  let results;
  if (args.n != null) {
    const { x, ref } = await runOnRef(tab, "read_table", { ...fargs, n: args.n, snap: args.snap }, ctx);
    results = [{ frameId: ref.frameId, x }];
  } else {
    const only = args.frame != null ? [+args.frame] : null;
    const res = await runFrames(tab, "read_table", fargs, only, timeoutOf(args, ctx));
    results = res.map((r) => { try { return { frameId: r.frameId, x: unwrap(r) }; } catch (e) { return null; } }).filter(Boolean);
  }
  aborted(ctx);
  const tables = [];
  for (const r of results) for (const t of r.x.tables || []) {
    const { local, index, ...rest } = t;
    tables.push({ index: tables.length + 1, n: assign(c, r.frameId, local, r.x.snap), ...rest, ...(r.frameId ? { frame: r.frameId } : {}) });
  }
  persist(tab.id, c);
  if (args.index != null) {
    const t = tables.find((x) => x.index === +args.index);
    if (!t) throw fail("bad_args", `No table number ${args.index} on this page (found ${tables.length}).`);
    return { tables: [t], count: tables.length, snap: c.snap };
  }
  return { tables, count: tables.length, snap: c.snap };
}

async function extractTextOp(args, ctx) {
  args = args || {};
  const tab = await getTab(args, ctx);
  guard(tab);
  const fargs = { mode: args.mode, format: args.format, links: args.links, images: args.images, max_chars: args.max_chars, offset: args.offset, selector: args.selector };
  if (args.n != null) {
    const { x } = await runOnRef(tab, "extract_text", { ...fargs, n: args.n, snap: args.snap }, ctx);
    return x;
  }
  const ms = timeoutOf(args, ctx);
  if (args.all_frames) {
    const res = await runFrames(tab, "extract_text", fargs, null, ms);
    const parts = []; let total = 0;
    for (const r of res) {
      let x; try { x = unwrap(r); } catch (e) { continue; }
      if (!x.text) continue;
      parts.push((r.frameId ? `--- frame ${r.frameId}: ${String(x.url || "").slice(0, 100)} ---\n` : "") + x.text);
      total += x.total_chars || 0;
    }
    return { text: parts.join("\n\n"), chars: parts.join("\n\n").length, total_chars: total, mode: args.mode || "main", frames: res.length };
  }
  const frameId = args.frame != null ? +args.frame : ctx && ctx.frameId != null ? +ctx.frameId : 0;
  const res = await runFrames(tab, "extract_text", fargs, [frameId], ms);
  if (!res.length) throw fail("frame_gone", `Frame ${frameId} did not answer.`);
  const x = unwrap(res[0]);
  if (frameId === 0 && !x.text && (args.mode || "main") !== "selection") {
    // a page whose real content lives in a frame (embedded apps): try the others
    const all = await runFrames(tab, "extract_text", fargs, null, ms);
    let best = x;
    for (const r of all) { try { const y = unwrap(r); if ((y.total_chars || 0) > (best.total_chars || 0)) best = { ...y, frame: r.frameId }; } catch (e) { /* skip */ } }
    return best;
  }
  return x;
}

async function elementInfoOp(args, ctx) {
  args = args || {};
  const tab = await getTab(args, ctx);
  guard(tab);
  if (args.n != null) {
    const { x, ref } = await runOnRef(tab, "element_info", { n: args.n, snap: args.snap }, ctx);
    const { local, ...rest } = x;
    return { n: +args.n, ...rest, ...(ref.frameId ? { frame: ref.frameId } : {}), snap: ref.globalSnap };
  }
  if (args.selector) {
    const c = await cacheFor(tab, true);
    const frameId = args.frame != null ? +args.frame : ctx && ctx.frameId != null ? +ctx.frameId : 0;
    const res = await runFrames(tab, "element_info", { selector: args.selector }, [frameId], timeoutOf(args, ctx));
    if (!res.length) throw fail("frame_gone", `Frame ${frameId} did not answer.`);
    const x = unwrap(res[0]);
    const { local, ...rest } = x;
    const n = assign(c, frameId, local, x.snap);
    persist(tab.id, c);
    return { n, ...rest, ...(frameId ? { frame: frameId } : {}), snap: c.snap };
  }
  throw fail("bad_args", "element_info needs n or selector.");
}

// ------------------------------------------------------------------------------------------------ registration
export function register(api) {
  const { registerOp, registerHook } = api;
  const meta = (extra) => ({ kind: "read", needsTab: true, frames: true, textFields: TEXT_FIELDS, ...extra });
  registerOp("state", stateOp, meta({ allowRestricted: true }));   // on a restricted page it still lists the tabs
  registerOp("find", findOp, meta());
  registerOp("read_table", readTableOp, meta());
  registerOp("extract_text", extractTextOp, meta());
  registerOp("element_info", elementInfoOp, meta());

  // a new document means every element number is void
  if (registerHook) {
    registerHook("onTabEvent", (ev) => {
      if (!ev) return;
      const id = ev.tabId != null ? ev.tabId : ev.data && ev.data.tabId;
      const kind = String(ev.type || ev.name || ev.kind || "");
      if (id != null && /nav|loading|commit|replace|remove|discard|reload/i.test(kind)) invalidate(id);
    });
  }
  if (globalThis.chrome && chrome.tabs) {
    try {
      chrome.tabs.onRemoved.addListener((id) => invalidate(id));
      chrome.tabs.onReplaced && chrome.tabs.onReplaced.addListener((added, removed) => invalidate(removed));
      chrome.tabs.onUpdated.addListener((id, info) => { if (info.status === "loading") invalidate(id); });
    } catch (e) { /* mocked chrome without these events */ }
  }
}

export const _internal = { merge, diffOf, lineOf, caches, runFrames, pageRun };
