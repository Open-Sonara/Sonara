// The gateway's settings, read from the Worker environment (wrangler.toml [vars], secrets and bindings).

const number = (value, fallback, { min = 0, max = Number.MAX_SAFE_INTEGER } = {}) => {
  if (value === undefined || value === null || value === "") return fallback;
  const n = Number(value);
  return Number.isFinite(n) && n >= min && n <= max ? n : fallback;
};

export const MIN_SECRET_LENGTH = 32;

/**
 * Everything the gateway needs, and what's missing. `problems` lists names only (never values): with any problem
 * the gateway refuses to serve media.
 */
export function readConfig(env) {
  const problems = [];
  if (!env.MEDIA || typeof env.MEDIA.get !== "function" || typeof env.MEDIA.head !== "function") {
    problems.push("the MEDIA R2 bucket binding is missing");
  }
  if (!env.LIMITER || typeof env.LIMITER.idFromName !== "function") {
    problems.push("the LIMITER Durable Object binding is missing");
  }
  const secret = typeof env.GATEWAY_SECRET === "string" ? env.GATEWAY_SECRET.trim() : "";
  if (secret.length < MIN_SECRET_LENGTH) problems.push(`the GATEWAY_SECRET secret isn't set (at least ${MIN_SECRET_LENGTH} characters)`);
  const previous = typeof env.GATEWAY_SECRET_PREVIOUS === "string" ? env.GATEWAY_SECRET_PREVIOUS.trim() : "";
  let sonaraUrl = typeof env.SONARA_URL === "string" ? env.SONARA_URL.trim().replace(/\/+$/, "") : "";
  try {
    if (!sonaraUrl || new URL(sonaraUrl).protocol !== "https:") throw new Error("not https");
  } catch {
    problems.push("SONARA_URL must be Sonara's https address");
    sonaraUrl = "";
  }
  const locationId = typeof env.SONARA_LOCATION_ID === "string" ? env.SONARA_LOCATION_ID.trim() : "";
  if (!/^[0-9a-f-]{36}$/i.test(locationId)) problems.push("SONARA_LOCATION_ID isn't set to the storage location's id");
  const origins = String(env.ALLOWED_ORIGINS ?? "*")
    .split(",")
    .map((o) => o.trim().replace(/\/+$/, ""))
    .filter(Boolean);
  return {
    problems,
    secrets: [secret, previous].filter((s) => s.length >= MIN_SECRET_LENGTH),
    sonaraUrl,
    locationId: locationId.toLowerCase(),
    keyPrefix: typeof env.KEY_PREFIX === "string" ? env.KEY_PREFIX.trim() : "",
    allowedOrigins: origins.length ? origins : ["*"],
    limits: {
      skew: number(env.CLOCK_SKEW_SECONDS, 30, { max: 600 }),
      maxStreamsPerUser: number(env.MAX_STREAMS_PER_USER, 0, { max: 1000 }),
      idleSeconds: number(env.STREAM_IDLE_SECONDS, 30, { min: 1, max: 3600 }),
      repeatFactor: number(env.REPEAT_FACTOR, 2, { min: 1, max: 100 }),
      maxRequestsPerToken: number(env.MAX_REQUESTS_PER_TOKEN, 2000, { min: 1 }),
      flushIntervalSeconds: number(env.FLUSH_INTERVAL_SECONDS, 30, { min: 1, max: 3600 }),
      leaseTtlSeconds: number(env.LEASE_TTL_SECONDS, 900, { min: 10, max: 86400 }),
      minResponseBytes: number(env.MIN_RESPONSE_BYTES, 256 * 1024, { min: 1 }),
      topupTimeoutMs: number(env.TOPUP_TIMEOUT_MS, 5000, { min: 100, max: 30000 }),
    },
  };
}
