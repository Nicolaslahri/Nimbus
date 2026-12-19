'use strict';
const test = require('node:test');
const assert = require('node:assert');
const { load, byIdent, stubChannel } = require('./helpers');

const page = (body) => '<!doctype html><html lang="en"><head><title>T</title></head><body>' + body + '</body></html>';
const nidOf = (t, id) => byIdent(t.observe(), id).nid;
const ev = (t, code) => t.w.eval(code);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ---------------------------------------------------------------- text fills
test('fill_intent: native setter, input+change+blur events, React-style value tracker not bypassed incorrectly', async () => {
  const t = load(page('<label for=q>Search</label><input id=q>'));
  ev(t, `
    window.log=[]; const el=document.getElementById('q'); let instanceSets=0;
    const nativeGet=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').get;
    Object.defineProperty(el,'value',{configurable:true,get(){return nativeGet.call(this)},set(v){instanceSets++;}});   // React installs a tracker like this
    window.instanceSets=()=>instanceSets;
    el.addEventListener('input',e=>window.log.push(['input',nativeGet.call(e.target),e.inputType]));
    el.addEventListener('change',()=>window.log.push(['change']));
    el.addEventListener('blur',()=>window.log.push(['blur']));`);
  const r = await t.perform({ op: 'fill_intent', nid: nidOf(t, 'q'), text: 'amul milk 500ml' });
  assert.equal(r.ok, true); assert.equal(r.verified, true);
  assert.equal(ev(t, 'instanceSets()'), 0, 'must use the prototype setter, not the instance tracker');
  const log = JSON.parse(JSON.stringify(ev(t, 'window.log')));
  assert.deepEqual(log.map((x) => x[0]), ['input', 'change', 'blur']);
  assert.equal(log[0][1], 'amul milk 500ml'); assert.equal(log[0][2], 'insertText');
  assert.ok(!JSON.stringify(r).includes('amul'), 'result never echoes the text');
});

test('fill_intent: textarea and contenteditable', async () => {
  const t = load(page('<textarea id=ta></textarea><div id=ce contenteditable=true></div>'));
  assert.equal((await t.perform({ op: 'fill_intent', nid: nidOf(t, 'ta'), text: 'line one' })).ok, true);
  assert.equal(t.doc.getElementById('ta').value, 'line one');
  const r = await t.perform({ op: 'fill_intent', nid: nidOf(t, 'ce'), text: 'hello' });
  assert.equal(r.ok, true); assert.equal(t.doc.getElementById('ce').textContent, 'hello');
});

test('fill_intent refusals: readonly, disabled, hidden, offscreen, secret fields, card-like, maxlength, non-text inputs', async () => {
  const t = load(page(`<input id=ro readonly><input id=dis disabled><input id=hid style="display:none"><input id=off style="position:absolute;left:-9999px">
    <input id=pw type=password><input id=cc autocomplete=cc-number><input id=cvv name=cvv><input id=otp autocomplete=one-time-code>
    <input id=ml maxlength=3><input id=ok type=checkbox><input id=ariaro aria-readonly=true><input id=plain>`));
  const code = async (id, text) => (await t.perform({ op: 'fill_intent', nid: nidOf(t, id), text: text || 'abc' })).error;
  assert.equal((await code('ro')).code, 'readonly');
  assert.equal((await code('ariaro')).code, 'readonly');
  assert.equal((await code('dis')).code, 'disabled');
  assert.equal((await code('hid')).code, 'not_visible');
  assert.equal((await code('off')).code, 'not_visible');
  for (const id of ['pw', 'cc', 'cvv', 'otp']) assert.equal((await code(id)).code, 'secret_field', id);
  assert.equal((await code('plain', '4111 1111 1111 1111')).code, 'looks_like_card');
  assert.equal((await code('ml', 'abcdef')).code, 'exceeds_maxlength');
  assert.equal((await code('ok')).code, 'not_text_field');
  assert.equal(t.doc.getElementById('ro').value, '');
});

test('fill_intent: expect_origin guards the frame', async () => {
  const t = load(page('<input id=a>'));
  const r = await t.perform({ op: 'fill_intent', nid: nidOf(t, 'a'), text: 'x', expect_origin: 'https://other.example' });
  assert.equal(r.error.code, 'origin_mismatch'); assert.equal(t.doc.getElementById('a').value, '');
});

test('document.activeElement never read by executor (fill, click, choose)', async () => {
  const t = load(page('<input id=a><button id=b>Go</button><select id=s><option>A<option>B</select>'));
  let reads = 0;
  Object.defineProperty(t.doc, 'activeElement', { get() { reads++; return null; } });
  const g = t.observe();
  await t.perform({ op: 'fill_intent', nid: byIdent(g, 'a').nid, text: 'x' });
  await t.perform({ op: 'click', nid: byIdent(g, 'b').nid });
  await t.perform({ op: 'choose', nid: byIdent(g, 's').nid, label: 'B' });
  assert.equal(reads, 0);
});

test('wrong frame, stale nid, unknown op, bad request never throw and never leak', async () => {
  const t = load(page('<input id=a>'));
  assert.equal((await t.perform({ op: 'fill_intent', nid: '3.1|html:1', text: 'x' })).error.code, 'wrong_frame');
  assert.equal((await t.perform({ op: 'fill_intent', nid: 't|html:1/body:1/div:9', text: 'x' })).error.code, 'stale_nid');
  assert.equal((await t.perform({ op: 'rm_rf' })).error.code, 'unknown_op');
  assert.equal((await t.perform({ op: 'click' })).error.code, 'bad_request');
  assert.equal((await t.perform(null)).error.code, 'unknown_op');
});

test('clear op empties a field', async () => {
  const t = load(page('<input id=a value=old>'));
  const r = await t.perform({ op: 'clear', nid: nidOf(t, 'a') });
  assert.equal(r.ok, true); assert.equal(t.doc.getElementById('a').value, '');
});

// ---------------------------------------------------------------- wallet fills
const CANARY = { 'auth.password': 'Hunter2-CANARY-PW', 'addr.pincode': '560001', 'pay.card.number': '4242424242424242', 'pay.card.cvv': '123', 'auth.otp': '999999' };
const W = (o) => Object.assign({ op: 'fill_wallet', role: 'auth.password', handle: 'login:shop', nonce: 'nonce-0001-abcd', allowed_origins: ['https://shop.example'] }, o);

test('fill_wallet: value only via the channel, written natively, never in the response, request has no value', async () => {
  const t = load(page('<label>Password <input id=pw type=password></label>'));
  const ch = stubChannel(CANARY); t.NS.wallet.setChannel(ch);
  ev(t, `window.seen=[]; document.getElementById('pw').addEventListener('input',e=>window.seen.push(e.target.value.length));`);
  const r = await t.perform(W({ nid: nidOf(t, 'pw') }));
  assert.equal(r.ok, true); assert.equal(r.verified, true); assert.equal(r.has_value, true);
  assert.equal(t.doc.getElementById('pw').value, CANARY['auth.password']);
  assert.ok(!JSON.stringify(r).includes('Hunter2'));
  assert.ok(!JSON.stringify(t.observe()).includes('Hunter2'), 'later observations do not leak it either');
  assert.equal(ch.calls.length, 1);
  assert.deepEqual(Object.keys(ch.calls[0]).sort(), ['ancestor_origins', 'frame_origin', 'handle', 'nid', 'nonce', 'role', 'top_origin']);
  assert.equal(ch.calls[0].frame_origin, 'https://shop.example');
  assert.deepEqual(JSON.parse(JSON.stringify(ev(t, 'window.seen'))), [CANARY['auth.password'].length]);
});

test('fill_wallet refuses: value in request, missing nonce/handle/role, nonce reuse, no channel, no allowed origins', async () => {
  const t = load(page('<input id=a type=password><input id=b type=password>'));
  const a = nidOf(t, 'a');
  for (const k of ['value', 'text', 'secret', 'password']) assert.equal((await t.perform(W({ nid: a, [k]: 'x' }))).error.code, 'value_in_request', k);
  assert.equal((await t.perform(W({ nid: a, nonce: 'x' }))).error.code, 'bad_request');
  assert.equal((await t.perform(W({ nid: a, handle: '' }))).error.code, 'bad_request');
  assert.equal((await t.perform(W({ nid: a, allowed_origins: [] }))).error.code, 'origin_not_bound');
  assert.equal((await t.perform(W({ nid: a }))).error.code, 'wallet_unavailable');
  t.NS.wallet.setChannel(stubChannel(CANARY));
  assert.equal((await t.perform(W({ nid: a }))).ok, true);
  assert.equal((await t.perform(W({ nid: nidOf(t, 'b') }))).error.code, 'nonce_reused');
});

test('fill_wallet: origin binding (frame, top, ancestors), PSP allowlist only for pay.* roles', async () => {
  const t = load(page('<input id=a type=password>'), { url: 'https://evil.example/login' });
  t.NS.wallet.setChannel(stubChannel(CANARY));
  let r = await t.perform(W({ nid: nidOf(t, 'a') }));
  assert.equal(r.error.code, 'origin_not_allowed'); assert.equal(t.doc.getElementById('a').value, '');

  // card field inside PSP iframe embedded in the bound merchant page
  const f = load(page('<input id=n autocomplete=cc-number>'), { url: 'https://checkout.razorpay.com/v1/frame', nonTop: true, ancestors: ['https://shop.example'] });
  const ch = stubChannel(CANARY); f.NS.wallet.setChannel(ch);
  r = await f.perform(W({ nid: nidOf(f, 'n'), role: 'pay.card.number', handle: 'card:hdfc' }));
  assert.equal(r.ok, true); assert.equal(f.doc.getElementById('n').value, CANARY['pay.card.number']);
  assert.equal(ch.calls[0].top_origin, 'https://shop.example'); assert.equal(r.frame_origin, 'https://checkout.razorpay.com');

  // same PSP frame but top-level page is NOT bound
  const bad = load(page('<input id=n autocomplete=cc-number>'), { url: 'https://checkout.razorpay.com/v1/frame', nonTop: true, ancestors: ['https://evil.example'] });
  bad.NS.wallet.setChannel(stubChannel(CANARY));
  r = await bad.perform(W({ nid: nidOf(bad, 'n'), role: 'pay.card.number' }));
  assert.equal(r.error.code, 'top_origin_not_allowed'); assert.equal(bad.doc.getElementById('n').value, '');

  // PSP allowlist does not cover login roles
  const login = load(page('<input id=n type=password>'), { url: 'https://checkout.razorpay.com/v1/frame', nonTop: true, ancestors: ['https://shop.example'] });
  login.NS.wallet.setChannel(stubChannel(CANARY));
  assert.equal((await login.perform(W({ nid: nidOf(login, 'n') }))).error.code, 'origin_not_allowed');

  // lookalike PSP host
  const look = load(page('<input id=n>'), { url: 'https://razorpay.com.evil.example/x', nonTop: true, ancestors: ['https://shop.example'] });
  look.NS.wallet.setChannel(stubChannel(CANARY));
  assert.equal((await look.perform(W({ nid: nidOf(look, 'n'), role: 'pay.card.number' }))).error.code, 'origin_not_allowed');

  // unknown top (no ancestorOrigins) in a frame
  const unk = load(page('<input id=n>'), { url: 'https://checkout.razorpay.com/v1/frame', nonTop: true });
  unk.NS.wallet.setChannel(stubChannel(CANARY));
  assert.equal((await unk.perform(W({ nid: nidOf(unk, 'n'), role: 'pay.card.number' }))).error.code, 'top_origin_unknown');
});

test('fill_wallet: user-only roles (OTP, CVV, UPI PIN, passkey, captcha) are never filled', async () => {
  const t = load(page('<input id=a>'));
  t.NS.wallet.setChannel(stubChannel(CANARY));
  let i = 0;
  for (const role of ['auth.otp', 'pay.card.cvv', 'pay.upi.pin', 'auth.passkey', 'auth.captcha', 'pay.3ds.otp']) {
    const r = await t.perform(W({ nid: nidOf(t, 'a'), role, nonce: 'nonce-user-' + i++ + '-xxxx' }));
    assert.equal(r.error.code, 'user_only_role', role);
  }
  assert.equal(t.doc.getElementById('a').value, '');
});

test('fill_wallet: readonly/hidden/disabled targets refused before the wallet is asked', async () => {
  const t = load(page('<input id=ro readonly><input id=h style="display:none"><input id=d disabled>'));
  const ch = stubChannel(CANARY); t.NS.wallet.setChannel(ch);
  let n = 0;
  for (const id of ['ro', 'h', 'd']) assert.ok((await t.perform(W({ nid: nidOf(t, id), nonce: 'nonce-t-' + n++ + '-zzzzz' }))).error);
  assert.equal(ch.calls.length, 0, 'wallet never asked for a value for a field we cannot fill');
});

test('fill_wallet: wallet refusal and thrown errors give generic codes with no detail leak', async () => {
  const t = load(page('<input id=a type=password>'));
  t.NS.wallet.setChannel(stubChannel(CANARY, { refuse: true }));
  assert.equal((await t.perform(W({ nid: nidOf(t, 'a') }))).error.code, 'wallet_refused');
  t.NS.wallet.setChannel({ async deliver() { throw new Error('Hunter2-CANARY-PW leaked in error'); } });
  const r = await t.perform(W({ nid: nidOf(t, 'a'), nonce: 'nonce-other-12345' }));
  assert.equal(r.error.code, 'wallet_refused'); assert.ok(!JSON.stringify(r).includes('Hunter2'));
});

test('fill_wallet: field replaced or hidden while waiting for the wallet -> nothing written', async () => {
  const t = load(page('<form id=f><input id=a type=password></form>'));
  const nid = nidOf(t, 'a');
  t.NS.wallet.setChannel(stubChannel(CANARY, { before: () => { t.doc.getElementById('f').innerHTML = '<input id=a type=password>'; } }));
  const r = await t.perform(W({ nid }));
  assert.equal(r.error.code, 'stale_nid');
  assert.equal(t.doc.getElementById('a').value, '');

  const t2 = load(page('<input id=a type=password>'));
  t2.NS.wallet.setChannel(stubChannel(CANARY, { before: () => { t2.doc.getElementById('a').style.display = 'none'; } }));
  assert.equal((await t2.perform(W({ nid: nidOf(t2, 'a') }))).error.code, 'not_visible');
  assert.equal(t2.doc.getElementById('a').value, '');
});

test('fill_wallet: page that removes the field on input (redirect/replace) -> field cleared, error', async () => {
  const t = load(page('<input id=a type=password>'));
  t.NS.wallet.setChannel(stubChannel(CANARY));
  const el = t.doc.getElementById('a');
  el.addEventListener('input', () => el.remove());
  const r = await t.perform(W({ nid: nidOf(t, 'a') }));
  assert.equal(r.error.code, 'post_check_failed');
  assert.equal(el.value, '', 'cleared after failed post-check');
});

test('fill_wallet: value longer than maxlength is refused, not truncated', async () => {
  const t = load(page('<input id=a maxlength=4>'));
  t.NS.wallet.setChannel(stubChannel(CANARY));
  const r = await t.perform(W({ nid: nidOf(t, 'a'), role: 'addr.pincode', nonce: 'nonce-ml-123456' }));
  assert.equal(r.error.code, 'exceeds_maxlength');
  assert.equal(t.doc.getElementById('a').value, '');
});

// ---------------------------------------------------------------- click
test('click: real event sequence, scroll, result; disabled/hidden/pointer-events refused', async () => {
  const t = load(page('<button id=b>Add</button><button id=d disabled>Nope</button><button id=h style="display:none">H</button><button id=pe style="pointer-events:none">PE</button><div aria-disabled=true role=button id=ad>X</div>'));
  ev(t, `window.seq=[]; ['pointerdown','mousedown','pointerup','mouseup','click'].forEach(t=>document.getElementById('b').addEventListener(t,()=>window.seq.push(t)));`);
  const g = t.observe();
  const r = await t.perform({ op: 'click', nid: byIdent(g, 'b').nid });
  assert.equal(r.ok, true); assert.equal(r.clicked.name, 'Add');
  assert.deepEqual(JSON.parse(JSON.stringify(ev(t, 'window.seq'))), ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']);
  assert.equal((await t.perform({ op: 'click', nid: byIdent(g, 'd').nid })).error.code, 'disabled');
  assert.equal((await t.perform({ op: 'click', nid: byIdent(g, 'h').nid })).error.code, 'not_visible');
  assert.equal((await t.perform({ op: 'click', nid: byIdent(g, 'pe').nid })).error.code, 'pointer_events_none');
  assert.equal((await t.perform({ op: 'click', nid: byIdent(g, 'ad').nid })).error.code, 'disabled');
});

test('click: pay/dispatch guard. Looks-like-pay needs final_pay + verified single-purpose token; Pay on delivery tile and Continue are fine', async () => {
  const t = load(page('<button id=pay>Pay ₹499</button><button id=po>Place order</button><button id=hi>भुगतान करें</button><button id=cont>Continue</button><button id=cod aria-pressed=false>Pay on delivery</button><button id=cod2>Pay on delivery</button>'));
  ev(t, `window.clicks=[]; document.querySelectorAll('button').forEach(b=>b.addEventListener('click',()=>window.clicks.push(b.id)));`);
  const g = t.observe();
  const click = (id, extra) => t.perform(Object.assign({ op: 'click', nid: byIdent(g, id).nid }, extra));
  for (const id of ['pay', 'po', 'hi']) assert.equal((await click(id)).error.code, 'unflagged_pay_click', id);
  assert.equal((await click('pay', { final_pay: true })).error.code, 'pay_token_required');
  const ch = stubChannel({}, { payOk: false }); t.NS.wallet.setChannel(ch);
  assert.equal((await click('pay', { final_pay: true })).error.code, 'pay_token_required', 'token missing');
  assert.equal((await click('pay', { final_pay: true, pay_token: 'tok-12345678', cart_hash: 'h1', total: 499 })).error.code, 'pay_token_invalid');
  assert.equal(JSON.parse(JSON.stringify(ev(t, 'window.clicks'))).length, 0, 'no click reached the page');
  const ch2 = stubChannel({}, { payOk: true }); t.NS.wallet.setChannel(ch2);
  const ok = await click('pay', { final_pay: true, pay_token: 'tok-12345678', cart_hash: 'h1', total: 499 });
  assert.equal(ok.ok, true); assert.equal(ok.pay_verified, true);
  assert.deepEqual(ch2.calls[0].pay, { token: 'tok-12345678', origin: 'https://shop.example', frame_origin: 'https://shop.example', cart_hash: 'h1', total: 499 });
  assert.deepEqual(JSON.parse(JSON.stringify(ev(t, 'window.clicks'))), ['pay']);
  assert.equal((await click('cont')).ok, true);
  assert.equal((await click('cod2')).ok, true);
  const ov = await click('po', { allow_pay_like: true });
  assert.equal(ov.ok, true); assert.equal(ov.pay_like_override, true);
});

test('click by target name: icon-only aria-label, role filter, ambiguity, container scope, first', async () => {
  const t = load(page(`<header><div id=close role=button tabindex=0 aria-label="Close"><svg></svg></div></header>
    <section id=a><h3>Milk</h3><button class=add>Add</button></section><section id=b><h3>Bread</h3><button class=add>Add</button></section>
    <a href="/cart" title="Open cart" id=cartlink><img alt="" src=x></a><button>Remove</button>`));
  ev(t, `window.hits=[]; document.getElementById('close').addEventListener('click',()=>window.hits.push('close')); document.querySelectorAll('.add').forEach((b,i)=>b.addEventListener('click',()=>window.hits.push('add'+i)));`);
  assert.equal((await t.perform({ op: 'click', target: { name: 'close' } })).ok, true);
  let r = await t.perform({ op: 'click', target: { name: 'Add' } });
  assert.equal(r.error.code, 'ambiguous'); assert.equal(r.error.detail.candidates.length, 2);
  const g = t.observe();
  const bread = g.nodes.find((n) => n.kind === 'text' && n.text === 'Bread');
  r = await t.perform({ op: 'click', target: { name: 'Add', container_nid: bread.nid } });
  assert.equal(r.ok, true);
  r = await t.perform({ op: 'click', target: { name: 'Add', first: true } });
  assert.equal(r.ok, true);
  assert.deepEqual(JSON.parse(JSON.stringify(ev(t, 'window.hits'))), ['close', 'add1', 'add0']);
  assert.equal((await t.perform({ op: 'click', target: { name: 'open cart', role: 'link' } })).ok, true);
  assert.equal((await t.perform({ op: 'click', target: { name: 'nonexistent thing' } })).error.code, 'not_found');
  const fc = await t.perform({ op: 'find_clickable', query: { name: 'add', match: 'exact' } });
  assert.equal(fc.ok, true); assert.equal(fc.matches.length, 2); assert.equal(fc.ambiguous, true);
});

test('click obscured by an overlay (layout) is refused with the covering element described', async () => {
  const t = load(page('<button id=b>Go</button><div id=cover>Cookie banner</div>'), { layout: true });
  t.w.document.elementFromPoint = () => t.doc.getElementById('cover');
  const r = await t.perform({ op: 'click', nid: nidOf(t, 'b') });
  assert.equal(r.error.code, 'obscured');
});

// ---------------------------------------------------------------- choose
test('choose select: by label, by value, Hindi, partial; disabled option; not found lists options; native change event', async () => {
  const t = load(page('<select id=s><option value="">Select</option><option value=MH>Maharashtra</option><option value=MP>Madhya Pradesh</option><option value=DL>दिल्ली</option><option value=X disabled>Closed</option></select>'));
  ev(t, `window.ch=[]; document.getElementById('s').addEventListener('change',e=>window.ch.push(e.target.value));`);
  const nid = nidOf(t, 's');
  let r = await t.perform({ op: 'choose', nid, label: 'maharashtra' });
  assert.equal(r.ok, true); assert.equal(r.picked, 'Maharashtra'); assert.equal(t.doc.getElementById('s').value, 'MH');
  r = await t.perform({ op: 'choose', nid, value: 'MP' }); assert.equal(r.ok, true); assert.equal(t.doc.getElementById('s').value, 'MP');
  r = await t.perform({ op: 'choose', nid, label: 'दिल्ली' }); assert.equal(r.ok, true);
  assert.equal((await t.perform({ op: 'choose', nid, label: 'Ma' })).error.code, 'ambiguous');
  assert.equal((await t.perform({ op: 'choose', nid, label: 'Closed' })).error.code, 'option_not_found');
  r = await t.perform({ op: 'choose', nid, label: 'Goa' });
  assert.equal(r.error.code, 'option_not_found'); assert.ok(r.error.detail.available.includes('Maharashtra'));
  assert.deepEqual(JSON.parse(JSON.stringify(ev(t, 'window.ch'))), ['MH', 'MP', 'X'.length ? 'DL' : '']);
});

test('choose via fill_intent on a select delegates to choose', async () => {
  const t = load(page('<select id=s><option>One<option>Two</select>'));
  const r = await t.perform({ op: 'fill_intent', nid: nidOf(t, 's'), text: 'Two' });
  assert.equal(r.ok, true); assert.equal(t.doc.getElementById('s').selectedIndex, 1);
});

test('choose chips/tiles: aria-pressed verified; no-op handler fails verification; class-only chips; already selected', async () => {
  const t = load(page(`<div role=group aria-label="Save as">
      <button class=chip aria-pressed=true id=home>Home</button><button class=chip aria-pressed=false id=work>Work</button><button class=chip aria-pressed=false id=dead>Dead</button></div>
    <div class=sizes><div class="size selected" id=s1 tabindex=0>S</div><div class=size id=s2 tabindex=0>M</div></div>`));
  ev(t, `
    const chips=[...document.querySelectorAll('.chip')];
    document.getElementById('work').addEventListener('click',()=>{chips.forEach(c=>c.setAttribute('aria-pressed',c.id==='work'));});
    const sizes=[...document.querySelectorAll('.size')];
    sizes.forEach(s=>s.addEventListener('click',()=>{sizes.forEach(x=>x.classList.toggle('selected',x===s));}));`);
  const g = t.observe();
  let r = await t.perform({ op: 'choose', nid: byIdent(g, 'work').nid });
  assert.equal(r.ok, true); assert.equal(r.mode, 'state'); assert.equal(t.doc.getElementById('work').getAttribute('aria-pressed'), 'true');
  r = await t.perform({ op: 'choose', nid: byIdent(g, 'dead').nid });
  assert.equal(r.error.code, 'selection_not_verified');
  r = await t.perform({ op: 'choose', nid: byIdent(g, 'work').nid });
  assert.equal(r.ok, true); assert.equal(r.already, true);
  r = await t.perform({ op: 'choose', nid: byIdent(g, 's2').nid, label: 'M' });
  assert.equal(r.ok, true); assert.ok(t.doc.getElementById('s2').classList.contains('selected'));
});

test('choose by group + label (chips) and native radios incl. visually-hidden input behind a label', async () => {
  const t = load(page(`<div><span>Save as</span><button aria-pressed=true id=c1>Home</button><button aria-pressed=false id=c2>Work</button></div>
    <label class=pill><input type=radio name=slot id=r1 style="position:absolute;opacity:0;width:0;height:0"> Today 6-8pm</label>
    <label class=pill><input type=radio name=slot id=r2 style="position:absolute;opacity:0;width:0;height:0"> Tomorrow 6-8am</label>`));
  ev(t, `const cs=[...document.querySelectorAll('button')]; cs.forEach(c=>c.addEventListener('click',()=>cs.forEach(x=>x.setAttribute('aria-pressed',x===c))));`);
  const g = t.observe();
  const grp = g.groups.find((x) => x.nids.includes(byIdent(g, 'c1').nid));
  let r = await t.perform({ op: 'choose', group: grp.id, label: 'work' });
  assert.equal(r.ok, true); assert.equal(t.doc.getElementById('c2').getAttribute('aria-pressed'), 'true');
  const rg = g.groups.find((x) => x.basis === 'radio-name');
  r = await t.perform({ op: 'choose', group: rg.id, label: 'tomorrow' });
  assert.equal(r.ok, true); assert.equal(t.doc.getElementById('r2').checked, true);
  assert.equal((await t.perform({ op: 'choose', group: rg.id, label: 'next week' })).error.code, 'option_not_found');
});

test('choose checkbox on/off', async () => {
  const t = load(page('<label><input type=checkbox id=cb checked> Save card</label>'));
  const nid = nidOf(t, 'cb');
  let r = await t.perform({ op: 'choose', nid, checked: false });
  assert.equal(r.ok, true); assert.equal(t.doc.getElementById('cb').checked, false);
  r = await t.perform({ op: 'choose', nid, checked: false }); assert.equal(r.already, true);
  r = await t.perform({ op: 'choose', nid, checked: true }); assert.equal(t.doc.getElementById('cb').checked, true);
});

function comboPage() {
  return page(`<label id=l>City</label><div id=combo role=combobox tabindex=0 aria-expanded=false aria-controls=lb aria-labelledby=l>Select city</div>
    <ul id=lb role=listbox style="display:none"><li role=option id=o1>Mumbai</li><li role=option id=o2>Pune</li><li role=option id=o3>Pune Camp</li></ul>`);
}
const comboScript = `
  const c=document.getElementById('combo'), lb=document.getElementById('lb');
  c.addEventListener('click',()=>{const open=c.getAttribute('aria-expanded')==='true'; c.setAttribute('aria-expanded',String(!open)); lb.style.display=open?'none':'block';});
  lb.querySelectorAll('[role=option]').forEach(o=>o.addEventListener('click',()=>{c.textContent=o.textContent;c.setAttribute('aria-expanded','false');lb.style.display='none';
    lb.querySelectorAll('[role=option]').forEach(x=>x.setAttribute('aria-selected',String(x===o)));}));`;

test('choose combobox: click-open, pick option from listbox, verify trigger text; ambiguity and not-found', async () => {
  const t = load(comboPage());
  ev(t, comboScript);
  const nid = nidOf(t, 'combo');
  assert.equal(byIdent(t.observe(), 'combo').kind, 'field');
  let r = await t.perform({ op: 'choose', nid, label: 'Mumbai' });
  assert.equal(r.ok, true, JSON.stringify(r)); assert.equal(r.picked, 'Mumbai'); assert.equal(t.doc.getElementById('combo').textContent, 'Mumbai');
  r = await t.perform({ op: 'choose', nid, label: 'pune' });
  assert.equal(r.ok, true); assert.equal(r.picked, 'Pune'); assert.equal(t.doc.getElementById('combo').textContent, 'Pune');
  r = await t.perform({ op: 'choose', nid, label: 'Delhi' });
  assert.equal(r.error.code, 'option_not_found'); assert.ok(r.error.detail.available.includes('Mumbai'));
});

test('choose combobox that ignores the click -> selection_not_verified (never claims success)', async () => {
  const t = load(comboPage());
  ev(t, `const c=document.getElementById('combo'), lb=document.getElementById('lb'); c.addEventListener('click',()=>{c.setAttribute('aria-expanded','true');lb.style.display='block';});`);
  const r = await t.perform({ op: 'choose', nid: nidOf(t, 'combo'), label: 'Mumbai' });
  assert.equal(r.error.code, 'selection_not_verified');
});

test('choose typeahead: type query into input, wait for async listbox, click option, verify input value', async () => {
  const t = load(page(`<label for=loc>Location</label><input id=loc role=combobox aria-expanded=false aria-controls=lb2><ul id=lb2 role=listbox style="display:none"></ul>`));
  ev(t, `
    const inp=document.getElementById('loc'), lb=document.getElementById('lb2');
    const nativeSet=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;
    inp.addEventListener('input',()=>{ const q=inp.value.toLowerCase(); setTimeout(()=>{ lb.innerHTML=''; ['Sector 62, Noida','Sector 18, Noida','Indirapuram'].filter(x=>x.toLowerCase().includes(q)).forEach(x=>{const li=document.createElement('li');li.setAttribute('role','option');li.textContent=x;
      li.addEventListener('click',()=>{nativeSet.call(inp,x);lb.style.display='none';inp.setAttribute('aria-expanded','false');}); lb.appendChild(li);}); lb.style.display='block'; inp.setAttribute('aria-expanded','true');},80);});`);
  const r = await t.perform({ op: 'choose', nid: nidOf(t, 'loc'), query: 'sector', label: 'Sector 62' });
  assert.equal(r.ok, true, JSON.stringify(r)); assert.equal(t.doc.getElementById('loc').value, 'Sector 62, Noida'); assert.equal(r.mode, 'trigger_text');
});

test('choose datalist input', async () => {
  const t = load(page('<input id=c list=dl><datalist id=dl><option value="Noida"><option value="Gurgaon"></datalist>'));
  const r = await t.perform({ op: 'choose', nid: nidOf(t, 'c'), label: 'gurg' });
  assert.equal(r.ok, true); assert.equal(t.doc.getElementById('c').value, 'Gurgaon');
});

// ---------------------------------------------------------------- misc ops
test('settle: quiet page settles fast; mutations delay it; aria-busy and network idle signal respected; timeout reported', async () => {
  const t = load(page('<div id=x></div>'));
  let r = JSON.parse(JSON.stringify(await t.engine.settle({ quietMs: 60 })));
  assert.equal(r.settled, true); assert.ok(r.waited_ms >= 60);
  let n = 0; const iv = setInterval(() => { t.doc.getElementById('x').textContent = String(++n); }, 30);
  setTimeout(() => clearInterval(iv), 300);
  r = JSON.parse(JSON.stringify(await t.engine.settle({ quietMs: 100, maxMs: 3000 })));
  assert.ok(r.mutations >= 5); assert.ok(r.waited_ms >= 300); assert.equal(r.settled, true);
  t.doc.getElementById('x').setAttribute('aria-busy', 'true');
  r = JSON.parse(JSON.stringify(await t.engine.settle({ quietMs: 50, maxMs: 300 })));
  assert.equal(r.timed_out, true); assert.equal(r.settled, false);
  t.doc.getElementById('x').removeAttribute('aria-busy');
  let idle = false; setTimeout(() => { idle = true; }, 250);
  const t2 = load(page('<p>x</p>'), { deps: { networkIdle: () => idle } });
  r = JSON.parse(JSON.stringify(await t2.engine.settle({ quietMs: 50, maxMs: 3000 })));
  assert.equal(r.settled, true); assert.ok(r.waited_ms >= 250);
});

test('settle sees mutations inside open shadow roots', async () => {
  const t = load(page('<div id=h></div>'));
  const root = t.doc.getElementById('h').attachShadow({ mode: 'open' });
  let n = 0; const iv = setInterval(() => { root.innerHTML = '<p>' + (++n) + '</p>'; }, 30); setTimeout(() => clearInterval(iv), 250);
  const r = JSON.parse(JSON.stringify(await t.engine.settle({ quietMs: 100, maxMs: 3000 })));
  assert.ok(r.mutations >= 4); assert.ok(r.waited_ms >= 250);
});

test('wait / press / scroll_into_view / describe ops', async () => {
  const t = load(page('<input id=q><button id=b disabled>Next</button><div id=far style="margin-top:3000px">Far</div>'));
  ev(t, `window.keys=[]; document.getElementById('q').addEventListener('keydown',e=>window.keys.push(e.key));`);
  const g = t.observe();
  assert.equal((await t.perform({ op: 'wait', settle: { quietMs: 30 } })).ok, true);
  assert.equal((await t.perform({ op: 'press', nid: byIdent(g, 'q').nid, key: 'Enter' })).ok, true);
  assert.equal((await t.perform({ op: 'press', nid: byIdent(g, 'q').nid, key: 'F12' })).error.code, 'bad_request');
  assert.deepEqual(JSON.parse(JSON.stringify(ev(t, 'window.keys'))), ['Enter']);
  assert.equal((await t.perform({ op: 'scroll_into_view', nid: byIdent(g, 'q').nid })).ok, true);
  await t.perform({ op: 'fill_intent', nid: byIdent(g, 'q').nid, text: 'abc' });
  const d = await t.perform({ op: 'describe', nid: byIdent(g, 'q').nid });
  assert.equal(d.state.has_value, true); assert.equal(d.state.value_len, 3); assert.ok(!('value' in d.state));
  const db = await t.perform({ op: 'describe', nid: byIdent(g, 'b').nid });
  assert.equal(db.state.disabled, true);
});

test('React-style controlled form: Continue enables only after the fill is seen by the framework', async () => {
  const t = load(page('<form><input id=ph type=tel><button id=go disabled>Continue</button></form>'));
  ev(t, `
    const ph=document.getElementById('ph'), go=document.getElementById('go');
    ph.addEventListener('input',e=>{ go.disabled = e.target.value.length!==10; });`);
  const g = t.observe();
  assert.equal(byIdent(g, 'go').disabled, true);
  await t.perform({ op: 'fill_intent', nid: byIdent(g, 'ph').nid, text: '9876543210' });
  const d = await t.perform({ op: 'describe', nid: byIdent(g, 'go').nid });
  assert.equal(d.state.disabled, false);
  assert.equal((await t.perform({ op: 'click', nid: byIdent(g, 'go').nid })).ok, true);
});

test('click: pay guard also catches amounts after the label, Hindi order phrases, and label-less buttons named like pay', async () => {
  const labels = ['Place order ₹499', 'Pay ₹499 now', 'Order now', 'Complete your order', 'Confirm & Pay ₹1,299', '₹499 का भुगतान करें', 'ऑर्डर प्लेस करें', 'Submit payment', 'Renew now'];
  const html = labels.map((l, i) => `<button id=b${i}>${l.replace('&', '&amp;')}</button>`).join('')
    + '<button id=poid class="btn place-order"><svg></svg></button><button id=sub type=submit data-testid="pay-button">Submit</button><button id=cod>Pay on delivery</button><button id=cont>Continue</button>';
  const t = load(page(html));
  const g = t.observe();
  for (let i = 0; i < labels.length; i++) {
    assert.equal((await t.perform({ op: 'click', nid: byIdent(g, 'b' + i).nid })).error.code, 'unflagged_pay_click', labels[i]);
  }
  for (const id of ['poid', 'sub']) assert.equal((await t.perform({ op: 'click', nid: byIdent(g, id).nid })).error.code, 'unflagged_pay_click', id);
  assert.equal((await t.perform({ op: 'click', nid: byIdent(g, 'cod').nid })).ok, true);
  assert.equal((await t.perform({ op: 'click', nid: byIdent(g, 'cont').nid })).ok, true);
});
