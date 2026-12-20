import { api } from './api.js';
import { MSG_EVENT, EVT } from './messages.js';
import { statusView, taskView, parseSite, siteModeLabel, normalizePairingCode } from './model.js';
import { $, h, clear } from './dom.js';

const els = {};
let site = { origin: '', host: '', restricted: true, reason: '' };
let siteInfo = null;
let tabId = null;

function el(id) { return els[id] || (els[id] = document.getElementById(id)); }
function show(id, on) { el(id).hidden = !on; }
function flash(id, msg) { const b = el(id); b.textContent = msg || ''; b.hidden = !msg; }

export function renderStatus(status) {
  const v = statusView(status);
  const dot = el('dot'); dot.className = 'dot ' + v.tone;
  el('status-label').textContent = v.label;
  el('status-detail').textContent = v.detail;
  show('pair', v.showPair);
  show('actions', v.canConnect || v.canPause);
  show('btn-connect', v.canConnect);
  show('btn-pause', v.canPause);
  renderTask(status && status.task);
  return v;
}

export function renderTask(task) {
  const t = taskView(task);
  show('task', !!t);
  if (!t) return;
  el('task-label').textContent = t.label;
  show('task-meter', t.pct != null);
  if (t.pct != null) el('task-bar').style.width = Math.round(t.pct * 100) + '%';
  const ul = clear(el('task-steps'));
  for (const s of t.steps) ul.append(h('li', { text: String(s) }));
}

export function renderSite() {
  el('site-host').textContent = site.host || 'This page';
  const toggle = el('site-toggle');
  if (site.restricted) {
    toggle.checked = false; toggle.disabled = true;
    el('site-note').textContent = site.reason || 'Not available on this page.';
    show('site-modes', false); show('site-grant', false);
    return;
  }
  toggle.disabled = !siteInfo;
  if (!siteInfo) { el('site-note').textContent = 'Checking...'; return; }
  const mode = siteInfo.mode;
  toggle.checked = mode !== 'blocked';
  const info = siteModeLabel(mode);
  let note = info.desc;
  if (siteInfo.source === 'default' && siteInfo.reason) note = siteInfo.reason + ' ' + note;
  el('site-note').textContent = note;
  show('site-modes', true);
  for (const b of el('site-modes').querySelectorAll('[data-mode]')) b.setAttribute('aria-pressed', String(b.dataset.mode === mode));
  show('site-grant', siteInfo.granted === false && mode !== 'blocked');
}

async function loadSite() {
  if (site.restricted) return renderSite();
  const r = await api.siteGet(site.origin);
  siteInfo = r.ok ? r : null;
  flash('site-error', r.ok ? '' : r.error.message);
  renderSite();
}

async function setMode(mode) {
  flash('site-error', '');
  const r = await api.siteSet(site.origin, mode);
  if (!r.ok) { flash('site-error', r.error.message); return; }
  await loadSite();
}

async function grant() {
  // chrome.permissions.request needs a user gesture, so it must run here, not in the worker.
  flash('site-error', '');
  const perms = globalThis.chrome && chrome.permissions;
  if (!perms || !site.origin.startsWith('http')) { flash('site-error', 'Cannot request access for this page.'); return; }
  let ok = false;
  try { ok = await perms.request({ origins: [site.origin + '/*'] }); } catch (e) { flash('site-error', String(e.message || e)); return; }
  if (!ok) { flash('site-error', 'Access was not granted.'); return; }
  await api.siteSet(site.origin, siteInfo && siteInfo.mode !== 'blocked' ? siteInfo.mode : 'ask');
  await loadSite();
}

async function grantAll() {
  // One grant for every site, so Nimbus can read and click any page without asking per site (owner's choice).
  flash('site-error', '');
  const perms = globalThis.chrome && chrome.permissions;
  if (!perms) { flash('site-error', 'Cannot request access here.'); return; }
  let ok = false;
  try { ok = await perms.request({ origins: ['<all_urls>'] }); } catch (e) { flash('site-error', String(e.message || e)); return; }
  if (!ok) { flash('site-error', 'Access was not granted.'); return; }
  await loadSite();
}

async function doPair() {
  const n = normalizePairingCode(el('pair-code').value);
  if (!n.ok) return flash('pair-error', n.error);
  flash('pair-error', '');
  el('btn-pair').disabled = true;
  const r = await api.pair(n.code);
  el('btn-pair').disabled = false;
  if (!r.ok) return flash('pair-error', r.error.message);
  el('pair-code').value = '';
  refresh();
}

async function refresh() {
  const r = await api.status();
  if (!r.ok) {
    renderStatus({ state: 'offline', lastError: r.error.message });
    return;
  }
  renderStatus(r);
}

async function init() {
  try {
    const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
    if (tabs[0]) { tabId = tabs[0].id; site = parseSite(tabs[0].url || ''); }
  } catch { /* popup opened outside a window */ }
  el('btn-options').addEventListener('click', () => { chrome.runtime.openOptionsPage(); window.close(); });
  el('btn-pair').addEventListener('click', doPair);
  el('pair-code').addEventListener('keydown', (e) => { if (e.key === 'Enter') doPair(); });
  el('btn-connect').addEventListener('click', async () => { await api.connect(); refresh(); });
  el('btn-pause').addEventListener('click', async () => { await api.disconnect(); refresh(); });
  el('btn-stop').addEventListener('click', async () => { const r = await api.stop(); if (!r.ok) flash('site-error', r.error.message); refresh(); });
  el('site-toggle').addEventListener('change', (e) => setMode(e.target.checked ? 'ask' : 'blocked'));
  for (const b of el('site-modes').querySelectorAll('[data-mode]')) b.addEventListener('click', () => setMode(b.dataset.mode));
  el('btn-grant').addEventListener('click', grant);
  el('btn-grant-all').addEventListener('click', grantAll);
  chrome.runtime.onMessage.addListener((m) => {
    if (!m || m.type !== MSG_EVENT) return;
    if (m.name === EVT.STATUS) renderStatus(m.data);
    else if (m.name === EVT.TASK) renderTask(m.data);
    else if (m.name === EVT.SITE) loadSite();
  });
  renderSite();
  await Promise.all([refresh(), loadSite()]);
}

if (typeof document !== 'undefined' && document.getElementById('dot')) init();
