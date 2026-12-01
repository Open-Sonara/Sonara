// Sonara playback tokens and signed callbacks (HMAC-SHA256 with the secret shared with Sonara).
//
// Token: "v1." + base64url(claims JSON) + "." + base64url(HMAC-SHA256(secret, "v1." + base64url(claims JSON))).
// Sonara signs it (server/sonara/services/storage/gateway.py); the gateway only verifies it. The claims:
//   v    1
//   loc  storage location id          k    object key in the bucket (the location's prefix included)
//   u    user id                      d    device id or null
//   sid  stream id                    jti  nonce: the token's identity for accounting
//   iat  issued at (unix seconds)     exp  expiry (unix seconds)
//   b    byte budget (unique bytes)   sz   object size or null
//   ct   content type or null         mt   "audio" | "video"
//   p    purpose: stream | prefetch | offline | sync
//   ms   most simultaneous streams for this user (0: no limit from Sonara)
//   top  whether the gateway may ask Sonara to top the budget up
//
// Callback signature: hex(HMAC-SHA256(secret, "v1:" + kind + ":" + location id + ":" + timestamp + ":" + body)),
// sent as `X-Sonara-Gateway-Signature: v1=<hex>[,v1=<hex>]` (one per configured secret, so a secret can be rotated
// without a gap) with `X-Sonara-Gateway-Timestamp: <unix seconds>`.

const encoder = new TextEncoder();
const decoder = new TextDecoder();
const keyCache = new Map();

export const PURPOSES = Object.freeze(["stream", "prefetch", "offline", "sync"]);

export function b64urlEncode(bytes) {
  let binary = "";
  for (const b of bytes) binary += String.fromCharCode(b);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function b64urlDecode(text) {
  if (!/^[A-Za-z0-9_-]*$/.test(text)) throw new Error("not base64url");
  const padded = text.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((text.length + 3) % 4);
  const binary = atob(padded);
  const out = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) out[i] = binary.charCodeAt(i);
  return out;
}

function hmacKey(secret) {
  let key = keyCache.get(secret);
  if (!key) {
    key = crypto.subtle.importKey("raw", encoder.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign", "verify"]);
    keyCache.set(secret, key);
  }
  return key;
}

async function sign(secret, data) {
  return new Uint8Array(await crypto.subtle.sign("HMAC", await hmacKey(secret), data));
}

function hex(bytes) {
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

const isId = (v) => typeof v === "string" && v.length > 0 && v.length <= 64;
const isCount = (v) => Number.isSafeInteger(v) && v >= 0;

function validClaims(c) {
  return (
    c !== null &&
    typeof c === "object" &&
    c.v === 1 &&
    isId(c.loc) &&
    typeof c.k === "string" &&
    c.k.length > 0 &&
    c.k.length <= 1024 &&
    isId(c.u) &&
    (c.d === null || c.d === undefined || isId(c.d)) &&
    isId(c.sid) &&
    isId(c.jti) &&
    isCount(c.iat) &&
    isCount(c.exp) &&
    isCount(c.b) &&
    (c.sz === null || c.sz === undefined || isCount(c.sz)) &&
    (c.mt === "audio" || c.mt === "video") &&
    PURPOSES.includes(c.p) &&
    isCount(c.ms ?? 0) &&
    typeof (c.top ?? false) === "boolean"
  );
}

/** Make a token (Sonara does this; here for tests and tooling). */
export async function signToken(claims, secret) {
  const payload = b64urlEncode(encoder.encode(JSON.stringify(claims)));
  const signed = `v1.${payload}`;
  return `${signed}.${b64urlEncode(await sign(secret, encoder.encode(signed)))}`;
}

/**
 * Verify a token against the configured secrets (the current one, then the previous one during a rotation). The
 * signature check is constant-time (`crypto.subtle.verify`). Expiry and issue time allow `skew` seconds of clock
 * difference. Returns `{ ok: true, claims }` or `{ ok: false, code }` with code `invalid_token` or `token_expired`.
 */
export async function verifyToken(token, secrets, { now, skew }) {
  if (typeof token !== "string" || token.length > 4096) return { ok: false, code: "invalid_token" };
  const parts = token.split(".");
  if (parts.length !== 3 || parts[0] !== "v1") return { ok: false, code: "invalid_token" };
  let signature;
  try {
    signature = b64urlDecode(parts[2]);
  } catch {
    return { ok: false, code: "invalid_token" };
  }
  const data = encoder.encode(`v1.${parts[1]}`);
  let valid = false;
  for (const secret of secrets) {
    if (!secret) continue;
    // every configured secret is tried, so the time taken doesn't tell which one matched
    const match = await crypto.subtle.verify("HMAC", await hmacKey(secret), signature, data);
    valid = valid || match;
  }
  if (!valid) return { ok: false, code: "invalid_token" };
  let claims;
  try {
    claims = JSON.parse(decoder.decode(b64urlDecode(parts[1])));
  } catch {
    return { ok: false, code: "invalid_token" };
  }
  if (!validClaims(claims)) return { ok: false, code: "invalid_token" };
  if (claims.iat > now + skew) return { ok: false, code: "invalid_token" };
  if (now > claims.exp + skew) return { ok: false, code: "token_expired" };
  return { ok: true, claims: { ms: 0, top: false, d: null, sz: null, ct: null, ...claims } };
}

/** The signature of one callback body (hex). */
export async function signCallback(secret, kind, locationId, timestamp, body) {
  const head = encoder.encode(`v1:${kind}:${locationId}:${timestamp}:`);
  const bytes = typeof body === "string" ? encoder.encode(body) : body;
  const data = new Uint8Array(head.length + bytes.length);
  data.set(head, 0);
  data.set(bytes, head.length);
  return hex(await sign(secret, data));
}

/** The `X-Sonara-Gateway-Signature` value: one `v1=` signature per configured secret. */
export async function callbackSignatureHeader(secrets, kind, locationId, timestamp, body) {
  const out = [];
  for (const secret of secrets) if (secret) out.push(`v1=${await signCallback(secret, kind, locationId, timestamp, body)}`);
  return out.join(",");
}
