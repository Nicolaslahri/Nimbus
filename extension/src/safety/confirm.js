// Confirmation flow for sensitive actions (downloads, purchases, account creation, form fill, sending, deleting).
//
//   1. beforeOp sees a 'confirm' verdict and calls pending.require(...): a pending entry is created and the op fails
//      with needs_confirm plus { confirm_id, reason, summary, expires_ms }. The tab banner shows Allow / Not now.
//   2. The user decides in the banner (or the popup, or in the daemon's own prompt).
//   3. The op is retried. It passes when EITHER it carries args.confirm = <confirm_id> (the daemon vouches that the
//      user said yes), OR the user already pressed Allow in the browser. Every confirmation works once, for the
//      same op, tab and arguments only, and expires after 60 s.

const IGNORE_ARGS = new Set(['confirm', 'confirm_id', 'snap', 'timeout', 'id', 'v']);

function stable(v) {
  if (Array.isArray(v)) return `[${v.map(stable).join(',')}]`;
  if (v && typeof v === 'object') {
    return `{${Object.keys(v).filter((k) => !IGNORE_ARGS.has(k)).sort().map((k) => `${JSON.stringify(k)}:${stable(v[k])}`).join(',')}}`;
  }
  return JSON.stringify(v) ?? 'null';
}
export const requestKey = (op, tabId, args) => `${op}|${tabId ?? ''}|${stable(args || {})}`;

function randomId() {
  const b = new Uint8Array(6);
  if (globalThis.crypto?.getRandomValues) globalThis.crypto.getRandomValues(b);
  else for (let i = 0; i < b.length; i++) b[i] = Math.floor(Math.random() * 256);
  return 'c_' + Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('');
}

export function createConfirmations({ ttlMs = 60_000, max = 20, now = () => Date.now() } = {}) {
  /** @type {Map<string, {id:string,key:string,op:string,tabId:any,reason:string,summary:string,expires:number,state:'pending'|'approved'|'denied'}>} */
  const map = new Map();

  const purge = () => {
    const t = now();
    for (const [id, e] of map) if (e.expires <= t) map.delete(id);
    while (map.size > max) map.delete(map.keys().next().value);
  };

  return {
    /**
     * Returns { pass: true } when the request is covered, { pass: false, declined: true } when the user said no,
     * or { pass: false, entry } for a (new or still waiting) entry the caller should surface as needs_confirm.
     */
    check({ key, token, op, tabId, reason, summary }) {
      purge();
      if (token) {
        const e = map.get(String(token));
        if (e && e.key === key) {
          map.delete(e.id);
          return e.state === 'denied' ? { pass: false, declined: true } : { pass: true };
        }
        // Unknown, expired or mismatched token: fall through and issue a fresh one.
      }
      for (const e of map.values()) {
        if (e.key !== key) continue;
        if (e.state === 'approved') { map.delete(e.id); return { pass: true }; }
        if (e.state === 'denied') { map.delete(e.id); return { pass: false, declined: true }; }
        return { pass: false, entry: e };
      }
      const entry = { id: randomId(), key, op, tabId, reason, summary, expires: now() + ttlMs, state: 'pending' };
      map.set(entry.id, entry);
      return { pass: false, entry, created: true };
    },
    decide(id, approve, fromTabId) {
      purge();
      const e = map.get(String(id));
      if (!e) return false;
      if (fromTabId != null && e.tabId != null && e.tabId !== fromTabId) return false; // a banner can only answer for its own tab
      e.state = approve ? 'approved' : 'denied';
      e.expires = now() + ttlMs;
      return true;
    },
    list() { purge(); return [...map.values()].filter((e) => e.state === 'pending').map(({ key, ...rest }) => rest); },
    clear() { map.clear(); },
    get size() { purge(); return map.size; },
  };
}
