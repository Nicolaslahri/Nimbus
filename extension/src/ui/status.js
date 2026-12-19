// Map the bridge client's status (state: disabled | connecting | connected | backoff | auth_failed | replaced | incompatible)
// to the states the popup and options page know (see messages.js STATES). Pure: no chrome.* access.

export function toUiStatus(st, extra = {}) {
  const s = st && typeof st === "object" ? st : {};
  let state;
  if (s.enabled === false || s.state === "disabled") state = "paused";
  else if (s.state === "connected") state = "connected";
  else if (!s.paired) state = "unpaired";               // no pairing code stored yet: ask for it before anything else
  else if (s.state === "auth_failed") state = "auth_failed";
  else if (s.state === "replaced") state = "replaced";
  else if (s.state === "connecting") state = "connecting";
  else state = "offline";                                // backoff, incompatible, anything unknown
  const out = {
    state, port: s.port, paired: !!s.paired, daemon: s.daemon ? String(typeof s.daemon === "object" ? (s.daemon.version ?? "") : s.daemon) || null : null, v: s.protocol || null,
    lastError: s.lastError ? String(s.lastError.message || s.lastError) : null,
    inflight: s.inflight || 0, queued: s.queued || 0,
  };
  return { ...out, ...extra };
}

// Popup/options show three modes the safety store does not name the same way.
export function siteModeFromLevel(level, source) {
  if (level === "block") return "blocked";
  if (level === "readonly") return "readonly";
  return source === "user" ? "allow" : "ask";             // no rule of the user's: Nimbus asks before anything sensitive
}
export function levelFromSiteMode(mode) {
  if (mode === "allow") return "allow";
  if (mode === "readonly") return "readonly";
  if (mode === "blocked") return "block";
  if (mode === "ask") return null;                        // drop the user's rule, the default policy applies
  throw new Error("unknown site mode " + mode);
}

// Options page profile keys <-> profile/schema.js keys.
const UI_TO_SCHEMA = { fullName: "fullName", email: "email", phone: "phone", address1: "addressLine1", address2: "addressLine2", city: "city", region: "region", postal: "postalCode", country: "country", company: "organization" };
export function profileToSchema(ui) {
  const out = {};
  for (const [k, v] of Object.entries(ui || {})) if (UI_TO_SCHEMA[k]) out[UI_TO_SCHEMA[k]] = v;
  return out;
}
export function profileToUi(schema) {
  const out = {};
  for (const [uk, sk] of Object.entries(UI_TO_SCHEMA)) if (schema && schema[sk]) out[uk] = schema[sk];
  return out;
}

export const hostFromOrigin = (origin) => { try { return new URL(origin).hostname.toLowerCase(); } catch { return ""; } };
export const stripWildcard = (p) => String(p || "").trim().toLowerCase().replace(/^\*\./, "");
