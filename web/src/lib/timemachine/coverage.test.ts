import { describe, expect, it } from "vitest";
import { BUCKET_STATE_LABELS, bucketStateText, COVERAGE_STATE_TEXT, coveredDaysText, listText, mergeWarnings } from "./coverage";

describe("coverage wording", () => {
  it("never says missing data means nothing was played", () => {
    expect(COVERAGE_STATE_TEXT.none).toBe("Sonara has no listening history for this period. That doesn’t mean nothing was played.");
    expect(Object.values(COVERAGE_STATE_TEXT).join(" ")).not.toMatch(/you didn.t listen/i);
    expect(BUCKET_STATE_LABELS.silent).not.toBe(BUCKET_STATE_LABELS.no_data);
    expect(bucketStateText("silent", ["Last.fm", "Played in Sonara"])).toBe("No plays recorded by Last.fm and Played in Sonara.");
    expect(bucketStateText("no_data")).toBe("No source of your listening history covers this time.");
  });

  it("counts covered days and merges warnings by code", () => {
    expect(coveredDaysText(120, 365)).toBe("120 of 365 days are covered by your listening history.");
    expect(coveredDaysText(365, 365)).toBe("Your listening history covers all 365 days.");
    expect(coveredDaysText(null, 365)).toBeNull();
    const a = { code: "gaps", message: "Some months…" };
    const b = { code: "history_paused", message: "Paused." };
    expect(mergeWarnings([a], null, [a, b])).toEqual([a, b]);
    expect(listText(["A", "B", "C"])).toBe("A, B and C");
  });
});
