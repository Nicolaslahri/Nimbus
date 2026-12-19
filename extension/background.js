// Nimbus Hands: a local bridge between the Nimbus assistant (ws://127.0.0.1:8777) and the browser.
// The agent asks for the page's interactive elements and clicks or types into them by number.
const URL_ = "ws://127.0.0.1:8777/hands";
let ws = null;

// ---- wallet: fill broker, navigation tickets, bridge authentication. If the wallet files are missing the extension
// cannot authenticate to the daemon and so does not connect at all.
let retryMs = 2000, walletBroker = null, tickets = null, native = null, session = null, pairCode = null, inbox = Promise.resolve(), outbox = Promise.resolve();
try {
  if (typeof importScripts === "function") {
    importScripts("wallet/origin.js", "wallet/psl_data.js", "wallet/nav_ticket.js", "wallet/frames.js", "wallet/pair.js", "wallet/native.js", "wallet/broker.js");
    const NW = globalThis.NimbusWallet;
    tickets = new NW.nav.NavTickets();
    native = new NW.native.NativeClient(chrome);
    walletBroker = NW.broker.createBroker({ chrome, native, tickets, getKey: () => (session && session.ready ? session.key : null) });
  }
} catch (e) { walletBroker = null; }
const isWalletOp = (op) => typeof op === "string" && (op.startsWith("wallet.") || op.startsWith("shop."));

// The pairing token lives in chrome.storage.local, the 6-digit code only in memory. Pairing is done in the popup.
const store = {
  async getToken() { const r = await chrome.storage.local.get("bridgeToken"); return r.bridgeToken || null; },
  async setToken(t) { await chrome.storage.local.set({ bridgeToken: t }); },
  async clearToken() { await chrome.storage.local.remove("bridgeToken"); },
  peekPairCode() { return pairCode; },
  takePairCode() { const c = pairCode; pairCode = null; return c; },
};

// Sealed frames in both directions are processed strictly in order (each one is verified against a counter).
function tell(m) {
  if (!ws || ws.readyState !== WebSocket.OPEN || !session || !session.ready) return;
  const sock = ws;
  outbox = outbox.then(async () => { const f = await session.seal(m); if (sock.readyState === WebSocket.OPEN) sock.send(JSON.stringify(f)); }).catch(() => {});
}

async function dispatch(req) {
  if (!req || typeof req !== "object") return;
  if (req.ping) { tell({ pong: true }); return; }
  if (req.op === undefined) return;
  let reply;
  try { reply = { id: req.id, ok: true, data: await handle(req) }; }
  catch (e) { reply = { id: req.id, ok: false, error: String(e && e.message || e) }; }
  tell(reply);
}

async function authFailed(e) {
  const denied = e && e.denied, msg = String(e && e.message || e);
  if (session && session.mode === "pair") pairCode = null;                                         // a code is single use
  else if (denied && /not paired|bad proof/.test(msg)) await store.clearToken().catch(() => {});   // daemon forgot us: pair again
  try { if (ws) ws.close(); } catch (x) { /* closed */ }
}

function connect() {
  if (!walletBroker) return;
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
  store.getToken().then((token) => {
    if (!token && !pairCode) return;                           // nothing to prove: the daemon would refuse us anyway
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
    let sock;
    try { sock = new WebSocket(URL_); } catch (e) { return; }
    ws = sock;
    session = new globalThis.NimbusWallet.pair.BridgeSession(chrome.runtime.id, store);
    const pairing = !!pairCode;
    sock.onmessage = (m) => {
      let obj;
      if (typeof m.data !== "string" || m.data.length > 8 * 1024 * 1024) { try { sock.close(); } catch (e) { /* closed */ } return; }   // frame cap
      try { obj = JSON.parse(m.data); } catch (e) { return; }
      if (!session.ready) {                                    // handshake: the daemon proves itself before we do or say anything
        inbox = inbox.then(async () => {
          const out = await session.step(obj);
          if (out) sock.send(JSON.stringify(out));
          if (session.ready) { retryMs = 2000; tell({ hello: "nimbus-hands", version: chrome.runtime.getManifest().version, ext_id: chrome.runtime.id }); report(); }
        }).catch(authFailed);
        return;
      }
      const p = inbox.then(() => session.open(obj));
      inbox = p.catch(() => {});
      p.then(dispatch, authFailed);
    };
    sock.onclose = () => {
      const was = session;
      if (ws === sock) { ws = null; session = null; }
      if (!(was && was.ready)) { if (pairing) pairCode = null; retryMs = Math.min(retryMs * 2, 60000); }   // refused or failed: back off, and a code is single use
      setTimeout(connect, retryMs);
    };
    sock.onerror = () => {};
  }).catch(() => {});
}
// The popup (our own page only) pairs, reports status and forgets.
if (chrome.runtime.onMessage) chrome.runtime.onMessage.addListener((m, sender, respond) => {
  if (!sender || sender.id !== chrome.runtime.id || !m || typeof m !== "object") return false;
  (async () => {
    if (m.type === "nimbus_pair" && /^\d{6}$/.test(String(m.code))) {
      pairCode = String(m.code);
      try { if (ws) ws.close(); } catch (e) { /* closed */ }
      ws = null; connect();
      respond({ ok: true });
    } else if (m.type === "nimbus_unpair") { await store.clearToken(); pairCode = null; try { if (ws) ws.close(); } catch (e) { /* closed */ } respond({ ok: true }); }
    else if (m.type === "nimbus_status") {
      respond({ paired: !!(await store.getToken()), connected: !!(session && session.ready), wallet: walletBroker ? await walletBroker.walletEnabled() : false });
    } else respond({ ok: false });
  })();
  return true;
});

// Several Chrome profiles can each run this extension. Nimbus acts in the one the user was in last, and never
// opens a tab in a profile without windows (Chrome would open a whole new window for it).
async function report() {
  const wins = await chrome.windows.getAll({ windowTypes: ["normal"] });
  tell({ windows: wins.length, focus: wins.some(w => w.focused) });
}
chrome.windows.onFocusChanged.addListener((id) => { if (id !== chrome.windows.WINDOW_ID_NONE) tell({ focus: true }); });
chrome.windows.onCreated.addListener(report);
chrome.windows.onRemoved.addListener(report);
if (chrome.tabs && chrome.tabs.onRemoved) chrome.tabs.onRemoved.addListener((id) => { if (tickets) tickets.revoke(id); });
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

// Page-side helpers (masking, control classifier) go into the tab before anything that reads or acts on it. If they
// cannot be injected the op fails: an unmasked page state or an unclassified click is never the fallback.
async function helpers(tabId) {
  if (!walletBroker) throw new Error("wallet helpers missing");
  await walletBroker.helpers(tabId);
}

async function handle(req) {
  if (isWalletOp(req.op)) {
    if (!walletBroker) throw new Error("wallet_disabled");
    return walletBroker.run(req);
  }
  const tab = await activeTab(req.windowId);
  switch (req.op) {
    case "state": {
      const tabs = (await chrome.tabs.query(req.windowId ? { windowId: req.windowId } : { lastFocusedWindow: true }))
        .map(t => ({ id: t.id, title: (t.title || "").slice(0, 60), url: (t.url || "").slice(0, 120), active: t.active }));
      let page = null;
      try { await helpers(tab.id); page = await inPage(tab.id, pageState, [req.max || 120]); } catch (e) { page = { error: String(e.message || e) }; }
      return { url: tab.url, title: tab.title, windowId: tab.windowId, tabs, page, fill_active: !!(walletBroker && walletBroker.fillActive()) };
    }
    case "navigate": {
      // The model may only go to http(s) pages: no javascript:, data:, file:, chrome:, blob: ...
      const nav = walletBroker ? globalThis.NimbusWallet.nav.modelNavigation(String(req.url))
        : (u => /^https?:\/\//i.test(u) ? { ok: true, url: u } : { ok: false, reason: "scheme_refused" })(/^[a-z]+:/.test(req.url) ? req.url : "https://" + req.url);
      if (!nav.ok) throw new Error("navigation refused: " + nav.reason);
      const url = nav.url;
      let navTab = tab.id;
      if (req.newTab) {
        let winId = req.windowId;
        if (!winId) {
          const [win] = await chrome.windows.getAll({ windowTypes: ["normal"] }).then(ws => ws.sort((a, b) => b.focused - a.focused));
          if (!win) throw new Error("no browser window open");
          winId = win.id;
        }
        const t = await chrome.tabs.create({ url, active: true, windowId: winId });
        navTab = t.id;
        if (req.focus) chrome.windows.update(winId, { focused: true }).catch(() => {});   // only when the user asked to go there
        await waitLoaded(t.id);
      }
      else { await chrome.tabs.update(tab.id, { url }); await waitLoaded(tab.id); }
      // nimbusd names the origins it is sending the user to; a redirect or popup elsewhere has no ticket and gets no fill
      if (tickets && Array.isArray(req.ticket_origins) && req.ticket_origins.length) tickets.grant(navTab, req.ticket_origins, (req.ticket_ttl_s || 600) * 1000);
      return { url, tab: navTab };
    }
    case "windows": {   // so nimbusd can tell which browser window is the one on screen
      const wins = await chrome.windows.getAll({ windowTypes: ["normal"], populate: true });
      return wins.map(w => ({ id: w.id, focused: w.focused, title: ((w.tabs || []).find(t => t.active) || {}).title || "" }));
    }
    case "back": await chrome.tabs.goBack(tab.id); await waitLoaded(tab.id); return {};
    case "switch_tab": await chrome.tabs.update(req.tab, { active: true }); return {};   // does not raise the window
    case "close_tab": await chrome.tabs.remove(req.tab || tab.id); return {};
    case "click": { await helpers(tab.id); const r = await inPage(tab.id, pageClick, [req.n]); await waitLoaded(tab.id, 3000); return r; }
    case "type": { await helpers(tab.id); const r = await inPage(tab.id, pageType, [req.n, req.text || "", !!req.enter, req.selector || ""]); if (req.enter) await waitLoaded(tab.id, 5000); return r; }
    case "scroll": return await inPage(tab.id, (dy) => { window.scrollBy(0, dy); return { y: window.scrollY }; }, [req.dy || 600]);
    case "click_selector": { await helpers(tab.id); const r = await inPage(tab.id, pageClickSelector, [req.selector, req.nth || 1]); await waitLoaded(tab.id, 3000); return r; }
    case "media": return await inPage(tab.id, pageMedia, [req.action || "toggle"]);
    case "video": return await inPage(tab.id, pageVideo, [req.action || "", req.value === undefined ? null : req.value]);
    case "reload": setTimeout(() => chrome.runtime.reload(), 100); return {};   // after an update on disk
    case "wait_load": await waitLoaded(tab.id, req.ms || 8000); return {};
    default: throw new Error("unknown op " + req.op);
  }
}

// ---- functions run inside the page (they must be self-contained)

function pageState(max) {
  const NW = globalThis.NimbusWallet;
  if (!NW || !NW.mask || !NW.cart) return { error: "masking helpers missing" };   // fail closed: never an unmasked state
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
    const masked = NW.mask.isMasked(el);
    let name = el.getAttribute("aria-label") || el.getAttribute("title") || el.getAttribute("placeholder") ||
      (el.labels && el.labels[0] ? (el.labels[0].innerText || "").replace(/\s+/g, " ").trim() : "") ||
      (masked ? "" : (el.innerText || "").replace(/\s+/g, " ").trim() || el.getAttribute("alt") || el.value) || "";
    name = String(name).slice(0, 70);
    if (!name && !["text", "search", "textarea", "textbox", "searchbox", "combobox", "email", "password", "tel", "number"].includes(role)) continue;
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
    Object.assign(item, NW.mask.describe(el));   // type, autocomplete, href, formAction, masked: for the guard and the risk gate
    const pk = NW.cart.classifyControl(el).kind;
    if (pk !== "other") item.pay = pk;           // final_pay / proceed / buy_now: the model cannot click a final_pay by number
    const card = el.closest(cards);
    const par = el.parentElement ? el.parentElement.tagName.toLowerCase() : "";
    if (card && (el.id === "video-title" || /^h[1-6]$/.test(par) || el.querySelector("h1, h2, h3"))) {
      if (!results.has(card)) results.set(card, results.size + 1);
      item.result = results.get(card);
    }
    if (tag === "input" || tag === "textarea") item.value = NW.mask.reportValue(el, 40);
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
  try { selection = NW.mask.isMasked(document.activeElement) ? "" : String(getSelection().toString()).slice(0, 1000); } catch (e) { /* none */ }
  try {
    const parts = [];
    const root = document.querySelector("main, [role=main], article") || document.body;
    const walker = document.createTreeWalker(root || document.body, NodeFilter.SHOW_TEXT);
    let len = 0;
    for (let t = walker.nextNode(), seenNodes = 0; t && len < 3000 && seenNodes < 4000; t = walker.nextNode(), seenNodes++) {
      const txt = (t.nodeValue || "").replace(/\s+/g, " ").trim();
      const pe = t.parentElement;
      if (!txt || !pe || /^(script|style|noscript)$/i.test(pe.tagName) || NW.mask.isMasked(pe)) continue;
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
  return {
    typed, elements: out, scrollY: Math.round(scrollY), height: document.documentElement.scrollHeight,
    viewport: [innerWidth, innerHeight], chrome: [outerWidth - innerWidth, outerHeight - innerHeight], zoom: devicePixelRatio,
    selection, visible_text: visible, video, url: NW.mask.safeUrl(location.href), origin: location.origin,
  };
}

function pageClick(n) {
  const el = document.querySelector(`[data-ffn="${n}"]`);
  if (!el) throw new Error(`element ${n} is gone; read the page again`);
  const NW = globalThis.NimbusWallet;
  if (!NW || !NW.cart) throw new Error("click helpers missing");
  const gate = NW.cart.classifyControl(el.closest("button, input[type=submit], [role=button], a[href]") || el).kind;
  if (gate === "final_pay" || gate === "buy_now") throw new Error("this is a pay control: it is not clickable by number, the user confirms it on the Nimbus card");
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
  let el = null;
  for (let i = 0; i < 40 && !el; i++) {   // the page may still be filling in (search results): wait up to 4 s
    el = [...document.querySelectorAll(selector)].filter(e => { const r = e.getBoundingClientRect(); return r.width > 4 && r.height > 4; })[Math.max(0, (nth || 1) - 1)];
    if (!el) await new Promise(r => setTimeout(r, 100));
  }
  if (!el) throw new Error("nothing matches " + selector);
  const NW = globalThis.NimbusWallet;
  if (!NW || !NW.cart) throw new Error("click helpers missing");
  const gate = NW.cart.classifyControl(el.closest("button, input[type=submit], [role=button], a[href]") || el).kind;
  if (gate === "final_pay" || gate === "buy_now") throw new Error("this is a pay control: it is not clickable by selector, the user confirms it on the Nimbus card");
  el.scrollIntoView({ block: "center" });
  el.click();
  return { clicked: (el.innerText || el.getAttribute("aria-label") || "").trim().slice(0, 80) };
}

function pageType(n, text, enter, selector) {
  const el = selector ? [...document.querySelectorAll(selector)].find(e => { const r = e.getBoundingClientRect(); return r.width > 4 && r.height > 4; })
    : n ? document.querySelector(`[data-ffn="${n}"]`) : document.activeElement;
  if (!el) throw new Error(selector ? `nothing matches ${selector}` : `element ${n} is gone; read the page again`);
  const NW = globalThis.NimbusWallet;
  if (!NW || !NW.mask || !NW.cart) throw new Error("typing helpers missing");
  if (NW.mask.isMasked(el)) throw new Error("this field holds a secret: Nimbus fills it from the wallet or the user types it");
  if (enter && el.form && [...el.form.querySelectorAll("button, input[type=submit]")].some(b => NW.cart.classifyControl(b).kind === "final_pay"))
    throw new Error("Enter here would submit a payment form: the user confirms it on the Nimbus card");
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
  if (action === "status") return { paused: v.paused };   // look only: is there media on this tab, and is it paused
  if (action === "play" || (action === "toggle" && v.paused)) v.play(); else v.pause();
  return { paused: v.paused };
}
