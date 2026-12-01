import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, test } from "node:test";

import { b64urlDecode, b64urlEncode, callbackSignatureHeader, signCallback, signToken, verifyToken } from "../src/token.js";
import { claimsFor, PREVIOUS, SECRET } from "./fakes.js";

const vectors = JSON.parse(readFileSync(new URL("./vectors.json", import.meta.url), "utf8"));
const now = () => Math.floor(Date.now() / 1000);

describe("playback tokens", () => {
  test("Sonara's token (shared vector) verifies, with its claims", async () => {
    const result = await verifyToken(vectors.token, [vectors.secret], { now: vectors.claims.iat + 10, skew: 30 });
    assert.equal(result.ok, true);
    assert.equal(result.claims.k, "music/Ärtist/Song – 1.flac");
    assert.equal(result.claims.b, 4194304);
    assert.equal(await signToken(vectors.claims, vectors.secret), vectors.token, "the same bytes as Sonara signs");
  });

  test("a fresh token verifies", async () => {
    const token = await signToken(claimsFor(), SECRET);
    const result = await verifyToken(token, [SECRET], { now: now(), skew: 30 });
    assert.equal(result.ok, true);
    assert.equal(result.claims.u, "user-1");
  });

  test("expired tokens are refused, within the clock skew they're not", async () => {
    const t = now();
    const token = await signToken(claimsFor({ iat: t - 400, exp: t - 20 }), SECRET);
    assert.equal((await verifyToken(token, [SECRET], { now: t, skew: 30 })).ok, true, "20 s late is within 30 s of skew");
    const result = await verifyToken(token, [SECRET], { now: t + 11, skew: 30 });
    assert.deepEqual(result, { ok: false, code: "token_expired" });
  });

  test("tokens issued in the future (beyond the skew) are refused", async () => {
    const t = now();
    const token = await signToken(claimsFor({ iat: t + 120, exp: t + 400 }), SECRET);
    assert.deepEqual(await verifyToken(token, [SECRET], { now: t, skew: 30 }), { ok: false, code: "invalid_token" });
  });

  test("tampering with the claims or the signature is refused", async () => {
    const token = await signToken(claimsFor({ b: 1000 }), SECRET);
    const [v, payload, signature] = token.split(".");
    const claims = JSON.parse(new TextDecoder().decode(b64urlDecode(payload)));
    claims.b = 10 ** 12; // a bigger budget
    const forged = `${v}.${b64urlEncode(new TextEncoder().encode(JSON.stringify(claims)))}.${signature}`;
    assert.deepEqual(await verifyToken(forged, [SECRET], { now: now(), skew: 30 }), { ok: false, code: "invalid_token" });
    const flipped = `${v}.${payload}.${signature.slice(0, -2)}${signature.endsWith("AA") ? "BB" : "AA"}`;
    assert.deepEqual(await verifyToken(flipped, [SECRET], { now: now(), skew: 30 }), { ok: false, code: "invalid_token" });
  });

  test("a token signed with another secret is refused; the previous secret is accepted during a rotation", async () => {
    const token = await signToken(claimsFor(), PREVIOUS);
    assert.deepEqual(await verifyToken(token, [SECRET], { now: now(), skew: 30 }), { ok: false, code: "invalid_token" });
    assert.equal((await verifyToken(token, [SECRET, PREVIOUS], { now: now(), skew: 30 })).ok, true);
  });

  test("malformed tokens and claims are refused", async () => {
    for (const bad of ["", "v1", "v2.a.b", "v1.!!!.abc", "v1.e30.", "x".repeat(5000)]) {
      assert.equal((await verifyToken(bad, [SECRET], { now: now(), skew: 30 })).ok, false, bad.slice(0, 20));
    }
    const noKey = await signToken({ ...claimsFor(), k: "" }, SECRET);
    assert.equal((await verifyToken(noKey, [SECRET], { now: now(), skew: 30 })).ok, false);
    const badPurpose = await signToken({ ...claimsFor(), p: "everything" }, SECRET);
    assert.equal((await verifyToken(badPurpose, [SECRET], { now: now(), skew: 30 })).ok, false);
  });
});

describe("callback signatures", () => {
  test("the shared vector's signature is reproduced", async () => {
    const { kind, location_id, timestamp, body, signature } = vectors.callback;
    assert.equal(await signCallback(vectors.secret, kind, location_id, timestamp, body), signature);
  });

  test("one signature per configured secret, so Sonara accepts either during a rotation", async () => {
    const header = await callbackSignatureHeader([SECRET, PREVIOUS, ""], "usage", "loc", "1", "{}");
    const parts = header.split(",");
    assert.equal(parts.length, 2);
    assert.ok(parts.every((p) => /^v1=[0-9a-f]{64}$/.test(p)));
  });

  test("the kind, location and timestamp are part of what's signed", async () => {
    const base = await signCallback(SECRET, "usage", "loc", "100", "{}");
    assert.notEqual(base, await signCallback(SECRET, "reserve", "loc", "100", "{}"));
    assert.notEqual(base, await signCallback(SECRET, "usage", "other", "100", "{}"));
    assert.notEqual(base, await signCallback(SECRET, "usage", "loc", "101", "{}"));
  });
});
