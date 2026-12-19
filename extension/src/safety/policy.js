// Pure policy: (op, args, element, tab URL, settings) -> verdict. No chrome.* calls, so it is easy to test.
// The verdict words match guard.py on the daemon side: 'allow' | 'confirm' | 'deny', each with a rule id and a reason.
//   classifyOp(...) -> { verdict, rule, why, code, hint, summary, kind }
// code is the NimbusError code to throw: blocked_by_policy | site_readonly | needs_confirm.

import { classify as classifyHost, hostOf, parseUrl, siteOf, isLocalHost } from './classes.js';
import { resolveSite } from './store.js';

// Fallback op kinds when the registry meta is missing. Registry meta (kind) wins.
export const OP_KINDS = {
  state: 'read', find: 'read', read_table: 'read', extract_text: 'read', element_info: 'read', read_site: 'read',
  media: 'read', video: 'read', pdf_text: 'read', tabs: 'read', windows: 'read', screenshot: 'read',
  screenshot_element: 'read', downloads_list: 'read', form_describe: 'read', wait_for: 'read', wait_load: 'read',
  scroll: 'read', fetch: 'read',
  click: 'act', type: 'act', key: 'act', hover: 'act', drag: 'act', select: 'act', click_selector: 'act', upload_set: 'act',
  batch: 'act',
  navigate: 'nav', back: 'nav', forward: 'nav', reload: 'nav', switch_tab: 'nav', close_tab: 'nav', new_tab: 'nav',
  download: 'sensitive', fill_form: 'sensitive',
};
// Allowed on a read-only site even though they are not strictly reads.
const SAFE_ON_READONLY = new Set(['scroll', 'hover', 'wait_for', 'wait_load']);
// Allowed on a blocked site: leaving it or closing it.
const LEAVE_OK = new Set(['navigate', 'back', 'forward', 'switch_tab', 'close_tab', 'new_tab', 'tabs', 'windows', 'wait_load']);

const SEND = /\b(?:send|submit|post|reply|publish|comment|tweet|share|send message)\b/i;
const BUY = /\b(?:buy(?: now)?|pay(?: now| later)?|checkout|check out|place (?:your |my )?order|order now|purchase|complete (?:order|purchase)|confirm (?:order|payment|purchase)|donate|subscribe|start (?:a )?(?:free )?trial|upgrade now|add payment)\b/i;
const DELETE = /\b(?:delete|permanently delete|remove account|move to trash|empty (?:the )?trash|erase|wipe|uninstall|deactivate|close account|cancel (?:subscription|account|membership))\b/i;
const SIGNUP = /\b(?:sign ?up|create (?:an? |your )?account|register|join now|get started)\b/i;
const GRANT = /\b(?:allow|grant|authori[sz]e|approve)\b[^.]{0,30}\b(?:access|permissions?|app|application)\b|\bauthori[sz]e\b|\bconnect (?:account|wallet)\b/i;
const MESSAGE_FIELD = /(?:message|mail|compose|comment|reply|chat|post|write something|what.s on your mind|say something)/i;
const SIGNUP_URL = /(?:sign-?up|register|create-?account|join|onboarding\/new)/i;
const CHECKOUT_URL = /(?:checkout|payment|\/pay\b|billing|\/cart\b|order\/confirm)/i;
const CRED_AUTOCOMPLETE = /\b(?:current-password|new-password|one-time-code|cc-(?:number|csc|exp|exp-month|exp-year|name|type)|webauthn)\b/i;
const CRED_NAME = /(?:pass(?:word|wd|code)?|pwd|cvv|cvc|cvn|security code|card ?(?:number|no)|credit card|\bpan\b|\bssn\b|social security|\botp\b|one.time|\bpin\b|secret|api.?key|token|iban|routing number|account number)/i;
const EXEC_EXT = /\.(?:exe|msi|bat|cmd|com|scr|pif|ps1|vbs|js|jse|wsf|jar|apk|dmg|pkg|deb|rpm|sh|run|appimage|bin|lnk|hta|iso|crx|xpi)(?:$|[?#])/i;
const ENTER_KEYS = /^(?:ctrl\+|cmd\+|meta\+)?(?:enter|return)$/i;

const lc = (s) => String(s ?? '').toLowerCase();
const labelOf = (args, el) => String(el?.name ?? args?.label ?? args?.name ?? args?.text_of ?? el?.text ?? '').slice(0, 200);

export function luhn(digits) {
  let sum = 0, alt = false;
  for (let i = digits.length - 1; i >= 0; i--) {
    let n = digits.charCodeAt(i) - 48;
    if (alt) { n *= 2; if (n > 9) n -= 9; }
    sum += n; alt = !alt;
  }
  return sum % 10 === 0;
}
export function looksLikeCardNumber(text) {
  const t = String(text ?? '');
  for (const m of t.matchAll(/(?:\d[ -]?){13,19}/g)) {
    const d = m[0].replace(/\D/g, '');
    if (d.length >= 13 && d.length <= 19 && luhn(d)) return true;
  }
  return false;
}

export function isCredentialElement(el) {
  if (!el) return false;
  if (lc(el.type) === 'password') return true;
  if (CRED_AUTOCOMPLETE.test(el.autocomplete || '')) return true;
  return false;
}
const credentialByName = (s) => CRED_NAME.test(String(s || ''));

const result = (verdict, rule, why, extra = {}) => ({
  verdict, rule, why,
  code: verdict === 'deny' ? (extra.code || 'blocked_by_policy') : verdict === 'confirm' ? 'needs_confirm' : undefined,
  ...extra,
});
const ALLOW = Object.freeze({ verdict: 'allow', rule: 'default', why: '' });

/** The URL an op is about to open, if any. */
export function targetUrl(args) {
  return targetUrls(args)[0] || null;
}

/** Every address an op is about to open or fetch (`url`, `href`, `target_url`, and the entries of `urls`). */
export function targetUrls(args) {
  const out = [];
  if (!args || typeof args !== 'object') return out;
  for (const k of ['url', 'href', 'target_url']) if (typeof args[k] === 'string' && args[k]) out.push(args[k]);
  if (Array.isArray(args.urls)) for (const x of args.urls.slice(0, 50)) if (typeof x === 'string' && x) out.push(x);
  return out;
}

// What the navigate op would turn a bare address into ("chase.com" opens https://chase.com), so the checks below see
// the same address the browser will.
function resolveLike(raw) {
  const t = String(raw).trim();
  if (/^\/\//.test(t)) return parseUrl('https:' + t);
  if (/^(?:localhost|\[::1\]|[\w-]+(?:\.[\w-]+)+)(?::\d+)?(?:[/?#]|$)/i.test(t) && !/^[a-z][a-z0-9+.-]*:\/\//i.test(t)) return parseUrl('https://' + t);
  return parseUrl(t);
}

function checkTargetUrl(raw, ctx) {
  const s = ctx.settings;
  const u = resolveLike(raw);
  if (!u) {
    // Relative and bare hosts are resolved by the navigate op; only reject things that are clearly script-like.
    if (/^\s*(?:javascript|vbscript|data)\s*:/i.test(raw)) return result('deny', 'script-url', 'script and data addresses are never opened');
    return null;
  }
  const p = u.protocol.toLowerCase();
  if (p === 'javascript:' || p === 'vbscript:' || p === 'data:' || p === 'blob:') {
    return result('deny', 'script-url', `${p} addresses are never opened`, { hint: 'Open the real page address instead.' });
  }
  if (p === 'file:') {
    if (!s.allowFileUrls) return result('deny', 'file-url', 'local files are off limits', { hint: 'Turn on local file access in Nimbus settings to allow read only access.' });
    return result('confirm', 'file-url', 'opens a file on this computer', { summary: `Open ${u.href.slice(0, 120)}` });
  }
  if (p !== 'http:' && p !== 'https:') {
    const c = classifyHost(u);
    return result('deny', 'internal-url', `${c.why || p} pages are not available to Nimbus`);
  }
  const site = resolveSite(s, u);
  if (site.level === 'block') return result('deny', 'blocked-site', `${hostOf(u)} is blocked: ${site.why || 'by your settings'}`, { hint: 'Change this in Nimbus site settings.' });
  if (u.username || u.password) return result('confirm', 'url-credentials', 'the address has a user name or password in it', { summary: `Open ${hostOf(u)} with embedded login` });
  if (p === 'http:' && !isLocalHost(hostOf(u)) && s.mode === 'strict') return result('confirm', 'insecure-url', 'opens an unencrypted page', { summary: `Open ${hostOf(u)} over http` });
  if (s.mode === 'strict' && ctx.url) {
    const cur = siteOf(hostOf(ctx.url));
    if (cur && siteOf(hostOf(u)) !== cur && !ctx.seenSites?.has(siteOf(hostOf(u)))) {
      return result('confirm', 'new-site', 'opens a site that is not the one you are on', { summary: `Go to ${hostOf(u)}` });
    }
  }
  return null;
}

/**
 * ctx = { op, args, kind?, url (current tab URL), settings, element?, seenSites?:Set }
 * element = { name, role, type, tag, href, autocomplete, formAction, inForm, formHasPassword } as far as known.
 */
export function classifyOp(ctx) {
  const op = ctx.op;
  const kind = ctx.kind || OP_KINDS[op] || 'act';
  const args = ctx.args || {};
  const s = ctx.settings;
  const out = (r) => ({ kind, ...r });

  if (op === 'batch') {
    let worst = ALLOW;
    const sub = Array.isArray(args.ops) ? args.ops : [];
    for (const o of sub) {
      const name = o?.op;
      const r = classifyOp({ ...ctx, op: name, kind: undefined, args: o?.args ?? o ?? {}, element: undefined });
      if (r.verdict === 'deny') return out({ ...r, why: `${name}: ${r.why}` });
      if (r.verdict === 'confirm' && worst.verdict !== 'confirm') worst = { ...r, why: `${name}: ${r.why}` };
    }
    return out(worst);
  }

  // 1. Where the tab is now.
  if (ctx.url) {
    const here = resolveSite(s, ctx.url);
    const host = hostOf(ctx.url) || String(ctx.url).slice(0, 40);
    if (here.level === 'block' && !LEAVE_OK.has(op) && !(kind === 'nav')) {
      return out(result('deny', 'blocked-site', `${host}: ${here.why || 'blocked'}`, {
        hint: here.cls === 'internal' || here.cls === 'webstore'
          ? 'Browser pages cannot be read or controlled. Open a normal web page.'
          : 'Nimbus does not touch this site. You can change it in Nimbus site settings.',
      }));
    }
    if (here.level === 'readonly' && (kind === 'act' || kind === 'sensitive') && !SAFE_ON_READONLY.has(op)) {
      return out(result('deny', 'readonly-site', `${host} is read only for Nimbus (${here.why || 'by your settings'})`, {
        code: 'site_readonly',
        hint: 'Nimbus can read and scroll this page. Do the click or typing yourself, or allow the site in Nimbus site settings.',
      }));
    }
  }

  // 2. Where the op is going.
  const dest = targetUrl(args);
  if (op !== 'wait_for') {   // wait_for's `url` is a pattern to wait for, not an address to open
    const worst = { deny: null, confirm: null };
    for (const d of targetUrls(args)) {
      let r = checkTargetUrl(d, ctx);
      // A read op that fetches an address (pdf_text) may go anywhere that is not blocked, local or a script: asking
      // the user about every new site would make reading useless.
      if (r && kind === 'read' && r.verdict === 'confirm' && r.rule !== 'file-url') r = null;
      if (!r) continue;
      const slot = worst[r.verdict];
      if (slot === null) worst[r.verdict] = { r, d };
    }
    const hit = worst.deny || worst.confirm;
    if (hit) return out({ ...hit.r, summary: hit.r.summary || `Open ${String(hit.d).slice(0, 120)}` });
  }

  const el = ctx.element || null;
  const label = labelOf(args, el);
  const lowerKeys = lc(args.keys ?? args.key);

  // 3. Credentials: Nimbus never types passwords, card numbers or one-time codes.
  if (op === 'type' || op === 'fill_form' || op === 'key' || op === 'select') {
    if (op === 'type' && (isCredentialElement(el) || (el && credentialByName(el.name) && /password|card|cvv|cvc|otp|one.time/i.test(el.name)))) {
      return out(result('deny', 'credential-field', 'that field takes a password, card or one-time code', {
        hint: 'Nimbus never types credentials. Ask the user to type it themselves.',
      }));
    }
    if (op === 'type' && looksLikeCardNumber(args.text ?? args.value)) {
      return out(result('deny', 'card-number', 'that text looks like a card number', { hint: 'Nimbus never types card numbers.' }));
    }
    if (op === 'fill_form') {
      const fields = Array.isArray(args.fields) ? args.fields : Array.isArray(args.values) ? args.values : args.profile && typeof args.profile === 'object' ? Object.keys(args.profile).map((k) => ({ name: k })) : [];
      const bad = fields.find((f) => isCredentialElement(f) || credentialByName(f?.name ?? f?.label ?? f?.key) || looksLikeCardNumber(f?.value));
      if (bad) {
        return out(result('deny', 'credential-field', `the form includes a credential field (${String(bad.name ?? bad.label ?? bad.key ?? 'card number').slice(0, 40)})`, {
          hint: 'Nimbus never fills passwords, card numbers or one-time codes. Remove that field and let the user type it.',
        }));
      }
    }
  }
  // Paste into a credential field is typing a credential too.
  if (op === 'key' && /(?:ctrl|cmd|meta)\+v$/.test(lowerKeys) && isCredentialElement(el)) {
    return out(result('deny', 'credential-field', 'pasting into a password or card field', { hint: 'Nimbus never types credentials.' }));
  }

  // 4. Confirmation for sensitive actions.
  const needs = (rule, why, summary) => out(result('confirm', rule, why, { summary: summary || `${op}${label ? ` "${label}"` : ''}` }));

  if (op === 'download') {
    const name = String(args.filename || dest || '').slice(0, 120);
    return needs(EXEC_EXT.test(String(args.filename || dest || '')) ? 'download-executable' : 'download',
      EXEC_EXT.test(String(args.filename || dest || '')) ? 'downloads a program or script file' : 'downloads a file', `Download ${name || 'a file'}`);
  }
  if (op === 'fill_form') return needs('fill-form', 'fills in a form with your saved details', 'Fill in the form with your saved details');
  if (op === 'upload_set') return needs('upload', 'sends a file from this computer to the page', `Upload ${String(args.name || args.path || 'a file').slice(0, 80)}`);

  if (op === 'click' || op === 'click_selector' || (op === 'key' && ENTER_KEYS.test(lowerKeys))) {
    const url = ctx.url || '';
    const isKey = op === 'key';
    if (!isKey && BUY.test(label)) return needs('purchase', 'looks like a purchase or payment');
    if (isKey && CHECKOUT_URL.test(url)) return needs('purchase', 'presses Enter on a checkout page', 'Press Enter on a checkout page');
    if (!isKey && DELETE.test(label)) return needs('delete', 'deletes or cancels something');
    if (!isKey && SIGNUP.test(label)) return needs('account-creation', 'creates an account');
    if (SIGNUP_URL.test(url) && (isKey || SEND.test(label) || /\b(?:continue|next|create|finish|done)\b/i.test(label)) && (el?.inForm || isKey)) {
      return needs('account-creation', 'submits a sign up form', 'Submit a sign up form');
    }
    if (!isKey && GRANT.test(label)) return needs('grant-access', 'gives an app access to your account');
    if (!isKey && SEND.test(label)) return needs('send', 'sends or posts something');
    if (isKey && MESSAGE_FIELD.test(el?.name || '')) return needs('send', 'presses Enter in a message or comment box', 'Press Enter in a message box');
    if (!isKey && el?.formAction && el.inForm && /(?:checkout|payment|charge|order|donate)/i.test(el.formAction)) return needs('purchase', 'submits a payment form');
    if (!isKey && el?.href && ctx.strictNewSite?.(el.href)) return needs('new-site', 'follows a link to a site you are not on', `Follow link to ${hostOf(el.href)}`);
    if (isKey && s.mode === 'strict' && el?.inForm) return needs('strict-enter', 'strict mode: submits a form with Enter', 'Press Enter in a form');
  }
  if (op === 'type' && args.enter) {
    if (CHECKOUT_URL.test(ctx.url || '')) return needs('purchase', 'submits a field on a checkout page', 'Type and press Enter on a checkout page');
    if (MESSAGE_FIELD.test(el?.name || '')) return needs('send', 'presses Enter in a message or comment box', 'Type and press Enter in a message box');
    if (s.mode === 'strict' && el?.inForm) return needs('strict-enter', 'strict mode: submits a form with Enter', 'Type and press Enter in a form');
  }
  if (op === 'drag' && DELETE.test(String(args.to_label || args.target_label || ''))) return needs('delete', 'drags something to the trash');

  return out(ALLOW);
}

export { checkTargetUrl };
