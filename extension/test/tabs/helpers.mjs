// Minimal fakes for the tabs-downloads-forms tests: a registry api and a chrome.* stand-in with just enough
// behaviour (tabs, windows, scripting, storage, downloads, permissions) to drive the ops.
import { JSDOM } from "jsdom";

export function makeApi() {
  const ops = {}, hooks = {}, events = [];
  return {
    ops, hooks, events,
    registerOp(name, fn, meta) { ops[name] = { fn, meta }; },
    registerHook(kind, fn) { (hooks[kind] = hooks[kind] || []).push(fn); },
    emit(name, data) { events.push({ name, data }); },
    errors: {},
    call(name, args = {}, ctx = {}) { return ops[name].fn(args, ctx); },
  };
}

function listeners() {
  const set = new Set();
  return { addListener: (f) => set.add(f), removeListener: (f) => set.delete(f), fire: (...a) => { for (const f of [...set]) f(...a); }, size: () => set.size };
}

export function makeChrome({ html = "<!doctype html><body></body>", url = "https://example.com/" } = {}) {
  let nextId = 100;
  const calls = [];
  const state = {
    tabs: [{ id: 1, windowId: 1, index: 0, active: true, status: "complete", url, title: "Example" }],
    wins: [{ id: 1, focused: true, state: "normal", incognito: false }],
    storageLocal: {}, storageSession: {}, perms: new Set(), downloads: [], loadDelay: 20,
  };
  const dom = new JSDOM(html, { url, runScripts: "outside-only" });
  const tabEvents = listeners();
  const find = (id) => state.tabs.find((t) => t.id === id);
  const loadTab = (t, newUrl) => {
    t.url = newUrl; t.status = "loading"; tabEvents.fire(t.id, { status: "loading" }, t);
    setTimeout(() => { t.status = "complete"; tabEvents.fire(t.id, { status: "complete" }, t); }, state.loadDelay);
  };
  const chrome = {
    runtime: { reload() { calls.push("runtime.reload"); }, id: "test" },
    tabs: {
      onUpdated: tabEvents, onRemoved: listeners(),
      async get(id) { const t = find(id); if (!t) throw new Error("No tab with id: " + id); return { ...t }; },
      async query(q) {
        return state.tabs.filter((t) => (q.active === undefined || t.active === q.active) && (q.windowId === undefined || t.windowId === q.windowId)).map((t) => ({ ...t }));
      },
      async update(id, props) {
        const t = find(id); if (!t) throw new Error("No tab with id: " + id);
        calls.push(["tabs.update", id, props]);
        if (props.url) loadTab(t, props.url);
        if (props.active) { state.tabs.filter((x) => x.windowId === t.windowId).forEach((x) => { x.active = x === t; }); }
        return { ...t };
      },
      async create(props) {
        const t = { id: nextId++, windowId: props.windowId || 1, index: state.tabs.length, active: !!props.active, status: "complete", url: "", title: "" };
        state.tabs.push(t); calls.push(["tabs.create", props]); loadTab(t, props.url); return { ...t };
      },
      async remove(id) { const i = state.tabs.findIndex((t) => t.id === id); if (i < 0) throw new Error("No tab"); state.tabs.splice(i, 1); chrome.tabs.onRemoved.fire(id); },
      async goBack(id) { if (!state.history) throw new Error("Cannot find a previous page in history"); calls.push(["goBack", id]); loadTab(find(id), "https://example.com/prev"); },
      async goForward() { throw new Error("Cannot find a next page in history"); },
      async reload(id, o) { calls.push(["reload", id, o]); loadTab(find(id), find(id).url); },
      async captureVisibleTab(winId, opts) { calls.push(["capture", winId, opts]); return "data:image/" + (opts.format || "png") + ";base64,AAAA"; },
    },
    windows: {
      async getAll(o) { return state.wins.map((w) => ({ ...w, tabs: o && o.populate ? state.tabs.filter((t) => t.windowId === w.id).map((t) => ({ ...t })) : undefined })); },
      async get(id) { const w = state.wins.find((x) => x.id === id); if (!w) throw new Error("No window"); return { ...w }; },
      async update(id, props) { calls.push(["windows.update", id, props]); return {}; },
    },
    storage: {
      local: { async get(k) { return k in state.storageLocal ? { [k]: state.storageLocal[k] } : {}; }, async set(o) { Object.assign(state.storageLocal, structuredClone(o)); } },
      session: { async get(k) { return k in state.storageSession ? { [k]: state.storageSession[k] } : {}; }, async set(o) { Object.assign(state.storageSession, structuredClone(o)); } },
    },
    permissions: { async contains(p) { return p.permissions.every((x) => state.perms.has(x)); }, async request(p) { p.permissions.forEach((x) => state.perms.add(x)); return true; }, onAdded: listeners() },
    scripting: {
      // Runs the injected function inside the jsdom page, like Chrome would. `confirm` lets a test answer the card.
      async executeScript({ target, func, args = [] }) {
        calls.push(["executeScript", target, func.name]);
        if (state.confirmAnswer && func.name === "pageConfirmFill") { state.lastConfirm = args[0]; return [{ frameId: 0, result: { ok: state.confirmAnswer === "yes" } }]; }
        const fn = dom.window.eval("(" + func.toString() + ")");
        return [{ frameId: 0, result: await fn(...args) }];
      },
    },
    downloads: {
      onChanged: listeners(),
      async download(o) { calls.push(["download", o]); const d = { id: 7, url: o.url, state: "in_progress", filename: "/dl/" + (o.filename || "file.bin") }; state.downloads.push(d); return d.id; },
      async search(q) { return state.downloads.filter((d) => (q.id === undefined || d.id === q.id)); },
      async cancel() {},
    },
  };
  return { chrome, state, dom, calls, tabEvents, loadTab };
}

export function install(ctx) { globalThis.chrome = ctx.chrome; return ctx; }
