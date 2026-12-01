import { describe, expect, it } from "vitest";
import type { ApiTrack, TrackFormat } from "@/lib/api/types";
import {
  DUPLICATE_ACTIONS,
  duplicateChoice,
  DUPLICATE_TIERS,
  canMerge,
  canMergeInBulk,
  compareQuality,
  DUPLICATE_CLASSES,
  duplicateClassInfo,
  MERGE_EFFECTS,
  confidenceText,
  duplicateKindLabel,
  duplicateReasonLabel,
  memberReasons,
  mergeResultText,
  bulkResultText,
  orderedMembers,
  parseTier,
  qualityFacts,
  tierCount,
  tierInfo,
} from "./duplicates";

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
    expect(duplicateKindLabel("exact")).toBe("Exact copies");
    expect(duplicateKindLabel("identical")).toBe("Identical recording");
    expect(duplicateKindLabel("related")).toBe("Related versions");
    expect(duplicateKindLabel("same_recording")).toBe("Same recording");
    expect(duplicateKindLabel("possible")).toBe("Possibly the same, not confirmed by sound");
    expect(duplicateReasonLabel("isrc", null)).toBe("Same ISRC");
    expect(duplicateReasonLabel("musicbrainz", null)).toBe("Same MusicBrainz recording");
    expect(duplicateReasonLabel("fingerprint", 0.973)).toBe("Sounds identical (97% similar)");
    expect(duplicateReasonLabel("metadata", null)).toBe("Same title, artist and length");
    expect(duplicateReasonLabel("checksum", null)).toBe("Identical file (same checksum)");
    expect(duplicateReasonLabel("other_version", null)).toBe("A different version");
    expect(duplicateReasonLabel("same_song", null)).toBe("Same song");
    expect(duplicateReasonLabel("something_new", null)).toBe("something new");
    expect(memberReasons({ reasons: ["isrc", "fingerprint"], similarity: 0.9 })).toEqual(["Same ISRC", "Sounds identical (90% similar)"]);
    expect(confidenceText(0.856)).toBe("86% confident");
  });

  it("describes resolving several groups", () => {
    const base = { resolved: 3, skipped: 0, merged: 4, files_moved_to_trash: 0, files_left_in_place: 0, backup_problem: null };
    expect(bulkResultText(base, "keep_suggested")).toBe("Resolved 3 groups: each kept its suggested copy.");
    expect(bulkResultText({ ...base, resolved: 1, files_moved_to_trash: 2, skipped: 1 }, "keep_suggested")).toBe(
      "Resolved 1 group: each kept its suggested copy. 2 files moved to the backup folder. 1 skipped (already resolved, related versions, which can only be dismissed, or groups with a warning to resolve one by one).",
    );
    expect(bulkResultText(base, "keep_both")).toBe("Kept every track of 3 groups.");
    expect(bulkResultText({ ...base, skipped: 2 }, "keep_both")).toBe("Kept every track of 3 groups. 2 skipped (already resolved).");
  });

  it("describes merge results", () => {
    expect(mergeResultText({ merged: 1, files_moved_to_trash: 0, files_left_in_place: 0 }, false)).toMatch(/extra files of the kept track/);
    expect(mergeResultText({ merged: 2, files_moved_to_trash: 1, files_left_in_place: 1 }, true)).toBe(
      "Kept the copy you chose; 2 others are now part of it. 1 file moved to the backup folder; 1 left in place (read-only library).",
    );
    expect(mergeResultText({ merged: 1, files_moved_to_trash: 0, files_left_in_place: 1, backup_problem: "It overlaps the library “Main”." }, true)).toMatch(
      /stayed in the library .* can’t be used: It overlaps the library “Main”\.$/,
    );
    expect(mergeResultText({ merged: 1, files_moved_to_trash: 0, files_left_in_place: 0, dropped_links: 2 }, false)).toMatch(
      /extra files of the kept track\. 2 confirmed links were not carried over: they would have linked the track to itself or made a loop\.$/,
    );
  });
});

describe("duplicate tiers", () => {
  it("lists the four tiers in order with plain names", () => {
    expect(DUPLICATE_TIERS.map((t) => [t.tier, t.label])).toEqual([
      [1, "Exact copies"],
      [2, "Identical recordings"],
      [3, "Probable duplicates"],
      [4, "Related versions"],
    ]);
    expect(tierInfo(4)?.description).toMatch(/only be dismissed/);
    expect(tierInfo(9)).toBeUndefined();
  });

  it("reads the tier from the address, or none for every duplicate", () => {
    expect(parseTier("2")).toBe(2);
    expect(parseTier("4")).toBe(4);
    expect(parseTier(null)).toBeNull();
    expect(parseTier("0")).toBeNull();
    expect(parseTier("5")).toBeNull();
    expect(parseTier("all")).toBeNull();
  });

  it("counts a tier, or tiers 1–3 together (related versions are separate)", () => {
    const tiers = { "1": 2, "2": 3, "3": 4, "4": 10 };
    expect(tierCount(tiers, null)).toBe(9);
    expect(tierCount(tiers, 4)).toBe(10);
    expect(tierCount({}, 2)).toBe(0);
    expect(tierCount(undefined, 1)).toBeUndefined();
  });

  it("never offers merging related versions or resolved groups", () => {
    expect(canMerge({ tier: 1, status: "open" })).toBe(true);
    expect(canMerge({ tier: 3, status: "open" })).toBe(true);
    expect(canMerge({ tier: 4, status: "open" })).toBe(false);
    expect(canMerge({ tier: 2, status: "resolved" })).toBe(false);
  });

  it("leaves groups with a warning out of bulk merges", () => {
    expect(canMergeInBulk({ tier: 1, status: "open" })).toBe(true);
    expect(canMergeInBulk({ tier: 1, status: "open", warnings: [] })).toBe(true);
    expect(canMergeInBulk({ tier: 1, status: "open", warnings: ["different confirmed version types"] })).toBe(false);
    expect(canMergeInBulk({ tier: 4, status: "open" })).toBe(false);
  });

  it("explains every automatic action the server accepts", () => {
    expect(DUPLICATE_ACTIONS.map((a) => a.value)).toEqual(["ask", "keep_both", "keep_best", "keep_original", "keep_smallest", "prefer_lossless", "ignore"]);
    expect(DUPLICATE_ACTIONS.every((a) => a.description.length > 20)).toBe(true);
    // Moving the other copies out is its own switch; the older "quarantine" rule reads as keep the best with it on.
    expect(duplicateChoice({ action: "quarantine", move_files: false })).toEqual({ action: "keep_best", moveFiles: true });
    expect(duplicateChoice({ action: "keep_original", move_files: true })).toEqual({ action: "keep_original", moveFiles: true });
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

describe("duplicate classes", () => {
  it("names every class the server sends", () => {
    expect(Object.keys(DUPLICATE_CLASSES)).toEqual([
      "identical_files",
      "re_encode",
      "quality_variant",
      "mastering",
      "modified_performance",
      "independent_performance",
      "other_version",
      "different_recording",
      "similar_metadata",
    ]);
    expect(duplicateClassInfo("quality_variant")?.label).toBe("Quality variants");
    expect(duplicateClassInfo("mastering")?.description).toMatch(/Never merged/);
    expect(duplicateClassInfo(null)).toBeUndefined();
    expect(duplicateClassInfo("something_new")).toBeUndefined();
    expect(duplicateReasonLabel("mastering", null)).toMatch(/Mastered differently/);
  });

  it("says what a merge keeps and moves, recording data included", () => {
    expect(MERGE_EFFECTS.join(" ")).toMatch(/version types, credits and links/);
    expect(MERGE_EFFECTS.join(" ")).toMatch(/nothing is deleted/);
  });
});
