import { describe, expect, it } from "vitest";
import { availabilityFromError, decideRecovery, isProxied, shouldInvestigate, streamTrackId, withProxy, type FailureFacts } from "./stream-recovery";

const ID = "0f8fad5b-d9cb-469f-a165-70867728950e";
const facts = (over: Partial<FailureFacts> = {}): FailureFacts => ({ proxied: false, started: false, attempts: 0, delivery: "direct", availability: "available", ...over });

describe("stream URLs", () => {
  it("adds proxy=1 and keeps the other parameters", () => {
    expect(withProxy(`/api/v1/tracks/${ID}/stream?formats=opus%2Cmp3`)).toBe(`/api/v1/tracks/${ID}/stream?formats=opus%2Cmp3&proxy=1`);
    expect(withProxy(`/api/v1/tracks/${ID}/stream`)).toBe(`/api/v1/tracks/${ID}/stream?proxy=1`);
    expect(isProxied(`http://host/api/v1/tracks/${ID}/stream?proxy=1`)).toBe(true);
    expect(isProxied(`/api/v1/tracks/${ID}/stream?formats=mp3`)).toBe(false);
    expect(streamTrackId(`http://host/api/v1/tracks/${ID}/stream?proxy=1`)).toBe(ID);
    expect(streamTrackId(`/api/v1/tracks/${ID}/stream-info`)).toBeNull();
  });

  it("looks into failures only where the server has remote storage", () => {
    expect(shouldInvestigate({}, `/api/v1/tracks/${ID}/stream`)).toBe(false);
    expect(shouldInvestigate({ availability: "available" }, `/api/v1/tracks/${ID}/stream`)).toBe(true);
    expect(shouldInvestigate({}, `/api/v1/tracks/${ID}/stream?proxy=1`)).toBe(true);
  });
});

describe("what the player does when a stream fails", () => {
  it("falls back to proxy=1 when a direct stream fails before playing (CSP or CORS): one retry", () => {
    expect(decideRecovery(facts())).toEqual({ kind: "proxy" });
    expect(decideRecovery(facts({ proxied: true, attempts: 1 }))).toEqual({ kind: "fail" });
  });

  it("asks for a fresh URL when a direct stream fails after it started (expired), then proxies", () => {
    expect(decideRecovery(facts({ started: true }))).toEqual({ kind: "reload" });
    expect(decideRecovery(facts({ started: true, attempts: 1 }))).toEqual({ kind: "proxy" });
    expect(decideRecovery(facts({ started: true, attempts: 2 }))).toEqual({ kind: "fail" });
  });

  it("treats a cloud gateway stream like a direct one: a new playback link once it started, else through Sonara", () => {
    expect(decideRecovery(facts({ delivery: "gateway" }))).toEqual({ kind: "proxy" });
    expect(decideRecovery(facts({ delivery: "gateway", started: true }))).toEqual({ kind: "reload" });
    expect(decideRecovery(facts({ delivery: "gateway", started: true, attempts: 1 }))).toEqual({ kind: "proxy" });
  });

  it("reconnects a proxied stream that dropped once", () => {
    expect(decideRecovery(facts({ delivery: "proxied", started: true }))).toEqual({ kind: "reload" });
    expect(decideRecovery(facts({ delivery: "proxied", started: false }))).toEqual({ kind: "fail" });
    expect(decideRecovery(facts({ delivery: "proxied", started: true, attempts: 1 }))).toEqual({ kind: "fail" });
  });

  it("skips tracks that can't be read now, naming why", () => {
    expect(decideRecovery(facts({ availability: "unavailable", delivery: null }))).toEqual({ kind: "skip", reason: "unavailable" });
    expect(decideRecovery(facts({ availability: "archived", attempts: 5 }))).toEqual({ kind: "skip", reason: "archived" });
  });

  it("keeps the usual error for local and cached files, missing files and unknown answers", () => {
    expect(decideRecovery(facts({ delivery: "local", started: true }))).toEqual({ kind: "fail" });
    expect(decideRecovery(facts({ delivery: "cached" }))).toEqual({ kind: "fail" });
    expect(decideRecovery(facts({ delivery: null, availability: "missing" }))).toEqual({ kind: "fail" });
    expect(decideRecovery(facts({ delivery: null, availability: null }))).toEqual({ kind: "fail" });
  });

  it("reads the reason from the API's error", () => {
    expect(availabilityFromError({ status: 503, code: "media_unavailable", details: { reason: "unavailable" } })).toBe("unavailable");
    expect(availabilityFromError({ status: 503, code: "media_unavailable", details: { reason: "archived" } })).toBe("archived");
    expect(availabilityFromError({ status: 503, code: "media_unavailable", details: null })).toBe("unavailable");
    expect(availabilityFromError({ status: 409, code: "media_archived" })).toBe("archived");
    expect(availabilityFromError({ status: 500, code: "internal_error" })).toBeNull();
    expect(availabilityFromError(null)).toBeNull();
  });
});

describe("Phase 34: streams the server refused", () => {
  it("reads refusals from /stream-info errors and never retries them", async () => {
    const { denialFromError } = await import("./stream-recovery");
    const denial = denialFromError({ code: "quota_exhausted", message: "The streaming allowance “Family” is used up for this month. It resets on 2027-01-01." });
    expect(denial).toEqual({ code: "quota_exhausted", message: expect.stringContaining("resets on 2027-01-01") });
    expect(denialFromError({ code: "media_unavailable", message: "x" })).toBeNull();
    expect(denialFromError(null)).toBeNull();
    // refused even when a proxy retry or reload would otherwise be tried
    expect(decideRecovery(facts({ denial, started: true }))).toEqual({ kind: "denied", denial, skip: true });
    expect(decideRecovery(facts({ denial: denialFromError({ code: "stream_limit", message: "Too many" }) })).kind).toBe("denied");
  });

  it("skips to the next track only when another one may still play", async () => {
    const { denialFromError } = await import("./stream-recovery");
    const skip = (code: string) => {
      const r = decideRecovery(facts({ denial: denialFromError({ code, message: "m" }) }));
      return r.kind === "denied" && r.skip;
    };
    expect(skip("quota_exhausted")).toBe(true);
    expect(skip("cloud_playback_suspended")).toBe(true);
    expect(skip("approval_required")).toBe(true);
    expect(skip("stream_limit")).toBe(false);
    expect(skip("playback_restricted")).toBe(false);
    expect(skip("rate_limited")).toBe(false);
  });

  it("says why, with the server's explanation and what the player did", async () => {
    const { denialToast } = await import("./stream-recovery");
    const text = denialToast("Song", { code: "stream_limit", message: "You’re already streaming on 2 devices, the most allowed." }, false);
    expect(text.message).toBe("Too many devices streaming: “Song”");
    expect(text.description).toBe("You’re already streaming on 2 devices, the most allowed. Playback stopped.");
  });

  it("learns the limits from /stream-info: preloading and investigating failures", async () => {
    const { forgetStreamLimits, preloadAllowed, rememberStreamLimits, streamLimits } = await import("./stream-recovery");
    forgetStreamLimits();
    expect(preloadAllowed()).toBe(true);
    rememberStreamLimits({ prefetch_allowed: false, quality_hint: "data_saver" });
    expect(preloadAllowed()).toBe(false);
    expect(streamLimits()).toEqual({ enforcing: true, prefetchAllowed: false, qualityHint: "data_saver" });
    expect(shouldInvestigate({}, `/api/v1/tracks/${ID}/stream`)).toBe(true); // a local-only server that enforces limits
    rememberStreamLimits({}); // a server that enforces nothing leaves the fields out
    expect(preloadAllowed()).toBe(true);
    expect(shouldInvestigate({}, `/api/v1/tracks/${ID}/stream`)).toBe(false);
    rememberStreamLimits(undefined); // no answer: nothing changes
    expect(streamLimits().enforcing).toBe(false);
    const { noteStreamInfoError } = await import("./stream-recovery");
    noteStreamInfoError({ code: "not_found", message: "x" });
    expect(streamLimits().enforcing).toBe(false);
    noteStreamInfoError({ code: "quota_exhausted", message: "Used up" }); // refused already: the server enforces limits
    expect(streamLimits().enforcing).toBe(true);
    forgetStreamLimits();
  });
});
