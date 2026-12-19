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
  if (req.op && req.op.startsWith("chat_")) return await chatOp(req);   // messaging helpers (chat.js-style, below)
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
