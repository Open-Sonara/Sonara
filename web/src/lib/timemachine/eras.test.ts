import { describe, expect, it } from "vitest";
import {
  analysisProgressText,
  changeSignals,
  eraColor,
  eraDaysError,
  eraYears,
  localToday,
  middleDay,
  nextDay,
  percent,
  signalTop,
  sortEras,
  splitDayError,
  stripLayout,
  titleBasisText,
  windowReasonText,
  type Era,
} from "./eras";

function era(over: Partial<Era> = {}): Era {
  return {
    id: "e1",
    spec: "era:e1",
    title: "Synthwave era",
    description: null,
    start_day: "2018-01-01",
    end_day: "2019-06-30",
    days: 546,
    origin: "detected",
    status: "proposed",
    user_edited: false,
    signals: {},
    analysis_id: null,
    algorithm_version: 1,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    ...over,
  };
}

describe("listening eras", () => {
  it("says why a window didn't count and formats shares", () => {
    expect(windowReasonText(null)).toBeNull();
    expect(windowReasonText("few_plays")).toBe("Fewer than 30 plays");
    expect(windowReasonText("aggregate_only")).toMatch(/imported totals/);
    expect(windowReasonText("weird")).toBe("Not enough data");
    expect(percent(0.456)).toBe("46%");
    expect(percent(0.004)).toBe("<1%");
    expect(percent(0.0456, 1)).toBe("4.6%");
    expect(percent(null)).toBe("—");
  });

  it("names the years and what a detected title rests on, never for the person's own titles", () => {
    expect(eraYears(era())).toBe("2018–2019");
    expect(eraYears(era({ end_day: "2018-03-01" }))).toBe("2018");
    const basis = { signal: "genres", key: "synthwave", label: "Synthwave", share: 0.46 };
    expect(titleBasisText(era({ signals: { title_basis: basis } }))).toBe("Named after its top genre: 46% of plays with a known value");
    expect(titleBasisText(era({ origin: "user", signals: { title_basis: basis } }))).toBeNull();
    expect(titleBasisText(era())).toBeNull();
  });

  it("picks the strongest changes and labelled top values", () => {
    const signals = { change: { score: 0.5, signals: [{ signal: "artists", distance: 0.2, basis: "measured" as const }, { signal: "genres", distance: 0.6, basis: "measured" as const }] } };
    expect(changeSignals(era({ signals })).map((s) => s.signal)).toEqual(["genres", "artists"]);
    expect(signalTop({ basis: "measured", coverage: 1, items: [{ key: "a", label: null, plays: 3, share: 0.5 }, { key: "b", label: "B", plays: 2, share: 0.3 }] })).toEqual([{ key: "b", label: "B", plays: 2, share: 0.3 }]);
  });

  it("sorts eras and lays them out on lanes when they overlap", () => {
    const a = era({ id: "a", start_day: "2018-01-01", end_day: "2018-12-31" });
    const b = era({ id: "b", start_day: "2019-01-01", end_day: "2019-12-31" });
    const c = era({ id: "c", origin: "user", start_day: "2018-06-01", end_day: "2019-03-01" });
    expect(sortEras([b, c, a]).map((e) => e.id)).toEqual(["a", "c", "b"]);
    const layout = stripLayout([b, c, a], "2018-01-01", "2019-12-31");
    expect(layout.map((l) => [l.era.id, l.lane])).toEqual([
      ["a", 0],
      ["c", 1],
      ["b", 0],
    ]);
    expect(layout[0].left).toBe(0);
    expect(layout[2].left).toBeCloseTo(0.5, 1);
    expect(layout[2].left + layout[2].width).toBeCloseTo(1, 5);
  });

  it("checks split days and an era's days", () => {
    const e = era({ start_day: "2020-01-01", end_day: "2020-01-31" });
    expect(middleDay(e)).toBe("2020-01-16");
    expect(nextDay("2020-02-28")).toBe("2020-02-29");
    expect(splitDayError(e, "2020-01-01")).toMatch(/after the era’s first day/);
    expect(splitDayError(e, "2020-02-01")).toMatch(/on or before/);
    expect(splitDayError(e, "2020-01-31")).toBeNull();
    expect(eraDaysError("1969-12-31", "1970-01-05", "2026-12-13")).toMatch(/1970/);
    expect(eraDaysError("2020-01-02", "2020-01-01", "2026-12-13")).toMatch(/before the first/);
    expect(eraDaysError("2020-01-01", "2027-01-01", "2026-12-13")).toMatch(/today at the latest/);
    expect(eraDaysError("1980-01-01", "2020-01-01", "2026-12-13")).toMatch(/40 years/);
    expect(eraDaysError("2020-01-01", "2020-06-01", "2026-12-13")).toBeNull();
  });

  it("says how far the analysis got", () => {
    const job = { status: "running" as const, step: "reading", waiting_for: null, progress: { windows: 12, total: 40 } };
    expect(analysisProgressText(job, "quarter")).toBe("Reading 12 of 40 quarters");
    expect(analysisProgressText({ ...job, status: "waiting", waiting_for: "rollups" }, "quarter")).toBe("Waiting for your listening history to be counted");
    expect(analysisProgressText({ ...job, status: "queued" }, "year")).toBe("Waiting to start");
    expect(analysisProgressText({ ...job, progress: {} }, "half")).toBe("Reading your listening history");
  });

  it("gives today as a local day and a stable colour per era", () => {
    expect(localToday(new Date(2026, 0, 5, 23, 30))).toBe("2026-01-05");
    expect(eraColor("abc")).toBe(eraColor("abc"));
    expect(eraColor("abc")).toMatch(/^color-mix\(in oklab, var\(--chart-[1-5]\) var\(--chart-mix, 100%\), black\)$/);
  });
});
