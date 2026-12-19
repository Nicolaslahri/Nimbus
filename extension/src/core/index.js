// createCore: builds the registry, router, snapshot tracker, injector and the `api` handed to every module's register().
//
// api (what modules get):
//   registerOp(name, handler, meta) / registerHook(kind, fn) / registerUi(cmd, handler)   see ../registry.js
//   storage { get, set, remove, getMany, setMany, session: {...} }   chrome.storage.local / .session, promise based
//   log (leveled logger, ring buffer)     errors { NimbusError, make, CODES, fromChrome, toWire }
//   handle(req) -> outcome                bridge calls this for every daemon request (v1 flat or v2), any shape accepted
//   stop(reason)                          abort in-flight + queued ops, run onStop hooks, tell daemon and UI
//   emit(name, data) / setEventSink(fn)   unsolicited events to the daemon; bridge installs the sink (events queue until then)
//   broadcast(name, data)                 event to popup/options pages (chrome.runtime.sendMessage type nimbus:event)
//   reportStatus(status)                  bridge reports its state; runs onStatus hooks and broadcasts to the UI
//   tabs { resolve({tab,windowId}), get(id) }   page { exec, ensure, call }   (frame-aware script injection)
//   snapshots { get, set, invalidate, check }   restricted { classifyUrl, isRestrictedUrl, tabUrl }
//   permissions { has(perm), hasHost(url) }     listOps()   caps()   chrome (raw chrome namespace)

import { createRegistry, defaultRegistry } from "../registry.js";
import { NimbusError, CODES, make, fromChrome, toWire } from "./errors.js";
import { createLogger } from "./log.js";
import { createStorage } from "./storage.js";
import { createSnapshotTracker } from "./snapshots.js";
import { createTargets } from "./targets.js";
import { createInjector } from "./inject.js";
import { createRouter } from "./router.js";
import { classifyUrl, isRestrictedUrl, tabUrl } from "./restricted.js";
import { wireChromeEvents } from "./events.js";
import { registerBuiltins } from "./builtin.js";

// A module whose register() throws leaves these degraded: act and sensitive ops are refused rather than run unguarded.
const REQUIRED = new Set(["safety"]);
const MAX_PENDING_EVENTS = 100;

export function createCore({ chrome: chromeApi = globalThis.chrome, registry = defaultRegistry, log = createLogger(), wire = true } = {}) {
  const storage = createStorage(chromeApi);
  const snapshots = createSnapshotTracker({ storage, log });
  const targets = createTargets(chromeApi, { log });
  const injector = createInjector(chromeApi, { log });
  const modules = {};      // name -> "ok" | "error: ..."
  const degradedBy = new Set();
  const startedAt = Date.now();
  let sink = null;
  const pending = [];
  const readyList = [snapshots.ready];

  // ----- events to daemon / UI
  // Events go to an explicit sink if one was set, else to api.emitEvent(name, data) once the bridge has defined it
  // (the bridge queues while offline), else wait here.
  function emit(name, data = {}) {
    const ev = { type: "event", name, data };
    pending.push(ev);
    if (pending.length > MAX_PENDING_EVENTS) pending.shift();
    flush();
  }
  function flush() {
    const send = sink ? (ev) => sink(ev) : typeof api.emitEvent === "function" ? (ev) => api.emitEvent(ev.name, ev.data) : null;
    if (!send) return;
    while (pending.length) {
      const ev = pending.shift();
      try { send(ev); } catch (e) { log.warn("event send failed", e && e.message); }
    }
  }
  function setEventSink(fn) {
    sink = typeof fn === "function" ? fn : null;
    flush();
  }
  function broadcast(name, data = {}) {
    try {
      const p = chromeApi.runtime.sendMessage({ type: "nimbus:event", name, data });
      if (p && typeof p.catch === "function") p.catch(() => {});   // nobody listening: popup closed
    } catch (_) { /* no receiver */ }
  }
  let lastStatus = null;
  function reportStatus(status) {
    lastStatus = status;
    registry.notify("onStatus", status);
    broadcast("status", status);
  }

  // ----- api
  const api = {
    registerOp: registry.registerOp, registerHook: registry.registerHook, registerUi: registry.registerUi,
    storage, log, errors: { NimbusError, make, CODES, fromChrome, toWire },
    chrome: chromeApi,
    listOps: () => registry.listOps(),
    snapshots,
    tabs: { resolve: (w) => targets.resolveTab(w), get: (id) => targets.getTab(id), frameExists: targets.frameExists },
    page: injector,
    restricted: { classifyUrl, isRestrictedUrl, tabUrl },
    emit, setEventSink, broadcast, reportStatus,
    get lastStatus() { return lastStatus; },
    permissions: {
      async has(perm) { try { return await chromeApi.permissions.contains(perm); } catch (_) { return false; } },
      async hasHost(url) {
        try { const u = new URL(url); return await chromeApi.permissions.contains({ origins: [`${u.protocol}//${u.host}/*`] }); } catch (_) { return false; }
      },
    },
  };

  const isDegraded = (entry) => {
    if (!degradedBy.size || entry.meta.kind === "read") return null;
    return `Nimbus is in safe mode because ${[...degradedBy].join(", ")} failed to load; it will only read pages.`;
  };

  const router = createRouter({ registry, chromeApi, targets, snapshots, log, api, isDegraded });
  api.handle = (req, opts) => router.handle(req, opts);
  api.handleRequest = api.handle;
  api.dispatch = api.handle;               // name the bridge looks for: dispatch(req, {signal})
  api.getOp = (name) => registry.getOp(name);
  // The daemon's Stop frame and the safety part's Stop button both call runHooks('onStop', info): that must also abort
  // everything the router has in flight, then run the onStop hooks (the bridge's hook emits the "stop" event).
  api.runHooks = (kind, ...a) => (kind === "onStop" ? router.stop(a[0] || {}) : registry.notify(kind, ...a));
  api.stop = async (reason = "user") => {
    const r = await router.stop({ source: "user", reason });
    broadcast("status", { stopped: true, reason });
    return r;
  };

  const core = {
    api, registry, router, snapshots, storage, log, targets, injector, modules,
    startedAt, ready: Promise.all(readyList),
    degraded: () => [...degradedBy],
    handle: api.handle, stop: api.stop,
    /** Run each module's register(api) synchronously (listeners must attach in the first turn). */
    registerModules(list) {
      for (const [name, mod] of list) {
        try {
          if (!mod || typeof mod.register !== "function") throw new Error("module has no register()");
          const r = mod.register(api);
          if (r && typeof r.then === "function") {
            readyList.push(r.then(() => { modules[name] = "ok"; }, (e) => fail(name, e)));
          }
          modules[name] = modules[name] || "ok";
        } catch (e) { fail(name, e); }
      }
      core.ready = Promise.all(readyList);
      return modules;
    },
  };
  function fail(name, e) {
    modules[name] = "error: " + String((e && e.message) || e).slice(0, 200);
    log.error(`module ${name} failed to register:`, e);
    if (REQUIRED.has(name)) degradedBy.add(name);
  }

  registerBuiltins(api, { core });

  // ----- UI command dispatch (popup/options -> service worker)
  const extOrigin = () => { try { return chromeApi.runtime.getURL(""); } catch (_) { return "chrome-extension://self/"; } };
  const isUiSender = (sender) => !!sender && sender.id === (chromeApi.runtime && chromeApi.runtime.id) && typeof sender.url === "string" && sender.url.startsWith(extOrigin());
  async function ui(msg, sender) {
    const h = registry.getUi(msg.cmd);
    try {
      const out = await h(msg, sender);
      return { ok: true, ...(out && typeof out === "object" ? out : {}) };
    } catch (e) {
      const w = toWire(e instanceof NimbusError ? e : fromChrome(e));
      return { ok: false, error: w };
    }
  }
  core.ui = ui;
  core.hasUi = (cmd) => !!registry.getUi(cmd);

  if (wire) core.unwire = wireChromeEvents({ chromeApi, registry, snapshots, emit, log, stop: api.stop, ui, hasUi: (cmd) => !!registry.getUi(cmd), isUiSender });
  return core;
}

export { NimbusError, CODES, createRegistry };
