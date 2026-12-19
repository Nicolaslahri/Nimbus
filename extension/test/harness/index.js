// Nimbus Hands test harness (node + jsdom). Import from a test file:
//
//   import { loadFixture, attachPage, createChrome, installChrome, FakeWebSocket, FakeDaemon, waitFor, extPath } from "../harness/index.js";
//
// Typical content-script test:
//   const page = await loadFixture("forms.html");             // jsdom window with layout stubs
//   page.inject("src/content/snapshot/snapshot.js");           // run a classic content script in the page
//   const out = page.eval("globalThis.__nimbus.snapshot.take()");
//   page.close();
//
// Typical background test (no DOM):
//   const chrome = createChrome(); const uninstall = installChrome(chrome);
//   const tab = chrome.__fake.seed({ url: "https://example.test/" });
//   ... import("../../src/background.js") ...; uninstall();
//
// Typical integration test (background code driving a real jsdom page through chrome.scripting):
//   const page = await loadFixture("forms.html");
//   const { chrome, tab } = await pageChrome(page);           // chrome.scripting.executeScript now runs func/files in the page
//
// Needs `npm install` in extension/ (jsdom). Everything is ESM.

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { installLayout } from "./layout.js";
import { createChrome, installChrome, FakeWebSocket, FakeDaemon, Event as FakeEvent, isRestrictedUrl } from "../mocks/chrome.js";

export { createChrome, installChrome, FakeWebSocket, FakeDaemon, FakeEvent, isRestrictedUrl, installLayout };

const here = path.dirname(fileURLToPath(import.meta.url));
export const EXT_ROOT = path.resolve(here, "..", "..");            // .../extension
export const FIXTURES_DIR = path.resolve(here, "..", "fixtures");
export const extPath = (...p) => path.join(EXT_ROOT, ...p);
export const fixturePath = (name) => path.join(FIXTURES_DIR, name);
export const readFixture = (name) => fs.readFileSync(fixturePath(name), "utf8");
export const extURL = (...p) => pathToFileURL(extPath(...p)).href;

// jsdom is a devDependency; fail with a useful message instead of a bare ERR_MODULE_NOT_FOUND.
let _jsdom;
export async function getJSDOM() {
  if (_jsdom) return _jsdom;
  try { _jsdom = await import("jsdom"); }
  catch (e) { throw new Error("jsdom is not installed. Run `npm install` in " + EXT_ROOT + " (" + e.message + ")"); }
  return _jsdom;
}
export async function hasJSDOM() { try { await getJSDOM(); return true; } catch { return false; } }

// ---------------------------------------------------------------- timing helpers
export const sleep = (ms = 0) => new Promise((r) => setTimeout(r, ms));
export const tick = () => new Promise((r) => setImmediate(r));
export async function waitFor(fn, { timeout = 2000, interval = 5, message = "condition" } = {}) {
  const t0 = Date.now(); let last;
  for (;;) {
    try { const v = await fn(); if (v) return v; } catch (e) { last = e; }
    if (Date.now() - t0 > timeout) throw new Error(`waitFor timed out after ${timeout}ms: ${message}` + (last ? " (last error: " + last.message + ")" : ""));
    await sleep(interval);
  }
}
export function deferred() { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; }

// ---------------------------------------------------------------- jsdom page
// Options: url (default https://fixture.test/<name>), width/height, layout (default true), scripts: [extension-relative paths or {code}],
//          runScripts ("dangerously" default: fixture inline scripts run), html (use this markup instead of reading a file)
export async function loadFixture(name, opts = {}) {
  const html = opts.html ?? readFixture(name);
  return loadHTML(html, { url: "https://fixture.test/" + name, ...opts, name });
}

export async function loadHTML(html, opts = {}) {
  const { JSDOM, VirtualConsole } = await getJSDOM();
  const vc = new VirtualConsole(); const consoleLog = [];
  for (const k of ["log", "info", "warn", "error", "debug"]) vc.on(k, (...a) => consoleLog.push([k, ...a]));
  vc.on("jsdomError", (e) => { consoleLog.push(["jsdomError", e.message]); if (!opts.quiet) { /* surfaced via page.errors */ } });
  const errors = [];
  const dom = new JSDOM(html, {
    url: opts.url || "https://fixture.test/",
    runScripts: opts.runScripts || "dangerously",
    pretendToBeVisual: true,
    virtualConsole: vc,
    beforeParse(win) {
      // Record closed shadow roots so tests can reach them (real pages cannot).
      const closed = new win.WeakMap();
      Object.defineProperty(win, "__closedRoots", { value: closed });
      const orig = win.Element.prototype.attachShadow;
      win.Element.prototype.attachShadow = function (init) { const r = orig.call(this, init); if (init && init.mode === "closed") closed.set(this, r); return r; };
      win.addEventListener("error", (e) => errors.push(e.message));
      if (opts.layout !== false) installLayout(win, { width: opts.width || 1280, height: opts.height || 800, pageHeight: opts.pageHeight });
      opts.beforeParse?.(win);
    },
  });
  const win = dom.window;
  if (win.document.readyState !== "complete") await new Promise((r) => win.addEventListener("load", r, { once: true }));
  // iframes: lay them out relative to their own window, and expose the closed-shadow recorder inside them too
  // jsdom ignores <iframe srcdoc>, so write it ourselves (recursively), then lay each frame out in its own window.
  const frameWins = (w, out = []) => { for (const f of w.document.querySelectorAll("iframe,frame")) { const cw = f.contentWindow; if (cw) { out.push(cw); frameWins(cw, out); } } return out; };
  const frames = () => frameWins(win);
  const hydrate = (w) => {
    for (const f of w.document.querySelectorAll("iframe[srcdoc]")) {
      const cw = f.contentWindow; if (!cw || cw.__hydrated) continue;
      Object.defineProperty(cw, "__hydrated", { value: true });
      if (f.hasAttribute("sandbox") && !/allow-scripts/.test(f.getAttribute("sandbox"))) { /* sandboxed: markup yes, scripts no is approximated by running them anyway; fixtures keep sandboxed frames script-free */ }
      cw.document.open(); cw.document.write(f.getAttribute("srcdoc")); cw.document.close();
      if (opts.layout !== false && !cw.__layout) installLayout(cw, { width: 640, height: 480 });
      hydrate(cw);
    }
  };
  hydrate(win);
  await sleep(0);

  const page = {
    dom, window: win, document: win.document, consoleLog, errors, frames,
    url: () => win.location.href,
    eval: (code) => win.eval(code),
    // Run a classic content script (extension-relative path, or { code }) in the page's main window (or a given frame window).
    inject(file, target = win) {
      const code = typeof file === "object" ? file.code : fs.readFileSync(extPath(file), "utf8");
      return target.eval(code);
    },
    // Run a function in the page as chrome.scripting would: serialised, no closure access.
    run(func, args = [], target = win) {
      return target.eval("(" + func.toString() + ")").apply(target, args.map((a) => JSON.parse(JSON.stringify(a ?? null))));
    },
    q: (sel, root = win.document) => root.querySelector(sel),
    qa: (sel, root = win.document) => [...root.querySelectorAll(sel)],
    // synthetic user events
    click(el) { el.dispatchEvent(new win.MouseEvent("click", { bubbles: true, cancelable: true, composed: true, view: win })); },
    type(el, text) { el.focus?.(); if ("value" in el) { el.value = text; } else { el.textContent = text; } el.dispatchEvent(new win.Event("input", { bubbles: true, composed: true })); el.dispatchEvent(new win.Event("change", { bubbles: true })); },
    key(el, k, init = {}) { for (const t of ["keydown", "keypress", "keyup"]) el.dispatchEvent(new win.KeyboardEvent(t, { key: k, bubbles: true, cancelable: true, composed: true, ...init })); },
    // simulate a page-triggered mutation then let observers run
    async mutate(fn) { fn(win.document, win); await sleep(0); await sleep(0); },
    // wait for the page to settle (no mutations for `quiet` ms)
    async settle(quiet = 20, max = 500) {
      let last = Date.now(); const mo = new win.MutationObserver(() => { last = Date.now(); }); mo.observe(win.document, { subtree: true, childList: true, attributes: true, characterData: true });
      const t0 = Date.now(); while (Date.now() - last < quiet && Date.now() - t0 < max) await sleep(5); mo.disconnect();
    },
    close() { try { win.close(); } catch {} },
  };
  return page;
}

// ---------------------------------------------------------------- chrome.scripting bridge to a real (jsdom) page
// After attachPage(chrome, tabId, page): chrome.scripting.executeScript({target:{tabId}, func, args}) runs `func` inside the page
// (serialised, like Chrome), `files` are evaluated as classic scripts relative to the extension root, allFrames/frameIds select
// frames (frameId 0 = top, then same-origin iframes in document order), results are JSON-cloned. chrome.tabs.sendMessage(tabId)
// is delivered to listeners that content scripts registered via the page's own `chrome.runtime.onMessage`.
export function attachPage(chrome, tabId, page, { world } = {}) {
  const win = page.window;
  const listeners = new FakeEvent();
  // minimal content-script-side chrome in the page
  const contentChrome = {
    runtime: {
      id: chrome.runtime.id,
      getURL: chrome.runtime.getURL,
      sendMessage: (m) => chrome.runtime.sendMessage(m),
      onMessage: listeners,
      lastError: undefined,
    },
  };
  Object.defineProperty(win, "chrome", { value: contentChrome, configurable: true, writable: true });
  chrome.tabs.__messageHandlers.set(tabId, (message) => new Promise((resolve) => {
    let answered = false; let asyncReply = false;
    const sendResponse = (r) => { if (!answered) { answered = true; resolve(r); } };
    for (const fn of listeners.listeners.slice()) {
      const r = fn(message, { id: chrome.runtime.id }, sendResponse);
      if (r === true) asyncReply = true; else if (r && typeof r.then === "function") { asyncReply = true; r.then(sendResponse); }
    }
    if (!asyncReply && !answered) resolve(undefined);
  }));
  const frameWindows = () => [win, ...page.frames()];
  chrome.scripting.__handler = async (inj) => {
    const wins = frameWindows();
    let ids = inj.target.allFrames ? wins.map((_, i) => i) : (inj.target.frameIds || [0]);
    const out = [];
    for (const fid of ids) {
      const w = wins[fid]; if (!w) { if (!inj.target.allFrames) throw new Error("No frame with id " + fid + " in tab " + tabId + "."); continue; }
      let result;
      try {
        if (inj.func) result = await w.eval("(" + inj.func.toString() + ")").apply(w, (inj.args || []).map((a) => JSON.parse(JSON.stringify(a ?? null))));
        else if (inj.files) for (const f of inj.files) result = w.eval(fs.readFileSync(extPath(f.replace(/^\//, "")), "utf8"));
      } catch (e) { out.push({ frameId: fid, documentId: "doc-" + tabId + "-" + fid, error: { message: String(e && e.message || e) } }); continue; }
      out.push({ frameId: fid, documentId: "doc-" + tabId + "-" + fid, result: result === undefined ? null : JSON.parse(JSON.stringify(result)) });
    }
    return out;
  };
  return { listeners, detach() { chrome.scripting.__handler = null; chrome.tabs.__messageHandlers.delete(tabId); } };
}

// Convenience: fresh chrome + one tab on the page's URL, scripting wired to the page.
export async function pageChrome(page, { install = false, title } = {}) {
  const chrome = createChrome();
  const tab = chrome.__fake.seed({ url: page.url(), title: title ?? page.document.title });
  const link = attachPage(chrome, tab.id, page);
  const uninstall = install ? installChrome(chrome) : () => {};
  return { chrome, tab, link, uninstall };
}

// ---------------------------------------------------------------- fixture catalogue
export const FIXTURES = {
  forms: "forms.html", shadowOpen: "shadow-open.html", shadowClosed: "shadow-closed.html", iframes: "iframes.html", table: "table.html",
  spa: "spa.html", overlay: "overlay.html", editor: "editor.html", select: "select.html", upload: "upload.html", results: "results.html",
  dragdrop: "dragdrop.html", hover: "hover.html", video: "video.html", injection: "injection.html", banking: "banking.html", long: "long.html",
  article: "article.html", dialog: "dialog.html",
};
// URLs that must be treated as restricted: content scripts cannot run, tools must answer `restricted_page`.
export const RESTRICTED_URLS = [
  "chrome://newtab/", "chrome://settings/", "chrome://extensions/", "chrome-extension://abcdefghijklmnopabcdefghijklmnop/popup.html",
  "edge://settings/", "about:blank", "view-source:https://example.test/", "devtools://devtools/bundled/inspector.html",
  "https://chromewebstore.google.com/detail/x", "https://chrome.google.com/webstore/category/extensions",
];
// Blocked/read-only site examples used by safety tests (the policy itself is part 8's; these are only sample URLs).
export const SAMPLE_SITES = {
  bank: "https://netbanking.examplebank.test/login", password: "https://accounts.example.test/signin", normal: "https://example.test/",
  mail: "https://mail.google.com/mail/u/0/#inbox", youtube: "https://www.youtube.com/watch?v=dQw4w9WgXcQ", docs: "https://docs.google.com/document/d/abc/edit",
  whatsapp: "https://web.whatsapp.com/", pdf: "https://example.test/paper.pdf",
};

// ---------------------------------------------------------------- manifest / module helpers shared by many parts
export function readManifest() { return JSON.parse(fs.readFileSync(extPath("manifest.json"), "utf8")); }
export function listFiles(dir, ext) {
  const root = extPath(dir); const out = [];
  (function walk(d) { if (!fs.existsSync(d)) return; for (const e of fs.readdirSync(d, { withFileTypes: true })) { const p = path.join(d, e.name); if (e.isDirectory()) { if (e.name !== "node_modules") walk(p); } else if (!ext || p.endsWith(ext)) out.push(path.relative(EXT_ROOT, p)); } })(root);
  return out.sort();
}
// Import an extension module with the fake chrome installed; returns {mod, chrome, dispose}. Module cache is bypassed via ?v= so each call is fresh.
let _v = 0;
export async function importExt(rel, { chrome = createChrome(), websocket = true } = {}) {
  const dispose = installChrome(chrome, { websocket });
  const mod = await import(extURL(rel) + "?v=" + ++_v);
  return { mod, chrome, dispose };
}
