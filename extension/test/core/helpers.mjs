// Minimal fake chrome.* for core tests (independent of the shared harness mock so core tests never break with it).
export function ev() {
  const fns = [];
  return { addListener: (f) => fns.push(f), removeListener: (f) => { const i = fns.indexOf(f); if (i >= 0) fns.splice(i, 1); }, fire: (...a) => fns.slice().map((f) => f(...a)), fns };
}

export function fakeChrome({ tabs = [{ id: 1, windowId: 1, active: true, url: "https://example.com/", highlighted: true }] } = {}) {
  const store = { local: {}, session: {} };
  const area = (o) => ({
    async get(k) { if (k == null) return { ...o }; const ks = Array.isArray(k) ? k : [k]; const r = {}; for (const x of ks) if (x in o) r[x] = JSON.parse(JSON.stringify(o[x])); return r; },
    async set(v) { Object.assign(o, JSON.parse(JSON.stringify(v))); },
    async remove(k) { for (const x of [].concat(k)) delete o[x]; },
  });
  const list = tabs.map((t) => ({ ...t }));
  const scriptingCalls = [];
  const c = {
    _tabs: list, _scriptingCalls: scriptingCalls, _store: store,
    runtime: { id: "ext-id", onStartup: ev(), onInstalled: ev(), onMessage: ev(), getURL: (p) => "chrome-extension://ext-id/" + p, getManifest: () => ({ version: "9.9.9", name: "N" }), reload() { c._reloaded = true; }, async getPlatformInfo() { return {}; }, sendMessage: async () => {} },
    storage: { local: area(store.local), session: area(store.session) },
    tabs: {
      onCreated: ev(), onRemoved: ev(), onActivated: ev(), onReplaced: ev(), onUpdated: ev(),
      async get(id) { const t = list.find((x) => x.id === id); if (!t) throw new Error(`No tab with id: ${id}.`); return { ...t }; },
      async query(q) {
        return list.filter((t) => (q.active === undefined || t.active === q.active) && (q.windowId === undefined || t.windowId === q.windowId)).map((t) => ({ ...t }));
      },
    },
    commands: { onCommand: ev() },
    scripting: {
      handler: null,
      async executeScript(inj) { scriptingCalls.push(inj); if (!c.scripting.handler) return [{ frameId: 0, result: null }]; return c.scripting.handler(inj); },
    },
    permissions: { async getAll() { return { permissions: ["scripting"], origins: [] }; }, async contains() { return true; } },
  };
  return c;
}

export const tick = (ms = 0) => new Promise((r) => setTimeout(r, ms));

export async function build({ tabs, wire = false, degraded } = {}) {
  const { createCore } = await import("../../src/core/index.js");
  const { createRegistry } = await import("../../src/registry.js");
  const { createLogger } = await import("../../src/core/log.js");
  const chrome = fakeChrome({ tabs });
  const registry = createRegistry();
  const core = createCore({ chrome, registry, log: createLogger({ sink: null }), wire });
  return { chrome, registry, core, api: core.api };
}
