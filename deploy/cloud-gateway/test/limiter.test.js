import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { Limiter } from "../src/limiter.js";
import { SonaraClient } from "../src/sonara.js";
import { claimsFor, FakeSonara, FakeStorage, LOCATION, SECRET } from "./fakes.js";

const MB = 1024 * 1024;

function setup({ options = {}, sonara = null, start = Date.now() } = {}) {
  const clock = { ms: start };
  const storage = new FakeStorage();
  let n = 0;
  const client = sonara ? new SonaraClient({ baseUrl: "https://sonara.test", locationId: LOCATION, secrets: [SECRET], fetch: sonara.fetch }) : null;
  const deps = { sonara: client, now: () => clock.ms, options, locationId: LOCATION, randomId: () => `id-${(n += 1)}` };
  const limiter = new Limiter({ storage, ...deps });
  return { limiter, storage, clock, deps };
}

const tokenState = (limiter, claims) => limiter.tokens.get(claims.jti);

describe("range accounting", () => {
  test("overlapping and repeated ranges count each byte once", async () => {
    const { limiter } = setup();
    const claims = claimsFor({ b: 10 * MB });
    const a = await limiter.reserve({ claims, start: 0, end: MB - 1 });
    await limiter.settle({ jti: claims.jti, lease: a.lease, sent: MB });
    const b = await limiter.reserve({ claims, start: MB / 2, end: 2 * MB - 1 }); // half of it counted already
    await limiter.settle({ jti: claims.jti, lease: b.lease, sent: 1.5 * MB });
    const c = await limiter.reserve({ claims, start: 0, end: MB - 1 }); // seeking back: a repeat
    await limiter.settle({ jti: claims.jti, lease: c.lease, sent: MB });
    const t = tokenState(limiter, claims);
    assert.equal(t.unique, 2 * MB, "unique bytes: 0–2 MB once");
    assert.equal(t.gross, 3.5 * MB, "bytes sent, repeats included");
    assert.equal(t.requests, 3);
  });

  test("a retried request isn't counted twice; a cancelled one only counts what it sent", async () => {
    const { limiter } = setup();
    const claims = claimsFor({ b: 4 * MB });
    const first = await limiter.reserve({ claims, start: 0, end: 4 * MB - 1 });
    await limiter.settle({ jti: claims.jti, lease: first.lease, sent: MB }); // the connection dropped after 1 MB
    let t = tokenState(limiter, claims);
    assert.equal(t.unique, MB);
    const retry = await limiter.reserve({ claims, start: 0, end: 4 * MB - 1 });
    assert.equal(retry.ok, true);
    assert.equal(retry.end, 4 * MB - 1, "the first MB is free, the rest fits the budget");
    await limiter.settle({ jti: claims.jti, lease: retry.lease, sent: 4 * MB });
    t = tokenState(limiter, claims);
    assert.equal(t.unique, 4 * MB);
    assert.equal(t.gross, 5 * MB);
  });

  test("bytes another request is still sending are handed over when the first one stops early", async () => {
    const { limiter } = setup();
    const claims = claimsFor({ b: 4 * MB });
    const a = await limiter.reserve({ claims, start: 0, end: 2 * MB - 1 }); // owns 0–2 MB
    const b = await limiter.reserve({ claims, start: MB, end: 3 * MB - 1 }); // owns 2–3 MB, skips 1–2 MB (a's)
    await limiter.settle({ jti: claims.jti, lease: a.lease, sent: MB / 2 }); // a stops at 0.5 MB
    await limiter.settle({ jti: claims.jti, lease: b.lease, sent: 2 * MB }); // b sent 1–3 MB
    const t = tokenState(limiter, claims);
    assert.equal(t.unique, 0.5 * MB + 2 * MB, "1–2 MB counted once, through b");
    assert.equal(Object.keys(t.leases).length, 0);
  });
});

describe("budgets", () => {
  test("a request past the budget is refused; an open-ended range is cut at the budget", async () => {
    const { limiter } = setup();
    const claims = claimsFor({ b: MB });
    const bounded = await limiter.reserve({ claims, start: 0, end: 2 * MB - 1 });
    assert.equal(bounded.ok, true);
    assert.equal(bounded.end, MB - 1, "served up to the budget (Content-Range says so)");
    await limiter.settle({ jti: claims.jti, lease: bounded.lease, sent: MB });
    const more = await limiter.reserve({ claims, start: MB, end: 2 * MB - 1 });
    assert.deepEqual(more, { ok: false, status: 403, code: "budget_exhausted" });
    const repeat = await limiter.reserve({ claims, start: 0, end: MB - 1 });
    assert.equal(repeat.ok, true, "bytes already counted are still served");
  });

  test("a whole-object response is all or nothing", async () => {
    const { limiter } = setup();
    const claims = claimsFor({ b: MB });
    const result = await limiter.reserve({ claims, start: 0, end: 2 * MB - 1, exact: true });
    assert.deepEqual(result, { ok: false, status: 403, code: "budget_exhausted" });
  });

  test("concurrent requests can't reserve more than the budget", async () => {
    const { limiter } = setup();
    const claims = claimsFor({ b: 3 * MB });
    const results = await Promise.all(
      Array.from({ length: 10 }, (_, i) => limiter.reserve({ claims, start: i * MB, end: (i + 1) * MB - 1 })),
    );
    assert.equal(results.filter((r) => r.ok).length, 3);
    assert.equal(results.filter((r) => !r.ok && r.code === "budget_exhausted").length, 7);
  });

  test("repeats stop at repeatFactor × budget", async () => {
    const { limiter } = setup({ options: { repeatFactor: 2 } });
    const claims = claimsFor({ b: MB });
    for (let i = 0; i < 2; i += 1) {
      const r = await limiter.reserve({ claims, start: 0, end: MB - 1 });
      assert.equal(r.ok, true);
      await limiter.settle({ jti: claims.jti, lease: r.lease, sent: MB });
    }
    const third = await limiter.reserve({ claims, start: 0, end: MB - 1 });
    assert.deepEqual(third, { ok: false, status: 403, code: "budget_exhausted" });
  });

  test("the budget is topped up through Sonara when the token allows it", async () => {
    const sonara = new FakeSonara({ grant: (nbytes) => Math.min(nbytes, 2 * MB) });
    const { limiter } = setup({ sonara });
    const claims = claimsFor({ b: MB, top: true, sz: 10 * MB });
    const { signToken } = await import("../src/token.js");
    const token = await signToken(claims, SECRET);
    const first = await limiter.reserve({ claims, token, start: 0, end: 10 * MB - 1, openEnded: true });
    assert.equal(first.end, MB - 1, "an open-ended range is cut at the budget first, without asking Sonara");
    assert.equal(sonara.received.length, 0);
    await limiter.settle({ jti: claims.jti, lease: first.lease, sent: MB });
    const next = await limiter.reserve({ claims, token, start: MB, end: 10 * MB - 1, openEnded: true });
    assert.equal(next.ok, true);
    assert.equal(next.end, 3 * MB - 1, "2 MB more granted");
    const asked = sonara.received.find((r) => r.kind === "reserve");
    assert.equal(asked.body.open_ended, true);
    assert.equal(asked.body.token, token);
  });

  test("no top-up without permission in the token, or when Sonara says no", async () => {
    const sonara = new FakeSonara({ grant: () => 0 });
    const { limiter } = setup({ sonara });
    const allowed = claimsFor({ b: MB, top: true });
    const { signToken } = await import("../src/token.js");
    const refused = await limiter.reserve({ claims: allowed, token: await signToken(allowed, SECRET), start: 0, end: 2 * MB - 1, exact: true });
    assert.equal(refused.code, "budget_exhausted");
    assert.equal(sonara.received.filter((r) => r.kind === "reserve").length, 1);
    const notAllowed = claimsFor({ b: MB, top: false });
    await limiter.reserve({ claims: notAllowed, token: "x", start: 0, end: 2 * MB - 1, exact: true });
    assert.equal(sonara.received.filter((r) => r.kind === "reserve").length, 1, "not asked again");
  });

  test("too many requests on one token", async () => {
    const { limiter } = setup({ options: { maxRequestsPerToken: 2 } });
    const claims = claimsFor();
    await limiter.touch({ claims });
    await limiter.touch({ claims });
    assert.equal((await limiter.touch({ claims })).code, "too_many_requests");
  });

  test("an expired token is refused", async () => {
    const { limiter, clock } = setup();
    const claims = claimsFor();
    clock.ms = (claims.exp + 31) * 1000;
    assert.equal((await limiter.reserve({ claims, start: 0, end: 10 })).code, "token_expired");
  });
});

describe("simultaneous streams", () => {
  test("a user's devices are limited; one device can preload its next track", async () => {
    const { limiter } = setup();
    const phone = claimsFor({ d: "phone", sid: "s1", ms: 2 });
    const laptop = claimsFor({ d: "laptop", sid: "s2", ms: 2 });
    const tv = claimsFor({ d: "tv", sid: "s3", ms: 2 });
    const phoneNext = claimsFor({ d: "phone", sid: "s4", ms: 2 });
    assert.equal((await limiter.reserve({ claims: phone, start: 0, end: 99 })).ok, true);
    assert.equal((await limiter.reserve({ claims: laptop, start: 0, end: 99 })).ok, true);
    const third = await limiter.reserve({ claims: tv, start: 0, end: 99 });
    assert.equal(third.code, "too_many_streams");
    assert.equal(third.status, 429);
    assert.equal((await limiter.reserve({ claims: phoneNext, start: 0, end: 99 })).ok, true, "the same device");
  });

  test("concurrent first requests from many devices can't exceed the limit", async () => {
    const { limiter } = setup();
    const results = await Promise.all(
      Array.from({ length: 8 }, (_, i) => limiter.reserve({ claims: claimsFor({ d: `device-${i}`, sid: `s-${i}`, ms: 3 }), start: 0, end: 99 })),
    );
    assert.equal(results.filter((r) => r.ok).length, 3);
  });

  test("a stream ends once idle and settled", async () => {
    const { limiter, clock } = setup({ options: { idleSeconds: 30 } });
    const phone = claimsFor({ d: "phone", ms: 1 });
    const tv = claimsFor({ d: "tv", ms: 1 });
    const r = await limiter.reserve({ claims: phone, start: 0, end: 99 });
    await limiter.settle({ jti: phone.jti, lease: r.lease, sent: 100 });
    assert.equal((await limiter.reserve({ claims: tv, start: 0, end: 99 })).code, "too_many_streams");
    clock.ms += 31_000;
    assert.equal((await limiter.reserve({ claims: tv, start: 0, end: 99 })).ok, true);
  });

  test("the gateway's own limit applies when Sonara sends none", async () => {
    const { limiter } = setup({ options: { maxStreamsPerUser: 1 } });
    assert.equal((await limiter.reserve({ claims: claimsFor({ d: "a" }), start: 0, end: 9 })).ok, true);
    assert.equal((await limiter.reserve({ claims: claimsFor({ d: "b" }), start: 0, end: 9 })).code, "too_many_streams");
  });
});

describe("usage reports", () => {
  test("usage is sent in a signed batch, and a final entry once the token expired", async () => {
    const sonara = new FakeSonara();
    const { limiter, clock } = setup({ sonara });
    const claims = claimsFor({ b: MB });
    const r = await limiter.reserve({ claims, start: 0, end: 999 });
    await limiter.settle({ jti: claims.jti, lease: r.lease, sent: 1000 });
    await limiter.flush();
    let entries = sonara.usage();
    assert.equal(entries.length, 1);
    assert.deepEqual(
      { unique: entries[0].unique_bytes, gross: entries[0].gross_bytes, requests: entries[0].requests, final: entries[0].final },
      { unique: 1000, gross: 1000, requests: 1, final: false },
    );
    assert.equal(entries[0].user_id, "user-1");
    assert.equal(entries[0].token_id, claims.jti);
    clock.ms = (claims.exp + 30 + 61) * 1000;
    await limiter.flush();
    entries = sonara.usage();
    assert.equal(entries.length, 2);
    assert.equal(entries[1].final, true);
    assert.equal(entries[1].unique_bytes, 0);
    assert.equal(limiter.tokens.size, 0, "the token's state is gone");
  });

  test("a batch Sonara doesn't accept is retried with the same id, later, and nothing is lost meanwhile", async () => {
    let down = true;
    const sonara = new FakeSonara({ status: () => (down ? 503 : 200) });
    const { limiter, clock } = setup({ sonara });
    const claims = claimsFor();
    const r = await limiter.reserve({ claims, start: 0, end: 99 });
    await limiter.settle({ jti: claims.jti, lease: r.lease, sent: 100 });
    await limiter.flush();
    const firstId = limiter.batch.id;
    assert.equal(limiter.batch.attempts, 1);
    assert.ok(limiter.batch.nextAt > clock.ms, "retried later, with a backoff");
    const r2 = await limiter.reserve({ claims, start: 100, end: 199 });
    await limiter.settle({ jti: claims.jti, lease: r2.lease, sent: 100 });
    down = false;
    clock.ms = limiter.batch.nextAt;
    await limiter.alarm();
    assert.equal(sonara.received.length, 1);
    assert.equal(sonara.received[0].body.id, firstId, "the same batch id: Sonara counts it once");
    await limiter.flush();
    const total = sonara.usage().reduce((sum, e) => sum + e.unique_bytes, 0);
    assert.equal(total, 200);
  });

  test("a request that never settles counts as fully sent after the lease time", async () => {
    const { limiter, clock } = setup({ options: { leaseTtlSeconds: 60 } });
    const claims = claimsFor({ b: MB });
    await limiter.reserve({ claims, start: 0, end: 999 });
    clock.ms += 61_000;
    await limiter.maintain();
    const t = tokenState(limiter, claims);
    assert.equal(t.unique, 1000);
    assert.equal(Object.keys(t.leases).length, 0);
  });

  test("state survives the object being evicted and loaded again", async () => {
    const { limiter, storage, deps } = setup();
    const claims = claimsFor({ b: MB });
    const r = await limiter.reserve({ claims, start: 0, end: MB - 1 });
    await limiter.settle({ jti: claims.jti, lease: r.lease, sent: MB });
    const again = await Limiter.load(storage, deps);
    assert.deepEqual((await again.reserve({ claims, start: MB, end: MB + 10 })).code, "budget_exhausted");
    assert.equal(tokenState(again, claims).unique, MB);
  });
});
