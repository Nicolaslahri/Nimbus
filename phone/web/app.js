// Nimbus phone: shell. Builds the status island, tab bar, sheets and the
// pairing flow, owns the socket, and exposes `window.Nimbus` so the other
// parts (talk, confirm, screen, share, push, settings, quick actions) can
// plug in without editing this file.
//
// EXTENSION POINTS (each part ships an ES module and Nimbus loads it; see
// MODULE_LIST below, or list extra modules in modules.json):
//   export default function (Nimbus) { ... }   // or a side-effect module
//   Nimbus.registerTab({ id, label, icon, order, ownHeader?, fill?, mount(el, Nimbus) })
//       mount runs once, lazily, the first time the tab is shown. It may return
//       { show(), hide() }. Registering an existing id replaces it (before it is
//       first shown). ownHeader:true hides the shell status island on that tab.
//   Nimbus.registerSheet({ id, title, mount(el, props, Nimbus) })
//   Nimbus.openSheet(id, props)  Nimbus.closeSheet(id?)
//   Nimbus.on(type, fn)   frames from the PC ("state","step","say","confirm"...)
//       plus local events: "status" (connection), "route", "island", "outbox".
//   Nimbus.send(t, payload)    live frame, false if not connected
//   Nimbus.submit(t, payload)  queued up to 10 min if the PC is unreachable
//   Nimbus.setBadge(tabId, n)  Nimbus.toast(text, kind)  Nimbus.navigate(tab)
//   Nimbus.ui = { h, icon, ICONS }   Nimbus.identity   Nimbus.socket
import * as C from "./crypto.js";
import { NimbusSocket, Emitter } from "./ws.js";
import { Router } from "./router.js";

export const VERSION = "1";
export const MODULE_LIST = ["./quick.js", "./share.js"]; // ES modules that `export default function (Nimbus)`; more via modules.json

// ---------------------------------------------------------------- icons ---
export const ICONS = {
  cloud: "M7.5 18.5h9a4 4 0 0 0 .6-7.95A5.5 5.5 0 0 0 6.4 9.6a4.6 4.6 0 0 0 1.1 8.9z",
  cloud_off: "M7.5 18.5h9a4 4 0 0 0 1.5-.3 M4 4l16 16 M6.4 9.6a4.6 4.6 0 0 0 1.1 8.9 M9.5 6.2a5.5 5.5 0 0 1 7.6 4.35",
  home: "M4 11l8-7 8 7v8a1 1 0 0 1-1 1h-4v-6h-6v6H5a1 1 0 0 1-1-1z",
  mic: "M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3z M5 11a7 7 0 0 0 14 0 M12 18v3",
  chat: "M5 4h14a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H9l-5 4V5a1 1 0 0 1 1-1z",
  monitor: "M3 5h18v11H3z M8 20h8 M12 16v4",
  bolt: "M13 3L5 13h6l-1 8 8-10h-6z",
  sliders: "M4 7h10 M18 7h2 M4 17h2 M10 17h10 M16 5v4 M8 15v4",
  check: "M5 12.5l4.5 4.5L19 7.5",
  close: "M6 6l12 12 M18 6L6 18",
  send: "M12 19V5 M6 11l6-6 6 6",
  stop: "M7 7h10v10H7z",
  qr: "M4 4h6v6H4z M14 4h6v6h-6z M4 14h6v6H4z M14 14h2v2h-2z M18 14h2 M14 18h2v2 M20 18v2",
  link: "M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1 M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1",
  phone: "M8 3h8a1 1 0 0 1 1 1v16a1 1 0 0 1-1 1H8a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1z M11 18h2",
  share: "M12 4v11 M7 9l5-5 5 5 M5 14v5h14v-5",
  bell: "M6 17v-6a6 6 0 0 1 12 0v6l1.5 2h-15z M10 21h4",
  shield: "M12 3l7 3v5c0 5-3 8-7 10-4-2-7-5-7-10V6z",
  hourglass: "M7 3h10 M7 21h10 M8 3c0 5 4 6 4 9s-4 4-4 9 M16 3c0 5-4 6-4 9s4 4 4 9",
  chevron: "M6 9l6 6 6-6",
  trash: "M5 7h14 M9 7V4h6v3 M7 7l1 13h8l1-13",
  refresh: "M20 11a8 8 0 1 0-2 6 M20 5v6h-6",
  info: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18z M12 11v5 M12 8v.01",
  warning: "M12 4l9 16H3z M12 10v4 M12 17v.01",
  download: "M12 4v11 M7 11l5 5 5-5 M5 20h14",
  add: "M12 5v14 M5 12h14",
  back: "M19 12H5 M11 6l-6 6 6 6",
  camera: "M4 8h3l2-3h6l2 3h3v11H4z M12 17a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7z",
};
const SVGNS = "http://www.w3.org/2000/svg";

export function icon(name, cls = "") {
  const svg = document.createElementNS(SVGNS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", ("ico " + cls).trim());
  svg.setAttribute("aria-hidden", "true");
  for (const d of (ICONS[name] || ICONS.info).split(" M")) {
    const p = document.createElementNS(SVGNS, "path");
    p.setAttribute("d", (d.startsWith("M") ? "" : "M") + d);
    svg.appendChild(p);
  }
  return svg;
}

// h("div", {class:"x", onclick:fn}, child, "text", [..]). Text is always a text
// node, never HTML, so reply text from the PC cannot inject markup.
export function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else if (k === "style" && typeof v === "object") Object.assign(el.style, v);
    else if (k === "dataset") Object.assign(el.dataset, v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  const add = (c) => {
    if (c == null || c === false) return;
    if (Array.isArray(c)) c.forEach(add);
    else el.append(c.nodeType ? c : document.createTextNode(String(c)));
  };
  kids.forEach(add);
  return el;
}

// ------------------------------------------------- pure status language ---
const WORDS = { listening: "Listening…", thinking: "Thinking…", acting: "Working…", done: "Done", error: "Something went wrong", idle: "Nimbus" };

// What the island shows. Pure so it is unit tested.
export function deriveIsland({ conn = "connecting", state = "idle", step = "", retryIn = 0, host = "" }) {
  if (conn === "unpaired") return { orb: "idle", line: "Nimbus", sub: "Not paired yet", dot: "", border: "idle", hideConn: true };
  if (conn === "unauthorized") return { orb: "error", line: "Your PC did not accept this phone", sub: "Check the phone clock, or pair again", dot: "bad", border: "error" };
  if (conn === "revoked") return { orb: "error", line: "Removed from your PC", sub: "Pair again to use this phone", dot: "bad", border: "error" };
  if (conn === "offline") {
    const s = Math.max(1, Math.round(retryIn / 1000));
    return { orb: "offline", line: "PC not reachable", sub: retryIn ? `Trying again in ${s} s. Is Tailscale on?` : "Trying again. Is Tailscale on?", dot: "bad", border: "idle" };
  }
  if (conn !== "open") return { orb: "idle", line: "Connecting…", sub: host, dot: "", border: "idle" };
  const busy = state === "thinking" || state === "acting";
  return {
    orb: state,
    line: WORDS[state] || WORDS.idle,
    sub: state === "acting" && step ? step : state === "idle" || state === "done" ? (host ? "Connected  ·  " + host : "Connected") : "",
    dot: busy ? "busy" : state === "error" ? "bad" : "ok",
    border: state,
  };
}

export function stepGlyph(status) {
  return status === "done" ? "✓" : status === "error" ? "×" : status === "running" ? "◌" : "–";
}

export function deviceNameGuess(ua = "") {
  if (/iPhone/.test(ua)) return "iPhone";
  if (/iPad/.test(ua)) return "iPad";
  const m = /Android[^;]*;\s*([^;)]+?)(?:\s+Build|[;)])/.exec(ua);
  if (m && m[1] && !/^(K|wv)$/.test(m[1])) return m[1].trim().slice(0, 40);
  return /Android/.test(ua) ? "Android phone" : "Phone";
}

const APV_FRAMES = new Set(["confirm", "confirm_done", "confirm_ack", "review", "review_end", "review_ack", "pending_sync", "hello"]);

// ------------------------------------------------------------ the shell ---
class NimbusApp extends Emitter {
  constructor() {
    super();
    this.version = VERSION;
    this.ui = { h, icon, ICONS };
    this.tabs = new Map();
    this.sheetDefs = new Map();
    this.sheetStack = [];
    this.mounted = new Map();
    this.identity = null;
    this.socket = null;
    this.conn = "connecting";
    this.retryIn = 0;
    this.agent = { state: "idle", step: "", steps: [], say: "" };
    this.deferredInstall = null;
    this.badges = new Map();
    this.libs = {};
    this._early = [];
  }

  // -- registry
  registerTab(def) {
    if (!def || !def.id || typeof def.mount !== "function") throw new Error("registerTab needs {id, mount}");
    const prev = this.tabs.get(def.id);
    if (prev && this.mounted.has(def.id)) return; // already on screen: first one wins after mount
    this.tabs.set(def.id, { order: 50, label: def.id, icon: "info", ...def });
    if (this.root) this.renderTabbar();
  }
  registerSheet(def) {
    if (!def || !def.id || typeof def.mount !== "function") throw new Error("registerSheet needs {id, mount}");
    this.sheetDefs.set(def.id, { title: "", ...def });
  }
  setBadge(tabId, n) {
    this.badges.set(tabId, n | 0);
    if (this.root) this.renderTabbar();
  }
  navigate(tab, sub = "", query = {}) { this.router.go(tab, sub, query); }

  // -- network
  send(t, payload) { return this.socket ? this.socket.send(t, payload) : false; }
  submit(t, payload) { return this.socket ? this.socket.submit(t, payload) : null; }

  toast(text, kind = "") {
    if (!this.toasts) return;
    const el = h("div", { class: "toast " + kind, role: "status" }, text);
    this.toasts.append(el);
    setTimeout(() => el.classList.add("out"), 2600);
    setTimeout(() => el.remove(), 3000);
  }

  // -- sheets
  openSheet(id, props = {}) {
    const def = this.sheetDefs.get(id);
    if (!def) { this.toast("That screen is not installed", "bad"); return false; }
    if (this.sheetStack.length) { this.router.dropLayer("sheet:" + this.sheetStack[0].id); this._dropSheet(); } // one at a time
    const body = h("div", { class: "stack" });
    const title = typeof def.title === "function" ? def.title(props) : def.title;
    const sheet = h("section", { class: "sheet", role: "dialog", "aria-modal": "true", "aria-label": title || id },
      h("div", { class: "grab" }),
      title ? h("div", { class: "sheet-head" }, h("h2", { text: title }), h("button", { class: "btn icon", "aria-label": "Close", onclick: () => this.closeSheet(id) }, icon("close"))) : null,
      body);
    const back = h("div", { class: "sheet-backdrop", onclick: () => this.closeSheet(id) });
    this.sheetsEl.replaceChildren(back, sheet);
    const handle = def.mount(body, props, this) || {};
    this.sheetStack = [{ id, handle }];
    this.router.pushLayer("sheet:" + id);
    requestAnimationFrame(() => requestAnimationFrame(() => this.sheetsEl.classList.add("open")));
    this.emit("sheet", { id, open: true });
    return true;
  }
  closeSheet(id) {
    const top = this.sheetStack[0];
    if (!top || (id && top.id !== id)) return;
    this.router.closeLayer("sheet:" + top.id);
    this._dropSheet();
  }
  _dropSheet() {
    const top = this.sheetStack.shift();
    if (!top) return;
    try { top.handle.close?.(); } catch {}
    this.sheetsEl.classList.remove("open");
    const el = this.sheetsEl;
    setTimeout(() => { if (!this.sheetStack.length) el.replaceChildren(); }, 320);
    this.emit("sheet", { id: top.id, open: false });
  }

  // -- tabs
  sortedTabs() { return [...this.tabs.values()].sort((a, b) => a.order - b.order); }

  renderTabbar() {
    const tabs = this.sortedTabs();
    this.tabbar.hidden = tabs.length < 2 || !this.identity;
    this.root.classList.toggle("no-tabbar", this.tabbar.hidden);
    const cur = this.router.current?.tab;
    this.tabbar.replaceChildren(...tabs.map((t) => {
      const n = this.badges.get(t.id) || 0;
      return h("button", { class: "tab", role: "tab", "aria-selected": String(cur === t.id), "aria-label": t.label, onclick: () => this.navigate(t.id) },
        typeof t.icon === "string" ? icon(t.icon) : t.icon, h("span", { text: t.label }),
        n ? h("span", { class: "badge", text: n > 9 ? "9+" : String(n) }) : null);
    }));
  }

  showTab(id) {
    const def = this.tabs.get(id);
    if (!def) return;
    for (const [tid, m] of this.mounted) { if (tid !== id) { m.el.hidden = true; try { m.handle?.hide?.(); } catch {} } }
    let m = this.mounted.get(id);
    if (!m) {
      const el = h("section", { class: "tab-panel" + (def.fill ? " fill" : ""), role: "tabpanel", "aria-label": def.label });
      this.view.append(el);
      let handle = null;
      try { handle = def.mount(el, this) || null; } catch (e) { console.error("tab mount", id, e); el.append(h("div", { class: "empty", text: "This screen could not load." })); }
      m = { el, handle };
      this.mounted.set(id, m);
    }
    m.el.hidden = false;
    this.islandHost.hidden = !!def.ownHeader;
    try { m.handle?.show?.(); } catch {}
    this.renderTabbar();
  }

  // -- island
  renderIsland() {
    const host = this.identity?.origin ? new URL(this.identity.origin).host : "";
    const d = deriveIsland({ conn: this.identity ? this.conn : "unpaired", state: this.agent.state, step: this.agent.step, retryIn: this.retryIn, host });
    const isl = this.island;
    isl.dataset.state = d.border;
    isl.querySelector(".orb").dataset.state = d.orb;
    isl.querySelector(".line").textContent = d.line;
    const sub = isl.querySelector(".sub");
    sub.textContent = d.sub; sub.hidden = !d.sub;
    isl.querySelector(".conn .dot").className = "dot " + d.dot;
    isl.querySelector(".conn").hidden = !!d.hideConn;
    this.emit("island", d);
  }

  // -- boot
  async boot() {
    this.root = document.getElementById("app");
    this.view = document.getElementById("view");
    this.tabbar = document.getElementById("tabbar");
    this.sheetsEl = document.getElementById("sheets");
    this.islandHost = document.getElementById("island-host");
    this.toasts = document.getElementById("toasts");
    this.router = new Router({ known: (t) => t === "pair" || this.tabs.has(t) || !this.identity, fallback: "home" });
    this.buildIsland();
    this.router.on("layer-pop", (key) => { if (key.startsWith("sheet:")) this._dropSheet(); });
    this.router.on("route", (r) => this.onRoute(r));
    window.addEventListener("beforeinstallprompt", (e) => { e.preventDefault(); this.deferredInstall = e; this.emit("installable", true); });
    document.addEventListener("visibilitychange", () => { if (!document.hidden) this.socket?.nudge(); });
    window.addEventListener("online", () => this.socket?.nudge());
    this.normalizePairUrl();
    this.registerBuiltins();
    this.registerServiceWorker();
    await this.loadModules();
    this.identity = await C.loadIdentity().catch(() => null);
    if (this.identity) await this.startSession();
    this.router.start();
    this.renderIsland();
    window.Nimbus = this;
    document.documentElement.dataset.ready = "1";
  }

  // The QR opens <origin>/pair#s=..&f=..; the app routes on #/pair?... so move it there (fragment only, never sent).
  normalizePairUrl() {
    const m = /^(.*\/)pair\/?$/.exec(location.pathname);
    if (m && /(^|[#&])s=/.test(location.hash)) history.replaceState(null, "", m[1] + "#/pair?" + location.hash.slice(1));
  }

  buildIsland() {
    this.island = h("div", { class: "island", role: "banner" },
      h("div", { class: "orb", "data-state": "idle" }, h("span", { class: "ring" }), h("span", { class: "arc" }), h("div", { class: "face" }, icon("cloud"))),
      h("div", { class: "status", "aria-live": "polite" }, h("div", { class: "line ellipsis", text: "Connecting…" }), h("div", { class: "sub ellipsis" })),
      h("button", { class: "conn", "aria-label": "Connection", onclick: () => this.openSheet("connection") }, h("span", { class: "dot" }), icon("chevron", "s16")));
    document.getElementById("island-host").replaceChildren(this.island);
  }

  async loadModules() {
    let list = [...MODULE_LIST];
    try {
      const r = await fetch("./modules.json", { cache: "no-cache" });
      if (r.ok) { const extra = await r.json(); if (Array.isArray(extra)) for (const m of extra) if (typeof m === "string" && /^\.\/[\w./-]+\.js$/.test(m) && !list.includes(m)) list.push(m); }
    } catch {}
    await Promise.all(list.map(async (src) => {
      try {
        const mod = await import(src);
        if (typeof mod.default === "function") await mod.default(this);
        else if (typeof mod.register === "function") await mod.register(this);
      } catch (e) {
        if (!/Failed to fetch|Importing a module script failed|error loading dynamically|404/i.test(String(e?.message))) console.error("module", src, e);
      }
    }));
  }

  registerServiceWorker() {
    if (!("serviceWorker" in navigator)) return;
    const had = !!navigator.serviceWorker.controller;
    navigator.serviceWorker.register("./sw.js", { scope: "./" }).catch((e) => console.debug("sw", e));
    navigator.serviceWorker.addEventListener("message", (ev) => {
      if (ev.data?.t === "sw-activated" && had) this.toast("Updated. Reload for the newest version.");
      this.emit("sw-message", ev.data);
    });
  }

  async onRoute(r) {
    if (!this.identity) { this.showPairing(r); return; }
    this.hidePairing();
    const tab = this.tabs.has(r.tab) ? r.tab : this.sortedTabs()[0]?.id;
    if (tab && tab !== r.tab) { this.router.go(tab, "", {}, { replace: true }); return; }
    if (tab) this.showTab(tab);
    this.emit("route", r);
  }

  async startSession() {
    const idn = this.identity;
    this.socket = new NimbusSocket({ identity: idn, base: idn.origin || location.origin });
    this.ensureApprovals();
    this.socket.on("status", (s) => {
      this.conn = s.state === "stopped" ? "offline" : s.state;
      this.retryIn = s.retryIn || 0;
      if (s.state === "offline") this.agent.state = "idle";
      this.libs.chat?.onConnection(s.state === "open" ? "open" : s.state === "connecting" || s.state === "authenticating" ? "connecting" : "closed");
      this.renderIsland();
      this.emit("status", s);
    });
    // the PC said so itself (bye frame or close 4403): forget the key at once
    this.socket.on("revoked", async () => {
      await C.clearIdentity();
      this.identity = null;
      this.socket = null;
      this.conn = "revoked";
      this.renderTabbar();
      this.renderIsland();
      this.router.go("pair", "", { revoked: "1" });
    });
    // the PC refused us without saying why: keep the key, say what to check
    this.socket.on("unauthorized", (e) => {
      this.conn = "unauthorized";
      this.skewMs = e.skewMs;
      this.renderIsland();
      this.toast(e.skewMs !== null && e.skewMs !== undefined && Math.abs(e.skewMs) > 50000 ? "Your phone clock is off. Set date and time to automatic." : "Your PC did not accept this phone", "bad");
    });
    this.socket.on("outbox", (l) => this.emit("outbox", l));
    this.socket.on("*", (type, f) => {
      if (["status", "outbox", "revoked", "unauthorized", "clock"].includes(type)) return;
      this.routeFrame(type, f);
      this.emit(type, f);
    });
    this.socket.on("state", (f) => this.onAgentState(f));
    this.socket.on("step", (f) => this.onStep(f));
    this.socket.on("say", (f) => { this.agent.say = f.text || ""; });
    this.socket.on("result", (f) => { if (f.text) this.agent.say = f.text; });
    this.socket.start();
    import("./push.js").then((m) => m.syncPush((method, path, body) => this.api(method, path, body))).catch(() => {});
  }

  // Signed JSON call for modules that want parsed JSON back (push settings).
  async api(method, path, body) {
    const r = await C.signedFetch(this.identity, path, { method, body: body == null ? undefined : JSON.stringify(body) }, undefined, this.identity.origin || "");
    let j = {}; try { j = await r.json(); } catch { /* empty */ }
    return j;
  }

  // Frames go to the built-in screens (chat, approvals, talk, screen view) the way tests/phone/e2e/system.js does.
  routeFrame(type, f) {
    const L = this.libs;
    if (L.chat) L.chat.onFrame(f); else if (this._early.length < 500) this._early.push(f);
    if (APV_FRAMES.has(type)) L.apv?.handle(f);
    if (type.startsWith("audio_")) L.ptt?.handleFrame(f);
    if (type.startsWith("screen_")) L.sv?.handle(f);
  }

  ensureApprovals() {
    if (this.libs.apv || !globalThis.NimbusApprovals) return;
    const host = document.getElementById("apv-host");
    this.libs.apv = globalThis.NimbusApprovals.create({
      root: host,
      send: (f) => !!this.socket?.send(f.t, f),
      sign: ({ id, ok }) => C.signConfirm(this.identity, id, ok),
      onChange: (st) => this.setBadge("home", st && st.count ? st.count : 0),
    });
  }

  onAgentState(f) {
    const prev = this.agent.state;
    const next = f.state || f.phase || "idle";
    if ((next === "thinking" || next === "acting") && (prev === "idle" || prev === "done" || prev === "error")) { this.agent.steps = []; this.agent.say = ""; }
    this.agent.state = next;
    clearTimeout(this._doneTimer);
    if (next === "done") this._doneTimer = setTimeout(() => { this.agent.state = "idle"; this.renderIsland(); }, 4000);
    if (next === "idle") this.agent.step = "";
    this.renderIsland();
  }

  onStep(f) {
    const steps = this.agent.steps;
    const i = steps.findIndex((s) => s.n === f.n);
    const s = { n: f.n, title: f.title || "", status: f.status || "running" };
    if (i >= 0) steps[i] = s; else steps.push(s);
    if (s.status === "running") this.agent.step = s.title;
    this.renderIsland();
  }

  // ------------------------------------------------------------ built-ins ---
  registerBuiltins() {
    this.registerSheet({ id: "connection", title: "This phone", mount: (el) => this.mountConnection(el) });
    const NP = globalThis.NimbusPhone;
    if (NP && NP.chat) this.registerTab({ id: "home", label: "Home", icon: "home", order: 0, ownHeader: true, fill: true, mount: (el) => this.mountChat(el) });
    else this.registerTab({ id: "home", label: "Home", icon: "home", order: 0, fallback: true, mount: (el) => this.mountFallbackHome(el) });
    if (globalThis.NimbusPTT) this.registerTab({ id: "talk", label: "Talk", icon: "mic", order: 10, mount: (el) => this.mountTalk(el) });
    if (globalThis.NimbusScreen) this.registerTab({ id: "screen", label: "Screen", icon: "monitor", order: 30, mount: (el) => this.mountScreen(el) });
    this.registerTab({ id: "more", label: "More", icon: "sliders", order: 90, mount: (el) => this.mountMore(el) });
  }

  mountChat(el) {
    const send = (f) => !!this.socket?.send(f.t, f);
    const chat = globalThis.NimbusPhone.chat.mount(el, { transport: { send, reconnect: () => this.socket?.nudge() } });
    this.libs.chat = chat;
    this.chat = chat;
    chat.onConnection(this.conn === "open" ? "open" : "connecting");
    for (const f of this._early.splice(0)) chat.onFrame(f);
    return { show: () => { if (this.router.current?.query?.focus) el.querySelector("textarea")?.focus(); } };
  }

  mountTalk(el) {
    const send = (f) => !!this.socket?.send(f.t, f);
    this.libs.ptt = globalThis.NimbusPTT.create({ root: el, send, onText: (text) => this.submit("task", { text, attachments: [], source: "phone" }) });
  }

  mountScreen(el) {
    const send = (f) => !!this.socket?.send(f.t, f);
    this.libs.sv = globalThis.NimbusScreen.create({ root: el, send });
    this.on("status", (st) => { if (st.state !== "open") this.libs.sv?.connectionLost?.(); });
  }

  mountMore(el) {
    const idn = this.identity;
    el.append(h("h2", { class: "title", text: "This phone" }));
    const card = h("div", { class: "stack" });
    el.append(card);
    this.mountConnection(card);
    const push = h("div", { class: "stack" });
    el.append(push);
    import("./push.js").then((m) => m.renderPushSettings(push, { api: (method, path, body) => this.api(method, path, body) })).catch(() => push.remove());
  }

  mountConnection(el) {
    const idn = this.identity;
    const row = (label, value) => h("div", { class: "row between" }, h("span", { class: "cap", text: label }), h("span", { class: "num", style: { fontSize: "14px" }, text: value }));
    const stateText = { open: "Connected", connecting: "Connecting…", authenticating: "Connecting…", offline: "PC not reachable", revoked: "Removed", unauthorized: "Not accepted", stopped: "Stopped" }[this.conn] || this.conn;
    const forget = h("div", { class: "row" });
    const askForget = () => forget.replaceChildren(
      h("span", { class: "cap grow", text: "Forget this phone? You will need to pair again. Also remove it in Settings on your PC." }),
      h("button", { class: "btn selected", onclick: () => forget.replaceChildren(forgetBtn) }, "Keep"),
      h("button", { class: "btn selected danger", onclick: () => this.forgetThisPhone() }, "Forget"));
    const forgetBtn = h("button", { class: "btn selected danger", onclick: askForget }, icon("trash"), "Forget this phone");
    forget.append(forgetBtn);
    const install = h("div", { class: "stack" });
    this.fillInstall(install);
    el.append(
      h("div", { class: "card plain stack" },
        row("Status", stateText),
        idn ? row("PC", new URL(idn.origin).host) : null,
        idn ? row("This phone", idn.name) : null,
        idn ? row("Phone key", C.displayFingerprint(idn.fingerprint)) : null,
        row("App version", VERSION)),
      h("div", { class: "row", style: { flexWrap: "wrap" } },
        h("button", { class: "btn selected", onclick: () => { this.socket?.nudge(); this.closeSheet("connection"); } }, icon("refresh"), "Reconnect now"), forget),
      install);
  }

  fillInstall(box) {
    const standalone = window.matchMedia?.("(display-mode: standalone)").matches || navigator.standalone;
    if (standalone) return;
    if (this.deferredInstall) {
      box.append(h("div", { class: "banner" }, h("span", { class: "grow", text: "Add Nimbus to your home screen." }),
        h("button", { class: "btn primary", onclick: async () => { this.deferredInstall.prompt(); await this.deferredInstall.userChoice; this.deferredInstall = null; box.replaceChildren(); } }, "Install")));
    } else if (/iPhone|iPad/.test(navigator.userAgent)) {
      box.append(h("div", { class: "banner" }, icon("share"), h("span", { class: "grow", text: "To install: tap Share, then Add to Home Screen. Notifications need the installed app." })));
    }
  }

  async forgetThisPhone() {
    this.socket?.stop();
    await C.clearIdentity();
    this.identity = null;
    this.socket = null;
    this.conn = "connecting";
    this.closeSheet();
    this.agent = { state: "idle", step: "", steps: [], say: "" };
    this.renderTabbar();
    this.renderIsland();
    this.router.go("pair", "", {}, { replace: true });
    this.toast("Forgotten on this phone");
  }

  // Minimal home used until the real Home module registers over it.
  mountFallbackHome(el) {
    const tray = h("div", { class: "card tray stack" });
    const list = h("div", { class: "stack" });
    const composer = h("textarea", { class: "input", rows: "1", placeholder: "Ask Nimbus anything…", "aria-label": "Ask Nimbus", enterkeyhint: "send" });
    const send = h("button", { class: "btn primary icon", "aria-label": "Send" }, icon("send"));
    const draw = () => {
      const a = this.agent;
      const busy = a.state === "thinking" || a.state === "acting";
      tray.replaceChildren(...[
        h("div", { class: "row" }, h("span", { class: "dot " + (a.state === "error" ? "bad" : busy ? "busy" : "ok") }),
          h("span", { style: { fontSize: "14px", fontWeight: "600" }, text: a.state === "error" ? "Something went wrong" : busy ? "In progress" : "Nimbus" })),
        ...a.steps.slice(-4).map((s) => h("div", { class: "row", style: { fontSize: "13px", color: s.status === "running" ? "var(--ink)" : "var(--dim)" } },
          h("span", { style: { width: "16px", textAlign: "center", color: s.status === "error" ? "var(--danger)" : s.status === "done" ? "var(--cyan)" : "var(--violet)" }, text: stepGlyph(s.status) }), h("span", { class: "ellipsis", text: s.title }))),
        a.say ? h("div", { style: { fontSize: "15px", lineHeight: "1.22", whiteSpace: "pre-wrap" }, text: a.say }) : null,
        !a.steps.length && !a.say ? h("div", { class: "cap", text: "Say or type what you want done on your PC." }) : null].filter(Boolean));
      send.replaceChildren(icon(busy ? "stop" : "send"));
      send.classList.toggle("danger", busy);
      send.setAttribute("aria-label", busy ? "Stop" : "Send");
    };
    const drawOutbox = (items = this.socket?.outboxList() || []) => {
      list.replaceChildren(...items.map((it) => h("div", { class: "tile row" },
        icon("hourglass", "s18"), h("div", { class: "grow" }, h("div", { class: "cap", text: it.status === "expired" ? "Not sent. The PC was away." : "Waiting for PC" }), h("div", { class: "ellipsis", text: it.payload.text || "" })),
        it.status === "expired" ? h("button", { class: "btn selected", onclick: () => this.socket.resend(it.id) }, "Resend") : null,
        h("button", { class: "btn icon", "aria-label": "Dismiss", onclick: () => this.socket.dismissOutbox(it.id) }, icon("close")))));
    };
    send.addEventListener("click", () => {
      const busy = this.agent.state === "thinking" || this.agent.state === "acting";
      if (busy) { this.send("cancel"); return; }
      const text = composer.value.trim();
      if (!text) return;
      this.submit("task", { text, attachments: [] });
      composer.value = ""; composer.style.height = "";
      drawOutbox();
    });
    composer.addEventListener("input", () => { composer.style.height = "auto"; composer.style.height = Math.min(composer.scrollHeight, 120) + "px"; });
    for (const ev of ["state", "step", "say", "result", "status"]) this.on(ev, draw);
    this.on("outbox", drawOutbox);
    draw();
    el.classList.add("fill");
    el.append(tray, list, h("div", { class: "row", style: { alignItems: "flex-end", marginTop: "auto" } }, h("div", { class: "grow" }, composer), send));
  }

  // -------------------------------------------------------------- pairing ---
  showPairing(route) {
    this.tabbar.hidden = true;
    for (const [, m] of this.mounted) m.el.hidden = true;
    if (!this.pairEl) { this.pairEl = h("section", { class: "pair", "aria-label": "Pair this phone" }); this.view.append(this.pairEl); }
    this.pairEl.hidden = false;
    this.pairView(route);
    this.islandHost.hidden = false;
    this.root.dataset.mode = "pair";
  }
  hidePairing() { if (this.pairEl) this.pairEl.hidden = true; delete this.root?.dataset.mode; }

  pairView(route) {
    const box = this.pairEl;
    const origin = location.origin;
    const q = route?.query || {};
    const fromHash = q.s ? C.parsePairLink(location.href, origin) : null;
    const hero = (title, text) => h("div", { class: "hero" }, h("div", { class: "orb", "data-state": "idle" }, h("div", { class: "face" }, icon("cloud"))), h("h2", { class: "title", style: { fontSize: "var(--fs-head)" }, text: title }), h("p", { text }));
    const err = (m) => h("div", { class: "card bad" }, h("div", { class: "heading" }, icon("warning"), "Could not pair"), h("div", { style: { marginTop: "8px" }, text: m }));
    const start = (link) => this.confirmPairView(link, hero);
    if (fromHash && fromHash.ok) { start(fromHash); return; }
    const linkInput = h("input", { class: "input", placeholder: "Paste the pairing link", "aria-label": "Pairing link", autocapitalize: "off", autocorrect: "off", spellcheck: "false", inputmode: "url" });
    const msg = h("div", { class: "stack" });
    if (q.revoked) msg.append(h("div", { class: "card warn" }, h("div", { class: "heading" }, icon("shield"), "Removed from your PC"), h("div", { style: { marginTop: "8px" }, text: "This phone was removed. Pair it again to keep using Nimbus." })));
    if (fromHash && !fromHash.ok) msg.append(err(fromHash.error));
    const usePasted = () => { const l = C.parsePairLink(linkInput.value, origin); if (!l.ok) { msg.replaceChildren(err(l.error)); return; } start(l); };
    const canScan = "BarcodeDetector" in globalThis && navigator.mediaDevices?.getUserMedia;
    const scanBox = h("div", { class: "stack" });
    const scanBtn = canScan ? h("button", { class: "btn primary block", onclick: () => this.scanQr(scanBox, (text) => { const l = C.parsePairLink(text, origin); if (!l.ok) { msg.replaceChildren(err(l.error)); return false; } start(l); return true; }) }, icon("qr"), "Scan QR code") : null;
    const install = h("div", { class: "stack" });
    this.fillInstall(install);
    box.replaceChildren(
      hero("Pair this phone", "It takes a minute. Nimbus asks you to approve on your PC."),
      msg,
      h("div", { class: "card plain stack" },
        h("ol", { class: "steps" },
          h("li", {}, h("span", { class: "n", text: "1" }), "On your PC, open Settings and tap Pair phone"),
          h("li", {}, h("span", { class: "n", text: "2" }), canScan ? "Scan the code here" : "Scan the code with your camera app"),
          h("li", {}, h("span", { class: "n", text: "3" }), "Approve this phone on your PC")),
        scanBtn, scanBox),
      h("div", { class: "card plain stack" }, h("div", { class: "cap", text: "Or paste the link" }), linkInput,
        h("button", { class: "btn selected block", onclick: usePasted }, icon("link"), "Use this link")),
      install);
  }

  confirmPairView(link, hero) {
    const box = this.pairEl;
    const name = h("input", { class: "input", value: deviceNameGuess(navigator.userAgent), maxlength: "40", "aria-label": "Phone name", autocomplete: "off" });
    const status = h("div", { class: "stack" });
    let ctl = null;
    const go = async () => {
      const nm = C.cleanDeviceName(name.value);
      ctl = new AbortController();
      status.replaceChildren(h("div", { class: "card plain row" }, h("div", { class: "dot busy" }), h("div", { text: "Contacting your PC…" })));
      const res = await C.pairDevice({
        base: link.origin, link, name: nm, signal: ctl.signal,
        onPending: ({ fingerprint }) => status.replaceChildren(
          h("div", { class: "card stack" },
            h("div", { class: "heading" }, icon("shield"), "Approve on your PC"),
            h("div", { class: "cap", text: "Check that your PC shows this fingerprint, then tap Approve there." }),
            h("div", { class: "tile fp", text: C.displayFingerprint(fingerprint) }),
            h("button", { class: "btn selected block", onclick: () => ctl.abort() }, "Cancel"))),
      });
      if (!res.ok) {
        status.replaceChildren(h("div", { class: "card bad stack" }, h("div", { class: "heading" }, icon("warning"), "Could not pair"), h("div", { text: res.error }),
          h("button", { class: "btn selected block", onclick: () => { history.replaceState(null, "", location.pathname + "#/pair"); this.pairView({ query: {} }); } }, "Back")));
        return;
      }
      this.identity = await C.saveIdentity({ ...res.identity });
      history.replaceState(null, "", location.pathname + "#/home");
      await this.startSession();
      this.toast("Paired with your PC");
      this.router.go(this.sortedTabs()[0]?.id || "home", "", {}, { replace: true });
      this.renderTabbar();
      this.renderIsland();
    };
    box.replaceChildren(
      hero("Pair with this PC?", link.fp ? "Make sure this fingerprint matches the one on your PC." : "You will approve this phone on your PC next."),
      h("div", { class: "card plain stack" }, h("div", { class: "cap", text: link.fp ? "PC certificate fingerprint" : "PC address" }),
        link.fp ? h("div", { class: "fp", text: link.fp.slice(0, 12).toUpperCase().match(/.{4}/g).join("-") }) : null, h("div", { class: link.fp ? "fine" : "fp", text: new URL(link.origin).host })),
      h("div", { class: "card plain stack" }, h("div", { class: "cap", text: "Name this phone" }), name,
        h("button", { class: "btn primary block", onclick: go }, "Pair this phone")),
      status);
  }

  async scanQr(box, onText) {
    let stream;
    try { stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" }, audio: false }); }
    catch { box.replaceChildren(h("div", { class: "cap", text: "Camera not allowed. Paste the link instead." })); return; }
    const video = h("video", { playsinline: "", muted: "", autoplay: "" });
    video.srcObject = stream;
    const stop = () => { stream.getTracks().forEach((t) => t.stop()); box.replaceChildren(); };
    box.replaceChildren(h("div", { class: "scanner" }, video), h("button", { class: "btn selected block", onclick: stop }, "Stop camera"));
    await video.play().catch(() => {});
    const det = new BarcodeDetector({ formats: ["qr_code"] });
    const tick = async () => {
      if (!stream.active) return;
      try {
        const codes = await det.detect(video);
        if (codes[0] && onText(codes[0].rawValue)) { stop(); return; }
      } catch {}
      setTimeout(tick, 250);
    };
    tick();
  }
}

export const app = new NimbusApp();
if (typeof document !== "undefined" && !globalThis.__NIMBUS_NO_BOOT) {
  app.boot().catch((e) => { console.error("nimbus boot", e); document.documentElement.dataset.ready = "error"; });
}
