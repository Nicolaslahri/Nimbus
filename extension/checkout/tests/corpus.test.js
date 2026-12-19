'use strict';
// Runs the observer over every HTML fixture of the shared corpus and reports observation accuracy.
// Fixtures are APPROXIMATE (not copies of live sites): this is regression coverage, not ground truth.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('fs');
const path = require('path');
const { load, CORPUS } = require('./helpers');

function walk(dir, out) {
  for (const f of fs.readdirSync(dir)) {
    const p = path.join(dir, f);
    if (fs.statSync(p).isDirectory()) walk(p, out); else if (p.endsWith('.html')) out.push(p);
  }
  return out;
}
const files = fs.existsSync(CORPUS) ? walk(CORPUS, []).sort() : [];

function fieldsOf(htmlPath) {
  const jp = htmlPath.replace(/\.html$/, '.json');
  if (!fs.existsSync(jp)) return [];
  try { const j = JSON.parse(fs.readFileSync(jp, 'utf8')); return Array.isArray(j.fields) ? j.fields : []; } catch (e) { return []; }
}

function resolveSel(t, sel) {
  const parts = String(sel).split('>>>').map((s) => s.trim()).filter(Boolean);
  let root = t.doc, el = null;
  for (let i = 0; i < parts.length; i++) {
    try { el = root.querySelector(parts[i]); } catch (e) { return null; }
    if (!el) return null;
    if (i < parts.length - 1) { root = el.shadowRoot || (t.deps.openOrClosedShadowRoot && t.deps.openOrClosedShadowRoot(el)); if (!root) return null; }
  }
  return el;
}

const CANARY = 'ZZCANARY-4412';
test('corpus: ' + files.length + ' fixtures loaded', () => { assert.ok(files.length >= 200, 'corpus copy missing at ' + CORPUS); });

test('corpus: observer recall, hidden-value safety, OTP/password hints, frames', () => {
  const stat = { files: 0, errors: [], selectors: 0, resolvable: 0, emitted: 0, otpExpected: 0, otpHit: 0, pwExpected: 0, pwHit: 0, leaks: [], frames: 0, nodes: 0, shadowFiles: 0, closedSeen: 0, missed: [] };
  for (const f of files) {
    const html = fs.readFileSync(f, 'utf8');
    let t;
    try { t = load(html, { scripts: true, closedShadow: true }); } catch (e) { stat.errors.push(f + ': load ' + e.message); continue; }
    stat.files++;
    const fields = fieldsOf(f);
    // seed canary values everywhere a value could live
    const all = [];
    (function collect(root) { for (const el of root.querySelectorAll('*')) { all.push(el); const sr = el.shadowRoot || (t.deps.openOrClosedShadowRoot && t.deps.openOrClosedShadowRoot(el)); if (sr) collect(sr); } })(t.doc);
    for (const el of all) {
      if (el.tagName === 'INPUT' && !['checkbox', 'radio', 'file', 'button', 'submit', 'hidden', 'image', 'reset'].includes((el.getAttribute('type') || 'text').toLowerCase())) {
        try { Object.getOwnPropertyDescriptor(t.w.HTMLInputElement.prototype, 'value').set.call(el, CANARY); } catch (e) { /* e.g. type=date */ }
      } else if (el.tagName === 'TEXTAREA') el.value = CANARY;
    }
    let g;
    try { g = t.observe(); } catch (e) { stat.errors.push(f + ': observe ' + e.message); continue; }
    stat.nodes += g.nodes.length; stat.frames += g.frames.length;
    if (g.shadow_roots) stat.shadowFiles++;
    stat.closedSeen += g.closed_shadow_roots;
    if (JSON.stringify(g).includes(CANARY)) stat.leaks.push(f);
    const nidToEl = new Map(g.nodes.map((n) => [n.nid, t.engine.observer.resolve(n.nid)]));
    const emittedEls = new Set(nidToEl.values());
    for (const fld of fields) {
      stat.selectors++;
      const el = resolveSel(t, fld.selector);
      if (!el) continue;
      stat.resolvable++;
      if (emittedEls.has(el)) stat.emitted++; else stat.missed.push(path.relative(CORPUS, f) + ' ' + fld.selector);
      const sem = String(fld.semantic || '');
      const node = g.nodes.find((n) => nidToEl.get(n.nid) === el);
      if (/otp|one.?time/i.test(sem) && !/cvv/i.test(sem) && node) { stat.otpExpected++; if (node.otp_hint) stat.otpHit++; }
      if (/password/i.test(sem) && !/otp/i.test(sem) && node && node.input_type === 'password') { stat.pwExpected++; if (node.is_password) stat.pwHit++; }
    }
    // every page with 4+ maxlength=1 inputs must produce an OTP box group
    const boxes = [...all].filter((e) => e.tagName === 'INPUT' && e.getAttribute('maxlength') === '1').length;
    if (boxes >= 4 && boxes <= 10 && !g.groups.some((x) => x.kind === 'otp')) stat.errors.push(f + ': OTP boxes not grouped');
  }
  const pct = (a, b) => (b ? Math.round((1000 * a) / b) / 10 : 100);
  const report = {
    fixtures: stat.files, nodes: stat.nodes, frames: stat.frames, pages_with_shadow: stat.shadowFiles, closed_roots_seen: stat.closedSeen,
    selectors_total: stat.selectors, selectors_resolvable: stat.resolvable, observation_recall_pct: pct(stat.emitted, stat.resolvable),
    otp_hint_pct: pct(stat.otpHit, stat.otpExpected), password_flag_pct: pct(stat.pwHit, stat.pwExpected),
    leaks: stat.leaks.length, errors: stat.errors.length,
  };
  console.log('CORPUS_REPORT ' + JSON.stringify(report));
  if (stat.missed.length) console.log('CORPUS_MISSED (first 15): ' + stat.missed.slice(0, 15).join(' | '));
  if (stat.errors.length) console.log('CORPUS_ERRORS: ' + stat.errors.slice(0, 10).join(' | '));
  assert.equal(stat.leaks.length, 0, 'value canary leaked in: ' + stat.leaks.slice(0, 5).join(', '));
  assert.equal(stat.errors.length, 0, stat.errors.slice(0, 5).join('; '));
  assert.ok(stat.resolvable / Math.max(1, stat.selectors) >= 0.8, 'selector resolution too low');
  assert.ok(stat.emitted / Math.max(1, stat.resolvable) >= 0.97, 'observation recall below 97%');
  assert.ok(stat.otpHit / Math.max(1, stat.otpExpected) >= 0.9, 'OTP hint accuracy below 90%');
  assert.equal(stat.pwHit, stat.pwExpected, 'password fields must always be flagged');
});

test('corpus: spot checks on known hard fixtures', () => {
  const rel = (p) => path.join(CORPUS, p);
  const spot = (p, opts) => { const t = load(fs.readFileSync(rel(p), 'utf8'), Object.assign({ scripts: true, closedShadow: true }, opts)); return { t, g: t.observe() }; };
  if (fs.existsSync(rel('5/shadow-dom/web-component-card.html'))) {
    const { g } = spot('5/shadow-dom/web-component-card.html');
    assert.ok(g.nodes.some((n) => n.in_shadow && n.autocomplete.includes('cc-number')), 'open shadow card number');
    assert.ok(g.nodes.some((n) => n.in_shadow && n.is_password), 'shadow cvv flagged as password');
    assert.equal(g.closed_shadow_roots, 1);
  }
  if (fs.existsSync(rel('5/otp-widgets/six-boxes.html'))) {
    const { g } = spot('5/otp-widgets/six-boxes.html');
    const grp = g.groups.find((x) => x.kind === 'otp');
    assert.ok(grp && grp.layout === 'boxes' && grp.nids.length === 6);
    assert.ok(g.nodes.some((n) => n.kind === 'button' && /verify/i.test(n.label) && n.disabled));
  }
  if (fs.existsSync(rel('5/otp-widgets/hindi-phone.html'))) {
    const { g } = spot('5/otp-widgets/hindi-phone.html');
    const ph = g.nodes.find((n) => n.input_type === 'tel');
    assert.equal(ph.label, 'मोबाइल नंबर'); assert.equal(ph.otp_hint, null);
    assert.ok(g.nodes.some((n) => n.kind === 'button' && n.label.includes('OTP')));
  }
  if (fs.existsSync(rel('5/address-forms/hindi.html'))) {
    const { g } = spot('5/address-forms/hindi.html');
    const fs2 = g.nodes.filter((n) => n.kind === 'field');
    assert.ok(fs2.length >= 5 && fs2.every((n) => n.label && /[ऀ-ॿ]/.test(n.label)), 'Hindi labels recovered for opaque names a-e');
  }
});
