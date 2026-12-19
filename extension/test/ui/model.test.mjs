import test from 'node:test';
import assert from 'node:assert/strict';
import * as m from '../../src/ui/model.js';

test('statusView maps every state and falls back to offline', () => {
  for (const s of ['unpaired','offline','connecting','connected','auth_failed','replaced','paused']) assert.equal(m.statusView({ state: s }).state, s);
  assert.equal(m.statusView(null).state, 'offline');
  assert.equal(m.statusView({ state: 'wat' }).state, 'offline');
});
test('statusView flags', () => {
  assert.ok(m.statusView({ state: 'unpaired' }).showPair);
  assert.ok(!m.statusView({ state: 'connected' }).showPair);
  assert.ok(m.statusView({ state: 'connected' }).canPause);
  assert.ok(m.statusView({ state: 'offline' }).canConnect);
  assert.ok(m.statusView({ state: 'connected', paired: true }).canUnpair);
  assert.equal(m.statusView({ state: 'offline', lastError: 'ECONNREFUSED' }).detail, 'ECONNREFUSED');
});
test('taskView', () => {
  assert.equal(m.taskView(null), null);
  const t = m.taskView({ label: 'Book flight', steps: [1,2,3,4,5,6], progress: 2 });
  assert.equal(t.steps.length, 4); assert.equal(t.pct, 1);
  assert.equal(m.taskView({}).pct, null);
});
test('parseSite', () => {
  assert.deepEqual(m.parseSite('https://mail.example.com/x?y=1'), { origin: 'https://mail.example.com', host: 'mail.example.com', restricted: false, reason: '' });
  assert.ok(m.parseSite('chrome://settings').restricted);
  assert.ok(m.parseSite('about:blank').restricted);
  assert.ok(m.parseSite('').restricted);
  assert.ok(m.parseSite('chrome-extension://abc/x.html').restricted);
  assert.equal(m.parseSite('file:///tmp/a.html').restricted, false);
});
test('normalizeHostPattern', () => {
  assert.equal(m.normalizeHostPattern(' Example.COM '), 'example.com');
  assert.equal(m.normalizeHostPattern('https://Bank.com:8443/login?x'), 'bank.com');
  assert.equal(m.normalizeHostPattern('*.bank.com'), '*.bank.com');
  assert.equal(m.normalizeHostPattern('not a host'), null);
  assert.equal(m.normalizeHostPattern('-bad-.com'), null);
  assert.equal(m.normalizeHostPattern('javascript:alert(1)'), null);
  assert.equal(m.normalizeHostPattern(''), null);
});
test('parseHostList dedupes and reports invalid', () => {
  const r = m.parseHostList('a.com\nA.com, *.b.com;;  bad_host');
  assert.deepEqual(r.list, ['a.com', '*.b.com']); assert.deepEqual(r.invalid, ['bad_host']);
});
test('hostMatches', () => {
  assert.ok(m.hostMatches('*.b.com', 'b.com')); assert.ok(m.hostMatches('*.b.com', 'x.y.b.com'));
  assert.ok(!m.hostMatches('*.b.com', 'evilb.com')); assert.ok(m.hostMatches('a.com', 'A.com')); assert.ok(!m.hostMatches('a.com', 'x.a.com'));
});
test('validatePort', () => {
  assert.deepEqual(m.validatePort('8777'), { ok: true, port: 8777 });
  for (const bad of ['80', '70000', 'abc', '', '87.5']) assert.equal(m.validatePort(bad).ok, false);
});
test('normalizePairingCode', () => {
  assert.deepEqual(m.normalizePairingCode(' ab12-cd34 '), { ok: true, code: 'AB12CD34' });
  assert.equal(m.normalizePairingCode('x').ok, false);
  assert.equal(m.normalizePairingCode('<script>').ok, false);
});
test('sanitizeProfile keeps only known fields, trims, drops secrets', () => {
  const p = m.sanitizeProfile({ email: ' a@b.c ', password: 'x', cardNumber: '4111', city: '', fullName: 'N'.repeat(500) });
  assert.deepEqual(Object.keys(p).sort(), ['email', 'fullName']); assert.equal(p.email, 'a@b.c'); assert.equal(p.fullName.length, 200);
});
test('file limits', () => {
  assert.ok(m.checkFileAdd({ name: 'a', size: 5 }, []).ok);
  assert.ok(!m.checkFileAdd({ name: 'a', size: m.MAX_FILE_BYTES + 1 }, []).ok);
  assert.ok(!m.checkFileAdd({ name: 'a', size: 0 }, []).ok);
  assert.ok(!m.checkFileAdd({ name: 'a', size: 1 }, new Array(m.MAX_FILES)).ok);
  assert.ok(!m.checkFileAdd(null, []).ok);
  assert.equal(m.formatBytes(1536), '1.5 KB'); assert.equal(m.formatBytes(5 * 1048576), '5.0 MB');
});
