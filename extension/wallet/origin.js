// Origin logic for the Nimbus wallet. JS twin of wallet/origin.py; both pass tests/vectors/origin.json.
//
// The rule is an EXACT origin match: https, ASCII host, same port, host listed in the binding. Everything else is a
// refusal. eTLD+1 and skeletons only explain WHY a page is refused (so the UI can warn about look-alikes); they never
// widen what is allowed. Needs psl_data.js (loaded in the service worker) for etld1; page-side code only needs
// parseOrigin / strictRefusal, which do not.
(function (root, factory) {
  // Injected again before every op: keep the instance that already holds this frame's state (pending fill, control ids).
  const ns = (root.NimbusWallet = root.NimbusWallet || {});
  const api = ns.origin || factory(root);
  if (typeof module === "object" && module.exports) module.exports = api;
  ns.origin = api;
})(typeof globalThis !== "undefined" ? globalThis : self, function (root) {
  "use strict";

  const MAX_ORIGIN_LEN = 300;
  const SUSPICIOUS = new Set(["punycode", "mixed_script", "confusable", "lookalike", "embedded_domain", "userinfo", "brand_in_domain"]);
  const PAYMENT_ROLES = new Set(["cc-number", "cc-exp", "cc-name", "cc-csc", "upi-id"]);

  // Latin look-alikes (UTS #39 subset). Generated from wallet/origin.py CONFUSABLES; the vectors check they agree.
  const CONFUSABLES = {"0": "o", "1": "l", "i": "l", "l": "l", "\u0131": "l", "\u0185": "b", "\u01c0": "l", "\u0251": "a", "\u0261": "g", "\u0269": "l", "\u03b1": "a", "\u03b3": "y", "\u03b9": "l", "\u03ba": "k", "\u03bd": "v", "\u03bf": "o", "\u03c1": "p", "\u03c4": "t", "\u03c5": "u", "\u03c7": "x", "\u03f2": "c", "\u03f3": "j", "\u0430": "a", "\u0433": "r", "\u0435": "e", "\u043a": "k", "\u043c": "m", "\u043e": "o", "\u0440": "p", "\u0441": "c", "\u0442": "t", "\u0443": "y", "\u0445": "x", "\u044c": "b", "\u0455": "s", "\u0456": "l", "\u0458": "j", "\u0461": "w", "\u0475": "v", "\u0493": "f", "\u049b": "k", "\u04af": "y", "\u04bb": "h", "\u04bd": "e", "\u04cf": "l", "\u0501": "d", "\u051b": "q", "\u051d": "w", "\u0570": "h", "\u0578": "n", "\u057d": "u", "\u0581": "g", "\u0585": "o", "\u0966": "o", "\u1d22": "z", "\u1e43": "m", "\u212f": "e", "\u2170": "l", "\u217c": "l", "\u217d": "c", "\u217e": "d", "\u217f": "m", "\uff41": "a"};
  const MULTI = [["rn", "m"], ["vv", "w"], ["cl", "d"]];

  function skeleton(s) {
    s = String(s).normalize("NFKC").toLowerCase().replace(/ß/g, "ss");
    s = s.normalize("NFD").replace(/\p{M}/gu, "");
    s = Array.from(s, (c) => (Object.prototype.hasOwnProperty.call(CONFUSABLES, c) ? CONFUSABLES[c] : c)).join("");
    for (const [a, b] of MULTI) s = s.split(a).join(b);
    return s;
  }
  const loose = (s) => skeleton(s).replace(/-/g, "");

  // ---- scripts
  const SCRIPTS = ["Latin", "Cyrillic", "Greek", "Armenian", "Hebrew", "Arabic", "Devanagari", "Bengali", "Gurmukhi", "Gujarati", "Oriya",
    "Tamil", "Telugu", "Kannada", "Malayalam", "Sinhala", "Thai", "Lao", "Tibetan", "Myanmar", "Georgian", "Hangul", "Hiragana", "Katakana",
    "Bopomofo", "Han", "Ethiopic", "Cherokee", "Khmer", "Mongolian"].map((n) => [n.toUpperCase(), new RegExp("\\p{Script=" + n + "}", "u")]);
  function script(ch) {
    if (/^[\x00-\x7f]$/.test(ch)) return /[a-zA-Z]/.test(ch) ? "LATIN" : null;
    if (/[\p{M}\p{N}\p{P}\p{S}\p{Z}]/u.test(ch)) return null;
    for (const [n, re] of SCRIPTS) if (re.test(ch)) return n;
    return "UNKNOWN";
  }
  function scriptsOf(label) { const s = new Set(); for (const c of label) { const x = script(c); if (x) s.add(x); } return s; }
  const ALLOWED_COMBOS = [["HAN", "HIRAGANA", "KATAKANA"], ["HAN", "BOPOMOFO"], ["HAN", "HANGUL"]];
  function isMixedScript(label) {
    const s = scriptsOf(label);
    if (s.size <= 1) return false;
    return !ALLOWED_COMBOS.some((combo) => Array.from(s).every((x) => combo.includes(x)));
  }

  // ---- punycode decode (RFC 3492)
  function punyDecode(input) {
    const base = 36, tMin = 1, tMax = 26, skew = 38, damp = 700;
    const out = [];
    let basic = input.lastIndexOf("-");
    if (basic < 0) basic = 0;
    for (let j = 0; j < basic; j++) { if (input.charCodeAt(j) >= 0x80) throw new RangeError("bad"); out.push(input.charCodeAt(j)); }
    const adapt = (delta, num, first) => {
      let k = 0; delta = first ? Math.floor(delta / damp) : delta >> 1; delta += Math.floor(delta / num);
      for (; delta > ((base - tMin) * tMax) >> 1; k += base) delta = Math.floor(delta / (base - tMin));
      return Math.floor(k + (base - tMin + 1) * delta / (delta + skew));
    };
    let n = 128, i = 0, bias = 72;
    for (let idx = basic > 0 ? basic + 1 : 0; idx < input.length;) {
      const oldi = i;
      for (let w = 1, k = base; ; k += base) {
        if (idx >= input.length) throw new RangeError("bad");
        const c = input.charCodeAt(idx++);
        const digit = c - 48 < 10 ? c - 22 : c - 65 < 26 ? c - 65 : c - 97 < 26 ? c - 97 : base;
        if (digit >= base) throw new RangeError("bad");
        i += digit * w;
        const t = k <= bias ? tMin : k >= bias + tMax ? tMax : k - bias;
        if (digit < t) break;
        w *= base - t;
      }
      const len = out.length + 1;
      bias = adapt(i - oldi, len, oldi === 0);
      n += Math.floor(i / len); i %= len;
      if (n > 0x10ffff) throw new RangeError("bad");
      out.splice(i++, 0, n);
    }
    return String.fromCodePoint(...out);
  }

  // ---- public suffix list
  let pslCache = null;
  function psl() {
    if (pslCache) return pslCache;
    const d = root.NimbusWallet && root.NimbusWallet.psl;
    if (!d) throw new Error("psl_data.js not loaded");
    pslCache = { rules: new Set(d.rules), wild: new Set(d.wild), exc: new Set(d.exc) };
    return pslCache;
  }
  function publicSuffix(host) {
    const p = psl(), labels = String(host).toLowerCase().split("."), n = labels.length;
    let best = 1;
    for (let i = 0; i < n; i++) {
      const cand = labels.slice(i).join("."), k = n - i;
      if (p.exc.has(cand)) return labels.slice(i + 1).join(".");
      if (p.rules.has(cand) && k > best) best = k;
      const parent = labels.slice(i + 1).join(".");
      if (i + 1 < n && p.wild.has(parent) && k > best) best = k;
    }
    return labels.slice(n - best).join(".");
  }
  function etld1(host) {
    const labels = String(host).toLowerCase().split("."), k = publicSuffix(host).split(".").length;
    return labels.length <= k ? null : labels.slice(labels.length - k - 1).join(".");
  }
  const sld = (host) => { const e = etld1(host); return e ? e.split(".")[0] : null; };

  // ---- strict parse of "https://host[:port]" (one trailing slash tolerated). Throws {reason}.
  const LABEL_RE = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;
  const PORT_RE = /^[1-9][0-9]{0,4}$/;
  const fail = (reason) => { const e = new Error(reason); e.reason = reason; return e; };
  function looksNumericHost(host) { const last = host.split(".").pop(); return /^[0-9]+$/.test(last) || /^0[xX][0-9a-fA-F]*$/.test(last); }
  const isAscii = (s) => !/[^\x00-\x7f]/.test(s);

  function parseOrigin(s) {
    if (typeof s !== "string" || !s || s.length > MAX_ORIGIN_LEN) throw fail("malformed");
    if (/[\x00-\x20\x7f]/.test(s) || s.includes("\\") || s.includes("%")) throw fail("malformed");
    if (s.slice(0, 8).toLowerCase() !== "https://") {
      if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(s)) throw fail("not_https");
      throw fail("malformed");
    }
    let rest = s.slice(8);
    if (rest.split("/")[0].split("?")[0].split("#")[0].includes("@")) throw fail("userinfo");
    if (rest.endsWith("/") && !/[\/?#]/.test(rest.slice(0, -1))) rest = rest.slice(0, -1);
    if (!rest || /[\/?#]/.test(rest)) throw fail(rest ? "not_an_origin" : "malformed");
    if (rest.startsWith("[")) throw fail("ip_host");
    let host = rest, portS = null;
    if (rest.includes(":")) {
      const i = rest.lastIndexOf(":");
      host = rest.slice(0, i); portS = rest.slice(i + 1);
      if (host.includes(":")) throw fail("malformed");
      if (!PORT_RE.test(portS) || parseInt(portS, 10) > 65535) throw fail("bad_port");
    }
    if (!host) throw fail("malformed");
    if (host.endsWith(".")) throw fail("trailing_dot");
    const port = portS === null || parseInt(portS, 10) === 443 ? null : parseInt(portS, 10);
    let idn = false;
    const ascii = isAscii(host);
    const hostL = ascii ? host.toLowerCase() : host.normalize("NFC").toLowerCase();
    if (ascii && looksNumericHost(hostL)) throw fail("ip_host");
    const labels = hostL.split(".");
    if (labels.some((l) => l === "")) throw fail("invalid_host");
    const uni = [], asc = [];
    for (const lab of labels) {
      if (isAscii(lab)) {
        if (!LABEL_RE.test(lab)) throw fail("invalid_host");
        if (lab.startsWith("xn--")) {
          idn = true;
          let dec;
          try { dec = punyDecode(lab.slice(4)); } catch (e) { throw fail("invalid_host"); }
          if (!dec || isAscii(dec)) throw fail("invalid_host");
          uni.push(dec);
        } else uni.push(lab);
        asc.push(lab);
      } else {
        idn = true;
        if (Array.from(lab).some((c) => !(/[\p{L}\p{N}\p{M}]|-/u.test(c))) || lab.startsWith("-") || lab.endsWith("-")) throw fail("invalid_host");
        uni.push(lab);
        let a;
        try { a = new URL("https://" + lab + ".invalid").hostname.slice(0, -".invalid".length); } catch (e) { throw fail("invalid_host"); }
        asc.push(a);
      }
    }
    const asciiHost = asc.join(".");
    if (asciiHost.length > 253 || asc.some((l) => l.length > 63)) throw fail("invalid_host");
    if (!asciiHost.includes(".")) throw fail("no_registrable_domain");
    return { origin: "https://" + asciiHost + (port ? ":" + port : ""), host: asciiHost, port, idn, unicodeHost: uni.join(".") };
  }
  const safeParse = (o) => { try { return parseOrigin(o); } catch (e) { return null; } };

  // Why a page origin string must never receive a secret by itself (null when it is a plausible https origin).
  function strictRefusal(origin) {
    let p;
    try { p = parseOrigin(origin); } catch (e) { return e.reason; }
    if (p.idn) return p.unicodeHost.split(".").some(isMixedScript) ? "mixed_script" : "punycode";
    return null;
  }

  // Origin of any http(s) URL (WHATWG), lowercase, default port stripped, or null. For tickets and navigation.
  function originOf(url) {
    if (typeof url !== "string" || !url || url.length > 4096) return null;
    let u; try { u = new URL(url); } catch (e) { return null; }
    if (u.protocol !== "https:" && u.protocol !== "http:") return null;
    if (!u.hostname) return null;
    const def = u.protocol === "https:" ? "443" : "80";
    return u.protocol + "//" + u.hostname + (u.port && u.port !== def ? ":" + u.port : "");
  }
  // Origin of a full https URL via the strict rules, or null (twin of origin_of_url)
  function originOfUrl(url) {
    if (typeof url !== "string" || !url.toLowerCase().startsWith("https://")) return null;
    const m = /^(https:\/\/[^\/?#]*)/i.exec(url);
    const p = m && safeParse(m[1]);
    return p ? p.origin : null;
  }

  // ---- the gate
  function bound(binding) {
    const out = [];
    for (const lst of [(binding && binding.origins) || [], (binding && binding.payment_iframe_origins) || []]) {
      for (const o of lst) { const p = safeParse(o); if (p && !p.idn) out.push(p); }
    }
    return out;
  }
  function whyNot(page, b) {
    const pageE = etld1(page.host);
    for (const x of b) if (page.host === x.host && page.port !== x.port) return "port_mismatch";
    for (const x of b) if (pageE && pageE === etld1(x.host)) return "subdomain_not_listed";
    const pageSld = sld(page.host) || "";
    for (const x of b) { const e = etld1(x.host) || x.host; if (("." + page.host + ".").includes("." + e + ".")) return "embedded_domain"; }
    for (const x of b) { const s = sld(x.host) || ""; if (pageSld && s && loose(pageSld) === loose(s)) return "lookalike"; }
    for (const x of b) { const s = sld(x.host) || ""; if (s.length >= 4 && page.host.replace(/-/g, "").replace(/\./g, "").includes(s)) return "brand_in_domain"; }
    return "origin_mismatch";
  }
  function verdict(ok, reason, origin, e1, matched) {
    return { ok, reason, origin: origin || null, etld1: e1 || null, matched: matched || null, suspicious: !ok && SUSPICIOUS.has(reason), match: ok ? "origin" : null };
  }
  // binding: {origins, payment_iframe_origins}. opts.role: a non-payment role never matches a payment iframe origin.
  function originMatches(origin, binding, opts) {
    let page;
    try { page = parseOrigin(origin); } catch (e) { return verdict(false, e.reason); }
    const role = opts && opts.role;
    const eff = role && !PAYMENT_ROLES.has(role) ? { origins: binding && binding.origins, payment_iframe_origins: [] } : binding;
    const e1 = etld1(page.host), b = bound(eff);
    if (page.idn) {
      let reason = "punycode";
      if (page.unicodeHost.split(".").some(isMixedScript)) reason = "mixed_script";
      else {
        const sk = loose(page.unicodeHost);
        if (b.some((x) => sk === loose(x.host) || sk.split(".")[0] === loose(sld(x.host) || ""))) reason = "confusable";
      }
      return verdict(false, reason, page.origin, e1);
    }
    if (e1 === null) return verdict(false, "public_suffix", page.origin, null);
    if (!b.length) return verdict(false, "no_binding", page.origin, e1);
    for (const x of b) {
      if (x.origin === page.origin) {
        const pay = ((eff && eff.payment_iframe_origins) || []).some((o) => { const q = safeParse(o); return q && q.origin === x.origin; })
          && !((eff && eff.origins) || []).some((o) => { const q = safeParse(o); return q && q.origin === x.origin; });
        const v = verdict(true, "ok", page.origin, e1, x.origin); v.match = pay ? "payment_iframe" : "origin"; return v;
      }
    }
    return verdict(false, whyNot(page, b), page.origin, e1);
  }

  return { parseOrigin, strictRefusal, originOf, originOfUrl, originMatches, skeleton, isMixedScript, etld1, publicSuffix, punyDecode, CONFUSABLES, PAYMENT_ROLES, SUSPICIOUS };
});
