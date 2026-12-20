// The live words under Listening: a looping preview shows once (live 2026-12-21).
const test = require('node:test'); const assert = require('node:assert');
const fs = require('fs'); const vm = require('vm'); const path = require('path');
const src = fs.readFileSync(path.join(__dirname, '../../shell/bloom/PartialText.js'), 'utf8').replace(/^\.pragma.*$/m, '');
const ctx = {}; vm.createContext(ctx); vm.runInContext(src, ctx);
test('a looping preview collapses to one copy', () => {
  assert.strictEqual(ctx.clean('bby Wow YouTube channel '.repeat(14)), 'bby Wow YouTube channel');
  assert.strictEqual(ctx.clean('you you you you you'), 'you');
});
test('real speech is kept', () => {
  assert.strictEqual(ctx.clean('stop stop stop'), 'stop stop stop');
  assert.strictEqual(ctx.clean('order milk from Blinkit'), 'order milk from Blinkit');
});
test('long text keeps the end', () => {
  const s = Array.from({ length: 60 }, (_, i) => 'w' + i).join(' ');
  const out = ctx.clean(s);
  assert.ok(out.length <= 141 && out.startsWith('…') && out.endsWith('w59'));
});
