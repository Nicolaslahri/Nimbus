/* Nimbus checkout: wallet fill hook. The content script never receives a value from the engine/model.
 * A fill request carries only (nid, role, handle, nonce, allowed origins). The VALUE arrives through the
 * wallet's own native-messaging path, behind WalletChannel (stubbed here). */
(function (g) {
  'use strict';
  const NS = (g.NimbusCheckout = g.NimbusCheckout || {});

  // PSP hosts that may host card/UPI fields inside a bound merchant page (https only, host or subdomain).
  const PSP_ALLOWLIST = ['razorpay.com', 'juspay.in', 'juspay.io', 'payu.in', 'payu.com', 'payumoney.com', 'cashfree.com', 'stripe.com', 'paytm.com', 'paytm.in', 'phonepe.com', 'billdesk.com'];
  // Roles the content script will never fill: the user types these (OTP, 3-DS) or the wallet's secure native input does (CVV, UPI PIN).
  const USER_ONLY_ROLE = /^(auth\.otp|auth\.passkey|auth\.captcha|pay\.card\.(cvv|cvc|csc)|pay\.upi\.pin|pay\.3ds|pay\.threeds|captcha)/i;

  function isPspOrigin(origin) {
    try {
      const u = new URL(origin);
      if (u.protocol !== 'https:') return false;
      return PSP_ALLOWLIST.some((h) => u.hostname === h || u.hostname.endsWith('.' + h));
    } catch (e) { return false; }
  }

  /**
   * WalletChannel interface (implemented by the wallet part, stubbed here):
   *   deliver({nonce, handle, role, nid, frame_origin, top_origin, ancestor_origins})
   *       -> Promise<{ok:true, value:string} | {ok:false, reason:string}>
   *   verifyPayToken({token, origin, frame_origin, cart_hash, total}) -> Promise<boolean>
   * The wallet validates origin binding itself as well; this side re-checks and refuses on mismatch.
   */
  const state = { channel: null };

  /** Default relay: content script -> extension background -> native host. The value is only in the reply to this call. */
  function createRuntimeChannel(chromeApi) {
    const send = (m) => new Promise((resolve) => {
      try { chromeApi.runtime.sendMessage(m, (r) => resolve(r || { ok: false, reason: 'no_reply' })); } catch (e) { resolve({ ok: false, reason: 'send_failed' }); }
    });
    return {
      deliver: (req) => send({ ns: 'nimbus.wallet', type: 'deliver', req }),
      verifyPayToken: (req) => send({ ns: 'nimbus.wallet', type: 'verify_pay_token', req }).then((r) => !!(r && r.ok === true)),
    };
  }

  NS.wallet = {
    PSP_ALLOWLIST, USER_ONLY_ROLE, isPspOrigin, createRuntimeChannel,
    setChannel(ch) { state.channel = ch || null; },
    getChannel() { return state.channel; },
  };
})(typeof globalThis !== 'undefined' ? globalThis : this);
