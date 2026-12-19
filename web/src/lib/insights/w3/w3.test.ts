import { describe, expect, it } from "vitest";
import { formatValue } from "../chart";
import { dimensionColumn, insightsResult, metricColumn, row } from "../fixtures";
import { parseFilter } from "../filters";
import type { FilterNode } from "../types";
import { hasAny, isKnown, withMetrics } from "./answers";
import { pageQuery } from "./api";
import { checkHref, DETAIL_SETS, detailsHref, detailSet, metricsFor, splitsOf, thingOf, TIME, timeStep } from "./details";
import { gatherRows, type ListedTrack } from "./hooks";
import type { LibraryFigure, StorageRoom } from "./types";
import { aboutText, coverageText, daysText, figureNote, figureValue, limitHref, limitLabel, roomBasis, roomText, shareOf, writeLimit, writeValue } from "./words";

const eq = (field: string, value: string): FilterNode => ({ field, op: "eq", value });

describe("what is behind a number", () => {
  it("is only found where it belongs", () => {
    expect(detailSet("traffic", "bandwidth")?.dataset).toBe("traffic");
    expect(detailSet("traffic", "library")).toBeNull();
    expect(detailSet("constructor", "library")).toBeNull();
    expect(detailSet(null, "library")).toBeNull();
    for (const [id, set] of Object.entries(DETAIL_SETS)) {
      expect(set.metrics.length, id).toBeLessThanOrEqual(6);
      expect(new Set(set.metrics).size, id).toBe(set.metrics.length);
    }
  });

  it("splits by what the filter doesn't hold fast", () => {
    const set = detailSet("downloads", "acquisition")!;
    expect(splitsOf(set, null)[0]).toBe("provider");
    expect(splitsOf(set, null)).toContain(TIME);
    expect(splitsOf(set, eq("provider", "youtube"))).not.toContain("provider");
    expect(splitsOf(set, eq("day", "2026-12-01"))).not.toContain(TIME);
    // A file that failed has no format, so its failures aren't known by format
    expect(metricsFor(set, "codec", null)).toEqual(["completed", "average_time", "received_bytes"]);
    expect(metricsFor(set, null, eq("failure", "transient"))).toEqual(["failed", "retries"]);
  });

  it("goes in steps that suit the period, never longer than what is asked", () => {
    expect([timeStep(30), timeStep(120), timeStep(4000)]).toEqual(["day", "week", "month"]);
    expect(timeStep(4000, eq("month", "2026-12"))).toBe("day");
  });

  it("has an address that says it all, and keeps the period", () => {
    const address = new URLSearchParams("period=year:2025&compare=previous&by=other&filter=%7B%7D");
    const href = detailsHref("downloads", eq("failure", "transient"), address)!;
    const url = new URL(href, "http://x");
    expect(url.pathname).toBe("/insights/acquisition/details");
    expect([...url.searchParams.keys()].sort()).toEqual(["compare", "filter", "of", "period"]);
    expect(parseFilter(url.searchParams)).toEqual(eq("failure", "transient"));
    // Nothing to say: no link, unless everything is meant
    expect(detailsHref("downloads", null, address)).toBeNull();
    expect(detailsHref("downloads", null, address, { all: true })).toContain("of=downloads");
    // What there is now has no period
    expect(detailsHref("storage", eq("category", "audio"), address)).not.toContain("period");
    expect(checkHref("a&b", "quality")).toBe("/insights/quality/tracks?check=a%26b");
  });

  it("leads to the thing itself when the numbers are about one", () => {
    expect(thingOf(eq("workflow", "w/1"))).toEqual({ name: "workflow", href: "/flow/w%2F1" });
    expect(thingOf({ all: [eq("codec", "flac"), eq("artist", "a1")] })).toEqual({ name: "artist", href: "/artists/a1" });
    expect(thingOf({ field: "artist", op: "in", value: ["a1", "a2"] })).toBeNull();
    expect(thingOf({ not: eq("artist", "a1") })).toBeNull();
    expect(thingOf(eq("toString", "x"))).toBeNull();
    expect(thingOf(null)).toBeNull();
  });
});

describe("answers before they are drawn", () => {
  const answer = insightsResult({
    columns: [dimensionColumn("day", "Day", { type: "time" }), metricColumn("completed", "Completed"), metricColumn("failed", "Failed"), metricColumn("rate", "Rate", { unit: "percent", additive: false })],
    rows: [row({ day: ["2026-12-01", "Dec 1"] }, { completed: 3, failed: 0, rate: null })],
    totals: { completed: 3, failed: 0, rate: null },
  });

  it("keeps the measures asked for, in that order, under the page's names", () => {
    const some = withMetrics(answer, ["failed", "completed", "missing"], { completed: "Arrived" });
    expect(some.columns.map((c) => c.label)).toEqual(["Day", "Failed", "Arrived"]);
    expect(answer.columns).toHaveLength(4);
  });

  it("tells not known from none", () => {
    expect([isKnown(answer, "failed"), isKnown(answer, "rate"), isKnown(null, "rate")]).toEqual([true, false, false]);
    expect([hasAny(answer, "failed"), hasAny(answer, "completed")]).toEqual([false, true]);
  });

  it("asks a page for a period in the address's words", () => {
    expect(pageQuery({ preset: "last_30" }, null)).toEqual({ period: "last_30" });
    expect(pageQuery({ spec: "year:2025" }, "previous")).toEqual({ period: "year:2025", compare: "previous" });
  });
});

const figure = (over: Partial<LibraryFigure>): LibraryFigure => ({ key: "played", label: "Played", value: 10, unit: "count", basis: "measured", definition: null, of: null, coverage: null, check: null, page: null, note: null, ...over });

describe("the words", () => {
  it("never writes 0 for what isn't known", () => {
    expect(writeValue(null, "count")).toBe("Not known");
    expect(writeValue(0, "count")).toBe("0");
    const nobodyLooked = figure({ value: 0, coverage: { key: "x", known: 0, total: 50, of: "tracks", since: null } });
    expect(figureValue(nobodyLooked)).toBeNull();
    expect(figureValue(figure({ value: 0, coverage: { key: "x", known: 5, total: 50, of: "tracks", since: null } }))).toBe(0);
  });

  it("writes shares that are nearly nothing or nearly all as that", () => {
    expect([shareOf(1, 10_000), shareOf(1, 4), shareOf(99_999, 100_000), shareOf(5, 5)]).toEqual(["under 0.1%", "25%", "over 99.9%", "100%"]);
    expect([shareOf(1, 0), shareOf(null, 5)]).toEqual([null, null]);
    expect([formatValue(99.9, "percent"), formatValue(99.96, "percent"), formatValue(99, "percent"), formatValue(100, "percent")]).toEqual(["99.9%", "over 99.9%", "99%", "100%"]);
  });

  it("says what a number rests on, in the unit it's about", () => {
    expect(coverageText({ key: "plays", known: 3, total: 8, of: "plays", since: null })).toBe("Known for 3 of 8 plays");
    expect(coverageText({ key: "bytes", known: 1024 ** 3, total: 3 * 1024 ** 3, of: "bytes", since: null })).toBe("Known for 1.0 GB of 3.0 GB");
    expect(coverageText({ key: "day", known: 2, total: 30, of: "days", since: "2026-12-17" })).toBe("Known for 2 of 30 days, recorded since Dec 17, 2026");
    expect(figureNote(figure({ value: 35, of: 100, note: "Files on this server." }))).toBe("35% of 100 · Files on this server");
    expect(figureNote(figure({}))).toBeUndefined();
  });

  it("writes what was rounded as about that much", () => {
    expect(aboutText(figure({ value: 2010, of: 4017, basis: "estimated" }))).toBe("About 50%");
    expect(aboutText(figure({ value: 4017, of: 4017, basis: "estimated" }))).toBe("Nearly all");
    expect(aboutText(figure({ value: 0, of: 4017, basis: "estimated" }))).toBe("Hardly any");
    expect(aboutText(figure({ value: null, basis: "estimated" }))).toBe("Not known");
  });

  it("says when a disk is full, or why nobody can say", () => {
    const room: StorageRoom = { kind: "disk", names: [], location_ids: [], limit_bytes: 100, used_bytes: 50, free_bytes: 50, percent: 50, growth_per_day: 1024 ** 3, measured_days: 20, measured_since: "2026-11-28", full_on: "2027-03-01", note: null, near: false };
    expect(roomText(room)).toBe("At this pace it’s full around Mar 1, 2027.");
    expect(roomBasis(room)).toBe("1.0 GB a day, from 20 days of sizes since Nov 28, 2026");
    expect(roomText({ ...room, full_on: null, note: "too_few_days", measured_days: 1 })).toContain("there is 1 day.");
    expect(roomText({ ...room, full_on: null, note: "not_growing" })).toContain("isn’t growing");
    expect(roomBasis({ ...room, growth_per_day: null })).toBeNull();
  });

  it("names a limit and where it is set", () => {
    const limit = { kind: "daily_downloads", scope: "location", scope_id: "l1", name: "Bucket", unit: "bytes", currency: null } as const;
    expect([limitLabel(limit), limitHref(limit), writeLimit(10 * 1024 ** 3, limit)]).toEqual(["Downloads a day: Bucket", "/settings/storage/locations/l1", "10.0 GB"]);
    expect(limitHref({ ...limit, scope: "provider" })).toBe("/settings/storage/usage");
    expect(limitLabel({ kind: "some_new_kind", scope: "installation", name: null })).toBe("some new kind");
    expect(writeLimit(5, { unit: "money", currency: "EUR" })).toContain("€");
  });

  it("writes one day once", () => {
    expect(daysText("2026-10-09T08:00:00Z", "2026-10-09T20:00:00Z")).toBe("on Oct 9, 2026");
    expect(daysText("2026-10-09T08:00:00Z", "2026-11-02T20:00:00Z")).toBe("from Oct 9, 2026 to Nov 2, 2026");
  });
});

describe("gathering a list to do something with it", () => {
  const rows = (from: number, n: number) => Array.from({ length: n }, (_, i) => ({ key: `${from + i}`, trackId: `t${from + i}` }) as unknown as ListedTrack);

  it("reads page after page, and stops at the most that is asked for", async () => {
    const asked: number[] = [];
    const load = async (offset: number, limit: number) => {
      asked.push(offset);
      const some = rows(offset, Math.min(limit, 1000 - offset));
      return { rows: some, next_offset: offset + some.length < 1000 ? offset + some.length : null, total: 1000, more: null };
    };
    const found = await gatherRows(load as never, true, 450);
    expect(found).toHaveLength(450);
    expect(new Set(found.map((r) => r.trackId)).size).toBe(450);
    expect(asked[0]).toBe(0);
    expect(asked.at(-1)!).toBeLessThan(450);
  });
});
