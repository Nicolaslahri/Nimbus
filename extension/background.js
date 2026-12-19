// Nimbus Hands: a local bridge between the Nimbus assistant (ws://127.0.0.1:8777) and the browser.
// The agent asks for the page's interactive elements and clicks or types into them by number.
if (typeof importScripts === "function") importScripts("draw_bridge.js");   // drawing v2: stable element ids and live boxes so drawings follow the page
if (typeof importScripts === "function") importScripts("readers/chess.js");   // nimbusReadChess, injected into the page for the chess goal
const URL_ = "ws://127.0.0.1:8777/hands";
let ws = null;
if (typeof importScripts === "function") importScripts("loops/router.js");   // continuous loops (scroll, skip ads, refresh...): in-page engine + router

function connect() {
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
  try { ws = new WebSocket(URL_); } catch (e) { return; }
  ws.onopen = () => { ws.send(JSON.stringify({ hello: "nimbus-hands", version: chrome.runtime.getManifest().version })); report(); };
  ws.onmessage = async (m) => {
    let req;
    try { req = JSON.parse(m.data); } catch (e) { return; }
    if (req.ping) { ws.send(JSON.stringify({ pong: true })); return; }
    if (typeof req.op === "string" && req.op.startsWith("loop_")) {   // loops are pinned to their own tab, not "the active tab"
      let r;
      try { r = { id: req.id, ok: true, data: await NimbusLoops.handle(req, tell) }; }
      catch (e) { r = { id: req.id, ok: false, error: String(e && e.message || e) }; }
      if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(r));
      return;
    }
    let reply;
    try { reply = { id: req.id, ok: true, data: await handle(req) }; }
    catch (e) { reply = { id: req.id, ok: false, error: String(e && e.message || e) }; }
    if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(reply));
  };
  ws.onclose = () => { ws = null; setTimeout(connect, 2000); };
  ws.onerror = () => {};
}
// Several Chrome profiles can each run this extension. Nimbus acts in the one the user was in last, and never
// opens a tab in a profile without windows (Chrome would open a whole new window for it).
function tell(o) { if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(o)); }
async function report() {
  const wins = await chrome.windows.getAll({ windowTypes: ["normal"] });
  tell({ windows: wins.length, focus: wins.some(w => w.focused) });
}
chrome.windows.onFocusChanged.addListener((id) => { if (id !== chrome.windows.WINDOW_ID_NONE) tell({ focus: true }); });
chrome.windows.onCreated.addListener(report);
chrome.windows.onRemoved.addListener(report);
// A page finished loading in the active tab: tell Nimbus its address and title (loopback only). Nimbus uses it only
// to offer saved prompts that the user marked `auto: true` for that domain, and only if "prompt_auto" is on.
chrome.tabs.onUpdated.addListener((id, info, tab) => {
  if (info.status === "complete" && tab.active && /^https?:/.test(tab.url || "")) tell({ page: { url: tab.url, title: tab.title || "" } });
});
chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(connect);
chrome.alarms.create("nimbus-reconnect", { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener(connect);
connect();

// The window to act in: the one nimbusd names (the one on screen), else the one the user was in last.
async function activeTab(windowId) {
  const [tab] = await chrome.tabs.query(windowId ? { active: true, windowId } : { active: true, lastFocusedWindow: true });
  if (!tab) throw new Error("no active tab");
  return tab;
}

// the page's scroll / resize / layout pushes (draw_bridge.js) go on to nimbusd, which moves the drawings
if (chrome.runtime.onMessage) chrome.runtime.onMessage.addListener((m) => { if (m && m.draw_ev) tell({ draw_ev: m.draw_ev }); });

function waitLoaded(tabId, ms = 8000) {
  return new Promise((resolve) => {
    const done = () => { chrome.tabs.onUpdated.removeListener(on); clearTimeout(t); resolve(); };
    const on = (id, info) => { if (id === tabId && info.status === "complete") done(); };
    const t = setTimeout(done, ms);
    chrome.tabs.onUpdated.addListener(on);
    chrome.tabs.get(tabId).then(tab => { if (tab.status === "complete") done(); }).catch(done);
  });
}

async function inPage(tabId, func, args = []) {
  const [r] = await chrome.scripting.executeScript({ target: { tabId }, func, args });
  return r && r.result;
}

function pageParagraphs() {
  const root = document.querySelector("article, main, [role=main]") || document.body;
  const els = [...root.querySelectorAll("h1,h2,h3,p,li,blockquote")].filter(e => {
    const r = e.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && (e.innerText || "").trim().length > 1;
  });
  window.__nimbusParas = els;
  return { paragraphs: els.map(e => e.innerText.replace(/\s+/g, " ").trim()).slice(0, 400) };
}

async function handle(req) {
  if (req.op === "batch") {   // several ops in one round trip; stops at the first failure
    const out = [];
    for (const sub of req.ops || []) {
      try { out.push({ ok: true, data: await handle(sub) }); }
      catch (e) { out.push({ ok: false, error: String(e && e.message || e) }); break; }
    }
    return out;
  }
  if (req.op && req.op.startsWith("chat_")) return await chatOp(req);   // messaging helpers (chat.js-style, below)
  const tab = await activeTab(req.windowId);
  switch (req.op) {
    case "state": {
      // One round trip, and the two reads (the window's tabs, the page) run side by side. `since` is the key of the
      // snapshot Nimbus already holds: if the page has not changed since (no DOM mutation, scroll, input or focus
      // change) only {unchanged:true} comes back and the element map is not rebuilt or sent again.
      if (req.settle && tab.status === "loading") await waitLoaded(tab.id, 3000);
      const tabsP = chrome.tabs.query(req.windowId ? { windowId: req.windowId } : { lastFocusedWindow: true });
      const pageP = inPage(tab.id, pageState, [req.max || 120, req.since || null, Math.min(+req.settle || 0, 500)])
        .catch(e => ({ error: String(e.message || e) }));
      const [all, page] = await Promise.all([tabsP, pageP]);
      const tabs = all.map(t => ({ id: t.id, title: (t.title || "").slice(0, 60), url: (t.url || "").slice(0, 120), active: t.active }));
      return { url: tab.url, title: tab.title, windowId: tab.windowId, tabs, page };
    }
    case "navigate": {
      const url = /^[a-z]+:/.test(req.url) ? req.url : "https://" + req.url;
      if (req.newTab) {
        let winId = req.windowId;
        if (!winId) {
          const [win] = await chrome.windows.getAll({ windowTypes: ["normal"] }).then(ws => ws.sort((a, b) => b.focused - a.focused));
          if (!win) throw new Error("no browser window open");
          winId = win.id;
        }
        const t = await chrome.tabs.create({ url, active: true, windowId: winId });
        if (req.focus) chrome.windows.update(winId, { focused: true }).catch(() => {});   // only when the user asked to go there
        await waitLoaded(t.id);
      }
      else { await chrome.tabs.update(tab.id, { url }); await waitLoaded(tab.id); }
      return { url };
    }
    case "windows": {   // so nimbusd can tell which browser window is the one on screen
      const wins = await chrome.windows.getAll({ windowTypes: ["normal"], populate: true });
      return wins.map(w => ({ id: w.id, focused: w.focused, title: ((w.tabs || []).find(t => t.active) || {}).title || "" }));
    }
    case "text": return await inPage(tab.id, () => ({ title: document.title, url: location.href,
      selection: String(getSelection() || "").slice(0, 20000), text: (document.body ? document.body.innerText : "").slice(0, 60000) }));
    case "tabs_all": return await listAllTabs();
    case "tabs_read": return await readTabs(req.tabs || [], req.max || 6000);
    case "tabs_close": return await closeTabs(req.tabs || []);
    case "selection": return { text: String(await inPage(tab.id, () => String(getSelection() || "")).catch(() => "") || "").slice(0, 20000) };
    case "meta": return { url: tab.url, title: tab.title, ...(await inPage(tab.id, pageMeta, [])) };

    case "page_context": {   // for saved prompts: {url}, {title} and the text selected on the page
      let selection = "";
      try { selection = String(await inPage(tab.id, () => String(getSelection() || "").slice(0, 20000)) || ""); } catch (e) {}
      return { url: tab.url || "", title: tab.title || "", selection };
    }
    case "back": await chrome.tabs.goBack(tab.id); await waitLoaded(tab.id); return {};
    case "switch_tab": await chrome.tabs.update(req.tab, { active: true }); return {};   // does not raise the window
    case "close_tab": await chrome.tabs.remove(req.tab || tab.id); return {};
    case "click": { const r = await inPage(tab.id, pageClick, [req.n]); await waitLoaded(tab.id, 3000); return r; }
    case "type": { const r = await inPage(tab.id, pageType, [req.n, req.text || "", !!req.enter, req.selector || ""]); if (req.enter) await waitLoaded(tab.id, 5000); return r; }
    case "conversation": return await inPage(tab.id, pageConversation, [req.max || 6000]);
    case "scroll": return await inPage(tab.id, (dy) => { window.scrollBy(0, dy); return { y: window.scrollY }; }, [req.dy || 600]);
    case "page_paragraphs": return await inPage(tab.id, pageParagraphs, []);   // read-along: the readable blocks, in order
    case "scroll_paragraph": return await inPage(tab.id, (i) => {
      const el = (window.__nimbusParas || [])[i];
      if (el) el.scrollIntoView({ block: "center", behavior: "smooth" });
      return { ok: !!el };
    }, [req.index | 0]);
    case "click_selector": { const r = await inPage(tab.id, pageClickSelector, [req.selector, req.nth || 1]); await waitLoaded(tab.id, 3000); return r; }
    case "media": return await inPage(tab.id, pageMedia, [req.action || "toggle"]);
    case "video": return await inPage(tab.id, pageVideo, [req.action || "", req.value === undefined ? null : req.value]);
    // Review pause (a short hold before a final click): look, never act. None of these dispatch an event to the page.
    case "highlight": return await inPage(tab.id, pageHighlight, [req.n || 0, req.selector || "", req.label || "", Number(req.seconds) || 5]);
    case "unhighlight": return await inPage(tab.id, pageUnhighlight, []);
    case "probe": return await inPage(tab.id, pageProbe, [req.n || 0, req.selector || ""]);
    case "scroll_capture": return await scrollCapture(tab, req.max_frames || 40);
    case "url": return { url: tab.url, title: tab.title };
    case "chess": {   // read the board on the page; view = where the page sits on the screen (daemon turns it into clicks)
      const raw = await inPage(tab.id, nimbusReadChess, [null, null, req.over || null]);
      const view = await inPage(tab.id, pageView);
      return { raw, view, url: tab.url };
    }
    case "reload": setTimeout(() => chrome.runtime.reload(), 100); return {};   // after an update on disk
    case "console_errors": {   // the page's recent errors, kept by console_capture.js (only pages opened after the extension loaded)
      const [r] = await chrome.scripting.executeScript({ target: { tabId: tab.id }, world: "MAIN", func: () => (window.__nimbusErrors || []).slice(-12) });
      return { url: tab.url, errors: (r && r.result) || [] };
    }
    case "wait_load": await waitLoaded(tab.id, req.ms || 8000); return {};
    case "draw_anchor": case "draw_rects": case "draw_watch": return await handleDrawOp(req, tab.id, inPage);
    default: throw new Error("unknown op " + req.op);
  }
}

// Whole-page screenshot: scroll one viewport at a time, grab each slice, put the page back where it was. The daemon
// stitches the slices (offsets are in CSS pixels; dpr says how many device pixels each is). Fixed and sticky elements
// are pinned out of the way after the first slice so a header is not repeated down the page.
async function scrollCapture(tab, maxFrames) {
  const m = await inPage(tab.id, () => {
    const de = document.documentElement;
    return { h: Math.max(de.scrollHeight, document.body ? document.body.scrollHeight : 0), vh: window.innerHeight,
             y: window.scrollY, dpr: window.devicePixelRatio || 1, title: document.title };
  });
  if (!m || !m.vh) throw new Error("this page cannot be captured");
  const step = Math.max(100, m.vh - 40), frames = [];
  let truncated = false, hidden = false;
  try {
    for (let y = 0; ; y += step) {
      const pos = Math.min(y, Math.max(0, m.h - m.vh));
      const real = await inPage(tab.id, (to) => { window.scrollTo(0, to); return window.scrollY; }, [pos]);
      await new Promise(r => setTimeout(r, 650));    // captureVisibleTab is rate limited, and lazy images need a moment
      if (frames.length === 1 && !hidden) {
        await inPage(tab.id, () => {
          window.__nimbusHidden = [];
          for (const el of document.querySelectorAll("body *")) {
            const p = getComputedStyle(el).position;
            if (p === "fixed" || p === "sticky") { window.__nimbusHidden.push([el, el.style.visibility]); el.style.visibility = "hidden"; }
          }
        });
        hidden = true;
      }
      const image = await chrome.tabs.captureVisibleTab(tab.windowId, { format: "jpeg", quality: 92 });
      frames.push({ y: real, image });
      if (pos >= m.h - m.vh) break;
      if (frames.length >= maxFrames) { truncated = true; break; }
    }
  } finally {
    await inPage(tab.id, (y) => {
      for (const [el, v] of (window.__nimbusHidden || [])) el.style.visibility = v;
      window.__nimbusHidden = null;
      window.scrollTo(0, y);
    }, [m.y]).catch(() => {});
  }
  return { frames, height: truncated ? Math.min(m.h, frames[frames.length - 1].y + m.vh) : m.h, dpr: m.dpr, title: m.title, truncated };
}

// ---- tabs_ask: several tabs in one request. Every tab is read in the background (never switched to).

async function listAllTabs() {
  const tabs = await chrome.tabs.query({ windowType: "normal" });
  const [cur] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  return tabs.map(t => ({
    id: t.id, windowId: t.windowId, title: (t.title || "").slice(0, 120), url: (t.url || "").slice(0, 300),
    active: !!t.active, highlighted: !!t.highlighted, current: !!cur && t.windowId === cur.windowId,
    accessed: t.lastAccessed || 0, index: t.index, audible: !!t.audible, pinned: !!t.pinned,
  }));
}

async function readTabs(ids, max) {
  ids = ids.slice(0, 12);
  return await Promise.all(ids.map(async (id) => {
    try {
      const tab = await chrome.tabs.get(id);
      if (!/^https?:|^file:/.test(tab.url || "")) return { id, title: tab.title || "", url: tab.url || "", error: "this page cannot be read" };
      const r = await inPage(id, pageExtract, [max]);
      return { id, title: tab.title || "", url: tab.url || "", ...(r || {}) };
    } catch (e) { return { id, error: String((e && e.message) || e) }; }
  }));
}

async function closeTabs(ids) {
  ids = ids.filter(n => Number.isInteger(n)).slice(0, 30);
  await chrome.tabs.remove(ids);
  return { closed: ids.length };
}

// ---- functions run inside the page (they must be self-contained)

function pageView() {
  // top-left of the page area on the screen, in the browser's own pixels (toolbar height = outer minus inner height)
  return { x: window.screenX + Math.round((outerWidth - innerWidth) / 2), y: window.screenY + (outerHeight - innerHeight) - Math.round((outerWidth - innerWidth) / 2), dpr: window.devicePixelRatio || 1 };
}

async function pageState(max, since, settle) {   // injected alone into the page: no helpers outside this function
  // A tracker lives in this page (this extension's isolated world) for as long as the document does. It bumps a
  // counter on every DOM mutation, scroll, resize, input and focus change, so an unchanged page is known without
  // scanning it, and so "has the page settled yet" is a clock reading instead of a fixed sleep.
  let T = globalThis.__nimbusTracker;
  if (!T) {
    T = globalThis.__nimbusTracker = { id: Math.random().toString(36).slice(2, 8), gen: 0, last: performance.now() };
    const bump = () => { T.gen++; T.last = performance.now(); };
    T.obs = new MutationObserver(bump);
    T.obs.observe(document.documentElement, { subtree: true, childList: true, characterData: true, attributes: true,
      attributeFilter: ["class", "style", "hidden", "disabled", "aria-hidden", "aria-label", "aria-expanded", "value",
                        "href", "src", "title", "placeholder", "open", "role", "contenteditable"] });
    for (const ev of ["scroll", "resize", "input", "change", "focusin", "focusout", "transitionend", "animationend"])
      addEventListener(ev, bump, { capture: true, passive: true });
  }
  const keyOf = () => `${T.id}.${T.gen}|${Math.round(scrollX)},${Math.round(scrollY)}|${innerWidth}x${innerHeight}|${location.href}|${max}`;
  if (settle) {   // wait for a quiet DOM (nothing changed for `settle` ms), at most ~6x that
    const stop = performance.now() + Math.max(settle * 6, 300);
    while (performance.now() - T.last < settle && performance.now() < stop)
      await new Promise(r => setTimeout(r, Math.max(10, settle - (performance.now() - T.last))));
  }
  if (since && since === keyOf()) return { unchanged: true, key: since };
  const sel = 'a[href], button, input, textarea, select, summary, [role=button], [role=link], [role=tab], [role=menuitem],' +
    '[role=checkbox], [role=option], [role=searchbox], [role=textbox], [role=combobox], [role=switch], [contenteditable=""],' +
    '[contenteditable=true], [onclick], ytd-video-renderer a#video-title, [tabindex]:not([tabindex="-1"])';
  const cand = [];
  const seen = new Set();
  document.querySelectorAll("[data-ffn]").forEach(e => e.removeAttribute("data-ffn"));
  // viewport only, then reading order (top to bottom, left to right), and only then the cap: it must never drop what is on screen
  for (const el of document.querySelectorAll(sel)) {
    if (seen.has(el)) continue;
    seen.add(el);
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4 || r.bottom < 0 || r.right < 0 || r.top > innerHeight || r.left > innerWidth) continue;
    const st = getComputedStyle(el);
    if (st.visibility === "hidden" || st.display === "none" || +st.opacity === 0) continue;
    if (el.disabled) continue;
    const tag = el.tagName.toLowerCase();
    const role = el.getAttribute("role") || (tag === "a" ? "link" : tag === "input" ? (el.type || "text") : tag);
    let name = el.getAttribute("aria-label") || el.getAttribute("title") || el.getAttribute("placeholder") ||
      (el.innerText || "").replace(/\s+/g, " ").trim() || el.getAttribute("alt") || el.value || "";
    name = String(name).slice(0, 70);
    if (!name && !["text", "search", "textarea", "textbox", "searchbox", "combobox"].includes(role)) continue;
    cand.push({ el, r, tag, role, name });
  }
  cand.sort((a, b) => (Math.round(a.r.top / 8) - Math.round(b.r.top / 8)) || (a.r.left - b.r.left));
  const out = [];
  const results = new Map();   // result card -> its ordinal, for "the second one"
  const cards = "ytd-video-renderer, ytd-rich-item-renderer, ytd-compact-video-renderer, ytd-grid-video-renderer, li.g, .g, article";
  for (const c of cand) {
    if (out.length >= max) break;
    const { el, r, tag, role, name } = c;
    const n = out.length + 1;
    el.setAttribute("data-ffn", String(n));
    const item = { n, role, name, box: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)] };
    const card = el.closest(cards);
    const par = el.parentElement ? el.parentElement.tagName.toLowerCase() : "";
    if (card && (el.id === "video-title" || /^h[1-6]$/.test(par) || el.querySelector("h1, h2, h3"))) {
      if (!results.has(card)) results.set(card, results.size + 1);
      item.result = results.get(card);
    }
    if (tag === "input" || tag === "textarea") item.value = String(el.value || "").slice(0, 40);
    if (el === document.activeElement) item.focused = true;
    out.push(item);
  }
  // Text typed into a form or editor on this page (not a search box): navigating away would lose it.
  let typed = false;
  for (const el of document.querySelectorAll('textarea, input:not([type=search]):not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=button]):not([type=submit]), [contenteditable=""], [contenteditable=true]')) {
    const label = (el.getAttribute("aria-label") || el.getAttribute("name") || el.getAttribute("placeholder") || "") + (el.getAttribute("role") || "");
    if (/search|query|find/i.test(label)) continue;
    if (String("value" in el ? el.value : el.innerText || "").trim().length > 2) { typed = true; break; }
  }
  let selection = "", visible = "", video = null;
  try { selection = String(getSelection().toString()).slice(0, 1000); } catch (e) { /* none */ }
  try {
    const parts = [];
    const root = document.querySelector("main, [role=main], article") || document.body;
    const walker = document.createTreeWalker(root || document.body, NodeFilter.SHOW_TEXT);
    let len = 0;
    for (let t = walker.nextNode(), seenNodes = 0; t && len < 3000 && seenNodes < 4000; t = walker.nextNode(), seenNodes++) {
      const txt = (t.nodeValue || "").replace(/\s+/g, " ").trim();
      const pe = t.parentElement;
      if (!txt || !pe || /^(script|style|noscript)$/i.test(pe.tagName)) continue;
      const pr = pe.getBoundingClientRect();
      if (pr.width < 1 || pr.height < 1 || pr.bottom < 0 || pr.top > innerHeight || pr.right < 0 || pr.left > innerWidth) continue;
      const ps = getComputedStyle(pe);
      if (ps.visibility === "hidden" || ps.display === "none") continue;
      parts.push(txt); len += txt.length + 1;
    }
    visible = parts.join(" ").slice(0, 3000);
  } catch (e) { /* none */ }
  try {
    const vids = Array.from(document.querySelectorAll("video")).filter(v => {
      const vr = v.getBoundingClientRect();
      return vr.width > 80 && vr.height > 50 && vr.bottom > 0 && vr.top < innerHeight;
    });
    const v = vids.find(x => !x.paused) || vids[0];
    if (v) {
      const t = document.querySelector("h1.ytd-watch-metadata, h1.title, h1");
      video = { title: String((t && t.innerText) || document.title || "").trim().slice(0, 120),
                currentTime: Math.round(v.currentTime || 0), duration: Math.round(v.duration || 0), paused: !!v.paused };
    }
  } catch (e) { /* none */ }
  T.obs.takeRecords();   // our own data-ffn marks are not page changes
  return {
    key: keyOf(), typed, elements: out, scrollY: Math.round(scrollY), height: document.documentElement.scrollHeight,
    viewport: [innerWidth, innerHeight], chrome: [outerWidth - innerWidth, outerHeight - innerHeight], zoom: devicePixelRatio,
    selection, visible_text: visible, video,
  };
}

function pageClick(n) {
  const el = document.querySelector(`[data-ffn="${n}"]`);
  if (!el) throw new Error(`element ${n} is gone; read the page again`);
  el.scrollIntoView({ block: "center", inline: "center" });
  const r = el.getBoundingClientRect();
  const o = { bubbles: true, cancelable: true, view: window, clientX: r.left + r.width / 2, clientY: r.top + r.height / 2 };
  el.dispatchEvent(new PointerEvent("pointerdown", o));
  el.dispatchEvent(new MouseEvent("mousedown", o));
  if (el.focus) el.focus();
  el.dispatchEvent(new PointerEvent("pointerup", o));
  el.dispatchEvent(new MouseEvent("mouseup", o));
  el.click();
  return { clicked: (el.innerText || el.getAttribute("aria-label") || "").trim().slice(0, 60) };
}

async function pageClickSelector(selector, nth) {
  const find = () => [...document.querySelectorAll(selector)].filter(e => { const r = e.getBoundingClientRect(); return r.width > 4 && r.height > 4; })[Math.max(0, (nth || 1) - 1)];
  let el = find();
  if (!el) {   // the page may still be filling in (search results): wake on DOM changes (and, for layout-only changes, every 250 ms), at most 4 s
    el = await new Promise(resolve => {
      let obs, tick;
      const done = (e) => { obs.disconnect(); clearInterval(tick); clearTimeout(t); resolve(e); };
      const check = () => { const e = find(); if (e) done(e); };
      obs = new MutationObserver(check);
      obs.observe(document.documentElement, { subtree: true, childList: true, attributes: true });
      tick = setInterval(check, 250);
      const t = setTimeout(() => done(null), 4000);
    });
  }
  if (!el) throw new Error("nothing matches " + selector);
  el.scrollIntoView({ block: "center" });
  el.click();
  return { clicked: (el.innerText || el.getAttribute("aria-label") || "").trim().slice(0, 80) };
}

function pageType(n, text, enter, selector) {
  const el = selector ? [...document.querySelectorAll(selector)].find(e => { const r = e.getBoundingClientRect(); return r.width > 4 && r.height > 4; })
    : n === "reply" ? document.querySelector("[data-nimbus-reply]") : n ? document.querySelector(`[data-ffn="${n}"]`) : document.activeElement;
  if (!el) throw new Error(selector ? `nothing matches ${selector}` : `element ${n} is gone; read the page again`);
  el.scrollIntoView({ block: "center" });
  el.focus();
  if (el.isContentEditable) {
    document.execCommand("selectAll", false);
    document.execCommand("insertText", false, text);
  } else {
    const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const set = Object.getOwnPropertyDescriptor(proto, "value").set;
    set.call(el, text);
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  }
  if (enter) {
    const k = { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true };
    const go = el.dispatchEvent(new KeyboardEvent("keydown", k));
    el.dispatchEvent(new KeyboardEvent("keypress", k));
    el.dispatchEvent(new KeyboardEvent("keyup", k));
    if (go && el.form) { if (el.form.requestSubmit) el.form.requestSubmit(); else el.form.submit(); }
  }
  return { typed: text.length };
}

// "Reply to this": the conversation's text (latest last), the user's selection, and the message box to type into.
function pageConversation(max) {
  const vis = (el) => { const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);
    return r.width > 20 && r.height > 14 && cs.visibility !== "hidden" && cs.display !== "none"; };
  const editable = (el) => el && (el.isContentEditable || el.tagName === "TEXTAREA" ||
    (el.tagName === "INPUT" && /^(text|search|)$/.test(el.type)) || el.getAttribute("role") === "textbox");
  document.querySelectorAll("[data-nimbus-reply]").forEach(e => e.removeAttribute("data-nimbus-reply"));
  let box = editable(document.activeElement) ? document.activeElement : null;
  if (!box) {
    const all = [...document.querySelectorAll("textarea, [contenteditable=true], [contenteditable=''], [role=textbox], input[type=text]")].filter(vis);
    box = all[all.length - 1] || null;   // the compose box is usually the last one on the page
  }
  if (box) box.setAttribute("data-nimbus-reply", "1");
  const host = location.hostname.replace(/^www\./, "");
  let root = null;
  const pick = (sels) => { for (const s of sels) { const e = document.querySelector(s); if (e && (e.innerText || "").length > 40) return e; } return null; };
  if (/web\.whatsapp\.com$/.test(host)) root = pick(["#main"]);
  else if (/discord\.com$/.test(host)) root = pick(["[data-list-id=chat-messages]", "main"]);
  else if (/mail\.google\.com$/.test(host)) {
    const bodies = [...document.querySelectorAll(".a3s")].filter(vis).slice(-3);
    const subj = (document.querySelector("h2.hP") || {}).innerText || "";
    if (bodies.length) return { url: location.href, host, title: document.title, selection: String(getSelection()),
      text: ("Subject: " + subj + "\n\n" + bodies.map(b => b.innerText).join("\n\n---\n\n")).slice(-max),
      box: box ? { found: true, value: (box.value !== undefined ? box.value : box.innerText || "").slice(0, 1500) } : { found: false } };
  } else root = pick(["[role=log]", "[role=feed]", "main", "[role=main]", "#main"]);
  const text = ((root || document.body).innerText || "").slice(-max);
  return { url: location.href, host, title: document.title, selection: String(getSelection()), text,
           box: box ? { found: true, value: (box.value !== undefined ? box.value : box.innerText || "").slice(0, 1500) } : { found: false } };
}

// Video controls: any <video> for speed / seek / mute; YouTube's own buttons for the rest; chapters ("sections")
// from the description's chapter list (titles) or else from the progress bar's chapter segments (times only).
function pageVideo(action, value) {   // injected alone into the page: no helpers outside this function
 try {
  const v = [...document.querySelectorAll("video")].sort((a, b) => (b.clientWidth * b.clientHeight) - (a.clientWidth * a.clientHeight))[0];
  const yt = location.hostname.endsWith("youtube.com");
  const click = (sels, what) => {
    for (const s of sels) { const el = document.querySelector(s); if (el && el.offsetParent !== null) { el.click(); return { ok: true, what }; } }
    throw new Error("no " + what + " button here");
  };
  const fmt = t => { t = Math.max(0, Math.round(t)); const h = Math.floor(t / 3600), m = Math.floor(t % 3600 / 60), x = t % 60;
                     return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(x).padStart(2, "0"); };
  const chapters = () => {
    const seen = new Set(), out = [];
    // the chapters panel when there is one (other panels hold key moments and the like)
    const panel = document.querySelector('ytd-engagement-panel-section-list-renderer[target-id="engagement-panel-macro-markers-description-chapters"]')
               || document.querySelector('ytd-engagement-panel-section-list-renderer[target-id="engagement-panel-structured-description"]');
    for (const it of (panel || document).querySelectorAll("ytd-macro-markers-list-item-renderer")) {
      const title = (it.querySelector("h3.macro-markers, h4.macro-markers, h3, h4")?.textContent || "").trim();
      const ts = (it.querySelector("#time")?.textContent || "").trim();
      if (!ts || seen.has(ts)) continue;
      seen.add(ts);
      const t = ts.split(":").reduce((a, b) => a * 60 + Number(b), 0);
      out.push({ t, title });
    }
    if (out.length > 1 || !v) return out.sort((a, b) => a.t - b.t);
    const segs = [...document.querySelectorAll(".ytp-chapters-container .ytp-chapter-hover-container")];
    if (segs.length < 2) return [];
    const widths = segs.map(s => s.getBoundingClientRect().width), total = widths.reduce((a, b) => a + b, 0);
    let acc = 0;
    return widths.map(w => { const c = { t: acc / total * v.duration, title: "" }; acc += w; return c; });
  };
  switch (action) {
    case "speed": {
      if (!v) throw new Error("no video on this page");
      let r = value === "up" ? v.playbackRate + 0.25 : value === "down" ? v.playbackRate - 0.25 : Number(value);
      r = Math.max(0.25, Math.min(4, r || 1)); v.playbackRate = r; return { ok: true, speed: r };
    }
    case "seek": { if (!v) throw new Error("no video on this page"); v.currentTime = Math.max(0, v.currentTime + Number(value || 10)); return { ok: true, at: fmt(v.currentTime) }; }
    case "seek_to": { if (!v) throw new Error("no video on this page"); v.currentTime = Math.max(0, Number(value || 0)); return { ok: true, at: fmt(v.currentTime) }; }
    case "mute": if (!v) throw new Error("no video on this page"); v.muted = value === null ? !v.muted : !!value; return { ok: true, muted: v.muted };
    case "next_chapter": case "prev_chapter": case "chapter": {
      if (!v) throw new Error("no video on this page");
      const cs = chapters();
      if (cs.length < 2) throw new Error("this video has no sections");
      const now = v.currentTime;
      let c;
      if (action === "next_chapter") c = cs.find(x => x.t > now + 1);
      else if (action === "prev_chapter") {
        const cur = cs.filter(x => x.t <= now + 0.5).pop();
        c = cur && now - cur.t > 3 ? cur : cs.filter(x => x.t < (cur ? cur.t : now) - 0.5).pop() || cs[0];
      } else {
        const want = String(value || "").toLowerCase();
        const n = Number(want);
        if (n && n <= cs.length && String(n) === want) c = cs[n - 1];
        else {
          const stop = new Set(["the", "and", "about", "where", "with", "talk", "talks", "part", "section", "chapter", "bit", "they", "this", "that", "for", "how"]);
          const words = want.split(/\W+/).filter(w => w.length > 1 && !stop.has(w));
          let best = 0;
          for (const x of cs) {
            const t = x.title.toLowerCase(), tw = t.split(/\W+/);
            // whole words count most, parts of words less; a title that is mostly the words asked for wins ties
            const sc = words.reduce((a, w) => a + (tw.includes(w) ? 2 : t.includes(w) ? 1 : 0), 0) + (t.includes(want) ? 5 : 0)
                     - tw.length * 0.01;
            if (sc > best) { best = sc; c = x; }
          }
        }
      }
      if (!c) throw new Error(action === "next_chapter" ? "this is the last section" : "no section like that");
      v.currentTime = c.t + 0.05; if (v.paused) v.play();
      return { ok: true, title: c.title, at: fmt(c.t), index: cs.indexOf(c) + 1, of: cs.length };
    }
    case "chapters": return { ok: true, chapters: chapters().map(c => fmt(c.t) + " " + c.title) };
  }
  if (!yt) throw new Error("that only works on YouTube");
  switch (action) {
    case "skip_ad": return click([".ytp-skip-ad-button", ".ytp-ad-skip-button-modern", ".ytp-ad-skip-button", "button[id^='skip-button']"], "skip ad");
    case "like": return click(["like-button-view-model button", "#segmented-like-button button", "ytd-toggle-button-renderer#button button"], "like");
    case "dislike": return click(["dislike-button-view-model button", "#segmented-dislike-button button"], "dislike");
    case "subscribe": return click(["ytd-watch-metadata #subscribe-button button", "#subscribe-button button"], "subscribe");
    case "captions": return click([".ytp-subtitles-button"], "captions");
    case "theater": return click([".ytp-size-button"], "theater mode");
    case "next": {  // YouTube hides the button on a lone video, but it still goes to Up next
      const b = document.querySelector(".ytp-next-button");
      if (!b) throw new Error("no next video here");
      b.click(); return { ok: true, what: "next video" };
    }
    case "track": {  // play a song by name from the playlist beside the video
      const want = String(value || "").toLowerCase(), words = want.split(/\W+/).filter(w => w.length > 1);
      let best = null, bs = 0;
      for (const it of document.querySelectorAll("ytd-playlist-panel-video-renderer")) {
        const t = (it.querySelector("#video-title")?.textContent || "").toLowerCase();
        const sc = words.reduce((a, w) => a + (t.includes(w) ? 1 : 0), 0) + (t.includes(want) ? 3 : 0);
        if (sc > bs) { bs = sc; best = it; }
      }
      if (!best || bs < Math.max(1, Math.ceil(words.length / 2))) throw new Error("no song like that in this playlist");
      (best.querySelector("a#wc-endpoint") || best.querySelector("a")).click();
      return { ok: true, title: best.querySelector("#video-title")?.textContent.trim() };
    }
    case "miniplayer": return click([".ytp-miniplayer-button"], "miniplayer");
  }
  throw new Error("unknown video action " + action);
 } catch (e) { return { error: String(e.message || e) }; }
}

function pageMedia(action) {
  const v = [...document.querySelectorAll("video, audio")].sort((a, b) => (b.clientWidth * b.clientHeight) - (a.clientWidth * a.clientHeight))[0];
  if (!v) throw new Error("no video or audio on this page");
  if (action === "status") return { paused: v.paused };   // look only: is there media on this tab, and is it paused
  if (action === "play" || (action === "toggle" && v.paused)) v.play(); else v.pause();
  return { paused: v.paused };
}

// ---- review pause (injected alone into the page: no helpers outside these functions, and no events dispatched)

// Draw a ring around the control Nimbus is about to click. The only thing added to the page is one fixed overlay.
function pageHighlight(n, selector, label, seconds) {
  const ID = "__nimbus_review";
  const find = () => selector
    ? [...document.querySelectorAll(selector)].find(e => { const r = e.getBoundingClientRect(); return r.width > 4 && r.height > 4; })
    : n ? document.querySelector(`[data-ffn="${n}"]`) : null;
  const el = find();
  if (!el) return { exists: false };
  const old = document.getElementById(ID);
  if (old) old.remove();
  el.scrollIntoView({ block: "center", inline: "center" });
  const nameOf = e => String(e.getAttribute("aria-label") || e.getAttribute("title") || (e.innerText || "").replace(/\s+/g, " ").trim() ||
    e.value || "").slice(0, 70);
  const box = document.createElement("div");
  box.id = ID;
  box.style.cssText = "position:fixed;z-index:2147483647;pointer-events:none;box-sizing:border-box;border:2px solid #83e4fa;" +
    "border-radius:10px;box-shadow:0 0 0 6px rgba(131,228,250,.18);margin:0;padding:0;background:transparent;";
  const cap = document.createElement("div");
  cap.textContent = label || "Nimbus is about to click this";
  cap.style.cssText = "position:absolute;left:50%;transform:translateX(-50%);top:calc(100% + 12px);white-space:nowrap;pointer-events:none;" +
    "font:500 13px/1 system-ui,sans-serif;color:#e8f9fd;background:rgba(14,18,22,.92);border:1px solid rgba(131,228,250,.45);" +
    "border-radius:999px;padding:6px 12px;";
  box.appendChild(cap);
  document.documentElement.appendChild(box);
  const place = () => {
    const r = el.getBoundingClientRect();
    const pad = 4;
    box.style.left = (r.left - pad) + "px"; box.style.top = (r.top - pad) + "px";
    box.style.width = (r.width + pad * 2) + "px"; box.style.height = (r.height + pad * 2) + "px";
    if (r.top + r.height + 60 > innerHeight) { cap.style.top = "auto"; cap.style.bottom = "calc(100% + 12px)"; }   // no room below: caption above
    else { cap.style.bottom = "auto"; cap.style.top = "calc(100% + 12px)"; }
    return r;
  };
  const r0 = place();
  const loop = () => { if (document.getElementById(ID) !== box || !el.isConnected) return; place(); requestAnimationFrame(loop); };
  requestAnimationFrame(loop);
  // a crash on Nimbus's side must never leave the ring stuck on the page
  setTimeout(() => { if (box.isConnected) box.remove(); }, (Math.max(0.5, seconds) + 2) * 1000);
  return { exists: true, rect: [Math.round(r0.left), Math.round(r0.top), Math.round(r0.width), Math.round(r0.height)],
           name: nameOf(el), viewport: [innerWidth, innerHeight] };
}

function pageUnhighlight() {
  const old = document.getElementById("__nimbus_review");
  if (old) old.remove();
  return { removed: !!old };
}

// Is the control still there, with the same name? Pure reading (no scrolling, no marks), for the last check before a click.
function pageProbe(n, selector) {
  const el = selector
    ? [...document.querySelectorAll(selector)].find(e => { const r = e.getBoundingClientRect(); return r.width > 4 && r.height > 4; })
    : n ? document.querySelector(`[data-ffn="${n}"]`) : null;
  if (!el || !el.isConnected) return { exists: false, url: location.href };
  const r = el.getBoundingClientRect();
  const name = String(el.getAttribute("aria-label") || el.getAttribute("title") || (el.innerText || "").replace(/\s+/g, " ").trim() ||
    el.value || "").slice(0, 70);
  return { exists: true, name, rect: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)],
           disabled: !!(el.disabled || el.getAttribute("aria-disabled") === "true"), url: location.href };
}

// ---- chat sites: read and write the web versions of WhatsApp, Telegram, Discord and Slack in the tab the user has open.
// Nimbus asks to send only after the user pressed Yes on its confirmation card. These selectors follow the sites'
// current pages; when a site changes them the op says so instead of guessing.

const CHAT_SITES = {
  whatsapp: ["https://web.whatsapp.com/*"],
  telegram: ["https://web.telegram.org/*"],
  discord: ["https://discord.com/channels/*", "https://discord.com/app"],
  slack: ["https://app.slack.com/*"],
};

async function chatOp(req) {
  const pats = CHAT_SITES[req.site];
  if (!pats) throw new Error("unknown chat site " + req.site);
  const tabs = await chrome.tabs.query({ url: pats });
  const tab = tabs.find(t => t.active) || tabs[0];
  if (!tab) throw new Error("Open " + req.site + " in the browser first, signed in");
  if (!/^chat_(list|read|send)$/.test(req.op)) throw new Error("unknown op " + req.op);
  return await inPage(tab.id, chatPage, [req.op, req.site, req.chat || "", req.limit || 5, req.text || ""]);
}

// One self-contained function: it is serialised into the page, so its helpers live inside it.
function chatPage(op, site, chat, limit, text) {
  const wait = (ms) => new Promise(r => setTimeout(r, ms));
  async function openWhatsAppChat(chat) {   // search by name, open the first hit, and check the header really is that person
    const box = document.querySelector('div[contenteditable="true"][data-tab="3"]');
    if (!box) throw new Error("WhatsApp Web's search box wasn't found");
    box.focus(); document.execCommand("selectAll"); document.execCommand("insertText", false, chat);
    await wait(900);
    const hit = document.querySelector('#pane-side [role="listitem"], #pane-side [role="row"]');
    if (!hit) throw new Error("no WhatsApp chat called " + chat);
    hit.click(); await wait(700);
    const head = document.querySelector("#main header span[title], #main header span[dir=auto]");
    const title = ((head && (head.getAttribute("title") || head.innerText)) || "").toLowerCase();
    const words = chat.toLowerCase().split(/\s+/).filter(Boolean);   // every spoken word must be in the opened chat's name
    if (!words.length || !words.every(w => title.includes(w))) throw new Error("the chat that opened was \"" + title + "\", not " + chat);
  }

  function chatList() {
    if (site !== "whatsapp") throw new Error("unread lists are only read from WhatsApp Web");
    const rows = [...document.querySelectorAll('#pane-side [role="listitem"], #pane-side [role="row"]')];
    if (!rows.length) throw new Error("WhatsApp Web shows no chat list (is it linked and loaded?)");
    const chats = rows.slice(0, 40).map(r => {
      const spans = [...r.querySelectorAll("span[title], span[dir=auto]")];
      const name = (spans[0] && (spans[0].getAttribute("title") || spans[0].innerText) || "").trim();
      const badge = r.querySelector('span[aria-label*="unread" i]');
      const unread = badge ? parseInt((badge.getAttribute("aria-label") || badge.innerText).replace(/\D+/g, ""), 10) || 1 : 0;
      const last = ((spans[spans.length - 1] || {}).innerText || "").trim();
      return { name, unread, last };
    }).filter(c => c.name);
    return { chats };
  }

  async function chatRead() {
    if (site === "whatsapp" && chat) await openWhatsAppChat(chat);
    const out = [];
    if (site === "whatsapp") {
      for (const el of [...document.querySelectorAll("div[data-pre-plain-text]")].slice(-limit)) {
        const pre = el.getAttribute("data-pre-plain-text") || "";   // "[10:15, 19/12/2026] Mom: "
        const m = pre.match(/^\[([^\]]*)\]\s*(.*?):\s*$/);
        out.push({ from: m ? m[2] : "", text: (el.innerText || "").trim(), time: m ? m[1] : "", ts: 0, out: !!el.closest(".message-out") });
      }
    } else if (site === "discord") {
      for (const li of [...document.querySelectorAll('li[id^="chat-messages-"]')].slice(-limit)) {
        const t = li.querySelector('[id^="message-content-"]');
        const who = li.querySelector('h3 [class*="username"]');
        out.push({ from: who ? who.innerText : "", text: t ? t.innerText.trim() : "", ts: 0, out: false });
      }
    } else if (site === "slack") {
      for (const el of [...document.querySelectorAll('[data-qa="virtual-list-item"]')].slice(-limit)) {
        const t = el.querySelector('[data-qa="message-text"], .c-message_kit__blocks');
        const who = el.querySelector('[data-qa="message_sender_name"]');
        if (t) out.push({ from: who ? who.innerText : "", text: t.innerText.trim(), ts: 0, out: false });
      }
    } else if (site === "telegram") {
      for (const el of [...document.querySelectorAll(".message .text-content, .bubble .message")].slice(-limit)) {
        out.push({ from: "", text: (el.innerText || "").trim(), ts: 0, out: !!el.closest(".is-out, .own") });
      }
    }
    if (!out.length) throw new Error("no messages found on the " + site + " page (open the chat first)");
    return { messages: out };
  }

  async function chatSend() {
    if (site === "whatsapp" && chat) await openWhatsAppChat(chat);
    const sel = { whatsapp: 'footer div[contenteditable="true"]', telegram: ".input-message-input, .composer-wrapper [contenteditable=true]",
                  discord: 'div[role="textbox"][contenteditable="true"]', slack: '[data-qa="message_input"] [contenteditable="true"]' }[site];
    const input = document.querySelector(sel);
    if (!input) throw new Error("the " + site + " message box wasn't found (open the chat first)");
    input.focus(); document.execCommand("insertText", false, text);
    await wait(250);
    const send = document.querySelector('button[aria-label="Send" i], span[data-icon="send"], [data-qa="texty_send_button"], .btn-send');
    if (send) (send.closest("button") || send).click();
    else input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true }));
    return { sent: true };
  }
  return { chat_list: chatList, chat_read: chatRead, chat_send: chatSend }[op]();
}

// Readable text plus the structured facts that make tabs comparable (price, rating, JSON-LD). Self-contained.
function pageExtract(max) {
  const root = document.querySelector("main, article, [role=main]") || document.body;
  const clone = root.cloneNode(true);
  clone.querySelectorAll("script, style, noscript, nav, footer, header, aside, form, svg, iframe, [aria-hidden=true]").forEach(e => e.remove());
  let text = (clone.innerText || clone.textContent || "").replace(/[ \t]+/g, " ").replace(/\n{3,}/g, "\n\n").trim();
  if (text.length < 400 && root !== document.body) text = (document.body.innerText || "").replace(/\s+/g, " ").trim();
  const facts = [];
  for (const s of document.querySelectorAll('script[type="application/ld+json"]')) {
    try {
      const walk = (o) => {
        if (!o || typeof o !== "object") return;
        if (Array.isArray(o)) { o.forEach(walk); return; }
        const t = [].concat(o["@type"] || []).join(",");
        if (/Product|Offer|Recipe|Hotel|Event|SoftwareApplication|LocalBusiness/.test(t)) {
          const f = {}; for (const k of ["name", "price", "priceCurrency", "lowPrice", "highPrice", "ratingValue", "reviewCount", "availability", "brand", "datePublished"]) if (o[k] != null && typeof o[k] !== "object") f[k] = o[k];
          if (o.offers) walk(o.offers); if (o.aggregateRating) walk(o.aggregateRating); if (o.brand && o.brand.name) f.brand = o.brand.name;
          if (Object.keys(f).length) facts.push(f);
        }
        if (o["@graph"]) walk(o["@graph"]);
      };
      walk(JSON.parse(s.textContent));
    } catch (e) {}
  }
  const meta = (n) => { const m = document.querySelector(`meta[property="${n}"], meta[name="${n}"], meta[itemprop="${n}"]`); return m ? m.content : ""; };
  const price = meta("product:price:amount") || meta("og:price:amount") || meta("price");
  if (price) facts.push({ price, priceCurrency: meta("product:price:currency") || meta("og:price:currency") || "" });
  return { text: text.slice(0, max), facts: facts.slice(0, 6), description: meta("og:description").slice(0, 300) };
}
// Research clipper: the selection plus citation data (Highwire citation_* tags, Dublin Core, JSON-LD, OpenGraph, DOI).
function pageMeta() {
  const m = (...names) => { for (const n of names) { const e = document.querySelector(`meta[name="${n}" i],meta[property="${n}" i]`); if (e && e.content) return e.content.trim(); } return ""; };
  const all = (n) => [...document.querySelectorAll(`meta[name="${n}" i]`)].map(e => e.content.trim()).filter(Boolean);
  let authors = all("citation_author"); if (!authors.length) authors = all("dc.creator");
  if (!authors.length && m("author")) authors = [m("author")];
  let ld = {};
  for (const s of document.querySelectorAll('script[type="application/ld+json"]')) {
    try { let j = JSON.parse(s.textContent); j = Array.isArray(j) ? j[0] : (j["@graph"] ? j["@graph"][0] : j);
      if (j && (j.headline || j.name)) { ld = j; break; } } catch (e) {}
  }
  if (!authors.length && ld.author) authors = [].concat(ld.author).map(a => typeof a === "string" ? a : a.name).filter(Boolean);
  const pages = m("citation_firstpage") ? m("citation_firstpage") + (m("citation_lastpage") ? "-" + m("citation_lastpage") : "") : "";
  const doi = m("citation_doi", "dc.identifier.doi", "prism.doi").replace(/^doi:/i, "");
  return {
    selection: String(getSelection() || ""),
    pdf: document.contentType === "application/pdf",
    meta: {
      title: m("citation_title", "dc.title", "og:title") || ld.headline || ld.name || document.title,
      authors, doi, url: m("citation_abstract_html_url", "og:url") || location.href,
      date: m("citation_publication_date", "citation_date", "dc.date", "article:published_time") || ld.datePublished || "",
      site: m("og:site_name") || (ld.publisher && ld.publisher.name) || "",
      journal: m("citation_journal_title", "prism.publicationName"), volume: m("citation_volume"),
      issue: m("citation_issue"), pages, pdf: document.contentType === "application/pdf",
    },
  };
}
