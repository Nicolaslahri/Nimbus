// Profile schema: the only personal data Nimbus may type into a form on the user's behalf.
// Credentials, payment data and government ids are NOT representable here, by design.

export const PROFILE_KEYS = [
  "fullName", "firstName", "lastName",
  "email", "phone",
  "organization", "jobTitle", "website",
  "addressLine1", "addressLine2", "city", "region", "postalCode", "country",
];

export const PROFILE_LABELS = {
  fullName: "Full name", firstName: "First name", lastName: "Last name",
  email: "Email", phone: "Phone",
  organization: "Organization", jobTitle: "Job title", website: "Website",
  addressLine1: "Address line 1", addressLine2: "Address line 2",
  city: "City", region: "State / region", postalCode: "Postal code", country: "Country",
};

const MAX_VALUE = 200;

// Words that mark a key or a value label as a secret. Anything matching is dropped on save.
const FORBIDDEN = /pass(word|wd|code)?|pwd|secret|token|otp|one.?time|2fa|mfa|pin\b|cvv|cvc|card|iban|routing|account.?(no|num)|ssn|social.?sec|aadhaar|aadhar|passport|\bpan\b|api.?key|private.?key|seed|mnemonic/i;

export function isForbiddenKey(key) {
  return FORBIDDEN.test(String(key));
}

function clean(v) {
  return String(v == null ? "" : v).replace(/[\u0000-\u001f\u007f]/g, " ").replace(/\s+/g, " ").trim().slice(0, MAX_VALUE);
}

// Returns { profile, dropped } where profile has only known keys with non-empty string values.
export function sanitizeProfile(input) {
  const profile = {};
  const dropped = [];
  for (const [k, v] of Object.entries(input && typeof input === "object" ? input : {})) {
    if (isForbiddenKey(k)) { dropped.push(k); continue; }
    if (!PROFILE_KEYS.includes(k)) { dropped.push(k); continue; }
    const s = clean(v);
    if (s) profile[k] = s;
  }
  // derive the missing name parts so forms that ask for either shape can be filled
  if (profile.fullName && !profile.firstName) {
    const parts = profile.fullName.split(" ");
    profile.firstName = parts[0];
    if (parts.length > 1 && !profile.lastName) profile.lastName = parts.slice(1).join(" ");
  }
  if (!profile.fullName && (profile.firstName || profile.lastName)) {
    profile.fullName = [profile.firstName, profile.lastName].filter(Boolean).join(" ");
  }
  return { profile, dropped };
}
