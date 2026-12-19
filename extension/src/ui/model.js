// Pure view-model logic (no DOM, no chrome.*): unit-testable in node.

export const DEFAULT_PORT = 8777;

const STATE_VIEW = {
  unpaired:    { tone: 'warn', label: 'Not paired',   detail: 'Enter the pairing code shown by Nimbus on your computer.' },
  offline:     { tone: 'err',  label: 'Nimbus is not running', detail: 'Start Nimbus on this computer. Reconnecting automatically.' },
  connecting:  { tone: 'busy', label: 'Connecting',   detail: 'Looking for Nimbus on this computer.' },
  connected:   { tone: 'ok',   label: 'Connected',    detail: 'Nimbus can use this browser when you ask.' },
  auth_failed: { tone: 'err',  label: 'Pairing code rejected', detail: 'Get a fresh code from Nimbus and pair again.' },
  replaced:    { tone: 'warn', label: 'Connected elsewhere',   detail: 'Another Nimbus window took over this connection.' },
  paused:      { tone: 'warn', label: 'Paused',       detail: 'Nimbus is disconnected from this browser.' },
};

export function statusView(status) {
  const s = status && STATE_VIEW[status.state] ? status.state : 'offline';
  const base = STATE_VIEW[s];
  const view = { state: s, tone: base.tone, label: base.label, detail: base.detail };
  if (status && status.lastError && (s === 'offline' || s === 'auth_failed')) view.detail = String(status.lastError);
  view.showPair = s === 'unpaired' || s === 'auth_failed';
  view.canConnect = s === 'offline' || s === 'paused' || s === 'replaced' || s === 'auth_failed';
  view.canPause = s === 'connected' || s === 'connecting';
  view.canUnpair = !!(status && status.paired);
  return view;
}

export function taskView(task) {
  if (!task) return null;
  const steps = Array.isArray(task.steps) ? task.steps.slice(-4) : [];
  const pct = Number.isFinite(task.progress) ? Math.max(0, Math.min(1, task.progress)) : null;
  return { label: String(task.label || 'Working in your browser'), steps, pct, tab: task.tabTitle ? String(task.tabTitle) : '' };
}

const SITE_MODE_LABELS = {
  allow: { label: 'Allowed', desc: 'Nimbus can read and act on this site.' },
  ask: { label: 'Ask first', desc: 'Nimbus asks before each action here.' },
  readonly: { label: 'Read only', desc: 'Nimbus can read this site but not click or type.' },
  blocked: { label: 'Blocked', desc: 'Nimbus cannot see or touch this site.' },
};
export function siteModeLabel(mode) { return (SITE_MODE_LABELS[mode] || SITE_MODE_LABELS.ask); }

/** Reduce a tab URL to {origin, host, restricted, reason}. */
export function parseSite(url) {
  let u;
  try { u = new URL(String(url)); } catch { return { origin: '', host: '', restricted: true, reason: 'No page' }; }
  if (u.protocol === 'http:' || u.protocol === 'https:') return { origin: u.origin, host: u.hostname, restricted: false, reason: '' };
  if (u.protocol === 'file:') return { origin: 'file://', host: 'Local file', restricted: false, reason: '' };
  if (/^chrome-extension:$/.test(u.protocol)) return { origin: u.origin, host: 'Extension page', restricted: true, reason: 'Browsers do not let extensions control other extensions.' };
  return { origin: '', host: u.protocol.replace(':', '') + ' page', restricted: true, reason: 'This browser page cannot be controlled by extensions.' };
}

/** Normalise user-typed blocklist entries: "Example.com", "https://x.com/path", "*.bank.com". Returns host pattern or null. */
export function normalizeHostPattern(input) {
  let s = String(input || '').trim().toLowerCase();
  if (!s) return null;
  if (/^[a-z][a-z0-9+.-]*:\/\//.test(s)) { try { s = new URL(s).hostname; } catch { return null; } }
  s = s.replace(/[\/?#].*$/, '').replace(/:\d+$/, '');
  let wild = false;
  if (s.startsWith('*.')) { wild = true; s = s.slice(2); }
  if (!/^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$/.test(s) && s !== 'localhost') return null;
  return wild ? '*.' + s : s;
}

export function parseHostList(text) {
  const out = []; const bad = [];
  for (const raw of String(text || '').split(/[\s,;]+/)) {
    if (!raw) continue;
    const n = normalizeHostPattern(raw);
    if (n) { if (!out.includes(n)) out.push(n); } else bad.push(raw);
  }
  return { list: out, invalid: bad };
}

export function hostMatches(pattern, host) {
  host = String(host || '').toLowerCase();
  if (pattern.startsWith('*.')) { const b = pattern.slice(2); return host === b || host.endsWith('.' + b); }
  return host === pattern;
}

export function validatePort(v) {
  const n = Number(String(v).trim());
  if (!Number.isInteger(n) || n < 1024 || n > 65535) return { ok: false, error: 'Use a port between 1024 and 65535.' };
  return { ok: true, port: n };
}

export function normalizePairingCode(v) {
  const s = String(v || '').replace(/[\s-]+/g, '').toUpperCase();
  if (!/^[A-Z0-9]{6,64}$/.test(s)) return { ok: false, error: 'Paste the code exactly as Nimbus shows it.' };
  return { ok: true, code: s };
}

export const PROFILE_FIELDS = [
  { key: 'fullName', label: 'Full name', autocomplete: 'name' },
  { key: 'email', label: 'Email', autocomplete: 'email', type: 'email' },
  { key: 'phone', label: 'Phone', autocomplete: 'tel', type: 'tel' },
  { key: 'address1', label: 'Address line 1', autocomplete: 'address-line1' },
  { key: 'address2', label: 'Address line 2', autocomplete: 'address-line2' },
  { key: 'city', label: 'City', autocomplete: 'address-level2' },
  { key: 'region', label: 'State or region', autocomplete: 'address-level1' },
  { key: 'postal', label: 'Postal code', autocomplete: 'postal-code' },
  { key: 'country', label: 'Country', autocomplete: 'country-name' },
  { key: 'company', label: 'Company', autocomplete: 'organization' },
];
// Never collected: passwords, card numbers, government IDs. Anything else is dropped.
const PROFILE_KEYS = new Set(PROFILE_FIELDS.map((f) => f.key));
export function sanitizeProfile(p) {
  const out = {};
  for (const [k, v] of Object.entries(p || {})) if (PROFILE_KEYS.has(k)) { const s = String(v == null ? '' : v).trim().slice(0, 200); if (s) out[k] = s; }
  return out;
}

export const MAX_FILE_BYTES = 10 * 1024 * 1024;
export const MAX_FILES = 20;
export function formatBytes(n) {
  n = Number(n) || 0;
  if (n < 1024) return n + ' B';
  if (n < 1024 * 1024) return (n / 1024).toFixed(n < 10240 ? 1 : 0) + ' KB';
  return (n / 1048576).toFixed(1) + ' MB';
}
export function checkFileAdd(file, existing) {
  if (!file) return { ok: false, error: 'No file chosen.' };
  if ((existing || []).length >= MAX_FILES) return { ok: false, error: 'File store is full (' + MAX_FILES + ' files). Remove one first.' };
  if (file.size > MAX_FILE_BYTES) return { ok: false, error: file.name + ' is larger than ' + formatBytes(MAX_FILE_BYTES) + '.' };
  if (file.size === 0) return { ok: false, error: file.name + ' is empty.' };
  return { ok: true };
}
