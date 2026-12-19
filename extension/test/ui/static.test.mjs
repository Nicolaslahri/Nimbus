import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const dir = path.join(path.dirname(fileURLToPath(import.meta.url)), '../../src/ui');
const read = (f) => fs.readFileSync(path.join(dir, f), 'utf8');

for (const page of ['popup', 'options']) {
  test(page + ': html is CSP-safe and ids used by js exist', () => {
    const html = read(page + '.html'), js = read(page + '.js');
    assert.ok(!/<script(?![^>]*\bsrc=)/i.test(html), 'no inline script');
    assert.ok(!/\son[a-z]+=/i.test(html), 'no inline handlers');
    assert.ok(!/https?:\/\//.test(html.replace(/<!doctype[^>]*>/i, '')), 'no remote resources');
    assert.ok(html.includes(page + '.js'));
    const ids = new Set([...html.matchAll(/\sid="([^"]+)"/g)].map((m) => m[1]));
    const used = [...js.matchAll(/\b(?:el|\$id|show|flash|note)\(\s*'([\w-]+)'/g)].map((m) => m[1]);
    for (const u of used) assert.ok(ids.has(u) || /^pf-/.test(u), page + ': missing id ' + u);
  });
  test(page + ': js never uses innerHTML or eval', () => {
    const js = read(page + '.js') + read('dom.js');
    assert.ok(!/innerHTML|outerHTML|insertAdjacentHTML|eval\(|new Function/.test(js));
  });
}
test('css vars used are defined in tokens', () => {
  const tokens = read('tokens.css');
  const defined = new Set([...tokens.matchAll(/(--[\w-]+)\s*:/g)].map((m) => m[1]));
  for (const f of ['components.css', 'popup.css', 'options.css']) {
    const local = new Set([...read(f).matchAll(/(--[\w-]+)\s*:/g)].map((m) => m[1]));
    for (const m of read(f).matchAll(/var\((--[\w-]+)/g)) assert.ok(defined.has(m[1]) || local.has(m[1]), f + ' uses undefined ' + m[1]);
  }
});
test('design tokens match the Nimbus language', () => {
  const t = read('tokens.css');
  for (const hex of ['#83e4fa', '#bdaaff', '#f5f5ff', '#b0b4ce', '#ff899c', '#ffca89', '#46495d']) assert.ok(t.includes(hex), hex);
});
test('popup.js imports resolve to existing files', () => {
  for (const f of ['popup.js', 'options.js', 'api.js', 'filestore.js']) for (const m of read(f).matchAll(/from '\.\/([\w.]+)'/g)) assert.ok(fs.existsSync(path.join(dir, m[1])), f + ' -> ' + m[1]);
});
