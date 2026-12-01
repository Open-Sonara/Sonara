// @vitest-environment node
import { createRequire } from "node:module";
import { describe, expect, it } from "vitest";
import { isMaintenanceError } from "@/lib/api/client";
import { changedTracks, collectionBytes, collectionKey, hasRoom, mediaSource, offlineDownloadUrl, planSync, savedCount, totalBytes, tracksOnlyIn } from "@/lib/offline/bookkeeping";
import { installState, isIosSafari } from "./install";

interface SwLib {
  OFFLINE_CACHE: string;
  streamTrackId(pathname: string): string | null;
  offlineIdsFrom(urls: string[]): Set<string>;
  offlineTrackKey(id: string): string;
  parseRange(header: string | null, size: number): { start: number; end: number } | "unsatisfiable" | null;
  rangeResponse(cached: Response, range: string | null, mediaKey?: string | null): Promise<Response>;
}
const sw = createRequire(import.meta.url)("../../../public/sw-lib.js") as SwLib;

const ID = "01a21e5e-def3-7021-9082-06f69c010059";

describe("service worker range handling", () => {
  it("recognizes stream requests and their cache key", () => {
    expect(sw.streamTrackId(`/api/v1/tracks/${ID}/stream`)).toBe(ID);
    expect(sw.streamTrackId(`/api/v1/tracks/${ID}/stream-info`)).toBeNull();
    expect(sw.streamTrackId(`/api/v1/tracks/${ID}`)).toBeNull();
    expect(sw.offlineTrackKey(ID.toUpperCase())).toBe(`/__offline/track/${ID}`);
  });

  it("parses byte ranges", () => {
    expect(sw.parseRange(null, 100)).toBeNull();
    expect(sw.parseRange("bytes=0-", 100)).toEqual({ start: 0, end: 99 });
    expect(sw.parseRange("bytes=10-19", 100)).toEqual({ start: 10, end: 19 });
    expect(sw.parseRange("bytes=90-500", 100)).toEqual({ start: 90, end: 99 });
    expect(sw.parseRange("bytes=-10", 100)).toEqual({ start: 90, end: 99 });
    expect(sw.parseRange("bytes=100-", 100)).toBe("unsatisfiable");
    expect(sw.parseRange("bytes=20-10", 100)).toBe("unsatisfiable");
    expect(sw.parseRange("items=0-1", 100)).toBe("unsatisfiable");
  });

  it("answers from a cached full response with the right slice", async () => {
    const body = new Uint8Array(Array.from({ length: 100 }, (_, i) => i));
    const cached = () => new Response(body, { headers: { "Content-Type": "audio/mpeg" } });

    const whole = await sw.rangeResponse(cached(), null);
    expect(whole.status).toBe(200);
    expect(whole.headers.get("Content-Length")).toBe("100");

    const part = await sw.rangeResponse(cached(), "bytes=10-19");
    expect(part.status).toBe(206);
    expect(part.headers.get("Content-Range")).toBe("bytes 10-19/100");
    expect(part.headers.get("Content-Type")).toBe("audio/mpeg");
    expect([...new Uint8Array(await part.arrayBuffer())]).toEqual([10, 11, 12, 13, 14, 15, 16, 17, 18, 19]);

    const open = await sw.rangeResponse(cached(), "bytes=95-");
    expect(open.headers.get("Content-Range")).toBe("bytes 95-99/100");

    const bad = await sw.rangeResponse(cached(), "bytes=200-");
    expect(bad.status).toBe(416);
    expect(bad.headers.get("Content-Range")).toBe("bytes */100");
  });
});

describe("offline storage bookkeeping", () => {
  const collections = [
    { key: "album:a", trackIds: ["t1", "t2"] },
    { key: "playlist:p", trackIds: ["t2", "t3"] },
  ];

  it("plans a sync: download what's missing, drop what nothing else uses", () => {
    expect(planSync(collections, "playlist:p", ["t2", "t4"], new Set(["t1", "t2", "t3"]))).toEqual({ download: ["t4"], orphaned: ["t3"] });
    // t2 is still in the album, so removing it from the playlist keeps the file.
    expect(planSync(collections, "playlist:p", ["t4"], new Set(["t1", "t2", "t3"]))).toEqual({ download: ["t4"], orphaned: ["t3"] });
    expect(planSync([], "liked", ["t1"], new Set())).toEqual({ download: ["t1"], orphaned: [] });
  });

  it("downloads saved tracks again when their file changed on the server (Phase 34)", () => {
    const v1 = "0123456789abcdef0123456789abcdef.00000000000000a1";
    const v2 = "0123456789abcdef0123456789abcdef.00000000000000b2";
    expect(mediaSource(`${v1}.opus-128-48000-2-1a2b3c4d`)).toBe(v1);
    expect(mediaSource(`${v1}.orig`)).toBe(v1);
    expect(mediaSource("not-a-key")).toBeNull();
    expect(mediaSource(null)).toBeNull();
    const stored = new Map([
      // Saved as a transcode of v1; the track's original is now v2: changed.
      ["t1", { media_key: `${v1}.opus-128-48000-2-1a2b3c4d` }],
      // Same source, other encoding: unchanged.
      ["t2", { media_key: `${v1}.flac-1a2b3c4d` }],
      // Saved before Phase 34 (no key): left alone.
      ["t3", {}],
    ]);
    const current = [
      { id: "t1", media_key: `${v2}.orig` },
      { id: "t2", media_key: `${v1}.orig` },
      { id: "t3", media_key: `${v2}.orig` },
      // An older server sends no key.
      { id: "t4" },
    ];
    expect(changedTracks(stored, current)).toEqual(["t1"]);
    expect(planSync(collections, "album:a", ["t1", "t2", "t5"], new Set(["t1", "t2", "t3"]), ["t1"])).toEqual({ download: ["t1", "t5"], orphaned: [] });
    // A changed track that left the collection isn't fetched.
    expect(planSync(collections, "album:a", ["t2"], new Set(["t1", "t2"]), ["t1"]).download).toEqual([]);
  });

  it("removes only tracks no other collection needs", () => {
    expect(tracksOnlyIn(collections, "album:a")).toEqual(["t1"]);
    expect(tracksOnlyIn(collections, "playlist:p")).toEqual(["t3"]);
  });

  it("counts sizes and saved tracks", () => {
    const sizes = new Map([
      ["t1", { size: 100 }],
      ["t2", { size: 50 }],
    ]);
    expect(collectionBytes({ trackIds: ["t1", "t2", "t2", "t9"] }, sizes)).toBe(150);
    expect(totalBytes([{ size: 1 }, { size: 2 }])).toBe(3);
    expect(savedCount({ trackIds: ["t1", "t9"] }, new Set(["t1"]))).toBe(1);
    expect(collectionKey("liked", null)).toBe("liked");
    expect(collectionKey("playlist", "p")).toBe("playlist:p");
  });

  it("builds whole-file download URLs and respects the quota", () => {
    // Always proxied through Sonara (Phase 31): a redirect to a storage URL would need that bucket's CORS.
    // Phase 34: marked as a download (`purpose=offline`), not playback.
    expect(offlineDownloadUrl(`/api/v1/tracks/${ID}/stream`, "standard", ["opus", "mp3"])).toBe(`/api/v1/tracks/${ID}/stream?quality=standard&formats=opus%2Cmp3&proxy=1&purpose=offline`);
    expect(hasRoom(null, 1e9)).toBe(true);
    expect(hasRoom({ usage: 50, quota: 100 }, 30)).toBe(true);
    expect(hasRoom({ usage: 80, quota: 100 }, 20)).toBe(false);
  });
});

describe("install prompt and maintenance", () => {
  const chrome = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";
  const iphone = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1";
  const firefox = "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0";
  const env = { standalone: false, hasPrompt: false, userAgent: chrome, maxTouchPoints: 0, secure: true };

  it("offers installing only where it works", () => {
    expect(installState({ ...env, hasPrompt: true })).toBe("prompt");
    expect(installState({ ...env, standalone: true, hasPrompt: true })).toBe("installed");
    expect(installState({ ...env, userAgent: iphone, maxTouchPoints: 5 })).toBe("ios");
    expect(installState({ ...env, userAgent: firefox })).toBe("unavailable");
    expect(installState({ ...env, hasPrompt: true, secure: false })).toBe("unavailable");
    expect(isIosSafari(iphone.replace("Safari/604.1", "CriOS/131 Safari/604.1"), 5)).toBe(false);
  });

  it("detects maintenance answers", () => {
    expect(isMaintenanceError(503, "maintenance")).toBe(true);
    expect(isMaintenanceError(503, "service_unavailable")).toBe(false);
    expect(isMaintenanceError(500, "maintenance")).toBe(false);
  });
});

describe("service worker: which streams it answers", () => {
  it("knows the tracks with an offline copy from the cache's keys", () => {
    const ids = sw.offlineIdsFrom([`/__offline/track/${ID}`, "/__offline/track/not-a-uuid", `/api/v1/artwork/${ID}?size=64`]);
    expect([...ids]).toEqual([ID]);
  });
});
