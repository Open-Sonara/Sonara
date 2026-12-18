import { describe, expect, it } from "vitest";
import { comparable, grainFor, isDay, keepPeriod, parseCompare, parsePeriod, periodParts, periodText, PRESET_GROUPS, PRESET_LABELS, samePeriod, statsHref } from "./period";
import type { Period } from "./types";

const at = (search: string) => new URLSearchParams(search);

describe("the period in the address", () => {
  it("reads presets, dates and Time Machine periods", () => {
    expect(parsePeriod(at("period=last_90"))).toEqual({ preset: "last_90" });
    expect(parsePeriod(at("from=2026-01-01&to=2026-01-31"))).toEqual({ from: "2026-01-01", to: "2026-01-31" });
    expect(parsePeriod(at("period=season:2017-summer"))).toEqual({ spec: "season:2017-summer" });
    expect(parsePeriod(at("period=first-year"))).toEqual({ spec: "first-year" });
    expect(parsePeriod(at(""))).toBeNull();
  });

  it("keeps the addresses of the Statistics page working", () => {
    expect(parsePeriod(at("period=30d"))).toEqual({ preset: "last_30" });
    expect(parsePeriod(at("period=all"))).toEqual({ preset: "lifetime" });
    expect(parsePeriod(at("period=2025"))).toEqual({ spec: "year:2025" });
    expect(parsePeriod(at("period=2025-03"))).toEqual({ spec: "month:2025-03" });
    expect(statsHref({ spec: "month:2025-03" })).toBe("/stats?period=2025-03");
    expect(statsHref({ preset: "lifetime" })).toBe("/stats?period=all");
    expect(statsHref({ preset: "quarter" })).toBe("/stats");
    expect(statsHref({ from: "2026-01-01", to: "2026-01-02" })).toBe("/stats");
    expect(statsHref(null)).toBe("/stats");
  });

  it("ignores what makes no sense", () => {
    for (const bad of ["from=2026-01-31&to=2026-01-01", "from=2026-02-30&to=2026-03-01", "from=2026-01-01", "period=toString", "period=nonsense", "period=year:<script>"]) expect(parsePeriod(at(bad)), bad).toBeNull();
    expect(isDay("2026-02-29")).toBe(false);
    expect(parseCompare(at("compare=previous"))).toBe("previous");
    expect(parseCompare(at("compare=last"))).toBeNull();
  });

  it("goes from page to page without the rest of an address", () => {
    expect(keepPeriod(at("period=year&compare=year_before&filter=%7B%7D&tab=2"))).toBe("?period=year&compare=year_before");
    expect(keepPeriod(at("tab=2"))).toBe("");
    const dates: Period = { from: "2026-01-01", to: "2026-01-31" };
    expect(periodParts(dates)).toEqual({ period: null, from: "2026-01-01", to: "2026-01-31" });
    expect(samePeriod(dates, { ...dates })).toBe(true);
    expect(samePeriod(dates, { preset: "month" })).toBe(false);
  });

  it("says a period in words", () => {
    expect(periodText({ preset: "week" })).toBe("This week");
    expect(periodText({ from: "2026-01-01", to: "2026-01-31" })).toBe("Jan 1, 2026 to Jan 31, 2026");
    expect(periodText({ from: "2026-01-01", to: "2026-01-01" })).toBe("Jan 1, 2026");
    expect(periodText({ spec: "month:2017-06" })).toBe("June 2017");
    expect(periodText({ spec: "season:2017-summer" })).toBe("Summer 2017");
    expect(periodText({ spec: "decade:2010" })).toBe("2010s");
    expect(periodText({ spec: "era:0190" })).toBe("An era of yours");
  });

  it("offers every preset once", () => {
    expect(PRESET_GROUPS.flatMap((g) => g.presets).sort()).toEqual(Object.keys(PRESET_LABELS).sort());
  });

  it("splits time into at most some sixty steps", () => {
    expect([30, 45, 90, 200, 365, 1900, 4000].map(grainFor)).toEqual(["day", "day", "week", "week", "month", "month", "year"]);
    expect(comparable({ preset: "lifetime" })).toBe(false);
    expect(comparable({ spec: "year:2025" })).toBe(true);
  });
});
