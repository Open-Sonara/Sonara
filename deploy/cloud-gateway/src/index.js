// Sonara cloud gateway: a Cloudflare Worker that serves media from a private R2 bucket to players holding a
// Sonara-signed playback token, within the token's byte budget, the user's simultaneous streams and Sonara's
// allowances. See README.md.
//
// Routes:
//   GET|HEAD /m/<token>   the object named in the token (Range, If-Range; 206 for ranges)
//   OPTIONS  /m/<token>   CORS preflight
//   GET      /health      whether the gateway is configured (names of what's missing, never values)
// (under any path prefix, for a route such as example.com/sonara/*)

import { readConfig } from "./config.js";
import { GatewayLimiter } from "./limiter.js";
import { ifRangeMatches, parseRange } from "./ranges.js";
import { verifyToken } from "./token.js";

export { GatewayLimiter };

const EXPOSED = "Content-Range, Content-Length, Accept-Ranges, ETag, Last-Modified, Content-Type";
const MESSAGES = {
  misconfigured: "The gateway isn't configured.",
  not_found: "Not found.",
  method_not_allowed: "Only GET and HEAD are allowed.",
  invalid_token: "This playback link isn't valid.",
  token_expired: "This playback link has expired. Ask Sonara for a new one.",
  wrong_location: "This playback link is for another storage location.",
  key_not_allowed: "This playback link names a file outside this gateway's folder.",
  budget_exhausted: "This playback link's transfer allowance is used up. Ask Sonara for a new one.",
  too_many_streams: "Too many streams at once for this account.",
  too_many_requests: "Too many requests for this playback link.",
  range_not_satisfiable: "The requested range is outside the file.",
  limiter_unavailable: "The gateway can't check the transfer allowance right now.",
  storage_unavailable: "The storage can't be reached right now.",
};

function corsHeaders(request, config) {
  const headers = {};
  const origin = request.headers.get("origin");
  if (config.allowedOrigins.includes("*")) headers["Access-Control-Allow-Origin"] = "*";
  else if (origin && config.allowedOrigins.includes(origin.replace(/\/+$/, ""))) {
    headers["Access-Control-Allow-Origin"] = origin;
    headers.Vary = "Origin";
  }
  if (headers["Access-Control-Allow-Origin"]) headers["Access-Control-Expose-Headers"] = EXPOSED;
  return headers;
}

function failure(status, code, { cors = {}, extra = {}, retryAfter } = {}) {
  const headers = { "Content-Type": "application/json", "Cache-Control": "no-store", ...cors, ...extra };
  if (retryAfter) headers["Retry-After"] = String(retryAfter);
  return new Response(JSON.stringify({ error: code, message: MESSAGES[code] ?? code }), { status, headers });
}

async function callLimiter(env, user, path, body) {
  const stub = env.LIMITER.get(env.LIMITER.idFromName(user));
  const response = await stub.fetch(`https://limiter${path}`, { method: "POST", body: JSON.stringify(body) });
  if (!response.ok) throw new Error(`limiter ${response.status}`);
  return response.json();
}

/** The object's bytes counted as they're pulled by the client; `onDone(sent)` when finished or cancelled. */
function countedBody(source, length, onDone) {
  let sent = 0;
  const counter = new TransformStream({
    transform(chunk, controller) {
      sent += chunk.byteLength;
      controller.enqueue(chunk);
    },
  });
  const done = source
    .pipeTo(counter.writable)
    .catch(() => {})
    .then(() => onDone(sent));
  let body = counter.readable;
  if (typeof FixedLengthStream === "function") {
    // Workers: a known Content-Length (media players want it) for a body that's streamed
    // eslint-disable-next-line no-undef
    const fixed = new FixedLengthStream(length);
    counter.readable.pipeTo(fixed.writable).catch(() => {});
    body = fixed.readable;
  }
  return { body, done };
}

function objectHeaders(object, claims, cors, nowS) {
  const headers = {
    "Accept-Ranges": "bytes",
    "Content-Type": claims.ct || object.httpMetadata?.contentType || "application/octet-stream",
    // the token is in the address: the browser may keep the response until the token expires, nobody else
    "Cache-Control": `private, max-age=${Math.max(0, Math.min(claims.exp - nowS, 3600))}`,
    ...cors,
  };
  if (object.httpEtag) headers.ETag = object.httpEtag;
  if (object.uploaded) headers["Last-Modified"] = new Date(object.uploaded).toUTCString();
  return headers;
}

async function serve(request, env, ctx, config, token, cors) {
  const nowS = Math.floor(Date.now() / 1000);
  const verified = await verifyToken(token, config.secrets, { now: nowS, skew: config.limits.skew });
  if (!verified.ok) return failure(403, verified.code, { cors });
  const claims = verified.claims;
  if (claims.loc.toLowerCase() !== config.locationId) return failure(403, "wrong_location", { cors });
  if (config.keyPrefix && !claims.k.startsWith(config.keyPrefix)) return failure(403, "key_not_allowed", { cors });

  if (request.method === "HEAD") {
    let counted;
    try {
      counted = await callLimiter(env, claims.u, "/touch", { claims });
    } catch {
      return failure(503, "limiter_unavailable", { cors });
    }
    if (!counted.ok) return failure(counted.status, counted.code, { cors, retryAfter: counted.retryAfter });
    let meta;
    try {
      meta = await env.MEDIA.head(claims.k);
    } catch {
      return failure(503, "storage_unavailable", { cors });
    }
    if (!meta) return failure(404, "not_found", { cors });
    return new Response(null, { status: 200, headers: { ...objectHeaders(meta, claims, cors, nowS), "Content-Length": String(meta.size) } });
  }

  const rangeHeader = request.headers.get("range");
  const ifRange = request.headers.get("if-range");
  let size = claims.sz;
  let meta = null;
  if (size === null || size === undefined || (ifRange && rangeHeader)) {
    try {
      meta = await env.MEDIA.head(claims.k);
    } catch {
      return failure(503, "storage_unavailable", { cors });
    }
    if (!meta) return failure(404, "not_found", { cors });
    size = meta.size;
  }
  let range = parseRange(rangeHeader, size);
  if (range.kind === "range" && ifRange && !ifRangeMatches(ifRange, { etag: meta?.httpEtag, lastModified: meta?.uploaded ? new Date(meta.uploaded) : null })) {
    range = { kind: "full" }; // the copy the client has changed: send the whole current object
  }
  if (range.kind === "unsatisfiable") {
    return failure(416, "range_not_satisfiable", { cors, extra: { "Content-Range": `bytes */${size}` } });
  }
  const partial = range.kind === "range";
  if (size === 0) {
    // nothing to send or count but the request
    try {
      await callLimiter(env, claims.u, "/touch", { claims });
    } catch {
      return failure(503, "limiter_unavailable", { cors });
    }
    return new Response(null, { status: 200, headers: { ...objectHeaders(meta ?? {}, claims, cors, nowS), "Content-Length": "0" } });
  }

  let lease;
  try {
    lease = await callLimiter(env, claims.u, "/reserve", {
      claims,
      token,
      start: partial ? range.start : 0,
      end: partial ? range.end : size - 1,
      openEnded: partial && range.openEnded,
      exact: !partial,
    });
  } catch {
    return failure(503, "limiter_unavailable", { cors });
  }
  if (!lease.ok) return failure(lease.status, lease.code, { cors, retryAfter: lease.retryAfter });
  const settle = (sent) => callLimiter(env, claims.u, "/settle", { jti: claims.jti, lease: lease.lease, sent }).catch(() => {});

  let object;
  try {
    object = await env.MEDIA.get(claims.k, { range: { offset: lease.start, length: lease.end - lease.start + 1 } });
  } catch {
    ctx.waitUntil(settle(0));
    return failure(503, "storage_unavailable", { cors });
  }
  if (!object) {
    ctx.waitUntil(settle(0));
    return failure(404, "not_found", { cors });
  }
  // the object may have changed since Sonara signed the token: describe what R2 actually sends
  const total = object.size;
  if (lease.start >= total) {
    if (object.body) ctx.waitUntil(object.body.cancel().catch(() => {}));
    ctx.waitUntil(settle(0));
    return failure(416, "range_not_satisfiable", { cors, extra: { "Content-Range": `bytes */${total}` } });
  }
  const end = Math.min(lease.end, total - 1);
  const length = end - lease.start + 1;
  const { body, done } = countedBody(object.body, length, (sent) => settle(sent));
  ctx.waitUntil(done);
  const headers = { ...objectHeaders(object, claims, cors, nowS), "Content-Length": String(length) };
  if (partial) headers["Content-Range"] = `bytes ${lease.start}-${end}/${total}`;
  return new Response(body, { status: partial ? 206 : 200, headers });
}

export default {
  async fetch(request, env, ctx) {
    const config = readConfig(env);
    const url = new URL(request.url);
    // the gateway may live under a path of its domain (a route like example.com/sonara/*): match the end
    if (url.pathname === "/health" || url.pathname.endsWith("/health")) {
      const ok = config.problems.length === 0;
      return new Response(JSON.stringify({ ok, problems: config.problems }), {
        status: ok ? 200 : 500,
        headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
      });
    }
    const match = /\/m\/([A-Za-z0-9._-]+)$/.exec(url.pathname);
    if (!match) return failure(404, "not_found");
    const cors = corsHeaders(request, config);
    if (config.problems.length) {
      // never serve without the bucket binding, the limiter or the secret: refuse instead
      return failure(500, "misconfigured", { cors });
    }
    if (request.method === "OPTIONS") {
      return new Response(null, {
        status: 204,
        headers: {
          ...cors,
          "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
          "Access-Control-Allow-Headers": "Range, If-Range",
          "Access-Control-Max-Age": "86400",
        },
      });
    }
    if (request.method !== "GET" && request.method !== "HEAD") {
      return failure(405, "method_not_allowed", { cors, extra: { Allow: "GET, HEAD, OPTIONS" } });
    }
    return serve(request, env, ctx, config, match[1], cors);
  },
};
