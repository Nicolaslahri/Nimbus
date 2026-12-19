import { api } from './api.js';
import { statusView, validatePort, parseHostList, PROFILE_FIELDS, sanitizeProfile, formatBytes, checkFileAdd, DEFAULT_PORT } from './model.js';
import { addFile, listFiles, removeFile } from './filestore.js';
import { h, clear } from './dom.js';
import { MSG_EVENT, EVT } from './messages.js';

const $id = (id) => document.getElementById(id);
function note(id, msg, tone = 'ok') { const b = $id(id); b.className = 'banner ' + tone; b.textContent = msg || ''; b.hidden = !msg; }

// The wallet is opt-in: it needs the optional "nativeMessaging" permission, which Chrome only grants on a click here.
const WALLET_PERM = { permissions: ['nativeMessaging'] };
async function renderWallet() {
  let on = false;
  try { on = !!(chrome.permissions && await chrome.permissions.contains(WALLET_PERM)); } catch (e) { on = false; }
  $id('wallet-state').textContent = on ? 'On: Nimbus can ask your wallet app to fill a shop you sent it to.' : 'Off';
  $id('btn-wallet').textContent = on ? 'Turn off wallet' : 'Turn on wallet';
  $id('btn-wallet').className = 'btn ' + (on ? 'danger selected' : 'primary');
  return on;
}
async function toggleWallet() {
  try {
    const on = await chrome.permissions.contains(WALLET_PERM);
    const ok = on ? !(await chrome.permissions.remove(WALLET_PERM)) : await chrome.permissions.request(WALLET_PERM);
    note('wallet-msg', ok ? '' : on ? 'Could not turn it off.' : 'Chrome did not grant the permission.', ok ? 'ok' : 'err');
  } catch (e) { note('wallet-msg', String((e && e.message) || e), 'err'); }
  await renderWallet();
}

function renderProfile(values) {
  const box = clear($id('profile-fields'));
  for (const f of PROFILE_FIELDS) {
    box.append(h('label', {}, f.label,
      h('input', { class: 'input', id: 'pf-' + f.key, type: f.type || 'text', autocomplete: f.autocomplete, value: (values && values[f.key]) || '' })));
  }
}
const readProfile = () => sanitizeProfile(Object.fromEntries(PROFILE_FIELDS.map((f) => [f.key, $id('pf-' + f.key).value])));

async function renderFiles() {
  const box = clear($id('files-list'));
  let files = [];
  try { files = await listFiles(); } catch (e) { note('files-msg', 'Could not read the file store: ' + (e.message || e), 'err'); return files; }
  if (!files.length) box.append(h('div', { class: 'fine', text: 'No files yet.' }));
  for (const f of files) {
    box.append(h('div', { class: 'list-row' },
      h('div', { class: 'grow' }, h('div', { text: f.name, style: 'font-size:14px' }), h('div', { class: 'fine tnum', text: formatBytes(f.size) })),
      h('button', { class: 'btn danger', type: 'button', 'aria-label': 'Remove ' + f.name, text: 'Remove', onclick: async () => { await removeFile(f.id); await syncFiles(); } })));
  }
  return files;
}
async function syncFiles() { const files = await renderFiles(); await api.filesChanged(files); }

async function loadStatus() {
  const r = await api.status();
  const v = statusView(r.ok ? r : { state: 'offline', lastError: r.error.message });
  $id('dot').className = 'dot ' + v.tone;
  $id('status-label').textContent = v.label + (r.ok && r.daemon ? ' (Nimbus ' + r.daemon + ')' : '');
}

async function load() {
  const [s] = await Promise.all([api.settingsGet(), loadStatus()]);
  const cfg = s.ok ? s : {};
  if (!s.ok) note('conn-msg', 'Could not load settings: ' + s.error.message, 'err');
  $id('port').value = String(cfg.port || DEFAULT_PORT);
  $id('blocklist').value = (cfg.blocklist || []).join('\n');
  $id('readonly').value = (cfg.readonlyList || []).join('\n');
  renderProfile(cfg.profile);
  await renderFiles();
}

function wire() {
  $id('btn-reconnect').addEventListener('click', async () => { await api.connect(); loadStatus(); });
  $id('btn-save-port').addEventListener('click', async () => {
    const v = validatePort($id('port').value);
    if (!v.ok) return note('conn-msg', v.error, 'err');
    const r = await api.settingsSet({ port: v.port });
    note('conn-msg', r.ok ? 'Saved. Reconnecting on port ' + v.port + '.' : r.error.message, r.ok ? 'ok' : 'err');
    if (r.ok) { await api.connect(); loadStatus(); }
  });
  $id('btn-unpair').addEventListener('click', async () => {
    const r = await api.unpair();
    note('conn-msg', r.ok ? 'Pairing forgotten. Pair again from the popup.' : r.error.message, r.ok ? 'ok' : 'err');
    loadStatus();
  });
  $id('btn-save-sites').addEventListener('click', async () => {
    const b = parseHostList($id('blocklist').value), ro = parseHostList($id('readonly').value);
    const bad = [...b.invalid, ...ro.invalid];
    if (bad.length) return note('sites-msg', 'Not valid sites: ' + bad.join(', '), 'err');
    const r = await api.settingsSet({ blocklist: b.list, readonlyList: ro.list });
    if (r.ok) { $id('blocklist').value = b.list.join('\n'); $id('readonly').value = ro.list.join('\n'); }
    note('sites-msg', r.ok ? 'Saved.' : r.error.message, r.ok ? 'ok' : 'err');
  });
  $id('btn-save-profile').addEventListener('click', async () => {
    const r = await api.settingsSet({ profile: readProfile() });
    note('profile-msg', r.ok ? 'Saved.' : r.error.message, r.ok ? 'ok' : 'err');
  });
  $id('btn-clear-profile').addEventListener('click', async () => {
    const r = await api.settingsSet({ profile: {} });
    if (r.ok) renderProfile({});
    note('profile-msg', r.ok ? 'Profile cleared.' : r.error.message, r.ok ? 'ok' : 'err');
  });
  $id('btn-wallet').addEventListener('click', toggleWallet);
  renderWallet();
  $id('file-input').addEventListener('change', async (e) => {
    const file = e.target.files && e.target.files[0];
    e.target.value = '';
    const existing = await listFiles().catch(() => []);
    const chk = checkFileAdd(file, existing);
    if (!chk.ok) return note('files-msg', chk.error, 'err');
    try { await addFile(file); note('files-msg', ''); await syncFiles(); } catch (err) { note('files-msg', 'Could not store the file: ' + (err.message || err), 'err'); }
  });
  chrome.runtime.onMessage.addListener((m) => { if (m && m.type === MSG_EVENT && m.name === EVT.STATUS) loadStatus(); });
}

if (typeof document !== 'undefined' && $id('btn-save-port')) { wire(); load(); }
