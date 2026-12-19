// The extension's bridge handshake and sealed frames against the REAL daemon module (bridge_auth.py) through a peer.
const path = require("path");
const { test, run, assert } = require("./lib.cjs");
const { Peer } = require("./harness/peer.cjs");
require(path.join(__dirname, "..", "wallet", "pair.js"));
const P = globalThis.NimbusWallet.pair;
const EXT = "abcdefghijklmnopabcdefghijklmnop";
const ORIGIN = "chrome-extension://" + EXT;

function memStore(token, code) {
  const s = { token: token || null, code: code || null,
    getToken: async () => s.token, setToken: async (t) => { s.token = t; }, peekPairCode: () => s.code, takePairCode: () => { const c = s.code; s.code = null; return c; } };
  return s;
}
async function handshake(peer, store, opts) {
  const sess = new P.BridgeSession(EXT, store);
  const { msg: ch } = await peer.call("challenge");
  const out = await sess.step(ch);
  const r = await peer.call("respond", { origin: (opts && opts.origin) || ORIGIN, reply: out });
  if (r.error) return { sess, error: r.error };
  await sess.step(r.msg);
  return { sess, out };
}

(async () => {
  const peer = new Peer();
  const token = "ab".repeat(32);

  test("canonical JSON is byte-identical to Python's (non-ASCII, nesting, control chars, big ints)", async () => {
    await peer.call("init", { token });
    for (const o of [{ b: 1, a: [1, 2, { z: "₹", y: null }] }, { s: "é ñ 日本 😀 \u007f \u0001 \n \" \\" }, { n: 123456789012, t: true, f: false, e: [], o: {} }, "plain", [3, "x"]]) {
      assert.strictEqual(P.canonical(o), (await peer.call("canon", { obj: o })).text, JSON.stringify(o));
    }
  });

  test("first pairing with the 6-digit code: the extension stores the token, both sides share the session", async () => {
    await peer.call("init", { token });
    const { code } = await peer.call("pairing_start");
    const store = memStore(null, code);
    const { sess, error } = await handshake(peer, store);
    assert.strictEqual(error, undefined); assert.strictEqual(sess.ready, true);
    assert.strictEqual(store.token, token); assert.strictEqual(store.code, null, "the code is single use");
    // sealed frames both ways, in order
    const m1 = { id: 1, op: "state", text: "₹ 99 é" };
    const f = await peer.call("seal", { m: m1 });
    assert.deepStrictEqual(await sess.open(f.frame), m1);
    const mine = await sess.seal({ id: 1, ok: true, data: { price: 9900, label: "Pay ₹99.00 😀" } });
    assert.strictEqual(mine.n, 1);
    const back = await peer.call("open", { frame: mine });
    assert.deepStrictEqual(back.m, { id: 1, ok: true, data: { price: 9900, label: "Pay ₹99.00 😀" } });
  });

  test("a paired extension reconnects with hello and the daemon accepts it", async () => {
    await peer.call("init", { token, pins: [EXT] });
    const { sess, error } = await handshake(peer, memStore(token, null));
    assert.strictEqual(error, undefined); assert.strictEqual(sess.ready, true);
  });

  test("hello with a token the daemon does not know is denied by the daemon", async () => {
    await peer.call("init", { token: "cd".repeat(32), pins: [EXT] });
    const { error } = await handshake(peer, memStore(token, null));
    assert.ok(/bad proof/.test(error), error);
  });

  test("an unpaired extension id is refused by the daemon", async () => {
    await peer.call("init", { token });
    const { error } = await handshake(peer, memStore(token, null));
    assert.ok(/not paired/.test(error), error);
  });

  test("the extension refuses a daemon that cannot prove it holds the token (port squatter)", async () => {
    const sess = new P.BridgeSession(EXT, memStore(token, null));
    await sess.step({ auth: "challenge", v: 1, nonce: "11".repeat(16) });
    await assert.rejects(sess.step({ auth: "ok", proof: "00".repeat(32) }), /daemon_not_authentic/);
    assert.strictEqual(sess.ready, false);
    const s2 = new P.BridgeSession(EXT, memStore(null, "123456"));
    await s2.step({ auth: "challenge", v: 1, nonce: "11".repeat(16) });
    await assert.rejects(s2.step({ auth: "paired", token: "ef".repeat(32), proof: "00".repeat(32) }), /daemon_not_authentic/);
    assert.strictEqual(s2.store.token, null, "nothing stored from an unproven daemon");
  });

  test("handshake abuse: bad challenge, no token and no code, unexpected frames", async () => {
    await assert.rejects(new P.BridgeSession(EXT, memStore(token)).step({ auth: "challenge", nonce: "zz" }), /bad_challenge/);
    await assert.rejects(new P.BridgeSession(EXT, memStore(null, null)).step({ auth: "challenge", v: 1, nonce: "11".repeat(16) }), /not_paired/);
    const s = new P.BridgeSession(EXT, memStore(token));
    await assert.rejects(s.step({ op: "state" }), /bad_challenge/);
    await assert.rejects(s.open({ n: 1, m: {}, mac: "00" }), /not_ready/);
    const d = new P.BridgeSession(EXT, memStore(token)); await d.step({ auth: "challenge", v: 1, nonce: "11".repeat(16) });
    await assert.rejects(d.step({ auth: "denied", reason: "extension not paired" }), /denied/);
  });

  test("sealed frames: replay, reorder, tamper and unsealed frames are all refused", async () => {
    await peer.call("init", { token, pins: [EXT] });
    const { sess } = await handshake(peer, memStore(token, null));
    const a = (await peer.call("seal", { m: { op: "state", id: 1 } })).frame, b = (await peer.call("seal", { m: { op: "click", id: 2, n: 3 } })).frame;
    await assert.rejects(sess.open(b), /bad_sequence/);                       // out of order
    assert.deepStrictEqual(await sess.open(a), { op: "state", id: 1 });
    await assert.rejects(sess.open(a), /bad_sequence/);                       // replay
    await assert.rejects(sess.open({ ...b, m: { op: "click", id: 2, n: 4 } }), /bad_mac/);   // tampered
    await assert.rejects(sess.open({ n: 2, m: b.m, mac: "00".repeat(32) }), /bad_mac/);
    await assert.rejects(sess.open({ op: "state", id: 9 }), /unsealed_frame/);
    assert.deepStrictEqual(await sess.open(b), { op: "click", id: 2, n: 3 });
  });

  test("pay tokens minted with the session key verify; wrong tab, origin, total, expiry, replay and foreign keys do not", async () => {
    await peer.call("init", { token, pins: [EXT] });
    const { sess } = await handshake(peer, memStore(token, null));
    const now = 1_800_000_000_000;
    const base = { cart_hash: "x".repeat(16), total_paise: 9900, origin: "https://blinkit.com", tab: 4, frame: 0, exp: now / 1000 + 60, jti: "j1" };
    const { token: tok } = await peer.call("mint_pay", { payload: base });
    const ctx = { tab: 4, frame: 0, origin: "https://blinkit.com", total_paise: 9900, now: () => now };
    const seen = new Set();
    const ok = await P.verifyPayToken(tok, sess.key, ctx, seen);
    assert.strictEqual(ok.ok, true); assert.strictEqual(ok.payload.total_paise, 9900);
    seen.add("j1");
    assert.strictEqual((await P.verifyPayToken(tok, sess.key, ctx, seen)).reason, "token_used");
    assert.strictEqual((await P.verifyPayToken(tok, sess.key, { ...ctx, tab: 5 }, new Set())).reason, "token_tab_frame_mismatch");
    assert.strictEqual((await P.verifyPayToken(tok, sess.key, { ...ctx, origin: "https://evil.test" }, new Set())).reason, "token_origin_mismatch");
    assert.strictEqual((await P.verifyPayToken(tok, sess.key, { ...ctx, total_paise: 100 }, new Set())).reason, "token_total_mismatch");
    assert.strictEqual((await P.verifyPayToken(tok, sess.key, { ...ctx, now: () => now + 61000 }, new Set())).reason, "token_expired");
    assert.strictEqual((await P.verifyPayToken(tok, new Uint8Array(32), ctx, new Set())).reason, "bad_token_mac");
    assert.strictEqual((await P.verifyPayToken(tok, null, ctx, new Set())).reason, "no_session");
    // a second connection has a different session key, so a token from the first cannot be replayed on it
    await peer.call("init", { token, pins: [EXT] });
    const second = (await handshake(peer, memStore(token, null))).sess;
    assert.strictEqual((await P.verifyPayToken(tok, second.key, ctx, new Set())).reason, "bad_token_mac");
  });

  const failed = await run("pair");
  peer.close();
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
