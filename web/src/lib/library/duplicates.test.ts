import { describe, expect, it } from "vitest";
import type { ApiTrack, TrackFormat } from "@/lib/api/types";
import { compareQuality, confidenceText, duplicateKindLabel, duplicateReasonLabel, memberReasons, mergeResultText, orderedMembers, qualityFacts } from "./duplicates";

const fmt = (over: Partial<TrackFormat>): TrackFormat => ({
  codec: "mp3",
  container: null,
  bitrate_kbps: 320,
  sample_rate_hz: 44_100,
  bit_depth: null,
  channels: 2,
  lossless: false,
  size_bytes: 1,
  playability: "native",
  ...over,
});

describe("duplicate wording", () => {
  it("names kinds and reasons in plain words", () => {
    expect(duplicateKindLabel("identical")).toBe("Identical files");
    expect(duplicateKindLabel("same_recording")).toBe("Same recording");
    expect(duplicateKindLabel("possible")).toBe("Possibly the same, not confirmed by sound");
    expect(duplicateReasonLabel("isrc", null)).toBe("Same ISRC");
    expect(duplicateReasonLabel("musicbrainz", null)).toBe("Same MusicBrainz recording");
    expect(duplicateReasonLabel("fingerprint", 0.973)).toBe("Sounds identical (97% similar)");
    expect(duplicateReasonLabel("metadata", null)).toBe("Same title, artist and length");
    expect(memberReasons({ reasons: ["isrc", "fingerprint"], similarity: 0.9 })).toEqual(["Same ISRC", "Sounds identical (90% similar)"]);
    expect(confidenceText(0.856)).toBe("86% confident");
  });

  it("describes merge results", () => {
    expect(mergeResultText({ merged: 1, files_moved_to_trash: 0, files_left_in_place: 0 }, false)).toMatch(/extra files of the kept track/);
    expect(mergeResultText({ merged: 2, files_moved_to_trash: 1, files_left_in_place: 1 }, true)).toBe(
      "Merged 2 tracks into the one you kept. 1 file moved to Sonara’s trash folder; 1 left in place (read-only library).",
    );
  });
});

describe("quality comparison", () => {
  it("lists codec, lossless, bitrate, sample rate and bit depth", () => {
    expect(qualityFacts(fmt({ codec: "flac", lossless: true, bitrate_kbps: 1411, bit_depth: 16 })).map((f) => f.label)).toEqual(["FLAC", "Lossless", "1411 kbps", "44.1 kHz", "16-bit"]);
  });

  it("marks the better value where members differ", () => {
    const [flac, mp3] = compareQuality([fmt({ codec: "flac", lossless: true, bitrate_kbps: 1411, sample_rate_hz: 96_000, bit_depth: 24 }), fmt({})]);
    expect(flac.filter((f) => f.best).map((f) => f.key)).toEqual(["lossless", "bitrate", "sample_rate", "bit_depth"]);
    expect(mp3.some((f) => f.best)).toBe(false);
    const same = compareQuality([fmt({}), fmt({})]);
    expect(same.flat().some((f) => f.best)).toBe(false);
  });

  it("puts the suggested track first", () => {
    const member = (id: string) => ({ track: { id } as ApiTrack, reasons: [], similarity: null, file_count: 1 });
    expect(orderedMembers({ members: [member("a"), member("b")], suggested_keep_track_id: "b" }).map((m) => m.track.id)).toEqual(["b", "a"]);
  });
});
