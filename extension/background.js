// Nimbus Hands: a local bridge between the Nimbus assistant (ws://127.0.0.1:8777) and the browser.
// The agent asks for the page's interactive elements and clicks or types into them by number.
const URL_ = "ws://127.0.0.1:8777/hands";
let ws = null;

function connect() {
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
  try { ws = new WebSocket(URL_); } catch (e) { return; }
  ws.onopen = () => ws.send(JSON.stringify({ hello: "nimbus-hands", version: chrome.runtime.getManifest().version }));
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
      if (req.newTab) { const t = await chrome.tabs.create({ url, active: true }); await waitLoaded(t.id); }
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

function pageClickSelector(selector) {
  const el = [...document.querySelectorAll(selector)].find(e => { const r = e.getBoundingClientRect(); return r.width > 4 && r.height > 4; });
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

function pageMedia(action) {
  const v = [...document.querySelectorAll("video, audio")].sort((a, b) => (b.clientWidth * b.clientHeight) - (a.clientWidth * a.clientHeight))[0];
  if (!v) throw new Error("no video or audio on this page");
  if (action === "play" || (action === "toggle" && v.paused)) v.play(); else v.pause();
  return { paused: v.paused };
}
