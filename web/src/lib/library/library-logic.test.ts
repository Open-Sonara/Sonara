import { describe, expect, it } from "vitest";
import type { ApiTrack, TrackFormat } from "@/lib/api/types";
import { planMove, planNudge, rangeBetween } from "./reorder";
import {
  artworkUrl,
  formatLabel,
  formatLongDuration,
  groupByDisc,
  preparePlayback,
  qualitySummary,
  toPlayerTrack,
  totalDurationMs,
} from "./track-mapping";

const fmt = (over: Partial<TrackFormat> = {}): TrackFormat => ({
  codec: "flac",
  container: "flac",
  bitrate_kbps: 1411,
  sample_rate_hz: 44100,
  bit_depth: 16,
  channels: 2,
  lossless: true,
  size_bytes: 1000,
  playability: "native",
  ...over,
});

const apiTrack = (id: string, over: Partial<ApiTrack> = {}): ApiTrack => ({
  id,
  title: `Track ${id}`,
  artists: [{ id: "a1", name: "Nova Lines" }],
  album: { id: "al1", title: "Night Signals" },
  album_artist: { id: "a1", name: "Nova Lines" },
  duration_ms: 200_000,
  track_number: 1,
  disc_number: null,
  year: 2021,
  explicit: null,
  version_tags: [],
  artwork_url: "/api/v1/artwork/x",
  stream_url: `/api/v1/tracks/${id}/stream`,
  added_at: "2026-11-27T00:00:00Z",
  format: fmt(),
  liked: false,
  ...over,
});

describe("track mapping", () => {
  it("maps an API track to a player track", () => {
    const t = toPlayerTrack(apiTrack("t1", { liked: true, format: fmt({ playability: "some_browsers" }) }));
    expect(t).toEqual({
      id: "t1",
      title: "Track t1",
      artists: [{ id: "a1", name: "Nova Lines" }],
      album: { id: "al1", title: "Night Signals" },
      duration_ms: 200_000,
      artwork_url: "/api/v1/artwork/x",
      stream_url: "/api/v1/tracks/t1/stream",
      playability: "some_browsers",
      liked: true,
    });
  });

  it("adds or replaces the artwork size parameter", () => {
    expect(artworkUrl("/api/v1/artwork/x", 128)).toBe("/api/v1/artwork/x?size=128");
    expect(artworkUrl("/api/v1/artwork/x?size=64", 512)).toBe("/api/v1/artwork/x?size=512");
    expect(artworkUrl("/a?v=2", 256)).toBe("/a?v=2&size=256");
    expect(artworkUrl(null, 64)).toBeNull();
  });

  it("skips tracks that need transcoding and maps the start index", () => {
    const list = [
      apiTrack("a"),
      apiTrack("b", { format: fmt({ codec: "wma", lossless: false, playability: "requires_transcoding" }) }),
      apiTrack("c"),
    ];
    expect(preparePlayback(list, 2)).toMatchObject({ startIndex: 1, skipped: 1, startUnplayable: false });
    const fromUnplayable = preparePlayback(list, 1);
    expect(fromUnplayable.tracks.map((t) => t.id)).toEqual(["a", "c"]);
    expect(fromUnplayable).toMatchObject({ startIndex: 1, startUnplayable: true });
    const none = preparePlayback([list[1]], 0);
    expect(none).toMatchObject({ startIndex: -1, skipped: 1, tracks: [] });
    // Unplayable last track: wrap to the first playable one.
    expect(preparePlayback([list[0], list[1]], 1)).toMatchObject({ startIndex: 0, startUnplayable: true });
  });
});

describe("quality labels", () => {
  it("formats lossless and lossy formats", () => {
    expect(formatLabel(fmt({ bit_depth: 24, sample_rate_hz: 96000 }))).toBe("FLAC 24/96");
    expect(formatLabel(fmt())).toBe("FLAC 16/44.1");
    expect(formatLabel(fmt({ codec: "mp3", lossless: false, bitrate_kbps: 320, bit_depth: null }))).toBe("MP3 320");
    expect(formatLabel(fmt({ codec: "opus", lossless: false, bitrate_kbps: null }))).toBe("Opus");
    expect(formatLabel(fmt({ codec: "alac", bit_depth: 24, sample_rate_hz: 88200 }))).toBe("ALAC 24/88.2");
  });

  it("summarises an album", () => {
    expect(qualitySummary([])).toBeNull();
    expect(qualitySummary([fmt(), fmt()])).toEqual({ label: "FLAC 16/44.1", lossless: true, variants: ["FLAC 16/44.1"] });
    expect(qualitySummary([fmt(), fmt({ bit_depth: 24, sample_rate_hz: 96000 })])?.label).toBe("FLAC up to 24/96");
    expect(qualitySummary([fmt(), fmt({ codec: "mp3", lossless: false, bitrate_kbps: 320 })])?.label).toBe("Mixed quality");
  });

  it("groups by disc and totals durations", () => {
    const tracks = [apiTrack("a", { disc_number: 2 }), apiTrack("b"), apiTrack("c", { disc_number: 1 })];
    expect(groupByDisc(tracks).map((g) => [g.disc, g.tracks.map((t) => t.id)])).toEqual([
      [1, ["b", "c"]],
      [2, ["a"]],
    ]);
    expect(totalDurationMs(tracks)).toBe(600_000);
    expect(formatLongDuration(45_000)).toBe("45 sec");
    expect(formatLongDuration(38 * 60_000)).toBe("38 min");
    expect(formatLongDuration(72 * 60_000)).toBe("1 hr 12 min");
    expect(formatLongDuration(120 * 60_000)).toBe("2 hr");
  });
});

describe("playlist reorder planning", () => {
  const order = ["a", "b", "c", "d", "e"];

  it("moves one entry before its new neighbour", () => {
    expect(planMove(order, ["d"], 1)).toEqual({ request: { entry_ids: ["d"], before_entry_id: "b" }, next: ["a", "d", "b", "c", "e"] });
  });

  it("moves to the end using after_entry_id", () => {
    expect(planMove(order, ["b"], 5)).toEqual({ request: { entry_ids: ["b"], after_entry_id: "e" }, next: ["a", "c", "d", "e", "b"] });
  });

  it("moves a multi-selection keeping its relative order", () => {
    // Selection given out of order; the request lists them in playlist order.
    expect(planMove(order, ["e", "b"], 0)).toEqual({
      request: { entry_ids: ["b", "e"], before_entry_id: "a" },
      next: ["b", "e", "a", "c", "d"],
    });
    // Dropping inside the selection itself collapses it there.
    expect(planMove(order, ["b", "d"], 3)).toEqual({
      request: { entry_ids: ["b", "d"], before_entry_id: "e" },
      next: ["a", "c", "b", "d", "e"],
    });
  });

  it("returns null for no-op moves", () => {
    expect(planMove(order, ["c"], 2)).toBeNull();
    expect(planMove(order, ["c"], 3)).toBeNull();
    expect(planMove(order, ["zz"], 0)).toBeNull();
    expect(planMove(["a"], ["a"], 1)).toBeNull();
  });

  it("nudges up and down", () => {
    expect(planNudge(order, ["c"], -1)?.next).toEqual(["a", "c", "b", "d", "e"]);
    expect(planNudge(order, ["c"], 1)?.next).toEqual(["a", "b", "d", "c", "e"]);
    expect(planNudge(order, ["a"], -1)).toBeNull();
    expect(planNudge(order, ["e"], 1)).toBeNull();
  });

  it("selects ranges in either direction", () => {
    expect(rangeBetween(order, "b", "d")).toEqual(["b", "c", "d"]);
    expect(rangeBetween(order, "d", "b")).toEqual(["b", "c", "d"]);
    expect(rangeBetween(order, "x", "b")).toEqual(["b"]);
  });
});
