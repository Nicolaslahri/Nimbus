import test from 'node:test';
import assert from 'node:assert/strict';
import { classify, siteOf } from '../../src/safety/classes.js';
import { createStore, resolveSite, DEFAULTS, KEY } from '../../src/safety/store.js';

const fakeArea = (init = {}) => {
  const data = { ...init };
  return { data, async get(k) { return k in data ? { [k]: data[k] } : {}; }, async set(o) { Object.assign(data, o); } };
};

test('default classes', () => {
  const cases = [
    ['https://vault.bitwarden.com/#/vault', 'password_manager', 'block'],
    ['https://my.1password.com/', 'password_manager', 'block'],
    ['https://vaultwarden.home.arpa/', 'password_manager', 'block'],
    ['https://netbanking.hdfcbank.com/', 'bank', 'readonly'],
    ['https://www.chase.com/', 'bank', 'readonly'],
    ['https://secure.examplebank.com/login', 'bank', 'readonly'],
    ['https://www.paypal.com/myaccount', 'payment', 'readonly'],
    ['https://dashboard.stripe.com/', 'payment', 'readonly'],
    ['https://www.coinbase.com/', 'crypto', 'readonly'],
    ['chrome://settings', 'internal', 'block'],
    ['edge://flags', 'internal', 'block'],
    ['about:blank', 'internal', 'block'],
    ['chrome-extension://abc/popup.html', 'internal', 'block'],
    ['https://chromewebstore.google.com/detail/x', 'webstore', 'block'],
    ['https://chrome.google.com/webstore/detail/x', 'webstore', 'block'],
    ['https://chrome.google.com/other', 'normal', 'allow'],
    ['https://www.wikipedia.org/', 'normal', 'allow'],
    ['https://bankrate-notes.example.com/', 'normal', 'allow'],
  ];
  for (const [url, cls, level] of cases) {
    const c = classify(url);
    assert.equal(c.cls, cls, url);
    assert.equal(c.level, level, url);
  }
});

test('host suffix matching does not match look-alikes', () => {
  assert.equal(classify('https://notpaypal.com/').cls, 'normal');
  assert.equal(classify('https://paypal.com.evil.test/').cls, 'normal');
});

test('siteOf', () => {
  assert.equal(siteOf('a.b.example.com'), 'example.com');
  assert.equal(siteOf('www.bbc.co.uk'), 'bbc.co.uk');
});

test('store: defaults, user override, blocklist, kill switch', async () => {
  const area = fakeArea();
  const s = createStore(area);
  assert.equal((await s.resolve('https://example.com/')).level, 'allow');
  assert.equal((await s.resolve('https://www.chase.com/')).level, 'readonly');
  await s.setSite('chase.com', 'allow');
  assert.equal((await s.resolve('https://www.chase.com/')).level, 'allow');
  assert.equal((await s.resolve('https://www.chase.com/')).source, 'user');
  await s.setSite('example.com', 'block');
  assert.equal((await s.resolve('https://a.example.com/')).level, 'block');
  await s.setSite('a.example.com', 'allow');
  assert.equal((await s.resolve('https://a.example.com/')).level, 'allow'); // most specific wins
  await s.addBlock('a.example.com');
  assert.equal((await s.resolve('https://a.example.com/')).level, 'block'); // blocklist beats allow
  await s.removeBlock('a.example.com');
  await s.setSite('example.com', null);
  assert.equal((await s.resolve('https://b.example.com/')).level, 'allow');
  assert.ok(area.data[KEY]);
  await s.update({ enabled: false });
  assert.equal((await s.resolve('https://b.example.com/')).level, 'block');
});

test('store: internal pages cannot be unlocked by a user rule', async () => {
  const s = createStore(fakeArea());
  await s.setSite('chromewebstore.google.com', 'allow');
  assert.equal((await s.resolve('https://chromewebstore.google.com/')).level, 'block');
  assert.equal((await s.resolve('chrome://version')).level, 'block');
});

test('store: file urls need the setting and are then read only', async () => {
  const s = createStore(fakeArea());
  assert.equal((await s.resolve('file:///etc/passwd')).level, 'block');
  await s.update({ allowFileUrls: true });
  assert.equal((await s.resolve('file:///tmp/a.html')).level, 'readonly');
});

test('store: garbage in storage falls back to defaults', async () => {
  const s = createStore(fakeArea({ [KEY]: { mode: 'weird', sites: { 'a.com': 'maybe', 'b.com': 'block' }, blocklist: [3, 'c.com'] } }));
  const v = await s.get();
  assert.equal(v.mode, DEFAULTS.mode);
  assert.deepEqual(v.sites, { 'b.com': 'block' });
  assert.deepEqual(v.blocklist, ['c.com']);
});

test('resolveSite is pure and never throws on junk', () => {
  assert.equal(resolveSite(DEFAULTS, 'not a url').level, 'block');
  assert.equal(resolveSite(DEFAULTS, undefined).level, 'block');
});
