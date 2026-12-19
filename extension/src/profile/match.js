// Maps a form field descriptor (from the page) to a profile key. Pure, so it is tested without a browser.
// Never maps credentials or payment fields: those come back as { sensitive: true } and are not filled.

const AUTOCOMPLETE = {
  "name": "fullName", "given-name": "firstName", "additional-name": null, "family-name": "lastName",
  "email": "email", "tel": "phone", "tel-national": "phone", "organization": "organization",
  "organization-title": "jobTitle", "url": "website",
  "street-address": "addressLine1", "address-line1": "addressLine1", "address-line2": "addressLine2",
  "address-level2": "city", "address-level1": "region", "postal-code": "postalCode",
  "country": "country", "country-name": "country",
};

const SENSITIVE_AUTOCOMPLETE = /^(cc-|current-password|new-password|one-time-code|username|transaction-)/;
const SENSITIVE_TEXT = /pass(word|wd|code)?\b|pwd|\botp\b|one.?time|verification.?code|security.?code|\bcvv\b|\bcvc\b|card.?(number|no)|credit.?card|debit.?card|expir|\biban\b|routing|account.?(number|no)|\bssn\b|social.?security|aadhaar|aadhar|passport|\bpan\b|\bpin\b|secret|api.?key|token/i;
const SKIP_TYPES = new Set(["password", "hidden", "file", "submit", "button", "reset", "image", "checkbox", "radio", "range", "color"]);

const RULES = [
  ["email", /e-?mail/i],
  ["phone", /phone|mobile|\btel\b|telephone|contact.?(no|number)|whatsapp/i],
  ["firstName", /first.?name|given.?name|fname|forename/i],
  ["lastName", /last.?name|family.?name|surname|lname/i],
  ["postalCode", /post(al)?.?code|zip|pin.?code|postcode/i],
  ["addressLine2", /address.?(line)?.?2|apt|apartment|suite|unit|flat|landmark/i],
  ["addressLine1", /address.?(line)?.?1|street|address/i],
  ["city", /\bcity\b|town|locality|suburb/i],
  ["region", /\bstate\b|province|region|county/i],
  ["country", /country|nation/i],
  ["organization", /company|organi[sz]ation|employer|business.?name/i],
  ["jobTitle", /job.?title|position|designation|occupation|\brole\b/i],
  ["website", /web.?site|homepage|\burl\b|portfolio/i],
  ["fullName", /full.?name|your.?name|\bname\b|contact.?name/i],
];

// field: { type, name, id, label, placeholder, aria, autocomplete, tag }
export function classifyField(field) {
  const f = field || {};
  const type = String(f.type || "text").toLowerCase();
  const ac = String(f.autocomplete || "").toLowerCase().split(/\s+/).filter(Boolean);
  const acMain = ac.length ? ac[ac.length - 1] : "";
  if (type === "password" || SENSITIVE_AUTOCOMPLETE.test(acMain)) return { key: null, sensitive: true, why: "credential or payment field" };
  if (SKIP_TYPES.has(type)) return { key: null, sensitive: false, why: "type " + type };

  const hay = [f.name, f.id, f.label, f.placeholder, f.aria].filter(Boolean).join(" ");
  if (SENSITIVE_TEXT.test(hay)) return { key: null, sensitive: true, why: "looks like a credential, payment or id field" };

  if (acMain && Object.prototype.hasOwnProperty.call(AUTOCOMPLETE, acMain)) {
    const key = AUTOCOMPLETE[acMain];
    return key ? { key, confidence: "high" } : { key: null, why: "no profile value for " + acMain };
  }
  if (type === "email") return { key: "email", confidence: "high" };
  if (type === "tel") return { key: "phone", confidence: "high" };
  if (type === "url") return { key: "website", confidence: "medium" };

  const specific = [f.label, f.aria, f.placeholder, f.name, f.id].filter(Boolean);
  for (const text of specific) {
    for (const [key, re] of RULES) {
      if (re.test(text)) return { key, confidence: text === f.label || text === f.aria ? "high" : "medium" };
    }
  }
  return { key: null, why: "no match" };
}

// Builds the fill plan: which field gets which profile value. Fields already holding text are skipped
// unless overwrite is set.
export function buildPlan(fields, profile, opts = {}) {
  const only = opts.only ? new Set(opts.only) : null;
  const plan = [], skipped = [];
  const used = new Map();
  for (const f of fields) {
    const c = classifyField(f);
    const label = f.label || f.placeholder || f.name || f.id || f.type || "field";
    if (c.sensitive) { skipped.push({ ref: f.ref, label, reason: c.why }); continue; }
    if (!c.key) { if (c.why !== "no match" && !String(c.why).startsWith("type ")) skipped.push({ ref: f.ref, label, reason: c.why }); continue; }
    if (only && !only.has(c.key)) continue;
    const value = profile[c.key];
    if (!value) { skipped.push({ ref: f.ref, label, reason: "profile has no " + c.key }); continue; }
    if (f.filled && !opts.overwrite) { skipped.push({ ref: f.ref, label, reason: "already has a value" }); continue; }
    if (used.has(c.key) && c.confidence !== "high") { skipped.push({ ref: f.ref, label, reason: "duplicate " + c.key }); continue; }
    used.set(c.key, true);
    plan.push({ ref: f.ref, frameId: f.frameId, sig: f.sig, label, key: c.key, value, tag: f.tag });
  }
  return { plan, skipped };
}
