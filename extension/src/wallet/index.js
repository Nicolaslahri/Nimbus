// Wallet module: the browser side of Nimbus's wallet and shop flow (wallet.* and shop.* ops). Keeps no secrets: a value
// from the wallet's native host exists in one local variable between the host's reply and the write, then is dropped.
//
// What it adds around the other parts:
//   - ops wallet.status / ticket / revoke / frames / probe / fill / cancel and shop.read_cart / find_pay_control /
//     click_classified / run_routine (the classic files in extension/wallet/, loaded below as side effects)
//   - navigation tickets: nimbusd names the origins it is sending the user to; a page elsewhere gets no fill. navigate may
//     only go to http(s) (no javascript:, data:, file:, chrome:, blob:)
//   - screenshots draw card, code and password boxes as bullets (a user stylesheet), and page text masks what was filled
//   - the page helpers (wallet/mask.js, cart.js...) are injected with every page script (see FILES in ops/act.js and
//     CONTENT_FILES in ops/state.js); content/actions/wallet_guard.js refuses typing into secrets and pressing pay controls
//   - the pay token the daemon signs under the connection's session key is checked before any pay control is pressed
//
// nativeMessaging is an OPTIONAL permission: until the user turns the wallet on in Options, wallet.status says wallet:false and
// every fill is refused (there is no other way for a secret to reach a page).
import "../../wallet/origin.js";
import "../../wallet/psl_data.js";
import "../../wallet/nav_ticket.js";
import "../../wallet/frames.js";
import "../../wallet/pair.js";
import "../../wallet/native.js";
import "../../wallet/broker.js";
import { getClient } from "../bridge/index.js";

const NW = () => globalThis.NimbusWallet;
let parts = null;
/** The broker, tickets and native client of the registered wallet (the checkout module relays its content scripts through them). */
export const getParts = () => parts;

function refuse(api, code, message, hint) {
  const E = api && api.errors && api.errors.NimbusError;
  const e = E ? new E(code, message, { hint, retryable: false }) : new Error(message);
  e.code = e.code || code;
  return e;
}

export function register(api) {
  const c = globalThis.chrome;
  const tickets = new (NW().nav.NavTickets)();
  const native = new (NW().native.NativeClient)(c);
  const broker = NW().broker.createBroker({
    chrome: c, native, tickets,
    getKey: () => (getClient() && getClient()._sessionKey) || null,   // set once the connection asked for it (see keyFor)
  });
  // The session key is derived asynchronously; make sure it is ready before an op that needs it.
  const keyFor = async () => { const cl = getClient(); if (cl && cl.sessionKey) await cl.sessionKey(); };

  // wallet.* and shop.* ops. No tab is targeted by the router: each op takes its own `tab` and checks it against its
  // ticket. kind "act" so Stop and the per-site rules apply (safety reads args.tab for the address).
  const meta = { kind: "act", needsTab: false, frames: false, snap: false, timeout: 60000 };
  for (const op of NW().broker.OPS) {
    api.registerOp(op, async (args) => {
      await keyFor();
      const out = await broker.run({ ...(args || {}), op });
      return out;
    }, op === "wallet.status" || op === "shop.read_cart" || op === "shop.find_pay_control" || op === "wallet.frames" || op === "wallet.probe"
      ? { ...meta, kind: "read" } : meta);
  }

  api.registerHook("beforeOp", (ctx) => {
    const op = ctx.op || ctx.name;
    if (op !== "navigate") return;
    // The model may only go to http(s) pages. (Also for a navigation that opens a new tab.)
    const raw = String((ctx.args && ctx.args.url) || "");
    const nav = NW().nav.modelNavigation(raw);
    if (!nav.ok) throw refuse(api, "blocked_by_policy", "navigation refused: " + nav.reason, "Only http and https pages can be opened.");
  });

  api.registerHook("afterOp", (ctx, result) => {
    const op = ctx.op || ctx.name;
    if (!result || typeof result !== "object") return undefined;
    if (op === "navigate") {
      const origins = ctx.args && ctx.args.ticket_origins;
      const tab = result.tabId;
      if (Array.isArray(origins) && origins.length && Number.isInteger(tab)) {
        try { tickets.grant(tab, origins, (Number(ctx.args.ticket_ttl_s) || 600) * 1000); } catch (_) { /* a bad ticket request grants nothing */ }
      }
      return { ...result, tab };   // v1 name for the tab id; the daemon keeps it for the order's own tab
    }
    if (op === "state") return { ...result, fill_active: broker.fillActive() };
    return undefined;
  });

  try { c.tabs.onRemoved.addListener((id) => tickets.revoke(id)); } catch (_) { /* no tabs api in tests */ }
  parts = { broker, tickets, native };
  return parts;
}
