import test from 'node:test';
import assert from 'node:assert/strict';
import { classifyOp, looksLikeCardNumber } from '../../src/safety/policy.js';
import { DEFAULTS } from '../../src/safety/store.js';

const S = (o = {}) => ({ ...DEFAULTS, sites: {}, blocklist: [], ...o });
const run = (op, args = {}, o = {}) => classifyOp({ url: 'https://shop.example.com/p/1', ...o, op, args, settings: S(o.settings) });
const v = (r) => r.verdict;

test('table of verdicts', () => {
  const T = [
    ['state', {}, {}, 'allow'],
    ['scroll', { dy: 700 }, {}, 'allow'],
    ['click', { n: 3 }, { element: { name: 'Next page' } }, 'allow'],
    ['click', { n: 3 }, { element: { name: 'Sort by newest' } }, 'allow'],
    ['click', { n: 3 }, { element: { name: 'Order history' } }, 'allow'],
    ['click', { n: 3 }, { element: { name: 'Buy now' } }, 'confirm'],
    ['click', { n: 3 }, { element: { name: 'Place your order' } }, 'confirm'],
    ['click', { n: 3 }, { element: { name: 'Pay $20' } }, 'confirm'],
    ['click', { n: 3 }, { element: { name: 'Proceed to checkout' } }, 'confirm'],
    ['click', { n: 3 }, { element: { name: 'Send' } }, 'confirm'],
    ['click', { n: 3 }, { element: { name: 'Post comment' } }, 'confirm'],
    ['click', { n: 3 }, { element: { name: 'Delete forever' } }, 'confirm'],
    ['click', { n: 3 }, { element: { name: 'Create account' } }, 'confirm'],
    ['click', { n: 3 }, { element: { name: 'Sign up' } }, 'confirm'],
    ['click', { n: 3 }, { element: { name: 'Authorize app' } }, 'confirm'],
    ['click', { n: 3 }, { element: { name: 'Log in' } }, 'allow'],
    ['click', { label: 'Buy now' }, {}, 'confirm'],
    ['key', { keys: 'Enter' }, { url: 'https://shop.example.com/checkout/2' }, 'confirm'],
    ['key', { keys: 'Enter' }, {}, 'allow'],
    ['key', { keys: 'Enter' }, { element: { name: 'Add a comment' } }, 'confirm'],
    ['type', { n: 2, text: 'lofi', enter: true }, { element: { name: 'Search', role: 'searchbox' } }, 'allow'],
    ['type', { n: 2, text: 'ok', enter: true }, { element: { name: 'Compose mail body' } }, 'confirm'],
    ['type', { n: 2, text: 'ok' }, { element: { name: 'Message' } }, 'allow'],
    ['download', { url: 'https://x.test/a.pdf' }, {}, 'confirm'],
    ['download', { url: 'https://x.test/setup.exe' }, {}, 'confirm'],
    ['fill_form', { fields: [{ name: 'email', value: 'a@b.c' }] }, {}, 'confirm'],
    ['upload_set', { path: '/tmp/a.png' }, {}, 'confirm'],
    ['navigate', { url: 'https://example.org/' }, {}, 'allow'],
  ];
  for (const [op, args, o, want] of T) assert.equal(v(run(op, args, o)), want, `${op} ${JSON.stringify(args)} ${JSON.stringify(o.element || '')}`);
});

test('rule ids identify why', () => {
  assert.equal(run('click', {}, { element: { name: 'Buy now' } }).rule, 'purchase');
  assert.equal(run('download', { url: 'https://x.test/a.exe' }).rule, 'download-executable');
  assert.equal(run('click', {}, { element: { name: 'Sign up' } }).rule, 'account-creation');
});

test('signup page submit asks, plain page click does not', () => {
  const el = { name: 'Continue', inForm: true };
  assert.equal(v(run('click', { n: 1 }, { url: 'https://x.test/signup', element: el })), 'confirm');
  assert.equal(v(run('click', { n: 1 }, { url: 'https://x.test/blog', element: el })), 'allow');
});

test('credentials are never typed', () => {
  const pw = run('type', { n: 1, text: 'hunter2' }, { element: { type: 'password', name: 'Password' } });
  assert.equal(pw.verdict, 'deny'); assert.equal(pw.rule, 'credential-field');
  assert.equal(v(run('type', { n: 1, text: 'x' }, { element: { autocomplete: 'cc-number' } })), 'deny');
  assert.equal(v(run('type', { n: 1, text: 'x' }, { element: { autocomplete: 'one-time-code' } })), 'deny');
  assert.equal(v(run('type', { n: 1, text: '4242 4242 4242 4242' })), 'deny');
  assert.equal(v(run('type', { n: 1, text: 'order 1234 5678 9012' })), 'allow');
  assert.equal(v(run('key', { keys: 'ctrl+v' }, { element: { type: 'password' } })), 'deny');
  assert.ok(looksLikeCardNumber('card: 4111-1111-1111-1111'));
  assert.ok(!looksLikeCardNumber('call 555 123 4567'));
});

test('fill_form refuses credential fields, even with confirm', () => {
  const r = run('fill_form', { fields: [{ name: 'email', value: 'a@b.c' }, { name: 'Password', value: 'x' }], confirm: 'c_1' });
  assert.equal(r.verdict, 'deny');
  assert.equal(v(run('fill_form', { fields: [{ name: 'cvv', value: '123' }] })), 'deny');
  assert.equal(v(run('fill_form', { fields: [{ name: 'note', value: '4111111111111111' }] })), 'deny');
  assert.equal(v(run('fill_form', { fields: [{ name: 'city', value: 'Pune' }] })), 'confirm');
});

test('read-only sites: read and scroll yes, act no', () => {
  const bank = { url: 'https://netbanking.hdfcbank.com/home' };
  assert.equal(v(run('state', {}, bank)), 'allow');
  assert.equal(v(run('scroll', { dy: 300 }, bank)), 'allow');
  assert.equal(v(run('hover', { n: 1 }, bank)), 'allow');
  const c = run('click', { n: 1 }, { ...bank, element: { name: 'Next' } });
  assert.equal(c.verdict, 'deny'); assert.equal(c.code, 'site_readonly');
  assert.equal(v(run('type', { n: 1, text: 'a' }, bank)), 'deny');
  assert.equal(v(run('download', { url: 'https://x.test/a.pdf' }, bank)), 'deny');
  assert.equal(v(run('navigate', { url: 'https://example.com/' }, bank)), 'allow'); // leaving is fine
});

test('blocked sites: nothing, except leaving', () => {
  for (const url of ['https://vault.bitwarden.com/', 'chrome://settings', 'https://chromewebstore.google.com/']) {
    assert.equal(run('state', {}, { url }).verdict, 'deny', url);
    assert.equal(run('click', {}, { url }).code, 'blocked_by_policy');
    assert.equal(v(run('navigate', { url: 'https://example.com/' }, { url })), 'allow');
    assert.equal(v(run('close_tab', {}, { url })), 'allow');
  }
});

test('user can open a read only site to allow, block a site, or switch Nimbus off', () => {
  const bank = { url: 'https://www.chase.com/' };
  assert.equal(v(run('click', {}, { ...bank, settings: { sites: { 'chase.com': 'allow' } } })), 'allow');
  assert.equal(v(run('state', {}, { url: 'https://a.test/', settings: { sites: { 'a.test': 'block' } } })), 'deny');
  assert.equal(v(run('state', {}, { settings: { enabled: false } })), 'deny');
});

test('url rules', () => {
  for (const url of ['javascript:alert(1)', ' JavaScript:alert(1)', 'data:text/html,<b>x', 'vbscript:x', 'blob:https://x/1']) {
    assert.equal(run('navigate', { url }).verdict, 'deny', url);
  }
  assert.equal(run('navigate', { url: 'file:///etc/passwd' }).rule, 'file-url');
  assert.equal(v(run('navigate', { url: 'file:///tmp/a.html' }, { settings: { allowFileUrls: true } })), 'confirm');
  assert.equal(v(run('navigate', { url: 'chrome://settings' })), 'deny');
  assert.equal(v(run('navigate', { url: 'https://vault.bitwarden.com/' })), 'deny');
  assert.equal(v(run('navigate', { url: 'https://www.paypal.com/' })), 'allow'); // readonly site: viewable
  assert.equal(v(run('navigate', { url: 'https://user:pw@example.com/' })), 'confirm');
  assert.equal(v(run('download', { url: 'javascript:alert(1)' })), 'deny');
  assert.equal(v(run('tabs', { url: 'javascript:alert(1)', action: 'new' })), 'deny');
});

test('strict mode asks about new sites and Enter in forms', () => {
  const strict = { settings: { mode: 'strict' } };
  assert.equal(v(run('navigate', { url: 'https://other.org/' }, strict)), 'confirm');
  assert.equal(v(run('navigate', { url: 'https://img.example.com/' }, strict)), 'allow');
  assert.equal(v(run('navigate', { url: 'http://plain.example.net/' }, strict)), 'confirm');
  assert.equal(v(run('key', { keys: 'Enter' }, { ...strict, element: { name: 'Name', inForm: true } })), 'confirm');
  assert.equal(v(run('navigate', { url: 'https://other.org/' })), 'allow');
});

test('batch takes the worst verdict', () => {
  assert.equal(v(run('batch', { ops: [{ op: 'state' }, { op: 'scroll', args: {} }] })), 'allow');
  assert.equal(v(run('batch', { ops: [{ op: 'state' }, { op: 'download', args: { url: 'https://x.test/a.zip' } }] })), 'confirm');
  assert.equal(v(run('batch', { ops: [{ op: 'download', args: { url: 'https://x.test/a.zip' } }, { op: 'navigate', args: { url: 'javascript:1' } }] })), 'deny');
  assert.equal(v(run('batch', { ops: [{ op: 'click', args: { n: 1 } }] }, { url: 'https://www.chase.com/' })), 'deny');
});

test('registry kind beats the name table', () => {
  assert.equal(v(classifyOp({ op: 'weird', kind: 'read', args: {}, url: 'https://www.chase.com/', settings: S() })), 'allow');
  assert.equal(v(classifyOp({ op: 'weird', args: {}, url: 'https://www.chase.com/', settings: S() })), 'deny'); // unknown ops count as act
});
