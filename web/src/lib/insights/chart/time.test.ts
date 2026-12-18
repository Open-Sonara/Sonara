import { describe, expect, it } from "vitest";
import { gather } from "./gather";
import { addSteps, calendarBlock, calendarBlocks, fillTime, hourLabels, parseTimeKey, stepsBetween, timeKey, timeLabel, timeTicks, weekdayLabels } from "./time";
import type { ChartData, ChartPoint, TimeBucket } from "./types";

const at = (key: string) => parseTimeKey(key)!.t;
const point = (key: string, value: number | null = 1): ChartPoint => ({ key, label: "", value });

describe("time keys", () => {
  it("reads and writes every bucket", () => {
    const keys: [string, TimeBucket][] = [["2026", "year"], ["2026-Q4", "quarter"], ["2026-11", "month"], ["2026-11-03", "day"]];
    for (const [key, bucket] of keys) {
      expect(parseTimeKey(key)?.bucket).toBe(bucket);
      expect(timeKey(at(key), bucket)).toBe(key);
    }
    // A week is written as the day it starts on.
    expect(timeKey(at("2026-11-02"), "week")).toBe("2026-11-02");
    expect(timeKey(at("2026-W45"), "day")).toBe("2026-11-02");
    expect(timeKey(at("2026-W01"), "day")).toBe("2025-12-29");
  });

  it("refuses what isn't a date", () => {
    for (const key of ["", "unknown", "2026-13", "2026-02-30", "2026-Q5", "2026-W54", "2026-11-03T25:00", "21"]) expect(parseTimeKey(key)).toBeNull();
  });

  it("steps over months and years of different lengths", () => {
    expect(timeKey(addSteps(at("2026-01"), "month", 13), "month")).toBe("2027-02");
    expect(stepsBetween(at("2024-01-01"), at("2025-01-01"), "day")).toBe(366);
    expect(stepsBetween(at("2025-11"), at("2026-02"), "month")).toBe(3);
    expect(stepsBetween(at("2026-Q1"), at("2027-Q1"), "quarter")).toBe(4);
  });

  it("names them short and in full", () => {
    expect([timeLabel("2026-11-03"), timeLabel("2026-11-03", true)]).toEqual(["Nov 3", "Tue, Nov 3, 2026"]);
    expect([timeLabel("2026-11-02", false, "week"), timeLabel("2026-11-02", true, "week")]).toEqual(["Nov 2", "Week of Nov 2, 2026"]);
    expect([timeLabel("2026-11"), timeLabel("2026-11", true)]).toEqual(["Nov", "November 2026"]);
    expect([timeLabel("2026-Q4"), timeLabel("2026-Q4", true)]).toEqual(["Q4", "Q4 2026"]);
    expect([timeLabel("2026-11-03T21:00+01:00"), timeLabel("2026-11-03T21:30+01:00", true)]).toEqual(["9 PM", "Nov 3, 2026, 9:30 PM"]);
    expect(timeLabel("unknown")).toBe("unknown");
  });
});

describe("a clock change", () => {
  it("has 25 hours in autumn, and says which of the two it is", () => {
    const hours = fillTime([point("2026-10-25T00:00+02:00"), point("2026-10-25T02:00+02:00"), point("2026-10-25T02:00+01:00"), point("2026-10-25T04:00+01:00")], "hour");
    const gaps = hours.slice(1).map((h, i) => h.t - hours[i].t);
    expect(new Set(gaps)).toEqual(new Set([3_600_000]));
    const names = hourLabels(hours.map((h) => h.point.key));
    expect(names.filter((n) => n.includes(", 2 AM"))).toEqual(["Oct 25, 2026, 2 AM (UTC+02:00)", "Oct 25, 2026, 2 AM (UTC+01:00)"]);
  });

  it("has no gap for the hour that's skipped in spring", () => {
    const hours = fillTime([point("2026-03-29T01:00+01:00"), point("2026-03-29T03:00+02:00")], "hour");
    expect(hours).toHaveLength(2);
    expect(hours.every((h) => h.point.value !== null)).toBe(true);
  });

  it("doesn't move the days", () => {
    expect(fillTime([point("2026-10-24"), point("2026-10-26")], "day").map((d) => d.point.key)).toEqual(["2026-10-24", "2026-10-25", "2026-10-26"]);
    expect(stepsBetween(at("2026-03-28"), at("2026-03-30"), "day")).toBe(2);
  });
});

describe("fillTime", () => {
  it("sorts, and puts missing steps in as not recorded rather than zero", () => {
    const filled = fillTime([point("2026-11-05"), point("2026-11-02"), point("nonsense")], "day");
    expect(filled.map((f) => [f.point.key, f.point.value])).toEqual([["2026-11-02", 1], ["2026-11-03", null], ["2026-11-04", null], ["2026-11-05", 1]]);
    expect(fillTime([point("2026-11-02"), point("2026-11-04")], "day", "zero")[1].point.value).toBe(0);
  });

  it("steps weeks by their first day, whichever that is", () => {
    const sundays = fillTime([point("2026-11-01"), point("2026-11-15")], "week");
    expect(sundays.map((f) => f.point.key)).toEqual(["2026-11-01", "2026-11-08", "2026-11-15"]);
    expect(sundays[1].point.longLabel).toBe("Week of Nov 8, 2026");
  });

  it("doesn't fill a span with more steps than anyone can draw", () => {
    expect(fillTime([point("0001-01-01"), point("2026-01-01")], "day")).toHaveLength(2);
  });
});

describe("timeTicks", () => {
  const ticks = (from: string, to: string, bucket: TimeBucket, most: number, opts?: Parameters<typeof timeTicks>[4]) => timeTicks(at(from), at(to), bucket, most, opts).map((t) => t.label);

  it("is on Mondays or Sundays, the first of a month, January", () => {
    expect(ticks("2026-11-01", "2026-11-30", "day", 6)).toEqual(["Nov 2", "Nov 9", "Nov 16", "Nov 23", "Nov 30"]);
    expect(ticks("2026-11-01", "2026-11-30", "day", 6, { weekStarts: "sunday" })[0]).toBe("Nov 1");
    expect(ticks("2026-01-15", "2026-12-20", "day", 13)[0]).toBe("Feb");
    expect(ticks("2019-01", "2026-12", "month", 8)).toEqual(["2019", "2020", "2021", "2022", "2023", "2024", "2025", "2026"]);
  });

  it("says the year where it changes", () => {
    expect(ticks("2025-11", "2026-04", "month", 12)).toEqual(["Nov ’25", "Dec", "Jan ’26", "Feb", "Mar", "Apr"]);
  });

  it("never has more than fit, nor one finer than the data", () => {
    for (const most of [2, 3, 5, 8, 20]) {
      expect(ticks("2020-01-01", "2026-12-31", "day", most).length).toBeLessThanOrEqual(most);
      expect(ticks("2026-01", "2026-06", "month", most).length).toBeLessThanOrEqual(6);
    }
  });

  it("has at least two where two fit: one date alone says nothing about the span", () => {
    for (const [from, to] of [["2026-11-10", "2026-12-18"], ["2026-03-02", "2026-04-28"], ["2025-02-10", "2026-01-20"]]) expect(ticks(from, to, "day", 2).length).toBe(2);
    expect(ticks("2026-11-03", "2026-11-03", "day", 4)).toEqual(["Nov 3"]);
  });
});

describe("calendar", () => {
  it("starts its weeks on either day", () => {
    const monday = calendarBlock("2026-11-01", "2026-11-30", "monday");
    const sunday = calendarBlock("2026-11-01", "2026-11-30", "sunday");
    // November 1, 2026 is a Sunday.
    expect(monday.cells[0]).toEqual({ day: "2026-11-01", week: 0, row: 6 });
    expect(sunday.cells[0]).toEqual({ day: "2026-11-01", week: 0, row: 0 });
    expect(monday.weeks).toBe(6);
    expect(sunday.weeks).toBe(5);
    expect(weekdayLabels("monday")[0]).toBe("Mon");
    expect(weekdayLabels("sunday")).toEqual(["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]);
  });

  it("has every day once, also in leap years and over a clock change", () => {
    const days = calendarBlock("2024-01-01", "2024-12-31").cells.map((c) => c.day);
    expect(new Set(days).size).toBe(366);
    expect(days).toContain("2024-02-29");
  });

  it("makes a block per year, and pieces that fit", () => {
    expect(calendarBlocks("2024-03-10", "2026-05-01").map((b) => b.label)).toEqual(["2024", "2025", "2026"]);
    const narrow = calendarBlocks("2026-01-01", "2026-12-31", "monday", 20);
    expect(narrow.length).toBe(3);
    expect(narrow.every((b) => b.weeks <= 20)).toBe(true);
    expect(narrow.flatMap((b) => b.cells.map((c) => c.day))).toHaveLength(365);
    expect(calendarBlocks("2026-05-01", "2026-04-01")).toEqual([]);
  });
});

describe("gather", () => {
  const days = (from: string, n: number, extra: (i: number) => Partial<ChartPoint> = () => ({})): ChartData => ({
    axis: "time",
    bucket: "day",
    unit: "plays",
    valueLabel: "Plays",
    pointLabel: "Day",
    series: [{ key: "a", label: "a", points: Array.from({ length: n }, (_, i) => ({ key: timeKey(addSteps(at(from), "day", i), "day"), label: "", value: 1, ...extra(i) })) }],
  });

  it("leaves what fits alone", () => {
    expect(gather(days("2026-11-01", 20), 20)).toMatchObject({ note: null, data: { bucket: "day" } });
  });

  it("puts days into weeks, months or years, whichever fits, and loses nothing", () => {
    const weeks = gather(days("2026-11-02", 60), 20);
    expect(weeks.data.bucket).toBe("week");
    expect(weeks.data.series[0].points[0]).toMatchObject({ key: "2026-11-02", value: 7, grouped: 7, longLabel: "Week of Nov 2, 2026" });
    const months = gather(days("2024-01-01", 900), 40).data;
    expect(months.bucket).toBe("month");
    expect(months.series[0].points.reduce((n, p) => n + p.value!, 0)).toBe(900);
    expect(weeks.note).toBe("Each bar adds up a week; the table has every day");
  });

  it("starts weeks on Sunday where they do", () => {
    const { data } = gather(days("2026-11-01", 60), 20, { weekStarts: "sunday" });
    expect(data.series[0].points[0]).toMatchObject({ key: "2026-11-01", value: 7 });
  });

  it("says when the first and last step are cut short, and when days in them aren't known", () => {
    const { data } = gather(days("2026-01-20", 120, (i) => (i === 20 ? { value: null } : {})), 10);
    const points = data.series[0].points;
    expect(points[0].note).toBe("Only 12 of 31 days are in this period");
    expect(points[1].note).toBe("1 of 28 not recorded");
    expect(points[2].note).toBeUndefined();
  });

  it("keeps the highest of what can't be added up, and says so", () => {
    const { data, note } = gather({ ...days("2026-11-02", 60, (i) => ({ value: i % 7 })), unit: "percent" }, 20);
    expect(data.series[0].points[0].value).toBe(6);
    expect(note).toContain("is the highest day of a week");
  });

  it("keeps the largest names, in their order", () => {
    const names: ChartData = { axis: "category", unit: "plays", valueLabel: "Plays", pointLabel: "Artist", series: [{ key: "a", label: "a", points: [3, 9, 1, 7].map((value, i) => ({ key: `k${i}`, label: `k${i}`, value })) }] };
    const { data, note } = gather(names, 2);
    expect(data.series[0].points.map((p) => p.key)).toEqual(["k1", "k3"]);
    expect(note).toBe("The 2 largest of 4; the table has all of them");
  });
});
