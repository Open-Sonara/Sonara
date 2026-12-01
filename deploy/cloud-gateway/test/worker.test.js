import assert from "node:assert/strict";
import { describe, test } from "node:test";

import worker from "../src/index.js";
import { signCallback, signToken } from "../src/token.js";
import { bytes, claimsFor, FakeContext, FakeSonara, LOCATION, makeEnv, PREVIOUS, SECRET } from "./fakes.js";

const MB = 1024 * 1024;
const KEY = "music/song.flac";

async function request(env, token, { method = "GET", headers = {} } = {}) {
  const ctx = new FakeContext();
  const response = await worker.fetch(new Request(`https://gateway.test/m/${token}`, { method, headers }), env, ctx);
  const body = method === "HEAD" ? new Uint8Array() : new Uint8Array(await response.arrayBuffer());
  await ctx.settled();
  return { response, body };
}

async function setup({ size = 2 * MB, claims = {}, env: overrides = {}, sonara } = {}) {
  const { env, sonara: fake } = makeEnv(overrides, sonara ? { sonara } : undefined);
  const data = bytes(size);
  env.MEDIA?.put?.(KEY, data);
  const c = claimsFor({ k: KEY, sz: size, b: size, ...claims });
  return { env, sonara: fake, data, claims: c, token: await signToken(c, SECRET) };
}

const json = (body) => JSON.parse(new TextDecoder().decode(body));
const flush = (env, user = "user-1") => env.LIMITER.get(env.LIMITER.idFromName(user)).fetch("https://limiter/flush", { method: "POST", body: "{}" });

describe("serving media", () => {
  test("a range is served as 206 with the right headers and bytes", async () => {
    const { env, data, token } = await setup();
    const { response, body } = await request(env, token, { headers: { Range: "bytes=100-199" } });
    assert.equal(response.status, 206);
    assert.equal(response.headers.get("content-range"), `bytes 100-199/${data.length}`);
    assert.equal(response.headers.get("content-length"), "100");
    assert.equal(response.headers.get("accept-ranges"), "bytes");
    assert.equal(response.headers.get("content-type"), "audio/flac");
    assert.equal(response.headers.get("etag"), '"abc123"');
    assert.match(response.headers.get("cache-control"), /^private, max-age=\d+$/);
    assert.deepEqual(body, data.slice(100, 200));
    assert.equal(env.MEDIA.ops.head, 0, "the size came with the token: no extra storage request");
  });

  test("the gateway can live under a path of its domain", async () => {
    const { env, data, token } = await setup();
    const ctx = new FakeContext();
    const response = await worker.fetch(new Request(`https://example.test/sonara/m/${token}`, { headers: { Range: "bytes=0-9" } }), env, ctx);
    assert.equal(response.status, 206);
    assert.deepEqual(new Uint8Array(await response.arrayBuffer()), data.slice(0, 10));
    await ctx.settled();
    const health = await worker.fetch(new Request("https://example.test/sonara/health"), env, new FakeContext());
    assert.equal(health.status, 200);
  });

  test("Safari's two-byte probe and an open-ended range", async () => {
    const { env, data, token } = await setup();
    const probe = await request(env, token, { headers: { Range: "bytes=0-1" } });
    assert.equal(probe.response.status, 206);
    assert.deepEqual(probe.body, data.slice(0, 2));
    const rest = await request(env, token, { headers: { Range: "bytes=0-" } });
    assert.equal(rest.response.status, 206);
    assert.equal(rest.body.length, data.length);
  });

  test("without Range the whole object is sent (200)", async () => {
    const { env, data, token } = await setup({ size: 300_000 });
    const { response, body } = await request(env, token);
    assert.equal(response.status, 200);
    assert.equal(response.headers.get("content-length"), String(data.length));
    assert.equal(body.length, data.length);
  });

  test("HEAD answers the size without a body", async () => {
    const { env, data, token } = await setup();
    const { response } = await request(env, token, { method: "HEAD" });
    assert.equal(response.status, 200);
    assert.equal(response.headers.get("content-length"), String(data.length));
  });

  test("If-Range: a matching tag keeps the range, a changed object sends everything", async () => {
    const { env, data, token } = await setup({ size: 300_000 });
    const same = await request(env, token, { headers: { Range: "bytes=10-19", "If-Range": '"abc123"' } });
    assert.equal(same.response.status, 206);
    const changed = await request(env, token, { headers: { Range: "bytes=10-19", "If-Range": '"old"' } });
    assert.equal(changed.response.status, 200);
    assert.equal(changed.body.length, data.length);
  });

  test("a range past the end is 416 with the size", async () => {
    const { env, data, token } = await setup();
    const { response } = await request(env, token, { headers: { Range: `bytes=${data.length}-` } });
    assert.equal(response.status, 416);
    assert.equal(response.headers.get("content-range"), `bytes */${data.length}`);
  });

  test("a missing object is 404, and nothing is counted", async () => {
    const { env, claims } = await setup();
    const token = await signToken({ ...claims, k: "music/gone.flac", jti: "gone" }, SECRET);
    const { response } = await request(env, token, { headers: { Range: "bytes=0-9" } });
    assert.equal(response.status, 404);
  });

  test("CORS: allowed origins only, and preflight", async () => {
    const { env, token } = await setup({ env: { ALLOWED_ORIGINS: "https://music.example" } });
    const ok = await request(env, token, { headers: { Range: "bytes=0-9", Origin: "https://music.example" } });
    assert.equal(ok.response.headers.get("access-control-allow-origin"), "https://music.example");
    assert.match(ok.response.headers.get("access-control-expose-headers"), /Content-Range/);
    const other = await request(env, token, { headers: { Range: "bytes=0-9", Origin: "https://evil.example" } });
    assert.equal(other.response.headers.get("access-control-allow-origin"), null);
    const preflight = await worker.fetch(new Request(`https://gateway.test/m/${token}`, { method: "OPTIONS", headers: { Origin: "https://music.example" } }), env, new FakeContext());
    assert.equal(preflight.status, 204);
    assert.match(preflight.headers.get("access-control-allow-headers"), /Range/);
  });
});

describe("refusals", () => {
  test("the gateway refuses to run without its bucket binding, limiter or secret", async () => {
    for (const missing of [{ MEDIA: undefined }, { LIMITER: undefined }, { GATEWAY_SECRET: "short" }, { SONARA_URL: "http://sonara.test" }]) {
      const { env, token } = await setup({ env: missing });
      const { response } = await request(env, token, { headers: { Range: "bytes=0-9" } });
      assert.equal(response.status, 500, JSON.stringify(Object.keys(missing)));
      const health = await worker.fetch(new Request("https://gateway.test/health"), env, new FakeContext());
      assert.equal(health.status, 500);
      const report = await health.json();
      assert.equal(report.ok, false);
      assert.ok(!JSON.stringify(report).includes(SECRET), "never the secret");
    }
    const { env } = await setup();
    const health = await worker.fetch(new Request("https://gateway.test/health"), env, new FakeContext());
    assert.deepEqual(await health.json(), { ok: true, problems: [] });
  });

  test("bad, expired, foreign and out-of-folder tokens are refused with 403", async () => {
    const { env, claims } = await setup();
    const now = Math.floor(Date.now() / 1000);
    const cases = {
      invalid_token: await signToken(claims, "another-secret-another-secret-0123"),
      token_expired: await signToken({ ...claims, iat: now - 600, exp: now - 100 }, SECRET),
      wrong_location: await signToken({ ...claims, loc: "0193a4f0-0000-7000-8000-000000000999" }, SECRET),
      key_not_allowed: await signToken({ ...claims, k: "private/backup.tar" }, SECRET),
    };
    for (const [code, token] of Object.entries(cases)) {
      const { response, body } = await request(env, token, { headers: { Range: "bytes=0-9" } });
      assert.equal(response.status, 403, code);
      assert.equal(json(body).error, code);
      assert.equal(response.headers.get("cache-control"), "no-store");
    }
    assert.equal(env.MEDIA.ops.get, 0, "storage is never read for a refused request");
  });

  test("the previous secret still works during a rotation", async () => {
    const { env, claims } = await setup({ env: { GATEWAY_SECRET_PREVIOUS: PREVIOUS } });
    const token = await signToken(claims, PREVIOUS);
    const { response } = await request(env, token, { headers: { Range: "bytes=0-9" } });
    assert.equal(response.status, 206);
  });

  test("past the budget: 403, and the same token keeps serving what it already counted", async () => {
    const { env, token } = await setup({ size: 2 * MB, claims: { b: MB } });
    const first = await request(env, token, { headers: { Range: "bytes=0-" } });
    assert.equal(first.response.status, 206);
    assert.equal(first.body.length, MB, "cut at the budget");
    const more = await request(env, token, { headers: { Range: `bytes=${MB}-` } });
    assert.equal(more.response.status, 403);
    assert.equal(json(more.body).error, "budget_exhausted");
    const again = await request(env, token, { headers: { Range: "bytes=0-1023" } });
    assert.equal(again.response.status, 206);
  });

  test("parallel requests on one token can't get more than its budget", async () => {
    const { env, token } = await setup({ size: 4 * MB, claims: { b: MB } });
    const chunk = 256 * 1024;
    const results = await Promise.all(
      Array.from({ length: 16 }, (_, i) => request(env, token, { headers: { Range: `bytes=${i * chunk}-${(i + 1) * chunk - 1}` } })),
    );
    const served = results.filter((r) => r.response.status === 206);
    assert.equal(served.length, 4);
    assert.equal(served.reduce((sum, r) => sum + r.body.length, 0), MB);
  });

  test("too many devices streaming at once: 429 with Retry-After", async () => {
    const { env, claims } = await setup({ claims: { ms: 1 } });
    const phone = await signToken({ ...claims, d: "phone", jti: "j-phone" }, SECRET);
    const tv = await signToken({ ...claims, d: "tv", jti: "j-tv" }, SECRET);
    assert.equal((await request(env, phone, { headers: { Range: "bytes=0-9" } })).response.status, 206);
    const refused = await request(env, tv, { headers: { Range: "bytes=0-9" } });
    assert.equal(refused.response.status, 429);
    assert.equal(refused.response.headers.get("retry-after"), "30");
  });

  test("a storage outage is 503 and costs nothing", async () => {
    const { env, token, claims } = await setup();
    env.MEDIA.failing = true;
    const { response } = await request(env, token, { headers: { Range: "bytes=0-9" } });
    assert.equal(response.status, 503);
    env.MEDIA.failing = false;
    await flush(env);
    // the failed attempt reserved nothing that stays counted
    const limiter = env.LIMITER.instance(claims.u).limiter;
    assert.equal(limiter.tokens.get(claims.jti).unique, 0);
  });
});

describe("reports to Sonara", () => {
  test("bytes actually sent are reported, signed with the shared secret", async () => {
    const sonara = new FakeSonara();
    const { env, token, claims } = await setup({ sonara });
    await request(env, token, { headers: { Range: "bytes=0-9999" } });
    await request(env, token, { headers: { Range: "bytes=5000-14999" } }); // half repeats
    await flush(env);
    const [entry] = sonara.usage();
    assert.equal(entry.token_id, claims.jti);
    assert.equal(entry.unique_bytes, 15000);
    assert.equal(entry.gross_bytes, 20000);
    assert.equal(entry.requests, 2);
    assert.equal(sonara.received[0].location, LOCATION);
  });

  test("a client that stops reading is charged only for what it pulled", async () => {
    const sonara = new FakeSonara();
    const { env, token, claims } = await setup({ size: 2 * MB, sonara });
    const ctx = new FakeContext();
    const response = await worker.fetch(new Request(`https://gateway.test/m/${token}`, { headers: { Range: "bytes=0-" } }), env, ctx);
    const reader = response.body.getReader();
    let got = 0;
    while (got < 128 * 1024) {
      const { value } = await reader.read();
      got += value.byteLength;
    }
    await reader.cancel();
    await ctx.settled();
    const limiter = env.LIMITER.instance(claims.u).limiter;
    const t = limiter.tokens.get(claims.jti);
    assert.ok(t.unique >= got && t.unique < MB, `counted ${t.unique} of ${2 * MB}`);
    assert.equal(Object.keys(t.leases).length, 0);
  });

  test("signatures match what Sonara verifies (kind, location, timestamp, body)", async () => {
    const seen = [];
    const fetchSpy = async (url, init) => {
      seen.push({ url, init });
      return Response.json({ accepted: 1 });
    };
    const sonara = { fetch: fetchSpy, usage: () => [] };
    const { env, token } = await setup({ sonara });
    await request(env, token, { headers: { Range: "bytes=0-9" } });
    await flush(env);
    assert.equal(seen.length, 1);
    const { url, init } = seen[0];
    assert.equal(url, `https://sonara.test/api/v1/storage/gateway/${LOCATION}/usage`);
    const ts = init.headers["X-Sonara-Gateway-Timestamp"];
    const expected = await signCallback(SECRET, "usage", LOCATION, ts, init.body);
    assert.equal(init.headers["X-Sonara-Gateway-Signature"], `v1=${expected}`);
  });

  test("an evicted limiter keeps its counts", async () => {
    const { env, token, claims } = await setup({ size: 2 * MB, claims: { b: MB } });
    await request(env, token, { headers: { Range: "bytes=0-" } });
    env.LIMITER.evict(claims.u);
    const after = await request(env, token, { headers: { Range: `bytes=${MB}-` } });
    assert.equal(after.response.status, 403);
  });
});
