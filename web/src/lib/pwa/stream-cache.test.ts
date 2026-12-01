// @vitest-environment node
import { createRequire } from "node:module";
import { describe, expect, it } from "vitest";
import {
  DEFAULT_STREAM_CACHE,
  likedTrackIds,
  normalizeStreamCacheConfig,
  protectedTrackIds,
  streamCacheName as pageCacheName,
  streamIdOf,
  type StreamCacheConfig,
} from "@/lib/offline/stream-cache";

/** Phase 34: the streaming cache's pure rules (public/sw-lib.js) and the page's side of it. */

interface Entry {
  key: string;
  trackId: string;
  mediaKey: string;
  size: number;
  type?: string;
  savedAt: number;
  lastAccess: number;
  hits: number;
}
interface Candidate {
  kind: "offline" | "stream";
  mediaKey: string | null;
  savedAt?: number;
}
interface SwLib {
  DEFAULT_STREAM_CONFIG: StreamCacheConfig;
  MAX_STREAM_ENTRY_BYTES: number;
  normalizeStreamConfig(raw: unknown): StreamCacheConfig;
  streamCacheName(account: unknown): string | null;
  isStreamCacheName(name: string): boolean;
  parseMediaKey(key: unknown): { key: string; audio: string; version: string; encoding: string; source: string } | null;
  mediaSource(key: unknown): string | null;
  streamEntryKey(trackId: string, mediaKey: string): string;
  parseContentRange(header: string | null): { start: number; end: number; size: number | null } | null;
  wholeFileSize(status: number, contentRange: string | null, contentLength: string | null): number | null;
  ifNoneMatch(keys: (string | null)[]): string;
  etagKey(etag: string | null): string | null;
  matchingCandidate<T extends Candidate>(candidates: T[], etag: string | null): T | null;
  bestCandidate<T extends Candidate>(candidates: T[]): T | null;
  isLossless(contentType: string | null, mediaKey?: string | null): boolean;
  connectionAllows(config: StreamCacheConfig, connection: { type?: string; saveData?: boolean } | null): boolean;
  freeBytes(estimate: { quota?: number; usage?: number } | null): number | null;
  storeDecision(config: StreamCacheConfig, facts: Record<string, unknown>): string | null;
  evictionOrder(entries: Entry[], policy: string): Entry[];
  evictionPlan(entries: Entry[], config: StreamCacheConfig, opts: { now: number; protectedIds?: Set<string>; free?: number | null }): string[];
  staleEntries(entries: Entry[], trackId: string, mediaKey: string): Entry[];
  bypassUrl(url: string): string;
  isBypass(url: string): boolean;
  streamPurpose(url: string): string;
  rangeResponse(cached: Response, range: string | null, mediaKey?: string | null): Promise<Response>;
}
const sw = createRequire(import.meta.url)("../../../public/sw-lib.js") as SwLib;

const ACCOUNT = "0193b0c2-0000-7000-8000-00000000000a";
const T1 = "01a21e5e-def3-7021-9082-06f69c010001";
const T2 = "01a21e5e-def3-7021-9082-06f69c010002";
const T3 = "01a21e5e-def3-7021-9082-06f69c010003";
const AUDIO = "0123456789abcdef0123456789abcdef";
const key = (version: string, encoding = "orig") => `${AUDIO}.${version.padStart(16, "0")}.${encoding}`;
const MB = 1024 * 1024;
const DAY = 86_400_000;
const on: StreamCacheConfig = { ...DEFAULT_STREAM_CACHE, enabled: true };

function entry(id: string, trackId: string, size: number, at: { savedAt: number; lastAccess?: number; hits?: number }, extra: Partial<Entry> = {}): Entry {
  return { key: `/__stream/${trackId}/${id}`, trackId, mediaKey: key("1"), size, savedAt: at.savedAt, lastAccess: at.lastAccess ?? at.savedAt, hits: at.hits ?? 1, ...extra };
}

describe("streaming cache: keys and accounts", () => {
  it("parses media keys and builds cache keys from them, never from URLs", () => {
    const parsed = sw.parseMediaKey(key("a1", "opus-128-48000-2-1a2b3c4d"));
    expect(parsed).toMatchObject({ audio: AUDIO, version: "00000000000000a1", encoding: "opus-128-48000-2-1a2b3c4d", source: `${AUDIO}.00000000000000a1` });
    expect(sw.mediaSource(key("a1", "flac-1a2b3c4d"))).toBe(sw.mediaSource(key("a1")));
    expect(sw.mediaSource(key("a2"))).not.toBe(sw.mediaSource(key("a1")));
    // Anything else is refused: it would end up in a cache path.
    for (const bad of ["", "orig", `${AUDIO}.orig`, `${AUDIO}.00a1.orig`, `${AUDIO}.${"0".repeat(16)}.../x`, `../${AUDIO}.${"0".repeat(16)}.orig`, null, 42]) {
      expect(sw.parseMediaKey(bad)).toBeNull();
    }
    expect(sw.streamEntryKey(T1.toUpperCase(), key("1"))).toBe(`/__stream/${T1}/${key("1")}`);
  });

  it("gives every account its own cache name, the same on the page and in the worker", () => {
    expect(sw.streamCacheName(ACCOUNT)).toBe(`sonara-stream-v1-${ACCOUNT}`);
    expect(pageCacheName(ACCOUNT)).toBe(sw.streamCacheName(ACCOUNT));
    expect(sw.streamCacheName("0193b0c2-0000-7000-8000-00000000000b")).not.toBe(sw.streamCacheName(ACCOUNT));
    expect(sw.streamCacheName(null)).toBeNull();
    expect(sw.streamCacheName("../other")).toBeNull();
    expect(pageCacheName("")).toBeNull();
    expect(sw.isStreamCacheName(sw.streamCacheName(ACCOUNT)!)).toBe(true);
    expect(sw.isStreamCacheName("sonara-offline-v1")).toBe(false);
  });

  it("validates settings the same way on both sides", () => {
    expect(sw.DEFAULT_STREAM_CONFIG).toEqual(DEFAULT_STREAM_CACHE);
    const raw = { enabled: true, maxMb: 5, maxAgeDays: -3, minFreeMb: 1e9, policy: "nope", keep: "protected", quality: "compressed", wifiOnly: true, avoidMetered: false, favorites: false, playlists: [T1, "x", T1.toUpperCase()] };
    expect(sw.normalizeStreamConfig(raw)).toEqual(normalizeStreamCacheConfig(raw));
    expect(normalizeStreamCacheConfig(raw)).toEqual({ enabled: true, maxMb: 64, maxAgeDays: 0, minFreeMb: 102400, policy: "lru", keep: "protected", quality: "compressed", wifiOnly: true, avoidMetered: false, favorites: false, playlists: [T1] });
    expect(sw.normalizeStreamConfig(undefined)).toEqual(DEFAULT_STREAM_CACHE);
  });
});

describe("streaming cache: what a response is", () => {
  it("keeps only responses that carry the whole file", () => {
    expect(sw.wholeFileSize(200, null, "1000")).toBe(1000);
    expect(sw.wholeFileSize(200, null, null)).toBe(-1);
    expect(sw.wholeFileSize(206, "bytes 0-999/1000", "1000")).toBe(1000);
    // Starts later, stops early, or doesn't say the size: a part, not the file.
    expect(sw.wholeFileSize(206, "bytes 10-999/1000", "990")).toBeNull();
    expect(sw.wholeFileSize(206, "bytes 0-499/1000", "500")).toBeNull();
    expect(sw.wholeFileSize(206, "bytes 0-999/*", "1000")).toBeNull();
    expect(sw.wholeFileSize(206, null, "1000")).toBeNull();
    expect(sw.wholeFileSize(304, null, null)).toBeNull();
    expect(sw.parseContentRange("bytes 5-2/10")).toBeNull();
    expect(sw.parseContentRange("bytes 0-10/10")).toBeNull();
  });

  it("builds If-None-Match from the keys held and finds the copy a 304 names", () => {
    expect(sw.ifNoneMatch([key("1"), key("1", "opus-96-48000-2-aa"), key("1"), null, "junk"])).toBe(`"${key("1")}", "${key("1", "opus-96-48000-2-aa")}"`);
    expect(sw.ifNoneMatch([])).toBe("");
    expect(sw.etagKey(`"${key("1")}"`)).toBe(key("1"));
    expect(sw.etagKey(`W/"${key("1")}"`)).toBe(key("1"));
    expect(sw.etagKey("nope")).toBeNull();
    const offline: Candidate = { kind: "offline", mediaKey: key("1", "opus-96-48000-2-aa") };
    const kept: Candidate = { kind: "stream", mediaKey: key("1"), savedAt: 5 };
    const older: Candidate = { kind: "stream", mediaKey: key("0"), savedAt: 1 };
    expect(sw.matchingCandidate([offline, kept], `"${key("1")}"`)).toBe(kept);
    expect(sw.matchingCandidate([offline, kept], `"${key("9")}"`)).toBeNull();
    expect(sw.matchingCandidate([offline, kept], null)).toBeNull();
    // Without the server: the offline copy first, else the newest kept file.
    expect(sw.bestCandidate([kept, offline])).toBe(offline);
    expect(sw.bestCandidate([older, kept])).toBe(kept);
    expect(sw.bestCandidate([])).toBeNull();
  });

  it("answers ranges from a kept file with its key as the ETag", async () => {
    const cached = new Response(new Uint8Array(10), { headers: { "Content-Type": "audio/ogg", "X-Sonara-Media-Key": key("1") } });
    const part = await sw.rangeResponse(cached, "bytes=2-5");
    expect(part.status).toBe(206);
    expect(part.headers.get("ETag")).toBe(`"${key("1")}"`);
    expect(part.headers.get("X-Sonara-Media-Key")).toBe(key("1"));
    const untagged = await sw.rangeResponse(new Response(new Uint8Array(4)), null);
    expect(untagged.headers.get("ETag")).toBeNull();
  });

  it("recognizes lossless files", () => {
    expect(sw.isLossless("audio/flac")).toBe(true);
    expect(sw.isLossless("audio/x-flac")).toBe(true);
    expect(sw.isLossless("audio/wav")).toBe(true);
    expect(sw.isLossless("audio/aiff")).toBe(true);
    expect(sw.isLossless("audio/mp4", key("1", "alac-1a2b"))).toBe(true);
    expect(sw.isLossless("audio/ogg", key("1", "opus-128-48000-2-1a2b"))).toBe(false);
    expect(sw.isLossless("audio/mpeg", key("1"))).toBe(false);
  });

  it("reads the marker and purpose of stream URLs", () => {
    const url = `https://sonara.test/api/v1/tracks/${T1}/stream?formats=opus&purpose=prefetch`;
    expect(sw.streamPurpose(url)).toBe("prefetch");
    expect(sw.streamPurpose(`https://sonara.test/api/v1/tracks/${T1}/stream`)).toBe("stream");
    expect(sw.streamPurpose(`https://sonara.test/api/v1/tracks/${T1}/stream?purpose=weird`)).toBe("stream");
    const bypass = sw.bypassUrl(url);
    expect(bypass).toBe(`${url}&sw=bypass`);
    expect(sw.isBypass(bypass)).toBe(true);
    expect(sw.isBypass(url)).toBe(false);
  });
});

describe("streaming cache: whether to keep a file", () => {
  const facts = { account: ACCOUNT, purpose: "stream", connection: null, free: null, size: 5 * MB, contentType: "audio/ogg", mediaKey: key("1"), trackId: T1, protectedIds: new Set<string>() };

  it("keeps a played file when it's on and nothing holds it back", () => {
    expect(sw.storeDecision(on, facts)).toBeNull();
    expect(sw.storeDecision(on, { ...facts, purpose: "prefetch" })).toBeNull();
    expect(sw.storeDecision(on, { ...facts, size: -1 })).toBeNull();
  });

  it("holds back for each rule", () => {
    expect(sw.storeDecision(DEFAULT_STREAM_CACHE, facts)).toBe("disabled");
    expect(sw.storeDecision(on, { ...facts, account: null })).toBe("no-account");
    expect(sw.storeDecision(on, { ...facts, purpose: "offline" })).toBe("purpose");
    expect(sw.storeDecision(on, { ...facts, mediaKey: null })).toBe("no-key");
    expect(sw.storeDecision(on, { ...facts, size: sw.MAX_STREAM_ENTRY_BYTES + 1 })).toBe("too-large");
    expect(sw.storeDecision({ ...on, maxMb: 64 }, { ...facts, size: 65 * MB })).toBe("too-large");
    expect(sw.storeDecision({ ...on, quality: "compressed" }, { ...facts, contentType: "audio/flac" })).toBe("lossless");
    expect(sw.storeDecision({ ...on, keep: "protected" }, facts)).toBe("not-protected");
    expect(sw.storeDecision({ ...on, keep: "protected" }, { ...facts, protectedIds: new Set([T1]) })).toBeNull();
    expect(sw.storeDecision({ ...on, minFreeMb: 512 }, { ...facts, free: 510 * MB })).toBe("low-space");
    expect(sw.storeDecision({ ...on, minFreeMb: 512 }, { ...facts, free: 600 * MB })).toBeNull();
    expect(sw.storeDecision({ ...on, minFreeMb: 0 }, { ...facts, free: 0 })).toBeNull();
  });

  it("follows the connection only where the browser reports it", () => {
    const wifiOnly = { ...on, wifiOnly: true, avoidMetered: false };
    expect(sw.connectionAllows(on, null)).toBe(true);
    expect(sw.connectionAllows(on, { type: "cellular" })).toBe(false);
    expect(sw.connectionAllows(on, { saveData: true })).toBe(false);
    expect(sw.connectionAllows({ ...on, avoidMetered: false }, { type: "cellular" })).toBe(true);
    expect(sw.connectionAllows(wifiOnly, { type: "wifi" })).toBe(true);
    expect(sw.connectionAllows(wifiOnly, { type: "ethernet" })).toBe(true);
    expect(sw.connectionAllows(wifiOnly, { type: "cellular" })).toBe(false);
    // Desktop Chrome reports no type: nothing to go by.
    expect(sw.connectionAllows(wifiOnly, {})).toBe(true);
    expect(sw.connectionAllows(wifiOnly, { type: "unknown" })).toBe(true);
    expect(sw.storeDecision(on, { ...facts, connection: { type: "cellular" } })).toBe("network");
  });

  it("reads free space from the storage estimate", () => {
    expect(sw.freeBytes({ quota: 1000, usage: 300 })).toBe(700);
    expect(sw.freeBytes({ quota: 100, usage: 300 })).toBe(0);
    expect(sw.freeBytes({ usage: 300 })).toBeNull();
    expect(sw.freeBytes(null)).toBeNull();
  });
});

describe("streaming cache: eviction", () => {
  const now = 1_000 * DAY;
  // a: oldest saved, played often; b: played least recently; c: newest, played once.
  const a = entry("a", T1, 40 * MB, { savedAt: now - 10 * DAY, lastAccess: now - 1 * DAY, hits: 9 });
  const b = entry("b", T2, 40 * MB, { savedAt: now - 5 * DAY, lastAccess: now - 4 * DAY, hits: 3 });
  const c = entry("c", T3, 40 * MB, { savedAt: now - 2 * DAY, lastAccess: now - 2 * DAY, hits: 1 });
  const all = [a, b, c];
  const small = { ...on, maxMb: 100, minFreeMb: 0 };

  it("orders by the chosen policy", () => {
    expect(sw.evictionOrder(all, "lru").map((e) => e.key)).toEqual([b.key, c.key, a.key]);
    expect(sw.evictionOrder(all, "frequent").map((e) => e.key)).toEqual([c.key, b.key, a.key]);
    expect(sw.evictionOrder(all, "recent").map((e) => e.key)).toEqual([a.key, b.key, c.key]);
  });

  it("removes just enough to fit the maximum size", () => {
    expect(sw.evictionPlan(all, small, { now })).toEqual([b.key]);
    expect(sw.evictionPlan(all, { ...small, policy: "frequent" }, { now })).toEqual([c.key]);
    expect(sw.evictionPlan(all, { ...small, policy: "recent" }, { now })).toEqual([a.key]);
    expect(sw.evictionPlan(all, { ...on, maxMb: 1024 }, { now })).toEqual([]);
  });

  it("removes protected tracks last, and never for “only protected tracks”", () => {
    const protectedIds = new Set([T2]);
    expect(sw.evictionPlan(all, small, { now, protectedIds })).toEqual([c.key]);
    // Room for one file only: both unprotected go before the protected one.
    expect(sw.evictionPlan(all, { ...small, maxMb: 64 }, { now, protectedIds })).toEqual([c.key, a.key]);
    // Even protected files go when they alone don't fit.
    expect(sw.evictionPlan(all, { ...small, maxMb: 64 }, { now, protectedIds: new Set([T1, T2, T3]) })).toEqual([b.key, c.key]);
    expect(sw.evictionPlan(all, { ...on, keep: "protected" }, { now, protectedIds })).toEqual([a.key, c.key]);
  });

  it("expires tracks not played for longer than the maximum age, except protected ones", () => {
    expect(sw.evictionPlan(all, { ...on, maxAgeDays: 3 }, { now })).toEqual([b.key]);
    expect(sw.evictionPlan(all, { ...on, maxAgeDays: 3 }, { now, protectedIds: new Set([T2]) })).toEqual([]);
    expect(sw.evictionPlan(all, { ...on, maxAgeDays: 0 }, { now })).toEqual([]);
  });

  it("shrinks when free space falls below the minimum", () => {
    // 20 MB short of 512 MB free: one file (40 MB) goes; counted after what other rules removed.
    expect(sw.evictionPlan(all, { ...on, minFreeMb: 512 }, { now, free: 492 * MB })).toEqual([b.key]);
    expect(sw.evictionPlan(all, { ...on, minFreeMb: 512, maxAgeDays: 3 }, { now, free: 492 * MB })).toEqual([b.key]);
    expect(sw.evictionPlan(all, { ...on, minFreeMb: 512 }, { now, free: 430 * MB })).toEqual([b.key, c.key, a.key]);
    expect(sw.evictionPlan(all, { ...on, minFreeMb: 512 }, { now, free: null })).toEqual([]);
  });

  it("drops everything when off, and lossless files for compressed only", () => {
    expect(sw.evictionPlan(all, DEFAULT_STREAM_CACHE, { now })).toEqual([a.key, b.key, c.key]);
    const flac = entry("f", T1, 30 * MB, { savedAt: now }, { type: "audio/flac", mediaKey: key("1", "flac-1a2b") });
    expect(sw.evictionPlan([flac, c], { ...on, quality: "compressed" }, { now, protectedIds: new Set([T1]) })).toEqual([flac.key]);
  });

  it("finds a track's files made from an older version of its file", () => {
    const old = entry("old", T1, 1, { savedAt: 1 }, { mediaKey: key("1", "opus-96-48000-2-aa") });
    const sameSource = entry("same", T1, 1, { savedAt: 2 }, { mediaKey: key("2", "flac-1a") });
    const other = entry("other", T2, 1, { savedAt: 3 }, { mediaKey: key("1") });
    expect(sw.staleEntries([old, sameSource, other], T1, key("2")).map((e) => e.key)).toEqual([old.key]);
  });
});

describe("streaming cache: protected tracks on the page", () => {
  it("knows liked tracks from the lookup, the queue and this session's likes", () => {
    const liked = likedTrackIds({
      lookup: [T1],
      queue: [
        { id: T2, liked: true },
        { id: "seg", liked: true, segment: { source_track_id: T3 } },
        { id: "x", liked: false },
      ],
      overrides: { [T1]: false, "new-like": true },
    });
    expect([...liked].sort()).toEqual([T2, T3, "new-like"].sort());
  });

  it("joins pinned, liked and playlist tracks", () => {
    expect(protectedTrackIds({ config: { favorites: true }, pinned: [T1.toUpperCase()], liked: [T2], playlists: [[T3, T2]] })).toEqual([T1, T2, T3]);
    expect(protectedTrackIds({ config: { favorites: false }, pinned: [], liked: [T2], playlists: [] })).toEqual([]);
    expect(streamIdOf({ id: "part", segment: { source_track_id: T1.toUpperCase() } })).toBe(T1);
    expect(streamIdOf({ id: T2 })).toBe(T2);
  });
});
