// Per-site permission store, kept in chrome.storage.local under one key.
//
//   {
//     v: 1,
//     enabled: true,                 // global kill switch (false = Nimbus acts nowhere)
//     mode: 'normal' | 'strict',     // strict also asks before opening unfamiliar sites and before Enter in forms
//     defaultLevel: 'allow',         // level for sites with no rule: 'allow' | 'readonly' | 'block'
//     sites: { 'example.com': 'allow' | 'readonly' | 'block' },   // user choice per host (covers subdomains)
//     blocklist: ['host', ...],      // extra hosts that are never touched
//     allowFileUrls: false,
//     indicator: true,               // show the "controlling this tab" banner
//   }

import { classify, hostOf, hostMatches, parseUrl } from './classes.js';

export const KEY = 'nimbus.safety';
export const LEVELS = ['allow', 'readonly', 'block'];
const RANK = { allow: 0, readonly: 1, block: 2 };

export const DEFAULTS = Object.freeze({
  v: 1, enabled: true, mode: 'normal', defaultLevel: 'allow', sites: {}, blocklist: [], allowFileUrls: false, indicator: true,
});

const clean = (raw) => {
  const s = { ...DEFAULTS, sites: {}, blocklist: [] };
  if (!raw || typeof raw !== 'object') return s;
  if (typeof raw.enabled === 'boolean') s.enabled = raw.enabled;
  if (raw.mode === 'strict' || raw.mode === 'normal') s.mode = raw.mode;
  if (LEVELS.includes(raw.defaultLevel)) s.defaultLevel = raw.defaultLevel;
  if (raw.sites && typeof raw.sites === 'object') {
    for (const [h, l] of Object.entries(raw.sites)) if (LEVELS.includes(l) && typeof h === 'string') s.sites[h.toLowerCase()] = l;
  }
  if (Array.isArray(raw.blocklist)) s.blocklist = raw.blocklist.filter((x) => typeof x === 'string').map((x) => x.toLowerCase());
  if (typeof raw.allowFileUrls === 'boolean') s.allowFileUrls = raw.allowFileUrls;
  if (typeof raw.indicator === 'boolean') s.indicator = raw.indicator;
  return s;
};

export const normalizeHost = (h) => String(h || '').trim().toLowerCase().replace(/^https?:\/\//, '').replace(/[/:?#].*$/, '').replace(/\.$/, '');

/** area: anything shaped like chrome.storage.local (get(key) -> Promise<{key: value}>, set({key: value})). */
export function createStore(area) {
  let cache = null;
  const listeners = new Set();
  const a = () => area || globalThis.chrome?.storage?.local;

  async function load() {
    if (cache) return cache;
    let raw;
    try { raw = (await a().get(KEY))?.[KEY]; } catch { raw = undefined; }
    cache = clean(raw);
    return cache;
  }
  async function save(next) {
    cache = clean(next);
    await a().set({ [KEY]: cache });
    for (const fn of listeners) { try { fn(cache); } catch { /* listener errors never break the store */ } }
    return cache;
  }
  const api = {
    load,
    get: async () => structuredClone(await load()),
    async update(patch) { return save({ ...(await load()), ...patch }); },
    async setSite(host, level) {
      const h = normalizeHost(host);
      if (!h) throw new Error('bad host');
      const s = await load();
      const sites = { ...s.sites };
      if (level == null || level === 'default') delete sites[h];
      else if (LEVELS.includes(level)) sites[h] = level;
      else throw new Error('bad level');
      return save({ ...s, sites });
    },
    async addBlock(host) {
      const h = normalizeHost(host);
      const s = await load();
      return save({ ...s, blocklist: [...new Set([...s.blocklist, h])] });
    },
    async removeBlock(host) {
      const h = normalizeHost(host);
      const s = await load();
      return save({ ...s, blocklist: s.blocklist.filter((x) => x !== h) });
    },
    onChange(fn) { listeners.add(fn); return () => listeners.delete(fn); },
    invalidate() { cache = null; },
    /** Resolve the effective policy for a URL. Never throws. */
    async resolve(url) { return resolveSite(await load(), url); },
  };
  return api;
}

/** Pure: settings + url -> { level, cls, source, why }. Browser-internal and web-store pages cannot be unlocked. */
export function resolveSite(settings, url) {
  const u = typeof url === 'string' ? parseUrl(url) : url;
  const base = classify(u);
  if (base.cls === 'internal' || base.cls === 'invalid' || base.cls === 'webstore') {
    return { level: 'block', cls: base.cls, source: 'default', why: base.why };
  }
  if (base.cls === 'file') {
    return settings.allowFileUrls
      ? { level: 'readonly', cls: 'file', source: 'user', why: 'local file (allowed by you, read only)' }
      : { level: 'block', cls: 'file', source: 'default', why: base.why };
  }
  const host = hostOf(u);
  if (!settings.enabled) return { level: 'block', cls: base.cls, source: 'user', why: 'Nimbus is switched off' };
  // Most specific user rule wins (longest matching key).
  let best = null;
  for (const [h, level] of Object.entries(settings.sites)) {
    if (hostMatches(host, h) && (!best || h.length > best.h.length)) best = { h, level };
  }
  const listed = settings.blocklist.some((h) => hostMatches(host, h));
  if (best) {
    // A user "allow" on a blocklisted host does not beat the blocklist; the user must remove it from there.
    if (listed && best.level !== 'block') return { level: 'block', cls: base.cls, source: 'user', why: 'on your blocklist' };
    return { level: best.level, cls: base.cls, source: 'user', why: best.level === 'allow' ? '' : `set to ${best.level} by you` };
  }
  if (listed) return { level: 'block', cls: base.cls, source: 'user', why: 'on your blocklist' };
  if (base.level !== 'allow') return { level: base.level, cls: base.cls, source: 'default', why: base.why };
  const lvl = settings.defaultLevel;
  return { level: lvl, cls: base.cls, source: 'default', why: lvl === 'allow' ? '' : `default is ${lvl}` };
}

export const stricter = (a, b) => (RANK[a] >= RANK[b] ? a : b);
