// Pages the extension cannot (or must not) script. Pure functions, no chrome.* needed.

const BLOCKED_SCHEMES = new Set([
  "chrome:", "chrome-untrusted:", "chrome-search:", "chrome-error:", "chrome-extension:", "devtools:", "edge:", "brave:",
  "opera:", "vivaldi:", "about:", "view-source:", "moz-extension:", "data:", "javascript:", "vbscript:", "blob:", "ftp:",
  "chrome-native:", "isolated-app:",
]);

// Sites the browser vendor locks against extensions (scripting fails there even with <all_urls>).
const STORE_HOSTS = new Set([
  "chromewebstore.google.com", "microsoftedge.microsoft.com", "addons.opera.com",
]);

/**
 * Classify a URL.
 * @returns {{restricted:boolean, reason?:string, scheme?:string}}
 *  reasons: "internal", "store", "empty", "file", "unknown"
 *  - empty: the extension could not see a URL (no host access yet); callers should try and map the error
 *  - file: file:// works only if the user enabled "Allow access to file URLs" for the extension
 */
export function classifyUrl(url) {
  if (!url || typeof url !== "string") return { restricted: false, reason: "empty" };
  let u;
  try { u = new URL(url); } catch (_) { return { restricted: true, reason: "unknown" }; }
  if (u.protocol === "about:" && u.href === "about:blank") return { restricted: false, reason: "blank", scheme: u.protocol };
  if (BLOCKED_SCHEMES.has(u.protocol)) return { restricted: true, reason: "internal", scheme: u.protocol };
  if (STORE_HOSTS.has(u.hostname)) return { restricted: true, reason: "store", scheme: u.protocol };
  if (u.hostname === "chrome.google.com" && u.pathname.startsWith("/webstore")) return { restricted: true, reason: "store", scheme: u.protocol };
  if (u.protocol === "file:") return { restricted: false, reason: "file", scheme: u.protocol };
  if (u.protocol !== "http:" && u.protocol !== "https:") return { restricted: true, reason: "unknown", scheme: u.protocol };
  return { restricted: false, scheme: u.protocol };
}

export function isRestrictedUrl(url) { return classifyUrl(url).restricted; }

/** A tab's best-known URL: committed, else the one it is loading. */
export function tabUrl(tab) { return (tab && (tab.url || tab.pendingUrl)) || ""; }

export function restrictedMessage(url, reason) {
  const what = reason === "store" ? "a browser extension store page" : reason === "unknown" ? "a page type Nimbus does not handle" : "a browser-internal page";
  return `Nimbus cannot read or control this page: it is ${what}${url ? " (" + String(url).slice(0, 80) + ")" : ""}.`;
}
