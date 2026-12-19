// Safety module (part 8). background.js calls register(api) first, so these hooks run before any op.
//
//   beforeOp  veto by throwing NimbusError: blocked_by_policy | site_readonly | needs_confirm | stopped
//   afterOp   fence page text with a per-call nonce; flag suspected injection; note read-only sites
//   onStop    clear pending confirmations, hide the banner, refuse new actions for a short while
//
// Hook context (what safety reads; every field optional except the op name):
//   ctx.op | ctx.name, ctx.args, ctx.meta.kind, ctx.tabId | ctx.tab.{id,url}, ctx.url
// Content-script contract (optional, from the snapshot/actions parts):
//   globalThis.__nimbus.describeElement(args) -> { name, role, type, tag, href, autocomplete, formAction, inForm, formHasPassword }
//   so that "Buy now" or a password field is recognised by what the element IS, not only by what the caller says.

import { createStore, resolveSite } from './store.js';
import { classifyOp, OP_KINDS } from './policy.js';
import { createConfirmations, requestKey } from './confirm.js';
import { createIndicator } from './indicator-control.js';
import { fenceResult, SYSTEM_NOTE } from './fence.js';
import { hostOf, siteOf } from './classes.js';

export { createStore, resolveSite, classifyOp, createConfirmations, fenceResult, SYSTEM_NOTE };

const ELEMENT_OPS = new Set(['click', 'click_selector', 'type', 'key', 'select', 'drag', 'hover', 'upload_set']);
const STOP_LATCH_MS = 20_000;
const BADGE = {
  click: 'Clicking', click_selector: 'Clicking', type: 'Typing', key: 'Pressing a key', hover: 'Hovering', drag: 'Dragging',
  select: 'Choosing an option', scroll: 'Scrolling', navigate: 'Opening a page', back: 'Going back', forward: 'Going forward',
  reload: 'Reloading', download: 'Downloading', fill_form: 'Filling in a form', upload_set: 'Attaching a file',
  switch_tab: 'Switching tab', close_tab: 'Closing tab', batch: 'Working',
};

/** Build a NimbusError whatever shape core's class has. Safe to call without core. */
export function makeError(api, code, message, extra = {}) {
  const E = api?.errors?.NimbusError;
  let err;
  try { err = E ? new E(code, message, extra) : null; } catch { err = null; }
  if (!err) { err = new Error(message); err.name = 'NimbusError'; }
  err.code = err.code || code;
  for (const [k, v] of Object.entries(extra)) if (err[k] === undefined) err[k] = v;
  if (err.retryable === undefined) err.retryable = code === 'needs_confirm';
  return err;
}

function pickArea(api) {
  // The store wants a raw chrome.storage area (get(key) -> {key: value}). core's api.storage is a different shape (get(key, dflt) -> value), so prefer the real one.
  if (api?.chrome?.storage?.local) return api.chrome.storage.local;
  const s = api?.storage;
  if (s && typeof s.get === 'function' && typeof s.set === 'function') return s;
  if (s?.local && typeof s.local.get === 'function') return s.local;
  return undefined; // createStore falls back to chrome.storage.local
}

export function createSafety(api = {}, deps = {}) {
  const chromeApi = deps.chrome ?? globalThis.chrome;
  const store = deps.store ?? createStore(pickArea(api));
  const confirmations = deps.confirmations ?? createConfirmations();
  const indicator = deps.indicator ?? createIndicator({ scripting: chromeApi?.scripting });
  const now = deps.now ?? (() => Date.now());
  const log = api.log ?? (() => {});
  const seenSites = new Set();
  let stoppedUntil = 0;

  const kindOf = (ctx, op) => ctx.meta?.kind || OP_KINDS[op] || 'act';
  const opName = (ctx) => ctx.op ?? ctx.name;

  async function tabInfo(ctx) {
    let tabId = ctx.tabId ?? ctx.tab?.id ?? ctx.args?.tab;
    let url = ctx.url ?? ctx.tab?.url;
    if (url == null) {
      try {
        const t = tabId != null ? await chromeApi.tabs.get(tabId)
          : (await chromeApi.tabs.query({ active: true, lastFocusedWindow: true }))[0];
        if (t) { tabId = tabId ?? t.id; url = t.url ?? t.pendingUrl; }
      } catch { /* no tab: fine for ops that do not need one */ }
    }
    return { tabId, url };
  }

  async function describeElement(tabId, args) {
    const s = chromeApi?.scripting;
    if (!s || tabId == null) return null;
    const target = { tabId, frameIds: [Number.isInteger(args.frame) ? args.frame : 0] };
    const run = s.executeScript({
      target, args: [args],
      func: (a) => { try { return globalThis.__nimbus?.describeElement?.(a) ?? null; } catch { return null; } },
    }).then((r) => r?.[0]?.result ?? null, () => null);
    return Promise.race([run, new Promise((res) => setTimeout(() => res(null), 400))]);
  }

  // The address of a frame other than the top one: a payment or bank form can sit in an iframe on an ordinary page.
  async function frameUrl(tabId, frameId) {
    const s = chromeApi?.scripting;
    if (!s || tabId == null || !Number.isInteger(frameId) || frameId <= 0) return null;
    const run = s.executeScript({ target: { tabId, frameIds: [frameId] }, func: () => location.href })
      .then((r) => r?.[0]?.result ?? null, () => null);
    return Promise.race([run, new Promise((res) => setTimeout(() => res(null), 400))]);
  }

  async function beforeOp(ctx) {
    const op = opName(ctx);
    if (!op || String(op).startsWith('safety_')) return;
    const args = ctx.args || {};
    const kind = kindOf(ctx, op);
    const settings = await store.load();

    if (kind !== 'read' && now() < stoppedUntil && !args.resume) {
      throw makeError(api, 'stopped', 'The user pressed Stop. Nimbus is not acting right now.', {
        hint: 'Wait for the user to ask again, then continue.', retryable: false,
      });
    }

    const { tabId, url } = await tabInfo(ctx);
    let element = ctx.element;
    if (!element && url && ELEMENT_OPS.has(op) && (args.n != null || args.selector || op === 'key' || op === 'type')) {
      element = await describeElement(tabId, args);
    }
    const here = url ? hostOf(url) : '';
    if (here) seenSites.add(siteOf(here));
    const verdict = classifyOp({
      op, args, kind, url, settings, element, seenSites,
      strictNewSite: (href) => settings.mode === 'strict' && siteOf(hostOf(href)) && !seenSites.has(siteOf(hostOf(href))),
    });
    ctx.safety = { verdict: verdict.verdict, rule: verdict.rule, url };

    // The same site rules apply to the frame the op runs in, not only to the tab's top address.
    const fid = ctx.frameId ?? ctx.args?.frame;
    if (verdict.verdict !== 'deny' && Number.isInteger(Number(fid)) && Number(fid) > 0) {
      const furl = await frameUrl(tabId, Number(fid));
      if (furl && furl !== url) {
        const fv = classifyOp({ op, args: {}, kind, url: furl, settings, element, seenSites });
        if (fv.verdict === 'deny') {
          log('safety deny (frame)', op, fv.rule);
          throw makeError(api, fv.code, `${op} not done: the frame ${hostOf(furl)} is ${fv.why}`, { hint: fv.hint, rule: fv.rule });
        }
      }
    }

    if (verdict.verdict === 'deny') {
      log('safety deny', op, verdict.rule);
      throw makeError(api, verdict.code, `${op} not done: ${verdict.why}`, { hint: verdict.hint, rule: verdict.rule });
    }
    if (verdict.verdict === 'confirm') {
      const key = requestKey(op, tabId, args);
      const token = args.confirm ?? args.confirm_id ?? ctx.confirm;
      const c = confirmations.check({ key, token, op, tabId, reason: verdict.why, summary: verdict.summary });
      if (c.declined) throw makeError(api, 'blocked_by_policy', `${op} not done: the user said no`, { rule: verdict.rule, hint: 'Do not retry. Ask the user what they want instead.' });
      if (!c.pass) {
        const e = c.entry;
        if (c.created && settings.indicator && tabId != null) {
          indicator.ask(tabId, { id: e.id, text: e.summary || verdict.why, reason: verdict.why }).catch(() => {});
        }
        api.emit?.('confirm', { id: e.id, tabId, op, reason: verdict.why, summary: e.summary });
        throw makeError(api, 'needs_confirm', `${op} needs the user's OK: ${verdict.why}`, {
          confirm_id: e.id, reason: verdict.why, summary: e.summary, expires_ms: Math.max(0, e.expires - now()),
          hint: 'Ask the user. If they agree, repeat this call with args.confirm set to confirm_id.', rule: verdict.rule,
        });
      }
    }
    if (kind !== 'read' && settings.indicator && tabId != null) {
      indicator.show(tabId, { badge: BADGE[op] || 'Working', readonly: false }).catch(() => {});
    }
  }

  async function afterOp(ctx, maybeResult) {
    const op = opName(ctx);
    const res = maybeResult !== undefined ? maybeResult : ctx.result;
    if (res == null || ctx.meta?.fence === false || String(op || '').startsWith('safety_')) return res;
    const { result } = fenceResult(res);
    const site = ctx.safety?.url ? resolveSite(await store.load(), ctx.safety.url) : null;
    if (site && site.level !== 'allow' && result && typeof result === 'object' && !Array.isArray(result)) {
      result.policy = { level: site.level, why: site.why };
    }
    if (maybeResult === undefined && 'result' in ctx) ctx.result = result;
    return result;
  }

  async function applyStop(info = {}) {
    stoppedUntil = now() + (info.latch_ms ?? STOP_LATCH_MS);
    confirmations.clear();
    await indicator.hideAll();
  }

  /** User pressed Stop (banner, popup, or daemon). Tell everyone. */
  async function requestStop(reason = 'user', tabId) {
    await applyStop({});
    try { await api.runHooks?.('onStop', { reason, tabId }); } catch (e) { log('onStop hook failed', String(e)); }
    api.emit?.('stop', { reason, tabId });
  }

  const resume = () => { stoppedUntil = 0; };

  async function onMessage(msg, sender) {
    if (!msg || typeof msg !== 'object' || sender?.id !== chromeApi?.runtime?.id) return undefined;
    // Content scripts come from a tab with a web URL. The popup has no tab, and the options page opens in a tab, but its
    // sender.url is one of our own pages (a web page cannot forge that), so it still counts as the extension.
    const extUrl = (() => { try { return chromeApi.runtime.getURL(''); } catch { return null; } })();
    const fromPage = !!sender.tab && !(extUrl && typeof sender.url === 'string' && sender.url.startsWith(extUrl));
    switch (msg.type) {
      case 'nimbus.stop':
        await requestStop(fromPage ? 'banner' : 'popup', sender.tab?.id);
        return { ok: true };
      case 'nimbus.confirm': {
        const ok = confirmations.decide(msg.id, !!msg.approve, fromPage ? sender.tab.id : undefined);
        if (ok) api.emit?.('confirm_decision', { id: msg.id, approved: !!msg.approve });
        return { ok };
      }
      default: break;
    }
    if (fromPage) return undefined; // everything below is for extension pages only (popup, options)
    switch (msg.type) {
      case 'nimbus.safety.get': return { ok: true, settings: await store.get(), pending: confirmations.list(), stopped: now() < stoppedUntil };
      case 'nimbus.safety.site': {
        const s = await store.resolve(msg.url);
        return { ok: true, ...s, host: hostOf(msg.url) };
      }
      case 'nimbus.safety.setSite': await store.setSite(msg.host, msg.level); return { ok: true };
      case 'nimbus.safety.update': {
        const patch = {};
        for (const k of ['enabled', 'mode', 'defaultLevel', 'allowFileUrls', 'indicator']) if (k in msg.patch) patch[k] = msg.patch[k];
        await store.update(patch);
        return { ok: true };
      }
      case 'nimbus.safety.addBlock': await store.addBlock(msg.host); return { ok: true };
      case 'nimbus.safety.removeBlock': await store.removeBlock(msg.host); return { ok: true };
      case 'nimbus.safety.resume': resume(); return { ok: true };
      default: return undefined;
    }
  }

  return { store, confirmations, indicator, beforeOp, afterOp, applyStop, requestStop, resume, onMessage, seenSites };
}

export function register(api) {
  const safety = createSafety(api);
  api.safety = safety;   // the popup and options commands (ui/commands.js) share its store, and so its cache
  api.registerHook('beforeOp', safety.beforeOp);
  api.registerHook('afterOp', safety.afterOp);
  api.registerHook('onStop', safety.applyStop);

  // Two small ops so the daemon can see the rules and start a new task. Neither can loosen a rule.
  api.registerOp?.('safety_status', async (ctx) => {
    const args = ctx?.args || {};
    const settings = await safety.store.get();
    const url = args.url || ctx?.url || ctx?.tab?.url;
    return {
      mode: settings.mode, enabled: settings.enabled, note: SYSTEM_NOTE,
      site: url ? { host: hostOf(url), ...(await safety.store.resolve(url)) } : undefined,
      pending: safety.confirmations.list(),
    };
  }, { kind: 'read', needsTab: false, frames: false, fence: false });
  api.registerOp?.('safety_resume', async () => { safety.resume(); return { resumed: true }; },
    { kind: 'read', needsTab: false, frames: false, fence: false });

  const rt = globalThis.chrome?.runtime;
  if (rt?.onMessage?.addListener) {
    rt.onMessage.addListener((msg, sender, sendResponse) => {
      const t = msg && msg.type;
      if (typeof t !== 'string' || !(t === 'nimbus.stop' || t === 'nimbus.confirm' || t.startsWith('nimbus.safety.'))) return false;
      safety.onMessage(msg, sender).then((r) => sendResponse(r !== undefined ? r : { ok: false, error: 'not allowed or unknown message' }), (e) => sendResponse({ ok: false, error: String(e) }));
      return true;
    });
  }
  globalThis.chrome?.tabs?.onRemoved?.addListener?.((id) => safety.indicator.forget(id));
  return safety;
}
