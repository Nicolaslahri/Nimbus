import test from 'node:test';
import assert from 'node:assert/strict';
import { send, api } from '../../src/ui/api.js';
import { MSG_UI, CMD } from '../../src/ui/messages.js';

const rt = (impl) => ({ lastError: null, sendMessage: impl });

test('send wraps message and returns reply', async () => {
  let seen;
  const r = await send(CMD.PAIR, { code: 'ABC123' }, { runtime: rt((m, cb) => { seen = m; cb({ ok: true, x: 1 }); }) });
  assert.deepEqual(seen, { type: MSG_UI, cmd: 'pair', code: 'ABC123' });
  assert.deepEqual(r, { ok: true, x: 1 });
});
test('error replies pass through', async () => {
  const r = await send('x', {}, { runtime: rt((m, cb) => cb({ ok: false, error: { code: 'bad_args', message: 'no' } })) });
  assert.equal(r.ok, false); assert.equal(r.error.code, 'bad_args');
});
test('no runtime, lastError, empty reply, throw, timeout never reject', async () => {
  assert.equal((await send('x', {}, { runtime: null })).error.code, 'no_runtime');
  const r1 = { lastError: { message: 'Receiving end does not exist.' }, sendMessage: (m, cb) => cb(undefined) };
  assert.equal((await send('x', {}, { runtime: r1 })).error.code, 'no_worker');
  assert.equal((await send('x', {}, { runtime: rt((m, cb) => cb(undefined)) })).error.code, 'no_reply');
  assert.equal((await send('x', {}, { runtime: rt(() => { throw new Error('boom'); }) })).error.code, 'no_worker');
  assert.equal((await send('x', {}, { timeout: 20, runtime: rt(() => {}) })).error.code, 'timeout');
});
test('api exposes every command', () => {
  for (const k of ['status','pair','unpair','connect','disconnect','stop','siteGet','siteSet','settingsGet','settingsSet','filesChanged']) assert.equal(typeof api[k], 'function');
});
