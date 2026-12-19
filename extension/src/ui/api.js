import { MSG_UI, CMD } from './messages.js';

const TIMEOUT_MS = 4000;

/** Send a command to the service worker. Never rejects: resolves {ok:false,error} on timeout/no worker. */
export function send(cmd, args = {}, { timeout = TIMEOUT_MS, runtime = globalThis.chrome && globalThis.chrome.runtime } = {}) {
  return new Promise((resolve) => {
    if (!runtime || !runtime.sendMessage) return resolve(fail('no_runtime', 'Extension runtime unavailable.'));
    let done = false;
    const finish = (v) => { if (!done) { done = true; clearTimeout(timer); resolve(v); } };
    const timer = setTimeout(() => finish(fail('timeout', 'Nimbus did not answer. Try again.')), timeout);
    try {
      const p = runtime.sendMessage({ type: MSG_UI, cmd, ...args }, (reply) => {
        const lastErr = runtime.lastError;
        if (lastErr) return finish(fail('no_worker', String(lastErr.message || lastErr)));
        if (reply == null) return finish(fail('no_reply', 'No reply from Nimbus.'));
        finish(reply.ok === false ? { ok: false, error: reply.error || { code: 'internal', message: 'Failed.' } } : { ok: true, ...reply });
      });
      if (p && typeof p.catch === 'function') p.catch((e) => finish(fail('no_worker', String(e && e.message || e))));
    } catch (e) {
      finish(fail('no_worker', String(e && e.message || e)));
    }
  });
}

export function fail(code, message) { return { ok: false, error: { code, message } }; }

export const api = {
  status: () => send(CMD.STATUS),
  pair: (code) => send(CMD.PAIR, { code }),
  unpair: () => send(CMD.UNPAIR),
  connect: () => send(CMD.CONNECT),
  disconnect: () => send(CMD.DISCONNECT),
  stop: () => send(CMD.STOP),
  siteGet: (origin) => send(CMD.SITE_GET, { origin }),
  siteSet: (origin, mode) => send(CMD.SITE_SET, { origin, mode }),
  settingsGet: () => send(CMD.SETTINGS_GET),
  settingsSet: (patch) => send(CMD.SETTINGS_SET, patch),
  filesChanged: (files) => send(CMD.FILES_CHANGED, { files }),
};
