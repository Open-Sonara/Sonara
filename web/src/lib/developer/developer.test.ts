import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api/errors";
import type { VideoLink } from "@/lib/api/types";
import { linkError, previewSummary, searchableProviders } from "@/lib/services/services";
import { audioResume, offsetText, playableLink, shouldAutoSwitch, streamUrlWithQuality, videoStart, youtubeEmbedUrl } from "@/lib/videos/videos";
import { nextDelay } from "@/lib/realtime/client";
import { handleProblem, keyState, parseDomains, publicUrls, scopeLabel, SCOPES, widgetCodes } from "./developer";

describe("developer access", () => {
  it("labels every scope the server lists", () => {
    const server = ["playback:read", "playback:write", "library:read", "library:write", "playlists:read", "playlists:write", "statistics:read", "downloads:read", "downloads:write", "imports:write", "library:scan", "inbox:write", "flow:run", "visualizer:read"];
    expect(SCOPES.map((s) => s.value)).toEqual(server);
    expect(scopeLabel("playback:read")).toBe("Read playback");
    expect(scopeLabel("future:scope")).toBe("future:scope");
  });

  it("knows when a key is revoked or expired", () => {
    const now = new Date("2026-11-28T12:00:00Z");
    expect(keyState({ revoked_at: null, expires_at: null }, now)).toBe("active");
    expect(keyState({ revoked_at: "2026-11-01T00:00:00Z", expires_at: null }, now)).toBe("revoked");
    expect(keyState({ revoked_at: null, expires_at: "2026-11-27T00:00:00Z" }, now)).toBe("expired");
    expect(keyState({ revoked_at: null, expires_at: "2026-12-27T00:00:00Z" }, now)).toBe("active");
  });

  it("checks handles like the server", () => {
    expect(handleProblem("zoey_hart-2")).toBeNull();
    expect(handleProblem("")).toBeNull();
    expect(handleProblem("zo")).toMatch(/3–32/);
    expect(handleProblem("Zoey")).toMatch(/lower-case/);
    expect(handleProblem("zoey hart")).toMatch(/lower-case/);
    expect(handleProblem("-zoey")).toMatch(/starting with/);
    expect(publicUrls("https://music.example/", "zoey").map((u) => u.url)).toEqual([
      "https://music.example/api/v1/public/users/zoey/now-playing",
      "https://music.example/api/v1/public/users/zoey/now-playing.svg",
      "https://music.example/api/v1/public/users/zoey/recently-played",
      "https://music.example/api/v1/public/users/zoey/statistics",
    ]);
  });

  it("builds embed codes from the widget token only", () => {
    const codes = widgetCodes("https://music.example", "wgt_abc123");
    expect(codes.map((c) => c.id)).toEqual(["iframe", "obs", "script", "markdown", "png", "json"]);
    for (const c of codes) {
      expect(c.code).toContain("/api/v1/public/widgets/wgt_abc123");
      expect(c.code).not.toMatch(/\/users\/|snr_|\/me\//);
    }
    expect(codes[0].code).toBe('<iframe src="https://music.example/api/v1/public/widgets/wgt_abc123.html" width="480" height="128" style="border:0" title="Now playing" loading="lazy"></iframe>');
    expect(codes[2].code).toContain('data-width="480px" data-height="128px"');
    expect(codes[3].code).toBe("![Now playing](https://music.example/api/v1/public/widgets/wgt_abc123.svg)");
    expect(widgetCodes("https://music.example", "wgt_x", "compact")[0].code).toContain('width="360" height="88"');
  });

  it("reads allowed domains from free text", () => {
    expect(parseDomains("example.com, *.example.org\nhttps://stream.tv/path  bad_domain localhost")).toEqual({
      domains: ["example.com", "*.example.org", "stream.tv", "localhost"],
      invalid: ["bad_domain"],
    });
  });
});

describe("live updates", () => {
  it("backs off exponentially within the server’s window", () => {
    expect(nextDelay(0, 1000, 30000, 0)).toBe(1000);
    expect(nextDelay(3, 1000, 30000, 0)).toBe(8000);
    expect(nextDelay(10, 1000, 30000, 0.99)).toBe(30000);
    expect(nextDelay(1, 1000, 30000, 0.5)).toBe(2200);
  });
});

describe("music services", () => {
  it("summarizes a link preview", () => {
    expect(previewSummary({ counts: { matched: 12, review: 3, unmatched: 1 }, total: 16, shown: 16 })).toBe("12 in your library · 3 to review · 1 not found");
    expect(previewSummary({ counts: { matched: 0, review: 0, unmatched: 2 }, total: 500, shown: 100 })).toBe("2 not found (first 100 of 500 shown)");
    expect(previewSummary({ counts: { matched: 0, review: 0, unmatched: 0 }, total: 0, shown: 0 })).toBe("No tracks");
  });

  it("explains link errors by code and points to settings when an account is needed", () => {
    const err = (code: string, provider = "spotify") => new ApiError({ status: 409, code, message: "x", details: { provider, reason: code } });
    expect(linkError(err("integration_auth_required")).settingsLink).toBe(true);
    // The link opens that service's settings on the integrations page.
    expect(linkError(err("integration_auth_required")).settingsHref).toBe("/settings/integrations?settings=spotify");
    expect(linkError(err("integration_auth_required", "deezer")).settingsHref).toBe("/settings/integrations");
    expect(linkError(err("integration_auth_required")).message).toMatch(/^Spotify needs your connected account/);
    expect(linkError(err("integration_disabled", "deezer")).message).toMatch(/^Deezer is turned off/);
    expect(linkError(err("integration_unrecognized")).message).toMatch(/doesn’t look like a link/);
    expect(linkError(err("integration_not_found")).message).toMatch(/private or deleted/);
    expect(linkError(new Error("boom")).message).toBe("Couldn’t read that link.");
  });

  it("offers catalog search only for available public services", () => {
    const p = (id: string, over: object = {}) => ({ id, name: id, description: "", available: true, enabled: true, capabilities: ["track_search"], requires: null, terms: "", health: {}, reason: null, ...over });
    expect(searchableProviders([p("deezer"), p("apple_music", { enabled: false }), p("musicbrainz"), p("youtube"), p("local")]).map((x) => x.id)).toEqual(["deezer", "musicbrainz"]);
  });
});

describe("music videos", () => {
  const link = (over: Partial<VideoLink>): VideoLink => ({ video: {} as never, status: "confirmed", confidence: 0.9, same_recording: true, sync_offset_ms: 0, is_default: false, decided_at: null, ...over });

  it("switches at the same moment only for the same recording", () => {
    expect(videoStart(30, link({ sync_offset_ms: 2500 }))).toEqual({ seconds: 32.5, seamless: true });
    expect(videoStart(1, link({ sync_offset_ms: -4000 }))).toEqual({ seconds: 0, seamless: true });
    expect(videoStart(30, link({ same_recording: false, sync_offset_ms: 2500 }))).toEqual({ seconds: 0, seamless: false });
    expect(audioResume(32.5, link({ sync_offset_ms: 2500 }))).toBe(30);
    expect(audioResume(10, link({ same_recording: false }))).toBeNull();
    expect(offsetText(2500)).toBe("+2.5 s");
    expect(offsetText(-500)).toBe("−0.5 s");
    expect(offsetText(0)).toBe("in sync");
  });

  it("offers the default confirmed video, never a suggestion", () => {
    expect(playableLink([link({ status: "suggested" })])).toBeNull();
    const a = link({ video: { id: "a" } as never });
    const b = link({ video: { id: "b" } as never, is_default: true });
    expect(playableLink([a, b])?.video.id).toBe("b");
    expect(playableLink([a, link({ status: "rejected" })])?.video.id).toBe("a");
    expect(shouldAutoSwitch(a, true)).toBe(true);
    expect(shouldAutoSwitch(a, false)).toBe(false);
    expect(shouldAutoSwitch(null, true)).toBe(false);
  });

  it("embeds YouTube on the privacy-enhanced host only", () => {
    const url = youtubeEmbedUrl("https://www.youtube.com/embed/dQw4w9WgXcQ?x=1", 42.7, "https://music.example")!;
    expect(new URL(url).hostname).toBe("www.youtube-nocookie.com");
    expect(url).toContain("/embed/dQw4w9WgXcQ");
    expect(url).toContain("start=42");
    expect(url).toContain("enablejsapi=1");
    expect(youtubeEmbedUrl("https://www.youtube-nocookie.com/embed/abcdefghijk", 0, "o")).not.toContain("start=");
    expect(youtubeEmbedUrl("not a url", 0, "o")).toBeNull();
    expect(youtubeEmbedUrl("https://evil.example/embed/<script>", 0, "o")).toBeNull();
    expect(streamUrlWithQuality("/api/v1/videos/1/stream", "720p")).toBe("/api/v1/videos/1/stream?quality=720p");
    expect(streamUrlWithQuality("/api/v1/videos/1/stream?x=1", "original")).toBe("/api/v1/videos/1/stream?x=1");
  });
});
