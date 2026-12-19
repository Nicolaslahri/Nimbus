// Thin promise wrapper over chrome.storage (local = durable, session = survives service-worker sleep but not browser
// restart). Falls back to memory when an area is missing (tests, old Chrome). Keys are plain strings.

function memoryArea() {
  const m = new Map();
  return {
    async get(keys) {
      const out = {};
      const list = keys == null ? [...m.keys()] : Array.isArray(keys) ? keys : typeof keys === "string" ? [keys] : Object.keys(keys);
      for (const k of list) if (m.has(k)) out[k] = structuredCloneSafe(m.get(k));
      return out;
    },
    async set(obj) { for (const [k, v] of Object.entries(obj)) m.set(k, structuredCloneSafe(v)); },
    async remove(keys) { for (const k of [].concat(keys)) m.delete(k); },
    async clear() { m.clear(); },
  };
}
function structuredCloneSafe(v) { try { return v === undefined ? v : JSON.parse(JSON.stringify(v)); } catch (_) { return v; } }

function wrap(area) {
  return {
    async get(key, dflt) {
      try {
        const r = await area.get(key);
        return r && key in r ? r[key] : dflt;
      } catch (_) { return dflt; }
    },
    async getMany(keys) { try { return (await area.get(keys)) || {}; } catch (_) { return {}; } },
    async set(key, value) { await area.set({ [key]: value }); },
    async setMany(obj) { await area.set(obj); },
    async remove(key) { await area.remove(key); },
  };
}

export function createStorage(chromeApi) {
  const st = chromeApi && chromeApi.storage;
  const local = wrap((st && st.local) || memoryArea());
  const session = wrap((st && st.session) || memoryArea());
  return { ...local, local, session, isMemory: !st };
}
