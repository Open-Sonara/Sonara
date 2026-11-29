import { describe, expect, it } from "vitest";
import { describePosition, markerTolerance, mergeMarkerSets, nearestMarker, percentOf, rangesAt } from "./markers";

const set = mergeMarkerSets([
  { markers: [{ position_ms: 61_000, label: "Verse 2", kind: "chapter" }], ranges: [{ start_ms: 0, end_ms: 4200, label: "Silence", tone: "warning" }] },
  { markers: [{ position_ms: 10_000, label: "Drop", kind: "highlight" }], ranges: [{ start_ms: 5000, end_ms: 4000, label: "Backwards", tone: "bad" }] },
  null,
]);

describe("seek bar markers", () => {
  it("merge several modules' sets in order and drop impossible ranges", () => {
    expect(set.markers.map((m) => m.label)).toEqual(["Drop", "Verse 2"]);
    expect(set.ranges.map((r) => r.label)).toEqual(["Silence"]);
  });

  it("find the marker near a position and the ranges it's in", () => {
    expect(markerTolerance(200_000)).toBe(3000);
    expect(markerTolerance(60_000)).toBe(2000);
    expect(nearestMarker(60_000, set, 2000)?.label).toBe("Verse 2");
    expect(nearestMarker(30_000, set, 2000)).toBeNull();
    expect(rangesAt(1000, set).map((r) => r.label)).toEqual(["Silence"]);
    expect(rangesAt(4200, set)).toEqual([]);
  });

  it("describe a position for screen readers", () => {
    expect(describePosition(61_500, 200_000, set)).toBe("Verse 2");
    expect(describePosition(2000, 200_000, set)).toBe("in Silence");
    expect(describePosition(100_000, 200_000, set)).toBe("");
    expect(describePosition(10_000, 200_000, null)).toBe("");
  });

  it("place positions as percentages", () => {
    expect(percentOf(50_000, 200_000)).toBe(25);
    expect(percentOf(500_000, 200_000)).toBe(100);
    expect(percentOf(1, 0)).toBe(0);
  });
});
