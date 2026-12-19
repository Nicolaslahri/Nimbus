import test from "node:test";
import assert from "node:assert/strict";
import { NimbusError, toWire } from "../../src/core/errors.js";
import { toError } from "../../src/bridge/protocol.js";

test("confirm details survive onto the wire so the daemon can repeat an approved call", () => {
  const e = new NimbusError("needs_confirm", "needs OK", { hint: "ask" });
  Object.assign(e, { confirm_id: "c_1", summary: "Fill in the form", expires_ms: 60000, rule: "fill-form", reason: "x", secret: "never" });
  for (const w of [toWire(e), toError(e)]) {
    assert.equal(w.confirm_id, "c_1");
    assert.equal(w.expires_ms, 60000);
    assert.equal(w.rule, "fill-form");
    assert.equal(w.secret, undefined);
  }
});
