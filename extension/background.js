// Nimbus Hands: a local bridge between the Nimbus assistant (ws://127.0.0.1:8777) and the browser.
// The agent asks for the page's interactive elements and clicks or types into them by number.
const URL_ = "ws://127.0.0.1:8777/hands";
let ws = null;

function connect() {
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
  try { ws = new WebSocket(URL_); } catch (e) { return; }
  ws.onopen = () => { ws.send(JSON.stringify({ hello: "nimbus-hands", version: chrome.runtime.getManifest().version })); report(); };
  ws.onmessage = async (m) => {
    let req;
    try { req = JSON.parse(m.data); } catch (e) { return; }
    if (req.ping) { ws.send(JSON.stringify({ pong: true })); return; }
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
chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(connect);
chrome.alarms.create("nimbus-reconnect", { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener(connect);
connect();

async function activeTab() {
  const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  if (!tab) throw new Error("no active tab");
  return tab;
}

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

async function handle(req) {
  const tab = await activeTab();
  switch (req.op) {
    case "state": {
      const tabs = (await chrome.tabs.query({ lastFocusedWindow: true }))
        .map(t => ({ id: t.id, title: (t.title || "").slice(0, 60), url: (t.url || "").slice(0, 120), active: t.active }));
      let page = null;
      try { page = await inPage(tab.id, pageState, [req.max || 120]); } catch (e) { page = { error: String(e.message || e) }; }
      return { url: tab.url, title: tab.title, tabs, page };
    }
    case "navigate": {
      const url = /^[a-z]+:/.test(req.url) ? req.url : "https://" + req.url;
      if (req.newTab) {
        const [win] = await chrome.windows.getAll({ windowTypes: ["normal"] }).then(ws => ws.sort((a, b) => b.focused - a.focused));
        if (!win) throw new Error("no browser window open");
        const t = await chrome.tabs.create({ url, active: true, windowId: win.id });
        chrome.windows.update(win.id, { focused: true }).catch(() => {});
        await waitLoaded(t.id);
      }
      else { await chrome.tabs.update(tab.id, { url }); await waitLoaded(tab.id); }
      return { url };
    }
    case "tabs_all": return await listAllTabs();
    case "tabs_read": return await readTabs(req.tabs || [], req.max || 6000);
    case "tabs_close": return await closeTabs(req.tabs || []);
    case "selection": return { text: String(await inPage(tab.id, () => String(getSelection() || "")).catch(() => "") || "").slice(0, 20000) };
    case "back": await chrome.tabs.goBack(tab.id); await waitLoaded(tab.id); return {};
    case "switch_tab": await chrome.tabs.update(req.tab, { active: true }); return {};
    case "close_tab": await chrome.tabs.remove(req.tab || tab.id); return {};
    case "click": { const r = await inPage(tab.id, pageClick, [req.n]); await waitLoaded(tab.id, 3000); return r; }
    case "type": { const r = await inPage(tab.id, pageType, [req.n, req.text || "", !!req.enter]); if (req.enter) await waitLoaded(tab.id, 5000); return r; }
    case "scroll": return await inPage(tab.id, (dy) => { window.scrollBy(0, dy); return { y: window.scrollY }; }, [req.dy || 600]);
    case "click_selector": { const r = await inPage(tab.id, pageClickSelector, [req.selector]); await waitLoaded(tab.id, 3000); return r; }
    case "media": return await inPage(tab.id, pageMedia, [req.action || "toggle"]);
    case "video": return await inPage(tab.id, pageVideo, [req.action || "", req.value === undefined ? null : req.value]);
    case "reload": setTimeout(() => chrome.runtime.reload(), 100); return {};   // after an update on disk
    case "wait_load": await waitLoaded(tab.id, req.ms || 8000); return {};
    default: throw new Error("unknown op " + req.op);
  }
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

function pageState(max) {
  const sel = 'a[href], button, input, textarea, select, summary, [role=button], [role=link], [role=tab], [role=menuitem],' +
    '[role=checkbox], [role=option], [role=searchbox], [role=textbox], [role=combobox], [role=switch], [contenteditable=""],' +
    '[contenteditable=true], [onclick], ytd-video-renderer a#video-title, [tabindex]:not([tabindex="-1"])';
  const out = [];
  const seen = new Set();
  let n = 0;
  document.querySelectorAll("[data-ffn]").forEach(e => e.removeAttribute("data-ffn"));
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
    n += 1;
    el.setAttribute("data-ffn", String(n));
    const item = { n, role, name, box: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)] };
    if (tag === "input" || tag === "textarea") item.value = String(el.value || "").slice(0, 40);
    if (el === document.activeElement) item.focused = true;
    out.push(item);
    if (out.length >= max) break;
  }
  return {
    elements: out, scrollY: Math.round(scrollY), height: document.documentElement.scrollHeight,
    viewport: [innerWidth, innerHeight], chrome: [outerWidth - innerWidth, outerHeight - innerHeight], zoom: devicePixelRatio,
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

async function pageClickSelector(selector) {
  let el = null;
  for (let i = 0; i < 40 && !el; i++) {   // the page may still be filling in (search results): wait up to 4 s
    el = [...document.querySelectorAll(selector)].find(e => { const r = e.getBoundingClientRect(); return r.width > 4 && r.height > 4; });
    if (!el) await new Promise(r => setTimeout(r, 100));
  }
  if (!el) throw new Error("nothing matches " + selector);
  el.scrollIntoView({ block: "center" });
  el.click();
  return { clicked: (el.innerText || el.getAttribute("aria-label") || "").trim().slice(0, 80) };
}

function pageType(n, text, enter) {
  const el = n ? document.querySelector(`[data-ffn="${n}"]`) : document.activeElement;
  if (!el) throw new Error(`element ${n} is gone; read the page again`);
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
  if (action === "play" || (action === "toggle" && v.paused)) v.play(); else v.pause();
  return { paused: v.paused };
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
