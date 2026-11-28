import { describe, expect, it } from "vitest";
import type { Wrapped } from "@/lib/api/types";
import { cardFileName, cardStrings, composeCard } from "./share-card";
import {
  axisScale,
  bucketLabel,
  diversityLabel,
  expectedKeys,
  formatHour,
  formatListening,
  formatStreak,
  formatStreakDates,
  niceMax,
  parsePeriodKey,
  percentChange,
  periodKey,
  periodLabel,
  periodParams,
  scaleValues,
  ticks,
  trendBuckets,
  zeroFill,
} from "./stats";

describe("durations", () => {
  it("formats listening time in hours and minutes", () => {
    expect(formatListening(0)).toBe("0 min");
    expect(formatListening(30_000)).toBe("under a minute");
    expect(formatListening(45 * 60_000)).toBe("45 min");
    expect(formatListening(60 * 60_000)).toBe("1 h");
    expect(formatListening((12 * 60 + 5) * 60_000)).toBe("12 h 5 min");
    expect(formatListening(1234 * 3_600_000)).toBe("1,234 h");
    expect(formatListening(Number.NaN)).toBe("0 min");
  });

  it("formats hours, streaks and changes", () => {
    expect(formatHour(21, "en-US")).toBe("9 PM");
    expect(formatHour(0, "en-US")).toBe("12 AM");
    expect(formatStreak({ days: 0, start: null, end: null })).toBe("No streak yet");
    expect(formatStreak({ days: 1, start: "2026-11-28", end: "2026-11-28" })).toBe("1 day, Nov 28, 2026");
    expect(formatStreak({ days: 5, start: "2026-11-02", end: "2026-11-06" })).toBe("5 days, Nov 2 – Nov 6, 2026");
    expect(formatStreakDates({ days: 5, start: "2025-12-30", end: "2026-01-02" })).toBe("Dec 30, 2025 – Jan 2, 2026");
    expect(percentChange(150, 100)).toBe(50);
    expect(percentChange(50, 100)).toBe(-50);
    expect(percentChange(50, null)).toBeNull();
    expect(percentChange(50, 0)).toBeNull();
  });

  it("describes genre diversity in plain words", () => {
    expect(diversityLabel(null, 0)).toBe("No genre data yet");
    expect(diversityLabel(0, 1)).toBe("One genre");
    expect(diversityLabel(0.1, 4)).toBe("Very focused");
    expect(diversityLabel(0.4, 4)).toBe("Focused");
    expect(diversityLabel(0.6, 6)).toBe("Varied");
    expect(diversityLabel(0.8, 9)).toBe("Very varied");
    expect(diversityLabel(0.95, 20)).toBe("Eclectic");
  });
});

describe("periods", () => {
  it("turns a period into query parameters, always with the time zone", () => {
    expect(periodParams({ kind: "range", range: "7d" }, "Europe/Berlin")).toEqual({ range: "7d", tz: "Europe/Berlin" });
    expect(periodParams({ kind: "year", year: 2026 }, "UTC")).toEqual({ year: 2026, tz: "UTC" });
    expect(periodParams({ kind: "month", year: 2026, month: 3 }, "America/Toronto")).toEqual({ year: 2026, month: 3, tz: "America/Toronto" });
  });

  it("round-trips period keys and rejects junk", () => {
    for (const key of ["7d", "30d", "90d", "365d", "all", "2026", "2026-03"]) expect(periodKey(parsePeriodKey(key)!)).toBe(key);
    expect(parsePeriodKey("2026-13")).toBeNull();
    expect(parsePeriodKey("yesterday")).toBeNull();
    expect(parsePeriodKey(null)).toBeNull();
    expect(periodLabel({ kind: "month", year: 2026, month: 3 })).toBe("March 2026");
    expect(periodLabel({ kind: "range", range: "all" })).toBe("All time");
  });

  it("picks the trend charts that suit the period", () => {
    expect(trendBuckets({ kind: "range", range: "30d" })).toEqual(["day"]);
    expect(trendBuckets({ kind: "range", range: "90d" })).toEqual(["day"]);
    expect(trendBuckets({ kind: "range", range: "365d" })).toEqual(["month"]);
    expect(trendBuckets({ kind: "range", range: "all" })).toEqual(["month", "year"]);
    expect(trendBuckets({ kind: "year", year: 2026 })).toEqual(["month"]);
    expect(trendBuckets({ kind: "month", year: 2026, month: 2 })).toEqual(["day"]);
  });
});

describe("chart helpers", () => {
  it("rounds the scale up to a nice number", () => {
    expect(niceMax(0)).toBe(1);
    expect(niceMax(7)).toBe(10);
    expect(niceMax(13)).toBe(20);
    expect(niceMax(22)).toBe(25);
    expect(niceMax(41)).toBe(50);
    expect(niceMax(100)).toBe(100);
    expect(niceMax(101)).toBe(200);
    expect(ticks(20, 4)).toEqual([0, 5, 10, 15, 20]);
    expect(axisScale(0)).toEqual({ top: 4, step: 1 });
    expect(axisScale(4.1)).toEqual({ top: 6, step: 2 });
    expect(axisScale(3.8)).toEqual({ top: 4, step: 1 });
    expect(axisScale(17)).toEqual({ top: 20, step: 5 });
    expect(axisScale(250)).toEqual({ top: 300, step: 100 });
  });

  it("scales values to fractions of the axis", () => {
    expect(scaleValues([0, 5, 10])).toEqual([0, 0.5, 1]);
    expect(scaleValues([0, 0])).toEqual([0, 0]);
    expect(scaleValues([3], 10)).toEqual([0.3]);
  });

  it("zero-fills hours and weekdays", () => {
    const filled = zeroFill([{ key: "21", plays: 3, listening_ms: 600_000 }], expectedKeys("hour"));
    expect(filled).toHaveLength(24);
    expect(filled[21]).toEqual({ key: "21", plays: 3, listening_ms: 600_000 });
    expect(filled[0]).toEqual({ key: "0", plays: 0, listening_ms: 0 });
    expect(zeroFill([], expectedKeys("weekday")).map((b) => b.key)).toEqual(["1", "2", "3", "4", "5", "6", "7"]);
    const days = [{ key: "2026-11-27", plays: 1, listening_ms: 1 }];
    expect(zeroFill(days, expectedKeys("day"))).toBe(days);
  });

  it("labels buckets", () => {
    expect(bucketLabel("hour", "13")).toBe("1 PM");
    expect(bucketLabel("weekday", "1")).toBe("Mon");
    expect(bucketLabel("day", "2026-11-28")).toBe("Nov 28");
    expect(bucketLabel("month", "2026-03")).toBe("Mar");
    expect(bucketLabel("month", "2025-03", { monthYear: true })).toBe("Mar ’25");
  });
});

describe("share card", () => {
  const wrapped = {
    period: { key: "2026", start: null, end: "", first_day: "2026-01-01", last_day: "2026-11-28", days: 332, tz: "UTC" },
    available: true,
    listening_ms: 7_200_000,
    minutes: 1234,
    plays: 310,
    completed: 250,
    skips: 12,
    tracks: 80,
    artists: 25,
    albums: 30,
    active_days: 90,
    new_artists: 7,
    top_tracks: [
      { track: { id: "t1", title: "Afterglow", artists: [{ id: "a1", name: "Nova Lines" }], artwork_url: "/api/v1/artwork/x" }, plays: 20, listening_ms: 1, skips: 0, last_played_at: null },
    ],
    top_artists: [{ artist: { id: "a1", name: "Nova Lines", artwork_url: "/api/v1/artwork/a" }, plays: 40, listening_ms: 1, tracks: 5 }],
    top_albums: [],
    top_genres: [],
    genre_count: 3,
    genre_diversity: 0.5,
    top_hour: 21,
    top_weekday: 5,
    busiest_day: null,
    longest_streak: { days: 9, start: "2026-03-01", end: "2026-03-09" },
    first_play: null,
    months: [],
    previous_listening_ms: null,
  } as unknown as Wrapped;

  it("shows only the listener's figures and names, never the server address", () => {
    const card = composeCard(wrapped, { periodTitle: "2026", isYear: true, displayName: null });
    const text = cardStrings(card).join(" | ");
    expect(text).toContain("1,234");
    expect(text).toContain("Nova Lines");
    expect(text).toContain("1. Afterglow — Nova Lines");
    expect(text).toContain("My year in music");
    expect(text).not.toContain(window.location.host);
    expect(text).not.toMatch(/https?:\/\/|localhost|\/api\//);
    expect(card.artworkUrl).toBe("/api/v1/artwork/a?size=512");
  });

  it("adds the display name only when asked", () => {
    expect(composeCard(wrapped, { periodTitle: "March 2026", isYear: false, displayName: "Zoey" }).owner).toBe("Zoey’s month in music");
    expect(composeCard(wrapped, { periodTitle: "2026", isYear: true, displayName: "  " }).owner).toBe("My year in music");
    expect(cardFileName("2026-03")).toBe("sonara-wrapped-2026-03.png");
  });
});
