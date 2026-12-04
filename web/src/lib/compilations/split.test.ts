import { describe, expect, it } from "vitest";
import { placementsOf, reviewOf, splitPending, splitSummary, type DownloadSplit, type SplitDownload } from "./split";

const split = (state: DownloadSplit["state"], message: string | null = null): DownloadSplit => ({ state, replace_in_playlist: true, same_artist: false, import_id: null, message });
const job = (state: SplitDownload["state"], s: DownloadSplit | null) => ({ state, split: s }) as SplitDownload;

describe("splitting downloads (Phase 35)", () => {
  it("says how far the split got", () => {
    expect(splitSummary(split("waiting"), "downloading")).toBe("Split into tracks once it’s downloaded.");
    expect(splitSummary(split("waiting"), "completed")).toBe("Reading its chapters…");
    expect(splitSummary(split("processing"), "completed")).toBe("Making the tracks…");
    expect(splitSummary(split("review"), "completed")).toBe("Review the tracks to split.");
    expect(splitSummary(split("done"), "completed")).toBe("Split into tracks.");
    expect(splitSummary(split("skipped", "You don't have permission to import compilations, so it stays one track."), "completed")).toContain("permission");
    expect(splitSummary(split("failed"), "completed")).toBe("Not split; it stays one track.");
  });

  it("keeps the list fresh only while a finished download's split is undecided", () => {
    expect(splitPending([job("completed", split("waiting"))])).toBe(true);
    expect(splitPending([job("skipped", split("processing"))])).toBe(true);
    expect(splitPending([job("downloading", split("waiting"))])).toBe(false);
    expect(splitPending([job("completed", split("review")), job("completed", null)])).toBe(false);
  });

  it("reads what a download left on its import", () => {
    expect(reviewOf({ status: "draft", options: { review: "Check it.", replace_in_playlists: ["p", 3], create_playlist: false } as never })).toEqual({
      reason: "Check it.",
      suggested: ["p"],
      createPlaylist: false,
    });
    expect(reviewOf({ status: "completed", options: { review: "Check it." } as never }).reason).toBeNull();
    expect(reviewOf({ status: "draft", options: {} })).toEqual({ reason: null, suggested: [], createPlaylist: null });
    expect(placementsOf({ report: { playlists: [{ playlist_id: "p", name: "P", replaced: true, added: 3, reason: null }] } as never })).toHaveLength(1);
    expect(placementsOf({ report: {} })).toEqual([]);
  });
});
