/**
 * Phase 36 (Sonara Quality): the player's quality labels say what is actually delivered (never "lossless" for a lossy
 * delivery, Hi-Res only for lossless), `metered=` for the automatic playback mode, and recovering from a storage outage
 * by playing another version of the recording.
 */
import { describe, expect, it } from "vitest";
import type { StreamInfo } from "@/lib/api/types";
import { isHiRes, qualityShort } from "./bar-layout";
import { connectionMetered, deliveredLossless, hiResDelivery, preloadAllowed, qualityBadge, qualityNotes, streamUrlWith, suspectAuthenticity, withDeliveredDepth, type DeliveredQuality } from "./sound";
import { decideRecovery, forgetStreamLimits, rememberStreamLimits, serverPlaysAlternates, shouldInvestigate, type FailureFacts } from "./stream-recovery";

const ID = "0f8fad5b-d9cb-469f-a165-70867728950e";
const FILE = "1c4e2b1a-8d55-4c3f-9a77-2b1f0e6d3a10";

const flac2496: DeliveredQuality = { codec: "flac", lossless: true, transcoded: false, sample_rate_hz: 96_000, bitrate_kbps: 2800, bit_depth: 24 };
/** A transcode of that FLAC for a remote connection: lossy, so no depth (the server sends null). */
const opusOfFlac: DeliveredQuality = { codec: "opus", lossless: false, transcoded: true, sample_rate_hz: 48_000, bitrate_kbps: 160, bit_depth: null };
/** ALAC 24/96 sent as FLAC to a browser that can't play ALAC ("lossless only"): still lossless. */
const alacAsFlac: DeliveredQuality = { codec: "flac", lossless: true, transcoded: true, sample_rate_hz: 96_000, bitrate_kbps: null, bit_depth: 24 };

function info(over: Partial<StreamInfo> = {}): StreamInfo {
  return { url: `/api/v1/tracks/${ID}/stream`, transcoded: false, quality: "original", codec: "flac", bitrate_kbps: 2800, lossless: true, sample_rate_hz: 96_000, reason: "original file", ...over };
}

describe("what is delivered", () => {
  it("is lossless only for the original lossless file or a transcode to FLAC", () => {
    expect(deliveredLossless(flac2496)).toBe(true);
    expect(deliveredLossless(alacAsFlac)).toBe(true);
    expect(deliveredLossless(opusOfFlac)).toBe(false);
    // Whatever a server says, a lossy codec's transcode is never lossless.
    expect(deliveredLossless({ codec: "opus", lossless: true, transcoded: true })).toBe(false);
    expect(deliveredLossless({ codec: "mp3", lossless: false, transcoded: false })).toBe(false);
  });

  it("is Hi-Res only when lossless, above 16 bits or 48 kHz, and not suspected of a lossy origin", () => {
    expect(hiResDelivery(flac2496)).toBe(true);
    expect(hiResDelivery(alacAsFlac)).toBe(true);
    expect(hiResDelivery({ ...flac2496, bit_depth: 16, sample_rate_hz: 44_100 })).toBe(false);
    expect(hiResDelivery({ ...opusOfFlac, bit_depth: 24, sample_rate_hz: 96_000 })).toBe(false); // a lossy delivery of a Hi-Res source
    expect(hiResDelivery({ ...flac2496, authenticity: "likely_lossy_origin" })).toBe(false);
    expect(hiResDelivery({ ...flac2496, authenticity: "possible_lossy_origin" })).toBe(false);
    expect(hiResDelivery({ ...flac2496, authenticity: "confirmed_by_source" })).toBe(true);
    expect(suspectAuthenticity("no_indicators")).toBe(false);
    expect(suspectAuthenticity(undefined)).toBe(false);
  });

  it("labels each delivery honestly", () => {
    expect(qualityBadge(flac2496)).toBe("FLAC 24/96");
    expect(qualityBadge(opusOfFlac)).toBe("Opus 160 kbps · transcoded");
    expect(qualityBadge(alacAsFlac)).toBe("FLAC 24/96 · transcoded");
    expect(qualityShort(alacAsFlac)).toBe("FLAC 24/96");
    expect(qualityShort(opusOfFlac)).toBe("Opus 160");
    // A server that wrongly flags a lossy transcode lossless still gets a bitrate, never a depth.
    expect(qualityShort({ ...opusOfFlac, lossless: true, bit_depth: 24 })).toBe("Opus 160");
    expect(isHiRes({ ...flac2496 })).toBe(true);
    expect(isHiRes({ ...alacAsFlac })).toBe(true);
    expect(isHiRes({ ...flac2496, authenticity: "likely_lossy_origin" })).toBe(false);
  });

  it("notes lossless or lossy, the source's analysis and a fallback", () => {
    expect(qualityNotes(flac2496)).toEqual(["Hi-Res lossless"]);
    expect(qualityNotes({ ...flac2496, bit_depth: 16, sample_rate_hz: 44_100, verified_lossless: true })).toEqual(["lossless", "source verified lossless"]);
    expect(qualityNotes(opusOfFlac)).toEqual(["lossy (transcoded for streaming)"]);
    expect(qualityNotes({ codec: "mp3", lossless: false, transcoded: false, sample_rate_hz: 44_100, bitrate_kbps: 320 })).toEqual(["lossy"]);
    expect(qualityNotes({ ...flac2496, authenticity: "likely_lossy_origin" })).toEqual(["lossless", "the source may come from lossy audio"]);
    // A lossy delivery never carries the lossless source's notes.
    expect(qualityNotes({ ...opusOfFlac, verified_lossless: true, authenticity: "likely_lossy_origin" })).toEqual(["lossy (transcoded for streaming)"]);
    expect(qualityNotes({ ...opusOfFlac, fallback: true, fallback_reason: "preferred_unreachable" })).toEqual([
      "lossy (transcoded for streaming)",
      "another version: the preferred one can’t be reached right now",
    ]);
    expect(qualityNotes({ ...opusOfFlac, fallback: true, fallback_reason: "previous_variant" })[1]).toMatch(/previous version/);
  });

  it("takes the bit depth from the delivery on Phase 36 servers, from the track on older ones", () => {
    // Phase 36: the asset sent (a fallback's own depth, null for lossy), whatever the track's primary file says.
    expect(withDeliveredDepth(info({ audio_file_id: FILE, bit_depth: 16, sample_rate_hz: 44_100 }), 24).bit_depth).toBe(16);
    expect(withDeliveredDepth(info({ audio_file_id: FILE, transcoded: true, codec: "opus", lossless: false, bit_depth: null }), 24).bit_depth).toBeNull();
    // Older servers: the track's depth while the original is sent, none for a transcode.
    expect(withDeliveredDepth(info(), 24).bit_depth).toBe(24);
    expect(withDeliveredDepth(info({ transcoded: true, codec: "opus", lossless: false }), 24).bit_depth).toBeNull();
  });
});

describe("metered connections", () => {
  it("are cellular or Data Saver; no report isn't metered", () => {
    expect(connectionMetered({ type: "cellular" })).toBe(true);
    expect(connectionMetered({ saveData: true, type: "wifi" })).toBe(true);
    expect(connectionMetered({ type: "wifi" })).toBe(false);
    expect(connectionMetered(null)).toBe(false);
    // Buffering ahead in "auto" follows the same rule.
    expect(preloadAllowed("auto", { type: "cellular" })).toBe(false);
    expect(preloadAllowed("auto", { type: "ethernet" })).toBe(true);
  });

  it("add metered=true to stream URLs only when metered", () => {
    expect(streamUrlWith("/s", { formats: ["opus"], metered: true })).toBe("/s?formats=opus&metered=true");
    expect(streamUrlWith("/s?proxy=1", { metered: true })).toBe("/s?proxy=1&metered=true");
    expect(streamUrlWith("/s", { metered: false })).toBe("/s");
  });
});

describe("a storage outage", () => {
  const facts = (over: Partial<FailureFacts> = {}): FailureFacts => ({ proxied: false, started: true, attempts: 0, delivery: "local", availability: "available", ...over });

  it("reloads the same stream when the server now plays another version, from the same position", () => {
    expect(decideRecovery(facts({ fallback: true }))).toEqual({ kind: "reload" });
    expect(decideRecovery(facts({ fallback: true, started: false }))).toEqual({ kind: "reload" });
    expect(decideRecovery(facts({ fallback: true, attempts: 1 }))).toEqual({ kind: "reload" });
    // Never endlessly, and never past a refusal or an unreadable track.
    expect(decideRecovery(facts({ fallback: true, attempts: 2 }))).toEqual({ kind: "fail" });
    expect(decideRecovery(facts({ fallback: true, denial: { code: "stream_limit", message: "x" } })).kind).toBe("denied");
    expect(decideRecovery(facts({ fallback: false }))).toEqual({ kind: "fail" });
  });

  it("asks the server why a stream failed once it knows the server plays other versions", () => {
    forgetStreamLimits();
    expect(serverPlaysAlternates()).toBe(false);
    expect(shouldInvestigate({}, `/api/v1/tracks/${ID}/stream`)).toBe(false);
    rememberStreamLimits({ audio_file_id: FILE });
    expect(serverPlaysAlternates()).toBe(true);
    expect(shouldInvestigate({}, `/api/v1/tracks/${ID}/stream`)).toBe(true);
    rememberStreamLimits({}); // an older server
    expect(serverPlaysAlternates()).toBe(false);
    rememberStreamLimits({ audio_file_id: FILE });
    forgetStreamLimits();
    expect(serverPlaysAlternates()).toBe(false);
  });
});
