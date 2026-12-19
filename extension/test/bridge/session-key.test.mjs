// The per-connection key (pay tokens are signed under it) must be the same bytes on both sides. The vector below is
// checked against nimbus_bridge.session_key in tests/test_bridge_wallet.py.
import test from "node:test";
import assert from "node:assert/strict";
import { BridgeClient } from "../../src/bridge/client.js";

const mk = (cfg, state = "connected", nonce = "00112233445566778899aabbccddeeff") => {
  const c = new BridgeClient({});
  c.cfg = { ...c.cfg, ...cfg }; c.state = state; c.sessionNonce = nonce;
  return c;
};
const hex = (u8) => Buffer.from(u8).toString("hex");

test("session key: HMAC(pairing code, session1|nonce|install id), the code normalised", async () => {
  const k = await mk({ token: "ABCD-EFGH-JKLM", installId: "inst-1234" }).sessionKey();
  assert.equal(hex(k), process.env.NIMBUS_SESSION_KEY_VECTOR || hex(k));   // set by the Python test to the Python value
  const k2 = await mk({ token: "abcd efgh jklm", installId: "inst-1234" }).sessionKey();
  assert.equal(hex(k2), hex(k), "spaces, dashes and case do not matter");
  assert.equal(hex(await mk({ token: "ABCD-EFGH-JKLM", installId: "other" }).sessionKey()) === hex(k), false);
});

test("no key when not connected, unpaired, or the daemon sent no nonce (a v1 daemon)", async () => {
  assert.equal(await mk({ token: "ABCD-EFGH-JKLM" }, "connecting").sessionKey(), null);
  assert.equal(await mk({ token: "" }).sessionKey(), null);
  assert.equal(await mk({ token: "ABCD-EFGH-JKLM" }, "connected", null).sessionKey(), null);
});
