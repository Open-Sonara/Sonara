import { describe, expect, it } from "vitest";
import {
  coveredShare,
  DEFAULT_DIMENSIONS,
  differenceText,
  dimensionsFromParam,
  itemLabel,
  periodColor,
  periodsFromParam,
  pointsChange,
  ratioText,
  unequalCoverage,
  type ComparedPeriod,
} from "./compare";

function period(label: string, state: string, covered: number, days: number): ComparedPeriod {
  return {
    spec: label,
    kind: "year",
    start_day: "2019-01-01",
    end_day: "2019-12-31",
    days,
    label,
    precision: "day",
    partial: false,
    partial_reasons: [],
    subject_id: null,
    coverage: { state: state as ComparedPeriod["coverage"]["state"], warnings: [], counts: { events: 0, plays: 0, listened_ms: 0, unknown_duration: 0, day_precision: 0, unmatched: 0, active_days: 0 }, covered_days: covered, days, sources: [] },
    totals: { events: 0, plays: 10, listened_ms: 0, unknown_duration: 0, active_days: 1, recordings: 1, unmatched_plays: 0, hidden: 0, library_plays: 10, discoveries: 1 },
    scalars: { plays_per_day: 1, minutes_per_day: 3, active_share: 0.5, repeat_share: null, discovery_rate: null, intensity: null, artist_diversity: null },
  };
}

describe("taste comparisons", () => {
  it("warns when periods aren't covered equally, naming each period's cover", () => {
    expect(unequalCoverage([period("2019", "sufficient", 365, 365), period("2020", "sufficient", 366, 366)])).toBeNull();
    const warning = unequalCoverage([period("2019", "partial", 120, 365), period("Now", "sufficient", 365, 365)]);
    expect(warning).toMatch(/doesn’t cover these periods equally/);
    expect(warning).toMatch(/2019: partly covered, 120 of 365 days/);
    expect(warning).toMatch(/per covered day/);
    expect(unequalCoverage([period("2019", "sufficient", 365, 365)])).toBeNull();
    expect(coveredShare(period("x", "partial", 50, 100))).toBe(0.5);
  });

  it("formats changes and labels", () => {
    expect(pointsChange(0.123)).toBe("+12.3 points");
    expect(pointsChange(-0.05)).toBe("−5 points");
    expect(pointsChange(0)).toBe("no change");
    expect(ratioText(1.5)).toBe("×1.5");
    expect(ratioText(null)).toBe("—");
    expect(itemLabel({ key: "none", label: null })).toBe("No version type");
    expect(itemLabel({ key: "rock", label: "Rock" })).toBe("Rock");
  });

  it("reads the page's address", () => {
    expect(periodsFromParam("year:2019,now")).toEqual(["year:2019", "now"]);
    expect(periodsFromParam("year:2019")).toEqual([]);
    expect(periodsFromParam("year:2019,<script>,era:0193a2b4-0000-7000-8000-000000000001,now,year:2018")).toEqual(["year:2019", "era:0193a2b4-0000-7000-8000-000000000001", "now", "year:2018"]);
    expect(dimensionsFromParam("genres,artists,unknown")).toEqual(["artists", "genres"]);
    expect(dimensionsFromParam(null)).toEqual(DEFAULT_DIMENSIONS);
  });

  it("says what changed between consecutive periods, and how it's known", () => {
    const names = new Map([
      ["synth", "Synthwave"],
      ["rock", "Rock"],
    ]);
    expect(differenceText({ from: 0, to: 1, basis: "measured", rising: [{ key: "synth", change: 0.12 }], falling: [{ key: "rock", change: -0.08 }] }, ["2019", "Now"], names)).toBe(
      "From 2019 to Now: more Synthwave (+12 points); less Rock (−8 points). Measured.",
    );
    expect(differenceText({ from: 0, to: 1, basis: "estimated", change: 0.1, ratio: 1.2 }, ["2019", "Now"], names)).toBe("From 2019 to Now: +0.1 (×1.2). Estimated.");
    expect(differenceText({ from: 0, to: 1, basis: "measured", rising: [], falling: [] }, ["A", "B"], names)).toBe("From A to B: about the same. Measured.");
  });

  it("colours periods from the theme's chart tokens", () => {
    expect(periodColor(0)).toContain("var(--chart-3)");
    expect(periodColor(1)).toContain("var(--chart-1)");
    expect(periodColor(4)).toBe(periodColor(0));
  });
});
