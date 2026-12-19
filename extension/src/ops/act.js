// Page action ops: click, type, key, hover, drag, select, scroll, click_selector, wait_for, upload_set,
// screenshot_element and batch. The work happens in the page (content/actions/*.js, one namespace per frame);
// this file targets the tab and frame, retries what is worth retrying, waits for navigations to settle, optionally
// sends trusted input through the debugger when the user granted it, and turns page failures into NimbusErrors.
import { NimbusError } from "../core/errors.js";
import { createInjector } from "../core/inject.js";
import { readFilePayload } from "../profile/files.js";
import { resolveRef } from "./state.js";

const DIR = "src/content/actions/";
export const WALLET_FILES = ["wallet/origin.js", "wallet/mask.js", "wallet/frames.js", "wallet/cart.js"];   // page helpers: masking and the pay-control classifier
export const FILES = [...WALLET_FILES, ...["util.js", "pointer.js", "keys.js", "form.js", "wait.js", "review.js", "wallet_guard.js", "index.js"].map((f) => DIR + f)];
export const NET_FILE = DIR + "net-main.js";

const C = () => globalThis.chrome;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const clamp = (n, lo, hi) => Math.min(hi, Math.max(lo, n));
const injector = () => createInjector(C());
const bad = (msg, hint) => new NimbusError("bad_args", msg, hint ? { hint } : {});

let api = null;
const touched = new Set();   // tabs where page actions ran (Stop aborts their waits)

// ---- talking to the page

function pageError(e) {
  return new NimbusError(e.code || "internal", e.message || "action failed", { hint: e.hint || undefined, detail: e.detail });
}
const isMissing = (e) => e && e.code === "unsupported" && /not loaded/.test(String(e.message));

async function page(tabId, frameId, op, args) {
  touched.add(tabId);
  const o = frameId !== undefined && frameId !== null ? { frameId } : { frameId: 0 };
  const inj = injector();
  let r;
  try { r = await inj.call(tabId, "actions", "run", [op, args], o); }
  catch (e) {
    if (!isMissing(e)) throw e;
    await inj.ensure(tabId, "actions", FILES, o);
    r = await inj.call(tabId, "actions", "run", [op, args], o);
  }
  if (!r || typeof r !== "object") throw new NimbusError("frame_gone", "The page did not answer.", { hint: "The page may be navigating. Wait for it to load and read it again." });
  if (r.ok === false) throw pageError(r.error || {});
  const { ok, ...rest } = r;
  return rest;
}

async function probeFrames(tabId, op, args) {
  const inj = injector();
  const run = () => inj.call(tabId, "actions", "run", ["probe", { ...args, probe_for: op }], { allFrames: true });
  let rs;
  try { rs = await run(); } catch (e) {
    if (!isMissing(e)) throw e;
    await inj.ensure(tabId, "actions", FILES, { allFrames: true });
    rs = await run();
  }
  return rs.filter((x) => x.result && x.result.ok && x.result.found).map((x) => x.frameId);
}

const hasTarget = (a, p = "") => a[p + "n"] != null || a[p + "selector"] || a[p + "role"] || a[p + "name"] || a[p + "text"] || a.__el;

// The daemon names elements by the number state gave them (global across frames). The page wants the frame, its own
// local number and its own snapshot id. No snapshot yet (a v1 daemon that marks elements itself): leave n alone.
async function translateRefs(a, ctx) {
  const out = { ...a };
  let frame;
  for (const key of ["n", "to_n"]) {
    if (a[key] === undefined || a[key] === null || a[key] === "") continue;
    let r;
    try { r = await resolveRef(ctx.tabId, a[key], key === "n" ? (a.snap !== undefined ? a.snap : ctx.snap) : undefined); }
    catch (e) { if (e && e.code === "stale_snapshot" && /No page snapshot/.test(String(e.message))) continue; throw e; }
    if (frame !== undefined && frame !== r.frameId) throw bad("the source and the target are in different frames", "Drag within one frame, or use coordinates.");
    frame = r.frameId;
    out[key] = r.local;
    out.snap = r.snap;
  }
  if (frame !== undefined) out.__frame = frame;
  return out;
}

// run `op` where the target lives: given frame, else the frame the ref points to, else top frame, else the iframe that has it
async function targeted(op, args, ctx, { wantTarget = true } = {}) {
  const tabId = ctx.tabId;
  let a = { ...args };
  if (a.snap === undefined && ctx.snap !== undefined) a.snap = ctx.snap;
  if (wantTarget && (a.n != null || a.to_n != null)) a = await translateRefs(a, ctx);
  if (ctx.frameId !== undefined) { delete a.__frame; return page(tabId, ctx.frameId, op, a); }
  if (a.__frame !== undefined) { const f = a.__frame; delete a.__frame; return page(tabId, f, op, a); }
  if (!wantTarget || !hasTarget(a)) return page(tabId, 0, op, a);
  const patient = a.wait_ms !== undefined ? a.wait_ms : (a.selector || a.text || a.role || a.name) ? 4000 : 0;
  try { return await page(tabId, 0, op, { ...a, wait_ms: 0 }); }
  catch (e) {
    if (!(e instanceof NimbusError) || e.code !== "stale_ref") throw e;
    let frames = [];
    try { frames = (await probeFrames(tabId, op, a)).filter((f) => f !== 0); } catch (_) { /* top frame error stands */ }
    if (frames.length) return page(tabId, frames[0], op, { ...a, wait_ms: 0 });
    if (patient > 0 && hasTarget(a)) return page(tabId, 0, op, { ...a, wait_ms: patient });
    throw e;
  }
}

// retry what clears by itself: animations finishing, dialogs closing
async function withRetry(fn, a, ctx) {
  const max = a.retries !== undefined ? clamp(Number(a.retries) || 0, 0, 3) : 1;
  let last;
  for (let i = 0; i <= max; i++) {
    try { return await fn(i); }
    catch (e) {
      last = e;
      const again = e instanceof NimbusError && (e.code === "blocked_by_overlay" || e.code === "not_visible" || e.code === "frame_gone") && !a.force;
      if (!again || i === max || (ctx.signal && ctx.signal.aborted)) throw e;
      // The page left while the action ran (a submit, a link): the action worked. Retrying would look for the element on the
      // new page and report a false stale_ref, so let the caller's survivedNavigation turn this into a success.
      if (e.code === "frame_gone" && ctx.tab && await survivedNavigation(e, ctx.tabId, ctx.tab)) throw e;
      if (e.code === "frame_gone") await waitStable(ctx.tabId, 4000);
      else await sleep(250 + 250 * i);
    }
  }
  throw last;
}

// ---- navigation awareness

async function getTab(tabId) { try { return await C().tabs.get(tabId); } catch (_) { return null; } }

function waitStable(tabId, ms) {
  return new Promise((resolve) => {
    let done = false;
    const fin = () => { if (done) return; done = true; clearTimeout(t); try { C().tabs.onUpdated.removeListener(on); } catch (_) { /* gone */ } resolve(); };
    const on = (id, info) => { if (id === tabId && info.status === "complete") fin(); };
    const t = setTimeout(fin, ms);
    try { C().tabs.onUpdated.addListener(on); } catch (_) { return fin(); }
    getTab(tabId).then((tab) => { if (!tab || tab.status === "complete") fin(); });
  });
}

// after an action: has the page started loading something? wait for it, report the new address
async function settle(tabId, before, a, res) {
  if (a.no_wait) return res;
  await sleep(50);
  let tab = await getTab(tabId);
  if (tab && tab.status === "loading") {
    await waitStable(tabId, clamp(Number(a.settle_ms) || 3000, 200, 15000));
    tab = await getTab(tabId);
  }
  if (tab && tab.url !== before.url) { res.url = tab.url; res.navigated = true; if (tab.title) res.title = tab.title; }
  return res;
}

function waitNewTab(openerId, ms) {
  return new Promise((resolve) => {
    let t;
    const on = (tab) => { if (tab.openerTabId === openerId) { clearTimeout(t); C().tabs.onCreated.removeListener(on); resolve({ id: tab.id, url: tab.pendingUrl || tab.url || "" }); } };
    t = setTimeout(() => { try { C().tabs.onCreated.removeListener(on); } catch (_) { /* gone */ } resolve(null); }, ms);
    try { C().tabs.onCreated.addListener(on); } catch (_) { clearTimeout(t); resolve(null); }
  });
}

// the page script died because the page navigated: if the tab really moved on, the action worked
async function survivedNavigation(e, tabId, before) {
  if (!(e instanceof NimbusError) || e.code !== "frame_gone") return null;
  await sleep(120);
  const tab = await getTab(tabId);
  if (tab && (tab.status === "loading" || tab.url !== before.url)) return tab;
  return null;
}

// ---- trusted input (debugger), only when the caller asks and the user granted the permission

async function debuggerGranted() {
  try { return !!(C().debugger && C().permissions && await C().permissions.contains({ permissions: ["debugger"] })); } catch (_) { return false; }
}
async function withDebugger(tabId, fn) {
  const target = { tabId };
  try { await C().debugger.attach(target, "1.3"); }
  catch (e) { if (!/already attached/i.test(String(e && e.message))) throw new NimbusError("unsupported", "Could not attach the debugger: " + String(e && e.message || e).slice(0, 100), { hint: "Close the developer tools on that tab, or retry without trusted." }); }
  const send = (m, p) => C().debugger.sendCommand(target, m, p || {});
  try { return await fn(send); }
  finally { try { await C().debugger.detach(target); } catch (_) { /* already detached */ } }
}
const wantsTrusted = async (a, ctx) => !!a.trusted && ctx.frameId === undefined && await debuggerGranted();

const KEYMAP = { Enter: [13, "Enter"], Tab: [9, "Tab"], Escape: [27, "Escape"], Backspace: [8, "Backspace"], Delete: [46, "Delete"], ArrowUp: [38, "ArrowUp"], ArrowDown: [40, "ArrowDown"],
  ArrowLeft: [37, "ArrowLeft"], ArrowRight: [39, "ArrowRight"], Home: [36, "Home"], End: [35, "End"], PageUp: [33, "PageUp"], PageDown: [34, "PageDown"], " ": [32, "Space"] };
const ALIAS = { esc: "Escape", return: "Enter", enter: "Enter", space: " ", del: "Delete", up: "ArrowUp", down: "ArrowDown", left: "ArrowLeft", right: "ArrowRight" };
export function cdpKey(spec) {
  const parts = String(spec).split("+").map((s) => s.trim());
  let key = parts.pop() || "+";
  let mods = 0;
  for (const p of parts) { const l = p.toLowerCase(); mods |= /^(alt|option)$/.test(l) ? 1 : /^(ctrl|control)$/.test(l) ? 2 : /^(meta|cmd|command|win)$/.test(l) ? 4 : /^shift$/.test(l) ? 8 : 0; }
  key = ALIAS[key.toLowerCase()] || key;
  const m = KEYMAP[key];
  const printable = key.length === 1 && !(mods & 6);
  const code = m ? m[1] : /^[a-z]$/i.test(key) ? "Key" + key.toUpperCase() : /^\d$/.test(key) ? "Digit" + key : "";
  const vk = m ? m[0] : key.length === 1 ? key.toUpperCase().charCodeAt(0) : 0;
  return { key, code, vk, mods, text: printable ? key : key === "Enter" ? "\r" : "" };
}
async function cdpPress(send, spec) {
  const k = cdpKey(spec);
  const base = { key: k.key, code: k.code, windowsVirtualKeyCode: k.vk, nativeVirtualKeyCode: k.vk, modifiers: k.mods };
  await send("Input.dispatchKeyEvent", { ...base, type: k.text ? "keyDown" : "rawKeyDown", text: k.text || undefined });
  await send("Input.dispatchKeyEvent", { ...base, type: "keyUp" });
}
const absPoint = (p, off) => [p[0] + ((off && off[0]) || 0), p[1] + ((off && off[1]) || 0)];
async function cdpClick(send, [x, y], a) {
  const button = a.button === "right" ? "right" : a.button === "middle" ? "middle" : "left";
  const n = a.double ? 2 : Math.max(1, Math.min(3, Number(a.count) || 1));
  await send("Input.dispatchMouseEvent", { type: "mouseMoved", x, y });
  for (let i = 1; i <= n; i++) {
    await send("Input.dispatchMouseEvent", { type: "mousePressed", x, y, button, clickCount: i, buttons: 1 });
    await send("Input.dispatchMouseEvent", { type: "mouseReleased", x, y, button, clickCount: i });
  }
}

// ---- ops

async function opClick(a, ctx) {
  const tabId = ctx.tabId;
  const before = ctx.tab || await getTab(tabId) || {};
  const run = async () => {
    if (await wantsTrusted(a, ctx)) {
      const prep = await targeted("click", { ...a, prepare: true }, ctx);
      await withDebugger(tabId, (send) => cdpClick(send, absPoint(prep.point, prep.frame_offset), a));
      return { clicked: (prep.target && prep.target.name) || "", tag: prep.target && prep.target.tag, point: prep.point, trusted: true };
    }
    return targeted("click", a, ctx);
  };
  let res;
  try { res = await withRetry(run, a, ctx); }
  catch (e) {
    const tab = await survivedNavigation(e, tabId, before);
    if (!tab) throw e;
    return { clicked: true, navigated: true, url: tab.url };
  }
  if (res.opens_new_tab) {
    let t = await waitNewTab(tabId, 1200);
    if (!t && /^https?:/i.test(res.href || "")) {   // a synthetic click is not a user gesture, so Chrome may block the popup: open the link ourselves
      try { const c = await C().tabs.create({ url: res.href, openerTabId: tabId, active: true }); t = { id: c.id, url: res.href, opened_by_nimbus: true }; } catch (_) { t = null; }
    }
    if (t) res.new_tab = t;
  }
  delete res.href;
  return settle(tabId, before, a, res);
}

async function opType(a, ctx) {
  const tabId = ctx.tabId;
  const before = ctx.tab || await getTab(tabId) || {};
  if (a.text === undefined && !a.clear) throw bad("type needs text", "Pass text (use clear:true to empty the field).");
  const args = { ...a, text: a.text === undefined ? "" : String(a.text) };
  if (args.n === "reply") { delete args.n; args.selector = "[data-nimbus-reply]"; }   // the message box that "reply to this" marked (conversation op)
  const run = async () => {
    if (await wantsTrusted(a, ctx)) {
      const prep = await targeted("type", { ...args, prepare: true }, ctx);   // refuses password fields, focuses, selects
      await withDebugger(tabId, async (send) => {
        if (args.text) await send("Input.insertText", { text: args.text });
        else await cdpPress(send, "Backspace");
        if (args.enter || args.submit) await cdpPress(send, "Enter");
      });
      return { typed: args.text.length, trusted: true, target: prep.target };
    }
    return targeted("type", args, ctx);
  };
  let res;
  try { res = await withRetry(run, a, ctx); }
  catch (e) {
    const tab = (a.enter || a.submit) ? await survivedNavigation(e, tabId, before) : null;
    if (!tab) throw e;
    return { typed: args.text.length, navigated: true, url: tab.url };
  }
  if (a.enter || a.submit) return settle(tabId, before, a, res);
  return res;
}

async function opKey(a, ctx) {
  const tabId = ctx.tabId;
  const before = ctx.tab || await getTab(tabId) || {};
  if (!a.key && !(Array.isArray(a.keys) && a.keys.length)) throw bad("key needs a key", "Pass key like Enter, Escape, ArrowDown or Control+A.");
  let res;
  try {
    if (await wantsTrusted(a, ctx) && a.key) {
      await targeted("key", { ...a, prepare: true }, ctx, {});   // focus and guard checks
      await withDebugger(tabId, async (send) => { for (let i = 0; i < clamp(Number(a.repeat) || 1, 1, 200); i++) await cdpPress(send, a.key); });
      res = { pressed: a.key, trusted: true };
    } else res = await withRetry(() => targeted("key", a, ctx), a, ctx);
  } catch (e) {
    const tab = await survivedNavigation(e, tabId, before);
    if (!tab) throw e;
    return { pressed: a.key, navigated: true, url: tab.url };
  }
  return settle(tabId, before, a, res);
}

async function opHover(a, ctx) {
  if (await wantsTrusted(a, ctx)) {
    const prep = await targeted("hover", { ...a, prepare: true }, ctx);
    await withDebugger(ctx.tabId, async (send) => { const [x, y] = absPoint(prep.point, prep.frame_offset); await send("Input.dispatchMouseEvent", { type: "mouseMoved", x, y }); await sleep(clamp(Number(a.hold_ms) || 250, 0, 3000)); });
    return { hovered: (prep.target && prep.target.name) || "", point: prep.point, trusted: true };
  }
  return withRetry(() => targeted("hover", a, ctx), a, ctx);
}

async function opDrag(a, ctx) {
  const before = ctx.tab || await getTab(ctx.tabId) || {};
  let res;
  if (await wantsTrusted(a, ctx)) {
    const prep = await targeted("drag", { ...a, prepare: true }, ctx);
    const steps = clamp(Number(a.steps) || 10, 2, 40);
    await withDebugger(ctx.tabId, async (send) => {
      const [x0, y0] = absPoint(prep.from, prep.frame_offset), [x1, y1] = absPoint(prep.to, prep.frame_offset);
      await send("Input.dispatchMouseEvent", { type: "mouseMoved", x: x0, y: y0 });
      await send("Input.dispatchMouseEvent", { type: "mousePressed", x: x0, y: y0, button: "left", clickCount: 1, buttons: 1 });
      for (let i = 1; i <= steps; i++) { await send("Input.dispatchMouseEvent", { type: "mouseMoved", x: x0 + (x1 - x0) * i / steps, y: y0 + (y1 - y0) * i / steps, button: "left", buttons: 1 }); await sleep(12); }
      await send("Input.dispatchMouseEvent", { type: "mouseReleased", x: x1, y: y1, button: "left", clickCount: 1 });
    });
    res = { dragged: (prep.target && prep.target.name) || "", from: prep.from, to: prep.to, trusted: true };
  } else res = await withRetry(() => targeted("drag", a, ctx), a, ctx);
  return settle(ctx.tabId, before, { ...a, settle_ms: 1000 }, res);
}

async function opSelect(a, ctx) {
  const before = ctx.tab || await getTab(ctx.tabId) || {};
  const res = await withRetry(() => targeted("select", a, ctx), a, ctx);
  return settle(ctx.tabId, before, { ...a, settle_ms: 1500 }, res);
}

async function opScroll(a, ctx) {
  return targeted("scroll", a, ctx);
}

// click_selector: the v1 op, kept; it is click with a selector (default first match, nth counts from 1, or from the end when negative)
async function opClickSelector(a, ctx) {
  if (!a.selector) throw bad("click_selector needs a selector", "Pass selector (CSS) and optionally nth and text.");
  return opClick({ ...a, nth: a.nth === undefined ? 1 : a.nth }, ctx);
}

// ---- wait_for: URL, title and load are checked here (they outlive a navigation); the rest runs in the page, in slices
function urlMatches(cond, url) {
  if (cond === undefined || cond === null || cond === "") return true;
  if (typeof cond === "object") {
    if (cond.equals !== undefined) return url === String(cond.equals);
    if (cond.regex !== undefined) { try { return new RegExp(String(cond.regex)).test(url); } catch (_) { throw bad("bad regular expression in url"); } }
    cond = cond.contains;
  }
  const s = String(cond);
  const m = s.match(/^\/(.+)\/([a-z]*)$/);
  if (m) { try { return new RegExp(m[1], m[2]).test(url); } catch (_) { throw bad("bad regular expression in url"); } }
  return url.includes(s);
}
export const _urlMatches = urlMatches;

async function opWaitFor(a, ctx) {
  const timeout = clamp(Number(a.timeout !== undefined ? a.timeout : 10000) || 10000, 100, 120000);
  const t0 = Date.now(), deadline = t0 + timeout;
  const tabId = ctx.tabId;
  const swConds = [];
  if (a.url !== undefined) swConds.push("url");
  if (a.title !== undefined) swConds.push("title");
  if (a.load || a.ready) swConds.push("load");
  const pageArgs = { ...a };
  for (const k of ["url", "title", "load", "ready", "timeout"]) delete pageArgs[k];
  const pageKeys = ["selector", "text", "text_gone", "role", "name", "dom_settle", "network_idle", "count"].filter((k) => pageArgs[k] !== undefined && pageArgs[k] !== false);
  if (!swConds.length && !pageKeys.length) throw bad("wait_for needs a condition", "Pass selector, text, text_gone, url, title, load, dom_settle or network_idle.");
  if (a.url !== undefined) urlMatches(a.url, "");   // validate a regex up front
  if (pageArgs.network_idle) { try { await injector().exec(tabId, { files: [NET_FILE], world: "MAIN", frameId: 0 }); } catch (_) { /* resource timing still works */ } }
  const slice = clamp(Math.max(700, 3 * Math.max(Number(pageArgs.dom_settle) || 0, Number(pageArgs.network_idle) || 0)), 700, 5000);
  const swUnmet = async () => {
    const tab = await getTab(tabId);
    if (!tab) throw new NimbusError("no_tab", "The tab was closed.");
    const u = [];
    if (a.url !== undefined && !urlMatches(a.url, tab.url || "")) u.push("url");
    if (a.title !== undefined && !(String(tab.title || "").toLowerCase().includes(String(a.title).toLowerCase()))) u.push("title");
    if ((a.load || a.ready) && tab.status !== "complete") u.push("load");
    return { unmet: u, tab };
  };
  const anyMode = !!a.any;
  let lastUnmet = [];
  while (true) {
    if (ctx.signal && ctx.signal.aborted) throw new NimbusError("stopped", "Stopped.");
    const sw = await swUnmet();
    const swMet = swConds.filter((c) => !sw.unmet.includes(c));
    let pageMet = null, pageUnmet = [];
    if (pageKeys.length) {
      if (!sw.tab.url || /^(chrome|edge|about|chrome-extension):/i.test(sw.tab.url)) throw new NimbusError("restricted_page", "This page cannot be scripted.");
      const left = deadline - Date.now();
      if (!(a.url !== undefined && sw.unmet.includes("url") && !anyMode)) {   // no point reading a page that is not the right one yet
        try {
          const r = await targeted("wait_for", { ...pageArgs, timeout: clamp(Math.min(left, slice), 50, 5000), wait_ms: 0 }, ctx, { wantTarget: false });
          pageMet = r.met || [];
        } catch (e) {
          if (e instanceof NimbusError && e.code === "timeout") pageUnmet = (e.detail && e.detail.unmet) || pageKeys;
          else if (e instanceof NimbusError && (e.code === "frame_gone" || e.code === "restricted_page") && Date.now() < deadline) { await waitStable(tabId, Math.min(left, 2000)); pageUnmet = pageKeys; }
          else throw e;
        }
      } else pageUnmet = pageKeys;
    }
    const allMet = (!sw.unmet.length) && (!pageKeys.length || pageMet);
    const someMet = swMet.length || pageMet;
    if (anyMode ? someMet : allMet) {
      return { waited_ms: Date.now() - t0, met: [...swMet, ...(pageMet || [])], url: sw.tab.url };
    }
    lastUnmet = [...sw.unmet, ...(pageKeys.length && !pageMet ? pageUnmet : [])];
    if (Date.now() >= deadline) break;
    if (!pageKeys.length || pageMet) await sleep(clamp(deadline - Date.now(), 0, 100));
  }
  throw new NimbusError("timeout", "timed out after " + (Date.now() - t0) + " ms waiting for " + lastUnmet.join(", "), {
    hint: "The page may be slow or the condition wrong. Read the page to see what is there.", detail: { unmet: lastUnmet },
  });
}

// ---- upload
const MAX_INLINE_BYTES = 6 * 1024 * 1024;
async function opUpload(a, ctx) {
  const ids = a.file_ids || (a.file_id ? [a.file_id] : []);
  const files = [];
  for (const id of ids) {
    let p = null;
    try { p = await readFilePayload(String(id)); } catch (e) { throw new NimbusError("internal", "Could not read the stored file: " + String(e && e.message || e).slice(0, 80)); }
    if (!p) throw bad("no stored file " + id, "List the files the user added with files_list and pass one of those ids.");
    files.push({ name: p.name, type: p.type, data_base64: p.base64 });
  }
  let inline = 0;
  for (const f of a.files || []) {
    const b = f.data_base64 || f.base64 || "";
    inline += b.length * 0.75;
    if (!b || !f.name) throw bad("an inline file needs name and base64 data");
    files.push({ name: String(f.name).slice(0, 200), type: f.type || "application/octet-stream", data_base64: b });
  }
  if (inline > MAX_INLINE_BYTES) throw bad("inline files are limited to 6 MB", "Ask the user to add the file in the Nimbus options and pass file_id.");
  if (!files.length) throw bad("no file to upload", "Pass file_id (from files_list), or ask the user to add the file in the Nimbus options page.");
  const before = ctx.tab || await getTab(ctx.tabId) || {};
  const res = await withRetry(() => targeted("upload", { ...a, files, file_ids: undefined }, ctx), a, ctx);
  return settle(ctx.tabId, before, { ...a, settle_ms: 1000 }, res);
}

// ---- screenshot_element
function b64(buf) {
  const u = new Uint8Array(buf);
  let s = "";
  for (let i = 0; i < u.length; i += 0x8000) s += String.fromCharCode.apply(null, u.subarray(i, i + 0x8000));
  return btoa(s);
}
export async function cropImage(dataUrl, rect, viewport) {
  if (typeof OffscreenCanvas === "undefined" || typeof createImageBitmap === "undefined") return null;
  const blob = await (await fetch(dataUrl)).blob();
  const probe = await createImageBitmap(blob);
  const k = viewport && viewport[0] ? probe.width / viewport[0] : 1;
  const sx = Math.max(0, Math.round(rect.x * k)), sy = Math.max(0, Math.round(rect.y * k));
  const sw = Math.max(1, Math.min(probe.width - sx, Math.round(rect.width * k))), sh = Math.max(1, Math.min(probe.height - sy, Math.round(rect.height * k)));
  const canvas = new OffscreenCanvas(sw, sh);
  canvas.getContext("2d").drawImage(probe, sx, sy, sw, sh, 0, 0, sw, sh);
  if (probe.close) probe.close();
  const out = await canvas.convertToBlob({ type: "image/png" });
  return { image: "data:image/png;base64," + b64(await out.arrayBuffer()), width: sw, height: sh };
}

async function opShotElement(a, ctx) {
  const tabId = ctx.tabId;
  const info = await targeted("rect", a, ctx);
  let tab = await getTab(tabId);
  if (!tab) throw new NimbusError("no_tab", "The tab was closed.");
  if (!tab.active) { await C().tabs.update(tabId, { active: true }); await sleep(150); tab = await getTab(tabId); }
  let full;
  try { full = await C().tabs.captureVisibleTab(tab.windowId, { format: "png" }); }
  catch (e) { throw new NimbusError("not_visible", "Could not capture the window: " + String(e && e.message || e).slice(0, 100), { hint: "The window may be minimised. Restore it and retry.", retryable: true }); }
  let cropped = null;
  try { cropped = await cropImage(full, info.rect, info.viewport); } catch (_) { cropped = null; }
  const out = { rect: info.rect, clipped: !!info.clipped, target: info.target, tabId, mime: "image/png" };
  if (ctx.frameId) out.frame_relative = true;
  if (cropped) return { ...out, image: cropped.image, width: cropped.width, height: cropped.height, cropped: true };
  return { ...out, image: full, cropped: false, note: "The element could not be cropped here; the whole visible tab is returned with its rectangle." };
}

// ---- batch
const NO_BATCH = new Set(["batch"]);
const FOLLOWS_TAB = new Set(["switch_tab", "open_tabs", "close_tab", "close_tabs"]);
async function opBatch(a, ctx) {
  const ops = a.ops;
  if (!Array.isArray(ops) || !ops.length) throw bad("batch needs ops", "Pass ops:[{op, args}, ...].");
  if (ops.length > 40) throw bad("at most 40 steps in a batch", "Split it.");
  const stopOnError = a.stop_on_error !== false;
  let pinned = a.tab !== undefined ? a.tab : undefined;
  if (pinned === undefined) { try { pinned = (await ctx.getTab()).id; } catch (_) { pinned = undefined; } }
  const results = [];
  let stoppedAt = null;
  for (let i = 0; i < ops.length; i++) {
    const sub = ops[i] || {};
    const name = sub.op;
    if (typeof name !== "string" || NO_BATCH.has(name)) { results.push({ ok: false, error: { code: "bad_args", message: "step " + (i + 1) + " has no valid op", retryable: false } }); if (stopOnError) { stoppedAt = i; break; } continue; }
    let args;
    if (sub.args && typeof sub.args === "object") args = sub.args;
    else { const { op, args: _a, snap, timeout, ...flat } = sub; args = flat; }
    if (ctx.signal && ctx.signal.aborted) { stoppedAt = i; break; }
    try {
      const r = await ctx.call(name, args, { tab: sub.tab !== undefined ? sub.tab : pinned, snap: sub.snap, timeout: sub.timeout });
      results.push({ ok: true, result: r });
      if (FOLLOWS_TAB.has(name)) pinned = undefined;
    } catch (e) {
      results.push({ ok: false, error: { code: e.code || "internal", message: String(e.message || e), hint: e.hint, retryable: !!e.retryable } });
      if (stopOnError) { stoppedAt = i; break; }
    }
    if (sub.delay_ms) await sleep(clamp(Number(sub.delay_ms) || 0, 0, 5000));
  }
  if (ctx.v === 1) return results.map((r) => (r.ok ? { ok: true, data: r.result } : { ok: false, error: r.error.message }));   // speed-bridge shape
  const out = { results, completed: results.filter((r) => r.ok).length, total: ops.length };
  if (stoppedAt !== null) out.stopped_at = stoppedAt + 1;
  return out;
}

// ---- registration
export function register(a) {
  api = a;
  const { registerOp } = a;
  const act = { kind: "act", needsTab: true, frames: true };
  registerOp("click", opClick, act);
  registerOp("click_selector", opClickSelector, act);
  registerOp("type", opType, act);
  registerOp("key", opKey, act);
  registerOp("hover", opHover, act);
  registerOp("drag", opDrag, act);
  registerOp("select", opSelect, act);
  registerOp("scroll", opScroll, { kind: "read", needsTab: true, frames: true, lock: "exclusive" });
  registerOp("wait_for", opWaitFor, { kind: "read", needsTab: true, frames: true, lock: "shared", timeout: 125000 });
  registerOp("upload_set", opUpload, { kind: "sensitive", needsTab: true, frames: true });
  registerOp("screenshot_element", opShotElement, { kind: "read", needsTab: true, frames: true });
  // review pause and drawing follow: look only, no event reaches the page (content/actions/review.js)
  const look = { kind: "read", needsTab: true, frames: true, lock: "shared" };
  registerOp("highlight", (args, ctx) => targeted("highlight", { ...args, wait_ms: 0 }, ctx).catch(() => ({ exists: false })), look);
  registerOp("unhighlight", (args, ctx) => targeted("unhighlight", args, ctx, { wantTarget: false }), look);
  registerOp("probe", (args, ctx) => targeted("probe_el", { ...args, wait_ms: 0 }, ctx).catch(() => ({ exists: false })), look);
  registerOp("draw_anchor", (args, ctx) => targeted("draw_anchor", args, ctx).catch(() => ({ nd: null })), look);
  registerOp("draw_rects", (args, ctx) => targeted("draw_rects", args, ctx, { wantTarget: false }), look);
  registerOp("draw_watch", (args, ctx) => targeted("draw_watch", args, ctx, { wantTarget: false }), look);
  registerOp("batch", opBatch, { kind: "act", needsTab: false, lock: "none", timeout: 120000, snap: false });
  a.registerHook && a.registerHook("onStop", async () => {
    const tabs = [...touched];
    touched.clear();
    await Promise.all(tabs.map((id) => C().scripting.executeScript({ target: { tabId: id, allFrames: true }, func: () => { const x = globalThis.__nimbus && globalThis.__nimbus.actions; if (x && x.abort) x.abort(); } }).catch(() => {})));
  });
  try { C().tabs.onRemoved.addListener((id) => touched.delete(id)); } catch (_) { /* no tabs api in tests */ }
}

export const _internals = { targeted, page, FILES, settle, cdpKey, opBatch };
