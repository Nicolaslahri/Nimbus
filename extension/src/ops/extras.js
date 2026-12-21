// Extra ops that ride on the rewritten extension: whole-page capture, several tabs in one request, the selection and
// citation metadata, "reply to this", read-along, chat sites (WhatsApp, Telegram, Discord, Slack), the chess reader,
// console errors and the continuous-loop router. They were written against the old single-file service worker and keep
// their page functions self-contained (executeScript serialises them), so each op here is a thin wrapper that picks the
// tab and calls one of them. Registers: text, selection, meta, page_context, url, conversation, page_paragraphs,
// scroll_paragraph, scroll_capture, tabs_all, tabs_read, tabs_close, chess, console_errors, chat_list, chat_read,
// chat_send, loop_start, loop_set, loop_stop, loop_list. Also tells Nimbus when the active tab finishes loading.
import { getClient } from "../bridge/index.js";
import "../../loops/router.js";    // classic script: sets globalThis.NimbusLoops (continuous loops: in-page engine + router)
import "../../readers/chess.js";   // classic script: sets globalThis.nimbusReadChess, injected into the page for the chess goal

const C = () => globalThis.chrome;
let api = null;

async function inPage(tabId, func, args = []) {
  const [r] = await C().scripting.executeScript({ target: { tabId }, func, args });
  return r && r.result;
}
function tell(o) {
  try { const c = getClient(); if (c && c.sendFlat) c.sendFlat(o); } catch (_) { /* offline */ }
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

function pageView() {
  // top-left of the page area on the screen, in the browser's own pixels (toolbar height = outer minus inner height)
  return { x: window.screenX + Math.round((outerWidth - innerWidth) / 2), y: window.screenY + (outerHeight - innerHeight) - Math.round((outerWidth - innerWidth) / 2), dpr: window.devicePixelRatio || 1 };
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

// ---- registration

export function register(a) {
  api = a;
  const { registerOp } = a;
  const read = { kind: "read", needsTab: true, frames: false };
  const act = { kind: "act", needsTab: true, frames: false };
  const noTab = { kind: "read", needsTab: false, frames: false };
  registerOp("text", (args, ctx) => inPage(ctx.tabId, () => ({ title: document.title, url: location.href,
    selection: String(getSelection() || "").slice(0, 20000), text: (document.body ? document.body.innerText : "").slice(0, 60000) })), read);
  registerOp("selection", async (args, ctx) => ({ text: String(await inPage(ctx.tabId, () => String(getSelection() || "")).catch(() => "") || "").slice(0, 20000) }), read);
  registerOp("meta", async (args, ctx) => ({ url: ctx.tab.url, title: ctx.tab.title, ...(await inPage(ctx.tabId, pageMeta, [])) }), read);
  registerOp("page_context", async (args, ctx) => {   // for saved prompts: {url}, {title} and the text selected on the page
    let selection = "";
    try { selection = String(await inPage(ctx.tabId, () => String(getSelection() || "").slice(0, 20000)) || ""); } catch (e) { /* none */ }
    return { url: ctx.tab.url || "", title: ctx.tab.title || "", selection };
  }, read);
  registerOp("url", async (args, ctx) => ({ url: ctx.tab.url, title: ctx.tab.title }), read);
  registerOp("conversation", (args, ctx) => inPage(ctx.tabId, pageConversation, [args.max || 6000]), act);
  registerOp("page_paragraphs", (args, ctx) => inPage(ctx.tabId, pageParagraphs, []), read);   // read-along: the readable blocks, in order
  registerOp("scroll_paragraph", (args, ctx) => inPage(ctx.tabId, (i) => {
    const el = (window.__nimbusParas || [])[i];
    if (el) el.scrollIntoView({ block: "center", behavior: "smooth" });
    return { ok: !!el };
  }, [args.index | 0]), act);
  // the boxes of what you can see on the page that is a picture, not a control: images, video, canvas, big svg
  // (the orb rings the thing an answer is about, and snaps to these: nimbusd "spot")
  registerOp("visual_rects", (args, ctx) => inPage(ctx.tabId, () => {
    const out = [], W = innerWidth, H = innerHeight;
    for (const el of document.querySelectorAll("img, video, canvas, svg, picture, [role=img]")) {
      if (out.length >= 80) break;
      const r = el.getBoundingClientRect();
      if (r.width < 40 || r.height < 40 || r.bottom <= 0 || r.right <= 0 || r.top >= H || r.left >= W) continue;
      const cs = getComputedStyle(el);
      if (cs.visibility === "hidden" || cs.display === "none" || Number(cs.opacity) < 0.1) continue;
      out.push({ box: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)],
                 kind: el.tagName.toLowerCase(), alt: String(el.getAttribute("alt") || el.getAttribute("aria-label") || "").slice(0, 60) });
    }
    return { viewport: [W, H], items: out };
  }, []), read);
  registerOp("scroll_capture", (args, ctx) => scrollCapture(ctx.tab, args.max_frames || 40), { kind: "read", needsTab: true, frames: false, timeout: 120000 });
  registerOp("tabs_all", () => listAllTabs(), noTab);
  registerOp("tabs_read", (args) => readTabs(args.tabs || [], args.max || 6000), { kind: "read", needsTab: false, frames: false, timeout: 60000 });
  registerOp("tabs_close", (args) => closeTabs(args.tabs || []), { kind: "act", needsTab: false, frames: false });
  registerOp("chess", async (args, ctx) => {   // read the board on the page; view = where the page sits on the screen (daemon turns it into clicks)
    const raw = await inPage(ctx.tabId, globalThis.nimbusReadChess, [null, null, args.over || null]);
    const view = await inPage(ctx.tabId, pageView);
    return { raw, view, url: ctx.tab.url };
  }, read);
  registerOp("console_errors", async (args, ctx) => {   // the page's recent errors, kept by console_capture.js (only pages opened after the extension loaded)
    const [r] = await C().scripting.executeScript({ target: { tabId: ctx.tabId }, world: "MAIN", func: () => (window.__nimbusErrors || []).slice(-12) });
    return { url: ctx.tab.url, errors: (r && r.result) || [] };
  }, read);
  for (const name of ["chat_list", "chat_read", "chat_send"]) {
    registerOp(name, (args) => chatOp({ ...args, op: name }), { kind: name === "chat_send" ? "act" : "read", needsTab: false, frames: false, timeout: 30000 });
  }
  for (const name of ["loop_start", "loop_set", "loop_stop", "loop_list"]) {   // loops are pinned to their own tab, not "the active tab"
    registerOp(name, (args) => globalThis.NimbusLoops.handle({ ...args, op: name }, tell), { kind: "act", needsTab: false, frames: false, lock: "none", snap: false, timeout: 15000 });
  }
  // A page finished loading in the active tab: tell Nimbus its address and title (loopback only). Nimbus uses it only
  // to offer saved prompts that the user marked `auto: true` for that domain, and only if "prompt_auto" is on.
  try {
    C().tabs.onUpdated.addListener((id, info, tab) => {
      if (info.status === "complete" && tab.active && /^https?:/.test(tab.url || "")) tell({ page: { url: tab.url, title: tab.title || "" } });
    });
  } catch (_) { /* no tabs api in tests */ }

  // console_capture.js keeps the page's recent errors for the console_errors op. The rewritten extension declares no static
  // content scripts (it does nothing on a page until the daemon asks), so this one is registered only once the user has
  // granted access to all sites, and Chrome keeps it registered across sessions.
  const arm = async () => {
    try {
      if (!(await C().permissions.contains({ origins: ["<all_urls>"] }))) return;
      const have = await C().scripting.getRegisteredContentScripts({ ids: ["nimbus-console"] });
      if (have && have.length) return;
      await C().scripting.registerContentScripts([{ id: "nimbus-console", matches: ["http://*/*", "https://*/*"], js: ["console_capture.js"],
        runAt: "document_start", world: "MAIN", allFrames: false, persistAcrossSessions: true }]);
    } catch (_) { /* no permission yet, or no scripting api in tests */ }
  };
  try { C().runtime.onStartup.addListener(arm); C().runtime.onInstalled.addListener(arm); C().permissions.onAdded.addListener(arm); } catch (_) { /* tests */ }
  arm();
}
