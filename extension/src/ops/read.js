// Site readers and media control. Registers: read_site, media, video, pdf_text.
// Selectors live in src/content/readers/*.js (shipped code, never fetched). Every failure is THROWN as a
// NimbusError; the content scripts return {ok:false,error} envelopes only because executeScript cannot carry a
// thrown error out of the page reliably, and this file rethrows them.
import { extractPdfText } from "../content/readers/pdf_text.js";

export const READER_FILES = [
  "src/content/readers/common.js", "src/content/readers/media.js", "src/content/readers/youtube.js",
  "src/content/readers/gmail.js", "src/content/readers/whatsapp.js", "src/content/readers/gdocs.js",
  "src/content/readers/generic.js",
];
const RESTRICTED = /^(chrome|chrome-extension|chrome-untrusted|chrome-search|edge|brave|devtools|about|view-source|data|blob|filesystem|moz-extension):/i;
const STORE = /^https:\/\/(chrome\.google\.com\/webstore|chromewebstore\.google\.com|microsoftedge\.microsoft\.com\/addons)/i;
const PDF_MAX_BYTES = 40 * 1024 * 1024;

export function createReadOps(api, chromeApi) {
  const chrome_ = chromeApi || globalThis.chrome;
  const pdfCache = new Map();   // url -> Uint8Array, newest last, 2 entries

  function err(code, message, hint, retryable) {
    const C = api && api.errors && (api.errors.NimbusError || api.errors.Error);
    let e;
    try { e = C ? new C(code, message, { hint: hint || "", retryable: !!retryable }) : new Error(message); } catch (x) { e = new Error(message); }
    if (!e.code) e.code = code;
    if (e.hint === undefined) e.hint = hint || "";
    if (e.retryable === undefined) e.retryable = !!retryable;
    return e;
  }
  const rethrow = (e) => { throw err(e.code || "internal", e.message, e.hint, e.retryable); };

  async function resolveTab(args, ctx) {
    const id = (ctx && ctx.tabId) || args.tab || args.tabId;
    let tab;
    try {
      if (id) tab = await chrome_.tabs.get(id);
      else {
        const q = { active: true };
        if (args.windowId) q.windowId = args.windowId; else q.lastFocusedWindow = true;
        [tab] = await chrome_.tabs.query(q);
      }
    } catch (e) { throw err("no_tab", "that tab is gone", "List the tabs and pick another.", false); }
    if (!tab) throw err("no_tab", "no active tab", "Open a tab in a normal browser window.", false);
    return tab;
  }
  function checkScriptable(tab) {
    const url = tab.url || tab.pendingUrl || "";
    if (url && (RESTRICTED.test(url) || STORE.test(url))) {
      throw err("restricted_page", "the browser does not let extensions read this page (" + url.split(/[?#]/)[0].slice(0, 80) + ")", "Open an ordinary web page, or ask the user to copy what they need.");
    }
  }
  function mapScriptError(e) {
    const m = String((e && e.message) || e);
    if (/Cannot access|extensions gallery|cannot be scripted|Missing host permission|not allowed|blocked/i.test(m)) return err("restricted_page", "the browser blocks scripts on this page", "Some pages (store, PDF viewer chrome, other extensions) cannot be read.");
    if (/No tab with id|tab was closed/i.test(m)) return err("no_tab", "that tab is gone", "", false);
    if (/Frame with ID|frame was removed|No frame/i.test(m)) return err("frame_gone", "the frame went away while reading", "Read the page again.", true);
    if (e && e.code) return e;
    return err("internal", m.slice(0, 200), "", true);
  }
  const withTimeout = (p, ms) => new Promise((resolve, reject) => {
    const t = setTimeout(() => reject(err("timeout", "the page did not answer in " + Math.round(ms / 1000) + " s", "It may be busy or frozen. Try again.", true)), ms);
    p.then((v) => { clearTimeout(t); resolve(v); }, (e) => { clearTimeout(t); reject(e); });
  });

  async function ensureInjected(tabId, frameId, allFrames) {
    const target = allFrames ? { tabId, allFrames: true } : { tabId, frameIds: [frameId || 0] };
    let probe;
    try { probe = await chrome_.scripting.executeScript({ target, func: () => !!(globalThis.__nimbus && globalThis.__nimbus.readers && globalThis.__nimbus.readers.__v >= 1 && globalThis.__nimbus.readers.names().includes("site")) }); }
    catch (e) { throw mapScriptError(e); }
    const missing = probe.filter((r) => !r.result).map((r) => r.frameId);
    if (!missing.length) return;
    try { await chrome_.scripting.executeScript({ target: allFrames ? { tabId, frameIds: missing } : { tabId, frameIds: [frameId || 0] }, files: READER_FILES }); }
    catch (e) { throw mapScriptError(e); }
  }
  function runIn(tabId, frameId, name, a, ms) {
    return withTimeout(chrome_.scripting.executeScript({
      target: { tabId, frameIds: [frameId || 0] },
      func: (n, x) => globalThis.__nimbus.readers.run(n, x),
      args: [name, a],
    }), ms).then((r) => {
      const v = r && r[0] && r[0].result;
      if (!v) throw err("frame_gone", "the page gave no answer", "Reload the page and try again.", true);
      if (!v.ok) rethrow(v.error);
      return v.result;
    }, (e) => { throw e.code && !/Cannot access/.test(e.message || "") ? e : mapScriptError(e); });
  }
  const ms = (args) => Math.max(1000, Math.min(Number(args.timeout) || 20000, 120000));

  // ---- read_site
  async function readSite(args, ctx) {
    args = args || {};
    const tab = await resolveTab(args, ctx);
    checkScriptable(tab);
    const frame = (ctx && ctx.frameId) || args.frame || 0;
    await ensureInjected(tab.id, frame, false);
    const r = await runIn(tab.id, frame, "site", args, ms(args));
    if (r && r.kind === "doc" && !r.text && !r.error) throw err("not_visible", "empty document", "", true);
    return Object.assign({ tab: tab.id, url: tab.url }, r);
  }

  // ---- media: find the frame that really has the player, then act there
  const pickBest = (results) => results.filter((r) => r.result && r.result.ok && r.result.result && r.result.result.has_media)
    .sort((a, b) => b.result.result._score - a.result.result._score)[0];
  function strip(o) { if (o && typeof o === "object") { delete o._score; } return o; }

  async function allFramesStatus(tabId, timeout) {
    await ensureInjected(tabId, 0, true);
    const res = await withTimeout(chrome_.scripting.executeScript({
      target: { tabId, allFrames: true },
      func: (n, x) => globalThis.__nimbus.readers.run(n, x),
      args: ["media", { action: "status" }],
    }), timeout).catch((e) => { throw e.code ? e : mapScriptError(e); });
    return res;
  }
  async function mediaOne(tabId, args, timeout) {
    const status = await allFramesStatus(tabId, timeout);
    const best = pickBest(status);
    const action = String(args.action || "status").toLowerCase();
    if (!best) {
      if (action === "status") return { has_media: false, count: 0 };
      throw err("not_visible", "no video or audio on this page", "Open the page that plays it, or check other tabs.");
    }
    const frameId = args.frame !== undefined ? args.frame : best.frameId;
    if (action === "status") return strip(Object.assign({ frame: best.frameId, frames_with_media: status.filter((r) => r.result && r.result.ok && r.result.result.has_media).length }, best.result.result));
    const r = await runIn(tabId, frameId, "media", { action, value: args.value }, timeout);
    return strip(Object.assign({ frame: frameId }, r));
  }
  async function media(args, ctx) {
    args = args || {};
    const timeout = ms(args);
    if (args.all_tabs || args.tab === "all") {
      const tabs = await chrome_.tabs.query({});
      const rows = [];
      await Promise.all(tabs.map(async (t) => {
        if (!t.id || RESTRICTED.test(t.url || "") || STORE.test(t.url || "")) return;
        if (!t.audible && !args.include_silent) return;
        try { const s = await mediaOne(t.id, { action: "status" }, Math.min(timeout, 6000)); if (s.has_media) rows.push({ tab: t.id, title: (t.title || "").slice(0, 80), url: (t.url || "").slice(0, 120), audible: !!t.audible, active: t.active, paused: s.paused, at: s.at, duration: s.duration_text }); }
        catch (e) { /* a tab we cannot read is simply not listed */ }
      }));
      return { tabs: rows, count: rows.length };
    }
    const tab = await resolveTab(args, ctx);
    checkScriptable(tab);
    const r = await mediaOne(tab.id, args, timeout);
    return Object.assign({ tab: tab.id }, r);
  }

  // ---- video (YouTube controls, plus seek/speed/mute on any single player)
  async function video(args, ctx) {
    args = args || {};
    const tab = await resolveTab(args, ctx);
    checkScriptable(tab);
    const frame = (ctx && ctx.frameId) || args.frame || 0;
    await ensureInjected(tab.id, frame, false);
    const r = await runIn(tab.id, frame, "video", { action: args.action || "status", value: args.value }, ms(args));
    return Object.assign({ tab: tab.id }, r);
  }

  // ---- pdf_text
  const b64 = (str) => { const bin = atob(str); const u = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i); return u; };
  async function fetchBytes(url, tabId, timeout) {
    let swErr;
    try {
      const r = await withTimeout(fetch(url, { credentials: "include" }), timeout);
      if (!r.ok) throw err("internal", "the server answered " + r.status + " for the PDF", r.status === 401 || r.status === 403 ? "The file needs a login the extension cannot reuse." : "", r.status >= 500);
      const len = Number(r.headers.get("content-length") || 0);
      if (len > PDF_MAX_BYTES) throw err("unsupported", "PDF is larger than " + (PDF_MAX_BYTES >> 20) + " MB", "Ask for specific pages of a smaller file.");
      const buf = new Uint8Array(await r.arrayBuffer());
      if (buf.length > PDF_MAX_BYTES) throw err("unsupported", "PDF is larger than " + (PDF_MAX_BYTES >> 20) + " MB", "");
      return buf;
    } catch (e) { if (e && e.code && e.code !== "timeout") throw e; swErr = e; }
    if (!tabId) throw err("internal", "could not download the PDF: " + String(swErr && swErr.message || swErr).slice(0, 120), "", true);
    // the tab itself may be allowed where the worker is not (cookies, same origin)
    const res = await chrome_.scripting.executeScript({
      target: { tabId }, args: [url, PDF_MAX_BYTES],
      func: async (u, cap) => {
        try {
          const r = await fetch(u, { credentials: "include" });
          if (!r.ok) return { err: "status " + r.status };
          const b = new Uint8Array(await r.arrayBuffer());
          if (b.length > cap) return { err: "too big" };
          let s = ""; for (let i = 0; i < b.length; i += 0x8000) s += String.fromCharCode.apply(null, b.subarray(i, i + 0x8000));
          return { data: btoa(s) };
        } catch (e) { return { err: String(e && e.message || e) }; }
      },
    }).catch((e) => { throw mapScriptError(e); });
    const v = res && res[0] && res[0].result;
    if (!v || v.err) throw err("internal", "could not download the PDF (" + ((v && v.err) || "no answer") + ")", "Check the tab is still open and the file is reachable.", true);
    return b64(v.data);
  }
  async function pdfText(args, ctx) {
    args = args || {};
    let url = args.url, tab = null;
    if (!url) { tab = await resolveTab(args, ctx); url = tab.url || ""; }
    else if (ctx && ctx.tabId) { try { tab = await chrome_.tabs.get(ctx.tabId); } catch (e) { tab = null; } }
    if (!/^(https?|file|ftp):/i.test(url)) throw err("bad_args", "no PDF address to read", "Open the PDF in a tab, or pass its url.");
    let bytes = pdfCache.get(url);
    if (!bytes) {
      bytes = await fetchBytes(url, tab && /^https?:/i.test(tab.url || "") ? tab.id : null, ms(args));
      pdfCache.set(url, bytes);
      while (pdfCache.size > 2) pdfCache.delete(pdfCache.keys().next().value);
    }
    let r;
    try { r = await extractPdfText(bytes, { pages: args.pages, max_pages: args.max_pages }); }
    catch (e) { throw err(e.code === "unsupported" ? "unsupported" : "internal", String(e.message || e), e.code === "unsupported" ? "" : "The file may be damaged.", false); }
    const maxChars = Math.max(500, Math.min(400000, Number(args.max_chars) || 40000));
    let text = "", used = 0;
    for (const p of r.pages) {
      const chunk = "--- page " + p.n + " ---\n" + (p.text || "(no text on this page)") + "\n";
      if (text.length + chunk.length > maxChars && used) break;
      text += chunk.length > maxChars ? chunk.slice(0, maxChars) : chunk; used++;
    }
    const empty = r.pages.length > 0 && r.pages.every((p) => !p.text);
    return {
      url, page_count: r.page_count, pages_read: used, truncated: used < r.pages.length, scanned: empty || undefined,
      note: empty ? "no text layer: this looks like a scanned PDF; use a screenshot and read it visually" : undefined,
      text: text.trimEnd(),
    };
  }

  return { readSite, media, video, pdfText };
}

export function register(api) {
  const ops = createReadOps(api);
  api.registerOp("read_site", ops.readSite, { kind: "read", needsTab: true, frames: false });
  api.registerOp("media", ops.media, { kind: "act", needsTab: true, frames: true });
  api.registerOp("video", ops.video, { kind: "act", needsTab: true, frames: false });
  api.registerOp("pdf_text", ops.pdfText, { kind: "read", needsTab: false, frames: false });
}
