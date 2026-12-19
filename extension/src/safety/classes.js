// Site classes: what Nimbus may do on which kind of site, by default.
//   block    - Nimbus neither reads nor acts (password managers, browser-internal pages, extension pages)
//   readonly - Nimbus may read and scroll, never click/type/submit (banks, payment, crypto, web stores of extensions)
// The user can change a single site in the permission store; browser-internal pages can never be unlocked.

export const INTERNAL_SCHEMES = new Set([
  'chrome:', 'chrome-untrusted:', 'chrome-search:', 'chrome-error:', 'chrome-extension:', 'devtools:', 'edge:', 'brave:',
  'opera:', 'vivaldi:', 'about:', 'view-source:', 'moz-extension:', 'data:', 'javascript:', 'vbscript:', 'blob:', 'ftp:',
]);

const d = (...a) => a;

const PASSWORD_MANAGERS = d(
  'bitwarden.com', 'bitwarden.eu', '1password.com', '1password.eu', '1password.ca', 'lastpass.com', 'dashlane.com',
  'keepersecurity.com', 'keepersecurity.eu', 'nordpass.com', 'roboform.com', 'enpass.io', 'passwords.google.com',
  'pass.proton.me', 'psono.com', 'keeper.io', 'myki.com', 'vault.zoho.com', 'passbolt.com',
);
const PASSWORD_MANAGER_RE = [/(^|\.)vaultwarden(\.|$)/, /(^|\.)(passwords?|vault)\.[a-z0-9-]+\.(?:home|lan|local)$/];

const BANK_DOMAINS = d(
  'chase.com', 'bankofamerica.com', 'wellsfargo.com', 'citi.com', 'citibank.com', 'capitalone.com', 'usbank.com',
  'pnc.com', 'td.com', 'tdbank.com', 'rbcroyalbank.com', 'bmo.com', 'scotiabank.com', 'cibc.com', 'ally.com',
  'schwab.com', 'fidelity.com', 'vanguard.com', 'americanexpress.com', 'discover.com', 'hsbc.com', 'barclays.co.uk',
  'lloydsbank.com', 'natwest.com', 'santander.com', 'santander.co.uk', 'monzo.com', 'revolut.com', 'n26.com',
  'hdfcbank.com', 'icicibank.com', 'onlinesbi.sbi', 'onlinesbi.com', 'sbi.co.in', 'axisbank.com', 'kotak.com',
  'pnbindia.in', 'bankofbaroda.in', 'indusind.com', 'yesbank.in', 'idfcfirstbank.com', 'hdfc.com', 'icicidirect.com',
  'zerodha.com', 'kite.zerodha.com', 'groww.in', 'upstox.com', 'ing.com', 'ing.nl', 'ing.de', 'commerzbank.de',
  'deutsche-bank.de', 'db.com', 'bnpparibas.com', 'societegenerale.fr', 'credit-agricole.fr', 'abnamro.nl', 'rabobank.nl',
  'commbank.com.au', 'anz.com', 'westpac.com.au', 'nab.com.au',
);
const BANK_RE = [
  /(?:netbanking|onlinebanking|online-banking|internetbanking|ebanking|e-banking|mobilebanking)/,
  /(?:^|[.-])secure[a-z0-9-]*\.[a-z0-9-]*bank/,
  /(?:^|\.)[a-z0-9-]*bank\.(?:com|in|co\.uk|de|net|org|nl|fr|ch|au|ca)$/,
  /(?:^|\.)hsbc\.[a-z.]+$/, /(?:^|\.)barclays\.[a-z.]+$/,
];

const PAYMENT_DOMAINS = d(
  'paypal.com', 'paypal.me', 'stripe.com', 'wise.com', 'venmo.com', 'cash.app', 'squareup.com', 'square.com',
  'razorpay.com', 'payu.in', 'payu.com', 'paytm.com', 'phonepe.com', 'pay.google.com', 'payments.google.com',
  'pay.amazon.com', 'klarna.com', 'afterpay.com', 'adyen.com', 'checkout.com', 'braintreegateway.com', 'authorize.net',
  'worldpay.com', 'payoneer.com', 'skrill.com', 'neteller.com', 'westernunion.com', 'moneygram.com', 'billdesk.com',
  'ccavenue.com', 'cashfree.com', 'instamojo.com', 'pay.apple.com', 'applepay.apple.com', 'zelle.com', 'remitly.com',
);

const CRYPTO_DOMAINS = d(
  'coinbase.com', 'binance.com', 'binance.us', 'kraken.com', 'crypto.com', 'gemini.com', 'bitfinex.com', 'kucoin.com',
  'bybit.com', 'okx.com', 'bitstamp.net', 'wazirx.com', 'coindcx.com', 'blockchain.com', 'metamask.io', 'phantom.app',
  'trezor.io', 'ledger.com', 'uniswap.org', 'robinhood.com', 'etoro.com', 'bitget.com', 'gate.io', 'huobi.com',
  'htx.com', 'mexc.com', 'bitpanda.com', 'bitso.com', 'zebpay.com', 'giottus.com', 'mudrex.com',
);

const WEBSTORE = [
  { host: 'chromewebstore.google.com' },
  { host: 'chrome.google.com', pathPrefix: '/webstore' },
  { host: 'microsoftedge.microsoft.com', pathPrefix: '/addons' },
  { host: 'addons.opera.com' },
  { host: 'addons.mozilla.org' },
];

export function hostMatches(host, domain) {
  if (!host || !domain) return false;
  if (domain.includes('/')) return false; // path-qualified entries are handled elsewhere
  return host === domain || host.endsWith('.' + domain);
}
const inList = (host, list) => list.some((x) => hostMatches(host, x));

export function parseUrl(url) {
  try { return new URL(String(url)); } catch { return null; }
}

/** Lower-case host without trailing dot and without www. prefix normalisation (matching is suffix based). */
export function hostOf(url) {
  const u = typeof url === 'string' ? parseUrl(url) : url;
  if (!u) return '';
  return (u.hostname || '').toLowerCase().replace(/\.$/, '');
}

/**
 * Default class of a URL. Returns { cls, level, why } where cls is one of
 * 'internal' | 'webstore' | 'password_manager' | 'bank' | 'payment' | 'crypto' | 'normal' | 'invalid'
 * and level is 'block' | 'readonly' | 'allow'.
 */
export function classify(url) {
  const u = typeof url === 'string' ? parseUrl(url) : url;
  if (!u) return { cls: 'invalid', level: 'block', why: 'not a valid address' };
  const proto = u.protocol.toLowerCase();
  if (INTERNAL_SCHEMES.has(proto)) {
    return { cls: 'internal', level: 'block', why: 'browser-internal or non-web page' };
  }
  if (proto === 'file:') return { cls: 'file', level: 'block', why: 'local file' };
  const host = hostOf(u);
  if (!host) return { cls: 'invalid', level: 'block', why: 'no host' };
  for (const w of WEBSTORE) {
    if (hostMatches(host, w.host) && (!w.pathPrefix || u.pathname.startsWith(w.pathPrefix))) {
      return { cls: 'webstore', level: 'block', why: 'browser extension store' };
    }
  }
  if (inList(host, PASSWORD_MANAGERS) || PASSWORD_MANAGER_RE.some((r) => r.test(host))) {
    return { cls: 'password_manager', level: 'block', why: 'password manager' };
  }
  if (inList(host, BANK_DOMAINS) || BANK_RE.some((r) => r.test(host))) {
    return { cls: 'bank', level: 'readonly', why: 'banking site' };
  }
  if (inList(host, PAYMENT_DOMAINS)) return { cls: 'payment', level: 'readonly', why: 'payment service' };
  if (inList(host, CRYPTO_DOMAINS)) return { cls: 'crypto', level: 'readonly', why: 'crypto exchange or wallet' };
  return { cls: 'normal', level: 'allow', why: '' };
}

const LOCAL_RE = /^(?:localhost|127\.\d+\.\d+\.\d+|\[::1\]|::1)$/;
export const isLocalHost = (host) => LOCAL_RE.test(host) || host.endsWith('.localhost') || host.endsWith('.test');

/** Registrable-ish domain (last two labels, three for common second-level suffixes). Good enough for "same site". */
export function siteOf(host) {
  if (!host) return '';
  if (/^\d+(\.\d+){3}$/.test(host) || host.includes(':')) return host;
  const p = host.split('.');
  if (p.length <= 2) return host;
  const sld = new Set(['co', 'com', 'org', 'net', 'gov', 'ac', 'edu']);
  return (sld.has(p[p.length - 2]) && p[p.length - 1].length === 2 ? p.slice(-3) : p.slice(-2)).join('.');
}
