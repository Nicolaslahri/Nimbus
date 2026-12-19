// Fake chrome.* API and fake WebSocket for Nimbus Hands extension tests.
//
//   import { createChrome, installChrome, FakeWebSocket, FakeDaemon } from "../mocks/chrome.js";
//   const chrome = createChrome();            // fresh, isolated instance
//   installChrome(chrome);                    // also sets globalThis.chrome and globalThis.WebSocket
//
// Covered: runtime, storage (local/sync/session + onChanged), alarms, tabs, windows, scripting, action,
// downloads, webNavigation, permissions, commands, notifications (minimal).
// Everything is synchronous-state + promise-returning, like MV3. Time is real unless the test installs fake
// timers; alarms fire only through chrome.alarms.__fire(name) so tests stay deterministic.

// ---------------------------------------------------------------- helpers
function clone(v) { return v === undefined ? undefined : JSON.parse(JSON.stringify(v)); }
function defined(o) { return Object.fromEntries(Object.entries(o || {}).filter(([, v]) => v !== undefined)); }

export class Event {
  constructor() { this.listeners = []; }
  addListener(fn) { if (!this.listeners.includes(fn)) this.listeners.push(fn); }
  removeListener(fn) { this.listeners = this.listeners.filter((f) => f !== fn); }
  hasListener(fn) { return this.listeners.includes(fn); }
  hasListeners() { return this.listeners.length > 0; }
  // test helper: call every listener, collect results (sync listeners; returns array of return values)
  dispatch(...args) { return this.listeners.slice().map((fn) => fn(...args)); }
}

function matchUrl(pattern, url) {
  if (!pattern || pattern === "<all_urls>") return true;
  const re = new RegExp("^" + String(pattern).replace(/[.+?^${}()|[\]\\]/g, "\\$&").replace(/\*/g, ".*") + "$");
  return re.test(url || "");
}

const RESTRICTED = /^(chrome|chrome-extension|edge|brave|about|devtools|view-source|chrome-search|chrome-untrusted):/i;
const RESTRICTED_HOSTS = /^https?:\/\/(chrome\.google\.com\/webstore|chromewebstore\.google\.com|microsoftedge\.microsoft\.com\/addons)/i;
export function isRestrictedUrl(url) { return !url || RESTRICTED.test(url) || RESTRICTED_HOSTS.test(url); }

// ---------------------------------------------------------------- fake WebSocket
// Instances register themselves in FakeWebSocket.instances. The "daemon side" is driven from tests with
// ws.__open(), ws.__receive(obj), ws.__close(code), and ws.sent (array of parsed JSON frames sent by the extension).
export class FakeWebSocket {
  static CONNECTING = 0; static OPEN = 1; static CLOSING = 2; static CLOSED = 3;
  static instances = [];
  static autoOpen = true;      // open on next microtask after construction
  static refuse = false;       // when true, connections fail (onerror then onclose 1006)
  static reset() { FakeWebSocket.instances = []; FakeWebSocket.autoOpen = true; FakeWebSocket.refuse = false; }
  static get last() { return FakeWebSocket.instances[FakeWebSocket.instances.length - 1]; }

  constructor(url, protocols) {
    this.url = String(url);
    this.protocols = protocols;
    this.readyState = FakeWebSocket.CONNECTING;
    this.sent = [];          // parsed JSON (or raw string if not JSON)
    this.rawSent = [];
    this.onopen = this.onmessage = this.onclose = this.onerror = null;
    this._listeners = { open: [], message: [], close: [], error: [] };
    this.bufferedAmount = 0;
    this.binaryType = "blob";
    FakeWebSocket.instances.push(this);
    queueMicrotask(() => {
      if (this.readyState !== FakeWebSocket.CONNECTING) return;
      if (FakeWebSocket.refuse) return this.__fail();
      if (FakeWebSocket.autoOpen) this.__open();
    });
  }
  get OPEN() { return 1; } get CLOSED() { return 3; } get CONNECTING() { return 0; } get CLOSING() { return 2; }
  addEventListener(type, fn) { (this._listeners[type] ||= []).push(fn); }
  removeEventListener(type, fn) { this._listeners[type] = (this._listeners[type] || []).filter((f) => f !== fn); }
  _emit(type, ev) {
    const h = this["on" + type]; if (typeof h === "function") h.call(this, ev);
    for (const fn of (this._listeners[type] || []).slice()) fn.call(this, ev);
  }
  send(data) {
    if (this.readyState !== FakeWebSocket.OPEN) throw new Error("FakeWebSocket: send while not OPEN (state " + this.readyState + ")");
    this.rawSent.push(data);
    let v = data; try { v = JSON.parse(data); } catch {}
    this.sent.push(v);
    this._onSend?.(v, data);
  }
  close(code = 1000, reason = "") {
    if (this.readyState === FakeWebSocket.CLOSED) return;
    this.readyState = FakeWebSocket.CLOSING;
    queueMicrotask(() => this.__close(code, reason, true));
  }
  // ---- daemon-side controls (tests only)
  __open() {
    if (this.readyState !== FakeWebSocket.CONNECTING) return;
    this.readyState = FakeWebSocket.OPEN; this._emit("open", { type: "open" });
  }
  __fail() {
    this._emit("error", { type: "error" });
    this.__close(1006, "", false);
  }
  __receive(obj) {
    if (this.readyState !== FakeWebSocket.OPEN) return;
    this._emit("message", { type: "message", data: typeof obj === "string" ? obj : JSON.stringify(obj) });
  }
  __close(code = 1006, reason = "", wasClean = code === 1000) {
    if (this.readyState === FakeWebSocket.CLOSED) return;
    this.readyState = FakeWebSocket.CLOSED;
    this._emit("close", { type: "close", code, reason, wasClean });
  }
  // sent frames filtered by predicate / by field
  framesWhere(pred) { return this.sent.filter((f) => f && typeof f === "object" && pred(f)); }
}

// Scriptable daemon for protocol-level tests: attach to every FakeWebSocket created.
// d = new FakeDaemon({ token: "abc", v: 2 }); d.attach(); ... ; d.request("state", {}) -> Promise<reply>
export class FakeDaemon {
  constructor({ token = "test-token", v = 2, answerHello = true, version = "test" } = {}) {
    Object.assign(this, { token, v, answerHello, version });
    this.nextId = 1; this.pending = new Map(); this.sockets = []; this.hellos = []; this.events = [];
    this._origCtor = null;
  }
  attach() {
    const self = this;
    const prev = Object.getOwnPropertyDescriptor(FakeWebSocket.prototype, "_onSend");
    FakeWebSocket.prototype._onSend = function (frame) { self._onFrame(this, frame); };
    this._restore = () => { if (prev) Object.defineProperty(FakeWebSocket.prototype, "_onSend", prev); else delete FakeWebSocket.prototype._onSend; };
    return this;
  }
  detach() { this._restore?.(); }
  _onFrame(ws, f) {
    if (!this.sockets.includes(ws)) this.sockets.push(ws);
    if (f && f.type === "hello") {
      this.hellos.push(f);
      if (!this.answerHello) return;
      if (f.token !== this.token) { ws.__receive({ type: "reject", code: "auth" }); ws.__close(1008, "auth", true); return; }
      const dup = this.sockets.find((s) => s !== ws && s.readyState === 1 && s.installId === f.id);
      if (dup) { dup.__receive({ type: "replaced" }); dup.__close(1000, "replaced", true); }
      ws.installId = f.id;
      ws.__receive({ type: "welcome", v: this.v, daemon: this.version, server_nonce: "nonce-" + this.hellos.length, replaced: !!dup });
      return;
    }
    if (f && f.type === "event") { this.events.push(f); return; }
    if (f && f.pong) return;
    if (f && f.id != null && this.pending.has(f.id)) { this.pending.get(f.id)(f); this.pending.delete(f.id); }
  }
  // send a request to the newest open socket and resolve with the extension's reply
  request(op, args = {}, extra = {}) {
    const ws = [...this.sockets].reverse().find((s) => s.readyState === 1) || FakeWebSocket.last;
    const id = this.nextId++;
    const msg = this.v >= 2 ? { id, v: 2, op, args, ...extra } : { id, op, ...args, ...extra };
    return new Promise((resolve, reject) => {
      const t = setTimeout(() => reject(new Error("FakeDaemon: no reply to " + op)), extra.__timeout || 2000);
      this.pending.set(id, (r) => { clearTimeout(t); resolve(r); });
      ws.__receive(msg);
    });
  }
}

// ---------------------------------------------------------------- chrome.*
export function createChrome(opts = {}) {
  const manifest = Object.assign({ manifest_version: 3, name: "Nimbus Hands", version: "0.0.0-test", permissions: [], host_permissions: [] }, opts.manifest);
  const id = opts.extensionId || "nimbusfakeextensionidabcdefghijklmn";
  const chrome = { __log: [] };
  const log = (name, ...a) => chrome.__log.push([name, ...a]);

  // ---- runtime
  const runtime = {
    id, lastError: undefined,
    getManifest: () => clone(manifest),
    getURL: (p = "") => `chrome-extension://${id}/${String(p).replace(/^\//, "")}`,
    onMessage: new Event(), onConnect: new Event(), onInstalled: new Event(), onStartup: new Event(),
    onSuspend: new Event(), onSuspendCanceled: new Event(), onUpdateAvailable: new Event(),
    sendMessage(...args) {
      // (message) | (extId, message) | optional callback ignored; dispatch to listeners, first sendResponse wins
      const message = args.length > 1 && typeof args[0] === "string" ? args[1] : args[0];
      log("runtime.sendMessage", message);
      return new Promise((resolve) => {
        let answered = false;
        const sendResponse = (r) => { if (!answered) { answered = true; resolve(r); } };
        let async_ = false;
        for (const fn of runtime.onMessage.listeners.slice()) {
          const r = fn(clone(message), { id, url: runtime.getURL("background.js") }, sendResponse);
          if (r === true) async_ = true;
          else if (r && typeof r.then === "function") { async_ = true; r.then(sendResponse); }
        }
        if (!async_ && !answered) resolve(undefined);
      });
    },
    connect() { return makePort(); },
    reload() { log("runtime.reload"); },
    getPlatformInfo: async () => ({ os: "linux", arch: "x86-64" }),
    openOptionsPage: async () => { log("runtime.openOptionsPage"); },
    setUninstallURL: async () => {},
  };
  function makePort() {
    const p = { onMessage: new Event(), onDisconnect: new Event(), posted: [], postMessage(m) { p.posted.push(m); }, disconnect() { p.onDisconnect.dispatch(p); } };
    return p;
  }
  chrome.runtime = runtime;

  // ---- storage
  function makeArea(areaName, quota) {
    const data = new Map();
    const area = {
      async get(keys) {
        if (keys == null) return Object.fromEntries([...data].map(([k, v]) => [k, clone(v)]));
        if (typeof keys === "string") keys = [keys];
        const out = {};
        if (Array.isArray(keys)) { for (const k of keys) if (data.has(k)) out[k] = clone(data.get(k)); }
        else for (const [k, def] of Object.entries(keys)) out[k] = data.has(k) ? clone(data.get(k)) : clone(def);
        return out;
      },
      async set(items) {
        const changes = {};
        for (const [k, v] of Object.entries(items)) {
          changes[k] = { newValue: clone(v) }; if (data.has(k)) changes[k].oldValue = clone(data.get(k));
          data.set(k, clone(v));
        }
        if (quota && JSON.stringify([...data]).length > quota) { for (const k of Object.keys(items)) data.delete(k); throw new Error("QUOTA_BYTES quota exceeded"); }
        storage.onChanged.dispatch(changes, areaName); area.onChanged.dispatch(changes);
      },
      async remove(keys) {
        const changes = {};
        for (const k of [].concat(keys)) if (data.has(k)) { changes[k] = { oldValue: clone(data.get(k)) }; data.delete(k); }
        if (Object.keys(changes).length) { storage.onChanged.dispatch(changes, areaName); area.onChanged.dispatch(changes); }
      },
      async clear() { await area.remove([...data.keys()]); },
      async getBytesInUse() { return JSON.stringify([...data]).length; },
      onChanged: new Event(),
      setAccessLevel: async () => {},
      __data: data,
    };
    return area;
  }
  const storage = { local: makeArea("local", 10 * 1024 * 1024), sync: makeArea("sync", 100 * 1024), session: makeArea("session", 10 * 1024 * 1024), onChanged: new Event() };
  chrome.storage = storage;

  // ---- alarms
  const alarms = new Map();
  chrome.alarms = {
    onAlarm: new Event(),
    async create(name, info) {
      if (typeof name === "object") { info = name; name = ""; }
      if (info.periodInMinutes != null && info.periodInMinutes < 0.5) throw new Error("periodInMinutes below the 30 s Chrome minimum");
      alarms.set(name, { name, scheduledTime: Date.now() + ((info.delayInMinutes ?? info.periodInMinutes ?? 0) * 60000), periodInMinutes: info.periodInMinutes });
    },
    async get(name = "") { return clone(alarms.get(name)); },
    async getAll() { return [...alarms.values()].map(clone); },
    async clear(name = "") { return alarms.delete(name); },
    async clearAll() { alarms.clear(); return true; },
    // test: fire an alarm by name (removes it unless periodic)
    __fire(name) { const a = alarms.get(name); if (!a) throw new Error("no alarm " + name); if (!a.periodInMinutes) alarms.delete(name); return chrome.alarms.onAlarm.dispatch(clone(a)); },
    __alarms: alarms,
  };

  // ---- windows
  const windowsState = { nextId: 1, list: new Map() };
  function addWindow(props = {}) {
    props = defined(props);
    const w = Object.assign({ id: windowsState.nextId++, focused: false, type: "normal", state: "normal", incognito: false, left: 0, top: 0, width: 1280, height: 800 }, props);
    windowsState.list.set(w.id, w); return w;
  }
  chrome.windows = {
    WINDOW_ID_NONE: -1, WINDOW_ID_CURRENT: -2,
    onCreated: new Event(), onRemoved: new Event(), onFocusChanged: new Event(),
    async getAll(info = {}) {
      let out = [...windowsState.list.values()];
      if (info.windowTypes) out = out.filter((w) => info.windowTypes.includes(w.type));
      return out.map((w) => Object.assign(clone(w), info.populate ? { tabs: tabsOfWindow(w.id).map(clone) } : {}));
    },
    async get(id) { const w = windowsState.list.get(id === -2 ? currentWindowId() : id); if (!w) throw new Error("No window with id: " + id); return clone(w); },
    async getCurrent() { return clone(windowsState.list.get(currentWindowId())); },
    async getLastFocused() { return clone([...windowsState.list.values()].find((w) => w.focused) || [...windowsState.list.values()][0]); },
    async create(props = {}) {
      const w = addWindow({ focused: props.focused !== false, type: props.type || "normal", incognito: !!props.incognito });
      for (const x of windowsState.list.values()) if (x !== w && w.focused) x.focused = false;
      const urls = props.url ? [].concat(props.url) : ["chrome://newtab/"];
      for (const u of urls) addTab({ windowId: w.id, url: u, active: u === urls[0] });
      chrome.windows.onCreated.dispatch(clone(w));
      return clone(w);
    },
    async update(id, info = {}) {
      const w = windowsState.list.get(id); if (!w) throw new Error("No window with id: " + id);
      if (info.focused) { for (const x of windowsState.list.values()) x.focused = false; w.focused = true; chrome.windows.onFocusChanged.dispatch(id); }
      for (const k of ["state", "left", "top", "width", "height"]) if (info[k] !== undefined) w[k] = info[k];
      return clone(w);
    },
    async remove(id) {
      for (const t of tabsOfWindow(id)) await chrome.tabs.remove(t.id);
      windowsState.list.delete(id); chrome.windows.onRemoved.dispatch(id);
    },
  };
  const currentWindowId = () => ([...windowsState.list.values()].find((w) => w.focused) || [...windowsState.list.values()][0] || {}).id;

  // ---- tabs
  const tabsState = { nextId: 100, list: new Map(), history: new Map() };
  const tabsOfWindow = (wid) => [...tabsState.list.values()].filter((t) => t.windowId === wid);
  function addTab(props = {}) {
    let windowId = props.windowId;
    if (windowId == null) windowId = currentWindowId() ?? addWindow({ focused: true }).id;
    const idx = tabsOfWindow(windowId).length;
    props = defined(props);
    const t = Object.assign({ id: tabsState.nextId++, windowId, index: idx, active: false, url: "about:blank", pendingUrl: undefined, title: "", status: "complete", audible: false, discarded: false, pinned: false, incognito: false, favIconUrl: "" }, props);
    if (t.active) for (const o of tabsOfWindow(windowId)) o.active = false;
    tabsState.list.set(t.id, t); tabsState.history.set(t.id, { stack: [t.url], pos: 0 });
    return t;
  }
  chrome.tabs = {
    TAB_ID_NONE: -1,
    onCreated: new Event(), onUpdated: new Event(), onRemoved: new Event(), onActivated: new Event(), onReplaced: new Event(),
    async query(q = {}) {
      let out = [...tabsState.list.values()];
      if (q.active != null) out = out.filter((t) => t.active === q.active);
      if (q.currentWindow || q.lastFocusedWindow) { const wid = currentWindowId(); out = out.filter((t) => t.windowId === wid); }
      if (q.windowId != null) out = out.filter((t) => t.windowId === q.windowId);
      if (q.url) { const ps = [].concat(q.url); out = out.filter((t) => ps.some((p) => matchUrl(p, t.url))); }
      if (q.title) out = out.filter((t) => matchUrl(q.title, t.title));
      if (q.status) out = out.filter((t) => t.status === q.status);
      if (q.audible != null) out = out.filter((t) => t.audible === q.audible);
      if (q.pinned != null) out = out.filter((t) => t.pinned === q.pinned);
      return out.map(clone);
    },
    async get(id) { const t = tabsState.list.get(id); if (!t) throw new Error("No tab with id: " + id); return clone(t); },
    async getCurrent() { return undefined; },
    async create(props = {}) {
      const t = addTab({ url: props.url || "chrome://newtab/", windowId: props.windowId, active: props.active !== false, pinned: !!props.pinned, status: props.url && !isRestrictedUrl(props.url) ? "loading" : "complete" });
      chrome.tabs.onCreated.dispatch(clone(t));
      if (props.active !== false) chrome.tabs.onActivated.dispatch({ tabId: t.id, windowId: t.windowId });
      if (t.status === "loading") queueMicrotask(() => chrome.tabs.__finishLoad(t.id));
      return clone(t);
    },
    async update(id, props = {}) {
      if (typeof id === "object") { props = id; id = (await chrome.tabs.query({ active: true, lastFocusedWindow: true }))[0]?.id; }
      const t = tabsState.list.get(id); if (!t) throw new Error("No tab with id: " + id);
      if (props.url) chrome.tabs.__navigate(id, props.url);
      if (props.active) { for (const o of tabsOfWindow(t.windowId)) o.active = false; t.active = true; chrome.tabs.onActivated.dispatch({ tabId: id, windowId: t.windowId }); }
      if (props.pinned != null) t.pinned = props.pinned;
      return clone(t);
    },
    async remove(ids) {
      for (const id of [].concat(ids)) {
        const t = tabsState.list.get(id); if (!t) throw new Error("No tab with id: " + id);
        tabsState.list.delete(id); tabsState.history.delete(id);
        chrome.tabs.onRemoved.dispatch(id, { windowId: t.windowId, isWindowClosing: false });
        if (t.active) { const rest = tabsOfWindow(t.windowId); if (rest.length) { rest[rest.length - 1].active = true; chrome.tabs.onActivated.dispatch({ tabId: rest[rest.length - 1].id, windowId: t.windowId }); } }
      }
    },
    async reload(id) { const t = tabsState.list.get(id); if (!t) throw new Error("No tab with id: " + id); chrome.tabs.__navigate(id, t.url, { push: false }); },
    async goBack(id) { return step(id, -1); },
    async goForward(id) { return step(id, +1); },
    async captureVisibleTab(windowId, opts = {}) { log("tabs.captureVisibleTab", windowId, opts); return "data:image/png;base64,iVBORw0KGgo="; },
    async sendMessage(tabId, message, opts = {}) {
      log("tabs.sendMessage", tabId, message);
      const h = chrome.tabs.__messageHandlers.get(tabId);
      if (!h) throw new Error("Could not establish connection. Receiving end does not exist.");
      return h(clone(message), opts);
    },
    async group() { return 1; }, async ungroup() {},
    async move(id, p) { const t = tabsState.list.get(id); if (p.windowId != null) t.windowId = p.windowId; if (p.index != null) t.index = p.index; return clone(t); },
    async duplicate(id) { const t = tabsState.list.get(id); return chrome.tabs.create({ url: t.url, windowId: t.windowId }); },
    async discard(id) { const t = tabsState.list.get(id); if (t) t.discarded = true; return clone(t); },
    // ---- test helpers
    __messageHandlers: new Map(),   // tabId -> (msg, opts) => reply; simulates a content-script listener
    __addTab: (p) => clone(addTab(p)),
    __raw: (id) => tabsState.list.get(id),
    __navigate(id, url, { push = true } = {}) {
      const t = tabsState.list.get(id); if (!t) throw new Error("No tab with id: " + id);
      const h = tabsState.history.get(id);
      if (push) { h.stack.splice(h.pos + 1); h.stack.push(url); h.pos = h.stack.length - 1; }
      t.url = url; t.title = ""; t.status = isRestrictedUrl(url) ? "complete" : "loading";
      chrome.tabs.onUpdated.dispatch(id, { status: t.status, url }, clone(t));
      if (t.status === "loading") queueMicrotask(() => chrome.tabs.__finishLoad(id));
    },
    __finishLoad(id, title) {
      const t = tabsState.list.get(id); if (!t || t.status === "complete") return;
      t.status = "complete"; if (title != null) t.title = title;
      chrome.tabs.onUpdated.dispatch(id, { status: "complete", title: t.title }, clone(t));
    },
    __setLoading(id) { const t = tabsState.list.get(id); t.status = "loading"; chrome.tabs.onUpdated.dispatch(id, { status: "loading" }, clone(t)); },
    __activate(id) { const t = tabsState.list.get(id); for (const o of tabsOfWindow(t.windowId)) o.active = false; t.active = true; chrome.tabs.onActivated.dispatch({ tabId: id, windowId: t.windowId }); },
  };
  async function step(id, d) {
    const h = tabsState.history.get(id); if (!h) throw new Error("No tab with id: " + id);
    const np = h.pos + d; if (np < 0 || np >= h.stack.length) throw new Error("Cannot find a next page in history.");
    h.pos = np; chrome.tabs.__navigate(id, h.stack[np], { push: false });
  }

  // ---- scripting
  // Tests register what a page "returns" via chrome.scripting.__handler = async ({tabId, frameIds, allFrames, func, args, files, world}) => result(s)
  // Default: restricted URLs reject like Chrome; otherwise run `func` in this process (node) so pure helpers work,
  // and treat `files` as no-ops returning [{result: null}].
  chrome.scripting = {
    __handler: null,
    __injections: [],
    __css: [],
    async executeScript(inj) {
      const tabId = inj.target && inj.target.tabId;
      const t = tabsState.list.get(tabId);
      if (!t) throw new Error("No tab with id: " + tabId);
      if (isRestrictedUrl(t.url)) throw new Error(`Cannot access a chrome:// URL`.replace("chrome://", t.url.split(":")[0] + "://"));
      if (t.discarded) throw new Error("The tab was closed.");
      chrome.scripting.__injections.push(clone({ target: inj.target, files: inj.files, world: inj.world, args: inj.args, hasFunc: !!inj.func }));
      const frames = inj.target.allFrames ? [{ frameId: 0, documentId: "doc-" + tabId + "-0" }] : (inj.target.frameIds || [0]).map((f) => ({ frameId: f, documentId: "doc-" + tabId + "-" + f }));
      if (chrome.scripting.__handler) {
        const r = await chrome.scripting.__handler({ tabId, tab: clone(t), frames, ...inj });
        return Array.isArray(r) ? r : frames.map((f) => ({ ...f, result: r }));
      }
      const run = inj.func ? await inj.func(...(inj.args || [])) : null;
      return frames.map((f) => ({ ...f, result: clone(run) }));
    },
    async insertCSS(inj) { chrome.scripting.__css.push(clone({ target: inj.target, files: inj.files, css: inj.css })); },
    async removeCSS() {},
    async registerContentScripts(list) { (chrome.scripting.__registered ||= []).push(...clone(list)); },
    async unregisterContentScripts() { chrome.scripting.__registered = []; },
    async getRegisteredContentScripts() { return clone(chrome.scripting.__registered || []); },
  };

  // ---- action
  const actionState = { badgeText: "", badgeColor: null, title: "", icon: null, popup: "", enabled: true, perTab: new Map() };
  chrome.action = {
    onClicked: new Event(),
    async setBadgeText({ text, tabId }) { if (tabId != null) actionState.perTab.set(tabId, { ...(actionState.perTab.get(tabId) || {}), badgeText: text }); else actionState.badgeText = text; },
    async getBadgeText({ tabId } = {}) { return (tabId != null && actionState.perTab.get(tabId)?.badgeText) ?? actionState.badgeText; },
    async setBadgeBackgroundColor({ color }) { actionState.badgeColor = color; },
    async setBadgeTextColor() {},
    async setTitle({ title }) { actionState.title = title; },
    async getTitle() { return actionState.title; },
    async setIcon(d) { actionState.icon = clone(d); },
    async setPopup({ popup }) { actionState.popup = popup; },
    async enable() { actionState.enabled = true; }, async disable() { actionState.enabled = false; },
    __state: actionState,
  };
  chrome.browserAction = undefined;

  // ---- downloads
  const dl = { nextId: 1, items: new Map() };
  chrome.downloads = {
    onCreated: new Event(), onChanged: new Event(), onDeterminingFilename: new Event(),
    async download(opts) {
      const item = { id: dl.nextId++, url: opts.url, filename: opts.filename || (opts.url.split("/").pop() || "download"), state: "in_progress", bytesReceived: 0, totalBytes: opts.__size ?? 1024, exists: true, startTime: new Date().toISOString(), mime: "application/octet-stream" };
      dl.items.set(item.id, item); chrome.downloads.onCreated.dispatch(clone(item));
      return item.id;
    },
    async search(q = {}) {
      let out = [...dl.items.values()];
      if (q.id != null) out = out.filter((i) => i.id === q.id);
      if (q.state) out = out.filter((i) => i.state === q.state);
      if (q.urlRegex) out = out.filter((i) => new RegExp(q.urlRegex).test(i.url));
      if (q.limit) out = out.slice(0, q.limit);
      return out.map(clone);
    },
    async pause() {}, async resume() {}, async cancel(id) { chrome.downloads.__setState(id, "interrupted", "USER_CANCELED"); },
    async show() {}, async open() {}, async erase(q) { for (const i of await chrome.downloads.search(q)) dl.items.delete(i.id); },
    __complete(id) { const i = dl.items.get(id); i.bytesReceived = i.totalBytes; chrome.downloads.__setState(id, "complete"); },
    __setState(id, state, error) {
      const i = dl.items.get(id); const prev = i.state; i.state = state; if (error) i.error = error;
      const delta = { id, state: { previous: prev, current: state } }; if (error) delta.error = { current: error };
      chrome.downloads.onChanged.dispatch(delta);
    },
  };

  // ---- webNavigation (events only; tests dispatch them)
  chrome.webNavigation = {
    onCommitted: new Event(), onCompleted: new Event(), onBeforeNavigate: new Event(), onHistoryStateUpdated: new Event(),
    onReferenceFragmentUpdated: new Event(), onDOMContentLoaded: new Event(), onErrorOccurred: new Event(),
    async getAllFrames({ tabId }) { return [{ frameId: 0, parentFrameId: -1, url: tabsState.list.get(tabId)?.url || "", documentId: "doc-" + tabId + "-0" }]; },
    async getFrame() { return null; },
  };

  // ---- permissions (optional permissions flow)
  const granted = new Set(opts.granted || []);
  chrome.permissions = {
    onAdded: new Event(), onRemoved: new Event(),
    __deny: new Set(), __requests: [],
    async contains({ permissions = [], origins = [] }) { return [...permissions, ...origins].every((p) => granted.has(p) || manifest.permissions.includes(p) || manifest.host_permissions.includes(p)); },
    async request(req) { chrome.permissions.__requests.push(clone(req)); const all = [...(req.permissions || []), ...(req.origins || [])]; if (all.some((p) => chrome.permissions.__deny.has(p))) return false; all.forEach((p) => granted.add(p)); return true; },
    async remove(req) { [...(req.permissions || []), ...(req.origins || [])].forEach((p) => granted.delete(p)); return true; },
    async getAll() { return { permissions: [...manifest.permissions, ...granted], origins: [...manifest.host_permissions] }; },
  };

  chrome.commands = { onCommand: new Event(), getAll: async () => [] };
  chrome.notifications = { onClicked: new Event(), onButtonClicked: new Event(), onClosed: new Event(), async create(id, o) { log("notifications.create", id, o); return id || "n1"; }, async clear() { return true; } };
  chrome.idle = { onStateChanged: new Event(), queryState: async () => "active", setDetectionInterval() {} };
  chrome.sidePanel = { open: async () => {}, setOptions: async () => {}, setPanelBehavior: async () => {} };
  chrome.declarativeNetRequest = { updateDynamicRules: async () => {}, getDynamicRules: async () => [] };

  // ---- convenience for tests
  chrome.__fake = {
    addWindow: (p) => clone(addWindow(p)),
    // one window, one active normal tab at `url`; returns the tab
    seed({ url = "https://example.test/", title = "Example", extra = [] } = {}) {
      const w = addWindow({ focused: true });
      const t = addTab({ windowId: w.id, url, title, active: true });
      for (const e of extra) addTab({ windowId: w.id, ...(typeof e === "string" ? { url: e } : e) });
      return clone(t);
    },
    reset() { tabsState.list.clear(); tabsState.history.clear(); windowsState.list.clear(); alarms.clear(); },
    // simulate the MV3 service worker being killed: drop in-memory state, keep storage + alarms (as Chrome does)
    killServiceWorker() { for (const ev of [runtime.onMessage, chrome.tabs.onUpdated, chrome.tabs.onRemoved, chrome.tabs.onActivated, chrome.alarms.onAlarm, chrome.windows.onFocusChanged, chrome.windows.onCreated, chrome.windows.onRemoved, runtime.onStartup, runtime.onInstalled]) ev.listeners = []; for (const w of FakeWebSocket.instances) w.__close(1001, "going away", true); },
    isRestricted: isRestrictedUrl,
  };
  return chrome;
}

// Install on globalThis (and WebSocket). Returns an uninstall function.
export function installChrome(chrome = createChrome(), { websocket = true } = {}) {
  const prev = { chrome: globalThis.chrome, WebSocket: globalThis.WebSocket };
  globalThis.chrome = chrome;
  if (websocket) { FakeWebSocket.reset(); globalThis.WebSocket = FakeWebSocket; }
  return () => { globalThis.chrome = prev.chrome; if (websocket) globalThis.WebSocket = prev.WebSocket; };
}
