// Tab and window ops: navigate, back, forward, reload, switch_tab, close_tab, tabs, windows, wait_load,
// screenshot, plus multi-tab helpers (open_tabs, close_tabs, find_tabs, wait_tabs).
// Rules: focus is only taken when the request says so ({focus:true}); waiting never blocks the op queue for longer
// than the caller's ms (capped) and is cancelled by Stop; every tab id is validated before use.
import { makeError, isInt, arg, clip, hostOf, isRestrictedUrl } from "./util.js";

const WAIT_DEFAULT = 8000, WAIT_MAX = 30000;
const BLOCKED_SCHEMES = /^(javascript|data|vbscript|blob|filesystem):/i;
const OPEN_SCHEMES = new Set(["http", "https", "file", "chrome", "edge", "brave", "view-source"]);
const LOCAL_HOST = /^(localhost|[\w-]+\.localhost|\[::1\]|127(\.\d{1,3}){3}|0\.0\.0\.0|10(\.\d{1,3}){3}|192\.168(\.\d{1,3}){2}|172\.(1[6-9]|2\d|3[01])(\.\d{1,3}){2}|[\w-]+(\.[\w-]+)*\.(local|test|home|lan|internal))(:\d+)?([/?#]|$)/i;

// ---- URL handling (pure, tested directly)

// Turns what the agent said into a URL Chrome can open. Returns { url, local } or throws { code, message, hint }.
export function normalizeUrl(input) {
  const raw = String(input == null ? "" : input).trim();
  const bad = (message, hint, code = "bad_args") => { const e = new Error(message); e.code = code; e.hint = hint; return e; };
  if (!raw) throw bad("no url given", "pass the address to open, e.g. example.com or localhost:3000");
  if (BLOCKED_SCHEMES.test(raw)) throw bad("that kind of address is not allowed", "only web addresses can be opened", "blocked_by_policy");
  if (/\s/.test(raw)) throw bad("an address can not contain spaces", "to search, open the search engine and type the query");
  let url;
  if (/^about:blank$/i.test(raw)) return { url: "about:blank", local: false };
  const m = raw.match(/^([a-z][a-z0-9+.-]*):\/\//i);
  if (m) {
    if (!OPEN_SCHEMES.has(m[1].toLowerCase())) throw bad("unsupported address type " + m[1], "use http, https or file");
    url = raw;
  } else if (/^view-source:/i.test(raw)) {
    url = raw;
  } else if (/^[a-z][a-z0-9+.-]*:(?!\d)/i.test(raw) && !LOCAL_HOST.test(raw)) {
    throw bad("unsupported address: " + clip(raw, 40), "use http, https or file addresses");
  } else if (LOCAL_HOST.test(raw)) {
    url = "http://" + raw;
  } else {
    const host = raw.split(/[/?#]/)[0].replace(/:\d+$/, "");
    if (!/^[^.]+\.[^.]+/.test(host) && !/^\[[0-9a-f:]+\]$/i.test(host)) {
      throw bad("not a full web address: " + clip(raw, 40), "give a domain like youtube.com, or localhost:3000");
    }
    url = "https://" + raw;
  }
  let parsed;
  try { parsed = new URL(url); } catch (_) { throw bad("not a valid address: " + clip(raw, 40), "check the address"); }
  const local = /^(localhost|127\.|\[::1\]|::1)/.test(parsed.hostname) || LOCAL_HOST.test(parsed.host);
  return { url: parsed.href, local };
}

// ---- module state

let api = null;
const waiters = new Set();            // cancel functions of in-flight waits (Stop calls them)
let opened = new Set();               // tab ids Nimbus opened in this task (so they can be closed together)
const OPENED_KEY = "nimbus.openedTabs";

async function loadOpened() {
  try {
    const s = globalThis.chrome.storage && globalThis.chrome.storage.session;
    if (!s) return;
    const got = await s.get(OPENED_KEY);
    if (Array.isArray(got && got[OPENED_KEY])) opened = new Set(got[OPENED_KEY]);
  } catch (_) {}
}
function saveOpened() {
  try {
    const s = globalThis.chrome.storage && globalThis.chrome.storage.session;
    if (s) s.set({ [OPENED_KEY]: [...opened] }).catch(() => {});
  } catch (_) {}
}
function track(id) { opened.add(id); saveOpened(); }
function untrack(id) { if (opened.delete(id)) saveOpened(); }

const C = () => globalThis.chrome;
const fail = (code, message, hint, retryable) => makeError(api, code, message, hint, retryable);

// ---- tab resolution

async function getTab(id) {
  if (!isInt(id)) throw fail("bad_args", "tab must be a tab id number", "call tabs to see the ids");
  try { return await C().tabs.get(id); }
  catch (_) { throw fail("no_tab", "tab " + id + " does not exist", "it may have been closed; call tabs to list the open ones"); }
}

async function activeTabIn(windowId) {
  const q = isInt(windowId) ? { active: true, windowId } : { active: true, lastFocusedWindow: true };
  let [tab] = await C().tabs.query(q);
  if (!tab && !isInt(windowId)) [tab] = await C().tabs.query({ active: true, currentWindow: true });
  if (!tab) throw fail("no_tab", "no active tab", "open a browser window first");
  return tab;
}

// The tab an op acts on: explicit args.tab, else the router's tab, else the active tab of args.windowId or the
// last focused window.
async function resolveTab(args, ctx) {
  const explicit = arg(args, "tab");
  if (explicit !== undefined && explicit !== null) return getTab(Number(explicit));
  const fromCtx = ctx && (ctx.tabId !== undefined ? ctx.tabId : ctx.tab && ctx.tab.id);
  if (isInt(fromCtx)) return getTab(fromCtx);
  return activeTabIn(arg(args, "windowId"));
}

async function pickWindow(args) {
  const wid = arg(args, "windowId");
  if (isInt(wid)) {
    try { return await C().windows.get(wid); } catch (_) { throw fail("no_tab", "window " + wid + " does not exist", "call windows to list them"); }
  }
  const wins = await C().windows.getAll({ windowTypes: ["normal"] });
  wins.sort((a, b) => (b.focused ? 1 : 0) - (a.focused ? 1 : 0));
  if (!wins.length) throw fail("no_tab", "no browser window is open", "open a Chrome window, then retry");
  return wins[0];
}

// ---- waiting for a load (event driven, cancellable, capped)

// Resolves { status, url, timedOut }. `after` is a promise for the navigation start (so a tab that is already
// "complete" from the previous page is not mistaken for the new load). Stop cancels it.
function waitForLoad(tabId, ms, { expectNav = true } = {}) {
  const limit = Math.min(Math.max(Number(ms) || WAIT_DEFAULT, 0), WAIT_MAX);
  return new Promise((resolve) => {
    let sawLoading = !expectNav, finished = false, grace = null;
    const finish = async (timedOut, stopped) => {
      if (finished) return; finished = true;
      C().tabs.onUpdated.removeListener(on); clearTimeout(timer); clearTimeout(grace); waiters.delete(cancel);
      let tab = null;
      try { tab = await C().tabs.get(tabId); } catch (_) {}
      resolve({ status: tab ? tab.status : "gone", url: tab ? tab.url || tab.pendingUrl || "" : "", timedOut: !!timedOut, stopped: !!stopped });
    };
    const on = (id, info) => {
      if (id !== tabId) return;
      if (info.status === "loading") sawLoading = true;
      if (info.status === "complete" && sawLoading) finish(false);
    };
    const cancel = () => finish(false, true);
    waiters.add(cancel);
    C().tabs.onUpdated.addListener(on);
    const timer = setTimeout(() => finish(true), limit);
    // The load may already have started or finished before this listener existed (same-document or cached
    // navigations never report "loading"): after a short grace, trust the tab's own state.
    const check = async () => {
      try {
        const tab = await C().tabs.get(tabId);
        if (tab.status === "loading") sawLoading = true;
        else if (!expectNav || sawLoading) finish(false);
      } catch (_) { finish(false); }
    };
    check();
    grace = setTimeout(async () => {
      if (finished || sawLoading) return;
      try { const tab = await C().tabs.get(tabId); if (tab.status === "complete") finish(false); } catch (_) { finish(false); }
    }, 500);
  });
}

function pageInfo(tab, w) {
  return { tabId: tab.id, windowId: tab.windowId, url: tab.url || tab.pendingUrl || "", title: clip(tab.title || "", 100),
    status: w ? w.status : tab.status, loaded: w ? w.status === "complete" : tab.status === "complete", ...(w && w.timedOut ? { timedOut: true } : {}) };
}

// ---- ops

async function opNavigate(args, ctx) {
  const { url, local } = normalizeUrl(arg(args, "url"));
  const wait = arg(args, "wait", "load");
  const ms = arg(args, "ms", WAIT_DEFAULT);
  let tab;
  if (arg(args, "newTab") || arg(args, "new_tab")) {
    const win = await pickWindow(args);
    tab = await C().tabs.create({ url, active: arg(args, "active", true) !== false, windowId: win.id });
    track(tab.id);
    if (arg(args, "focus")) C().windows.update(win.id, { focused: true }).catch(() => {});   // only when asked
  } else {
    const t0 = await resolveTab(args, ctx);
    tab = await C().tabs.update(t0.id, { url });
    if (!tab) throw fail("no_tab", "the tab went away", "call tabs and retry");
    if (arg(args, "focus")) C().windows.update(tab.windowId, { focused: true }).catch(() => {});
  }
  let w = null;
  if (wait !== "none") w = await waitForLoad(tab.id, ms, { expectNav: true });
  const fresh = w ? await C().tabs.get(tab.id).catch(() => tab) : tab;
  return { ...pageInfo(fresh, w), tab: fresh.id, requested: url, ...(local ? { local: true } : {}) };
}

async function opHistory(dir, args, ctx) {
  const tab = await resolveTab(args, ctx);
  try { await (dir < 0 ? C().tabs.goBack(tab.id) : C().tabs.goForward(tab.id)); }
  catch (_) { throw fail("unsupported", dir < 0 ? "no earlier page in this tab" : "no later page in this tab", "use navigate to open an address"); }
  const w = await waitForLoad(tab.id, arg(args, "ms", WAIT_DEFAULT), { expectNav: true });
  return pageInfo(await C().tabs.get(tab.id).catch(() => tab), w);
}

async function opReloadPage(args, ctx) {
  const tab = await resolveTab(args, ctx);
  await C().tabs.reload(tab.id, { bypassCache: !!arg(args, "bypassCache", arg(args, "hard", false)) });
  if (arg(args, "wait", "load") === "none") return pageInfo(tab);
  const w = await waitForLoad(tab.id, arg(args, "ms", WAIT_DEFAULT), { expectNav: true });
  return pageInfo(await C().tabs.get(tab.id).catch(() => tab), w);
}

// "reload" from the v1 daemon reloads the EXTENSION after an update on disk; any page-ish arg makes it a page reload.
async function opReload(args, ctx) {
  const pagey = ["tab", "page", "bypassCache", "hard", "windowId"].some((k) => arg(args, k) !== undefined);
  if (pagey) return opReloadPage(args, ctx);
  setTimeout(() => C().runtime.reload(), 100);
  return { reloading: "extension" };
}

async function opSwitchTab(args) {
  const tab = await getTab(Number(arg(args, "tab")));
  await C().tabs.update(tab.id, { active: true });          // does not raise the window
  if (arg(args, "focus")) await C().windows.update(tab.windowId, { focused: true }).catch(() => {});
  return pageInfo(await C().tabs.get(tab.id).catch(() => tab));
}

async function opCloseTab(args, ctx) {
  const tab = await resolveTab(args, ctx);
  const [inWindow, wins] = await Promise.all([C().tabs.query({ windowId: tab.windowId }), C().windows.getAll({ windowTypes: ["normal"] })]);
  if (inWindow.length === 1 && wins.length <= 1 && !arg(args, "force")) {
    throw fail("bad_args", "that is the only open tab; closing it closes the browser", "pass force:true if that is what the user wants");
  }
  await C().tabs.remove(tab.id);
  untrack(tab.id);
  return { closed: tab.id, remaining: inWindow.length - 1 };
}

function tabRow(t) {
  return { id: t.id, windowId: t.windowId, index: t.index, active: !!t.active, title: clip(t.title || "", 80), url: clip(t.url || t.pendingUrl || "", 200),
    status: t.status, pinned: !!t.pinned, audible: !!t.audible, ...(t.groupId > 0 ? { groupId: t.groupId } : {}), ...(opened.has(t.id) ? { openedByNimbus: true } : {}), ...(Number.isInteger(t.openerTabId) ? { openerTabId: t.openerTabId } : {}) };
}

async function opTabs(args) {
  const wid = arg(args, "windowId");
  const q = arg(args, "all") ? {} : isInt(wid) ? { windowId: wid } : { lastFocusedWindow: true };
  let tabs = await C().tabs.query(q);
  const needle = String(arg(args, "query", "")).toLowerCase();
  if (needle) tabs = tabs.filter((t) => ((t.title || "") + " " + (t.url || "")).toLowerCase().includes(needle));
  return { tabs: tabs.map(tabRow) };
}

async function opWindows() {
  const wins = await C().windows.getAll({ windowTypes: ["normal"], populate: true });
  // v1 fields (id, focused, title) are kept; the rest is additive.
  return wins.map((w) => {
    const active = (w.tabs || []).find((t) => t.active) || {};
    return { id: w.id, focused: !!w.focused, title: active.title || "", state: w.state, incognito: !!w.incognito, tabCount: (w.tabs || []).length, activeTab: active.id };
  });
}

async function opWaitLoad(args, ctx) {
  const tab = await resolveTab(args, ctx);
  const w = await waitForLoad(tab.id, arg(args, "ms", WAIT_DEFAULT), { expectNav: !!arg(args, "expectNav", false) });
  return pageInfo(await C().tabs.get(tab.id).catch(() => tab), w);
}

async function opScreenshot(args, ctx) {
  const tab = await resolveTab(args, ctx);
  if (isRestrictedUrl(tab.url)) throw fail("restricted_page", "this page can not be captured", "chrome:// and store pages are off limits; open a normal page");
  if (!tab.active) {
    if (!arg(args, "activate")) throw fail("not_visible", "that tab is in the background; only the visible tab can be captured", "pass activate:true to show it first, or switch_tab");
    await C().tabs.update(tab.id, { active: true });
    await new Promise((r) => setTimeout(r, 150));
  }
  const format = arg(args, "format", "png") === "jpeg" ? "jpeg" : "png";
  const quality = Math.min(100, Math.max(10, Number(arg(args, "quality", 80)) || 80));
  const cap = async (fmt, q) => C().tabs.captureVisibleTab(tab.windowId, fmt === "jpeg" ? { format: "jpeg", quality: q } : { format: "png" });
  let image, used = format;
  try { image = await cap(format, quality); }
  catch (e) { throw fail("not_visible", "could not capture the window: " + clip(String((e && e.message) || e), 100), "the window may be minimised; restore it and retry", true); }
  if (image.length > 8 * 1024 * 1024 && format === "png") { image = await cap("jpeg", 70); used = "jpeg"; }
  return { image, mime: "image/" + used, tabId: tab.id, windowId: tab.windowId, bytes: Math.round(image.length * 0.75) };
}

// ---- multi-tab helpers

async function opOpenTabs(args) {
  const urls = arg(args, "urls");
  if (!Array.isArray(urls) || !urls.length) throw fail("bad_args", "urls must be a non-empty list", "pass urls:[...]");
  if (urls.length > 10) throw fail("bad_args", "at most 10 tabs at once", "split the list");
  const win = await pickWindow(args);
  const active = !!arg(args, "active", false);
  const created = [];
  const results = [];
  for (let i = 0; i < urls.length; i++) {
    let n;
    try { n = normalizeUrl(urls[i]); } catch (e) { results.push({ url: String(urls[i]), error: e.message, code: e.code }); continue; }
    const tab = await C().tabs.create({ url: n.url, active: active && i === 0, windowId: win.id });
    track(tab.id);
    created.push(tab.id);
    results.push({ tabId: tab.id, url: n.url });
  }
  if (arg(args, "wait", "load") !== "none" && created.length) {
    const waits = await Promise.all(created.map((id) => waitForLoad(id, arg(args, "ms", WAIT_DEFAULT), { expectNav: true })));
    for (let i = 0; i < created.length; i++) {
      const r = results.find((x) => x.tabId === created[i]);
      r.status = waits[i].status; r.title = clip((await C().tabs.get(created[i]).catch(() => ({}))).title || "", 80);
    }
  }
  if (arg(args, "focus")) C().windows.update(win.id, { focused: true }).catch(() => {});
  return { windowId: win.id, tabs: results };
}

async function opCloseTabs(args) {
  let ids = arg(args, "tabs");
  if (ids === "opened") ids = [...opened];
  if (!Array.isArray(ids) || !ids.length) throw fail("bad_args", "tabs must be a list of tab ids, or \"opened\"", "call tabs to see the ids");
  const all = new Set((await C().tabs.query({})).map((t) => t.id));
  const closed = [], missing = [];
  for (const id of ids) {
    if (!isInt(id) || !all.has(id)) { missing.push(id); untrack(id); continue; }
    await C().tabs.remove(id).catch(() => {});
    untrack(id); closed.push(id);
  }
  return { closed, missing };
}

async function opWaitTabs(args) {
  const ids = arg(args, "tabs");
  if (!Array.isArray(ids) || !ids.length) throw fail("bad_args", "tabs must be a list of tab ids", "call tabs to see the ids");
  const rs = await Promise.all(ids.map(async (id) => {
    try { await getTab(id); } catch (e) { return { tabId: id, status: "gone" }; }
    const w = await waitForLoad(id, arg(args, "ms", WAIT_DEFAULT), { expectNav: false });
    return { tabId: id, status: w.status, timedOut: w.timedOut };
  }));
  return { tabs: rs, allLoaded: rs.every((r) => r.status === "complete") };
}

// ---- registration

export function register(a) {
  api = a;
  const reg = a.registerOp;
  const read = { kind: "read", needsTab: false, frames: false };
  reg("navigate", opNavigate, { kind: "nav", needsTab: false, frames: false });
  reg("back", (args, ctx) => opHistory(-1, args, ctx), { kind: "nav", needsTab: false, frames: false });
  reg("forward", (args, ctx) => opHistory(1, args, ctx), { kind: "nav", needsTab: false, frames: false });
  reg("reload", opReload, { kind: "nav", needsTab: false, frames: false });
  reg("reload_page", opReloadPage, { kind: "nav", needsTab: false, frames: false });
  reg("switch_tab", opSwitchTab, { kind: "act", needsTab: false, frames: false });
  reg("close_tab", opCloseTab, { kind: "act", needsTab: false, frames: false });
  reg("tabs", opTabs, read);
  reg("windows", opWindows, read);
  reg("wait_load", opWaitLoad, read);
  reg("screenshot", opScreenshot, read);
  reg("open_tabs", opOpenTabs, { kind: "nav", needsTab: false, frames: false });
  reg("close_tabs", opCloseTabs, { kind: "act", needsTab: false, frames: false });
  reg("wait_tabs", opWaitTabs, read);
  a.registerHook && a.registerHook("onStop", () => { for (const cancel of [...waiters]) cancel(); });
  if (C() && C().tabs && C().tabs.onRemoved) C().tabs.onRemoved.addListener((id) => untrack(id));
  loadOpened();
}

export const _internals = { waitForLoad, hostOf };
