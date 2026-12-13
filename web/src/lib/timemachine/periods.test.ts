import { describe, expect, it } from "vitest";
import { buildPeriodSpec, defaultDraft, isoWeekOf, isoWeeksIn, mondayOfIsoWeek, newSeed, parseDay, parsePeriodSpec, PERIOD_KINDS, type PeriodDraft, type PeriodKind } from "./periods";

const TODAY = "2026-12-13";
const draft = (kind: PeriodKind, over: Partial<PeriodDraft> = {}): PeriodDraft => ({ ...defaultDraft(kind, TODAY), ...over });
const ERA = "0b0f7d3c-6a0e-4a43-9a5e-1f3c2b4d5e6f";

describe("period specs", () => {
  it("builds every kind the API resolves in its grammar", () => {
    expect(PERIOD_KINDS.map((k) => k.kind)).toEqual(["year", "month", "season", "week", "day", "decade", "range", "ago", "first-year", "earliest", "random", "era", "chapter"]);
    expect(buildPeriodSpec(draft("year", { year: "2017" }))).toEqual({ spec: "year:2017" });
    expect(buildPeriodSpec(draft("month", { year: "2017", month: "6" }))).toEqual({ spec: "month:2017-06" });
    expect(buildPeriodSpec(draft("season", { year: "2017", season: "winter" }))).toEqual({ spec: "season:2017-winter" });
    expect(buildPeriodSpec(draft("week", { day: "2017-06-14" }))).toEqual({ spec: "week:2017-W24" });
    expect(buildPeriodSpec(draft("week", { day: "2021-01-02" }))).toEqual({ spec: "week:2020-W53" }); // ISO weeks cross years
    expect(buildPeriodSpec(draft("day", { day: "2017-06-12" }))).toEqual({ spec: "day:2017-06-12" });
    expect(buildPeriodSpec(draft("decade", { decade: "2010" }))).toEqual({ spec: "decade:2010" });
    expect(buildPeriodSpec(draft("range", { from: "2017-01-01", to: "2017-03-31" }))).toEqual({ spec: "range:2017-01-01..2017-03-31" });
    expect(buildPeriodSpec(draft("ago", { ago: "05" }))).toEqual({ spec: "ago:5y" });
    expect(buildPeriodSpec(draft("first-year"))).toEqual({ spec: "first-year" });
    expect(buildPeriodSpec(draft("earliest"))).toEqual({ spec: "earliest" });
    expect(buildPeriodSpec(draft("random"))).toEqual({ spec: "random" });
    expect(buildPeriodSpec(draft("random", { seed: "42" }))).toEqual({ spec: "random:42" });
    expect(buildPeriodSpec(draft("era", { id: ERA.toUpperCase() }))).toEqual({ spec: `era:${ERA}` });
    expect(buildPeriodSpec(draft("chapter", { id: ERA }))).toEqual({ spec: `chapter:${ERA}` });
  });

  it("refuses what the server's syntax check refuses", () => {
    expect(buildPeriodSpec(draft("year", { year: "1969" })).error).toMatch(/1970 to 2100/);
    expect(buildPeriodSpec(draft("year", { year: "201" })).error).toBeDefined();
    expect(buildPeriodSpec(draft("month", { month: "13" })).error).toBe("Choose a month.");
    expect(buildPeriodSpec(draft("day", { day: "2017-02-30" })).error).toBe("Choose a day.");
    expect(buildPeriodSpec(draft("decade", { decade: "2015" })).error).toBe("Choose a decade.");
    expect(buildPeriodSpec(draft("range", { from: "2017-03-01", to: "2017-01-01" })).error).toMatch(/before the first/);
    expect(buildPeriodSpec(draft("range", { from: "1980-01-01", to: "2020-01-01" })).error).toMatch(/40 years/);
    expect(buildPeriodSpec(draft("range", { from: "1980-01-01", to: "2019-12-31" })).spec).toBe("range:1980-01-01..2019-12-31");
    expect(buildPeriodSpec(draft("range", { from: "2060-02-29", to: "2100-02-28" })).error).toMatch(/40 years/); // 29 February moves to the 28th
    expect(buildPeriodSpec(draft("range", { from: "2060-02-29", to: "2100-02-27" })).spec).toBe("range:2060-02-29..2100-02-27");
    expect(buildPeriodSpec(draft("ago", { ago: "0" })).error).toMatch(/1 to 100/);
    expect(buildPeriodSpec(draft("ago", { ago: "101" })).error).toMatch(/1 to 100/);
    expect(buildPeriodSpec(draft("era", { id: "" })).error).toBe("Choose a listening era.");
    expect(buildPeriodSpec(draft("chapter", { id: "nope" })).error).toBe("Choose a life chapter.");
  });

  it("reads specs back into the picker's fields", () => {
    for (const spec of ["year:2017", "month:2017-06", "season:2017-winter", "week:2017-W24", "day:2017-06-12", "decade:2010", "range:2017-01-01..2017-03-31", "ago:5y", "first-year", "earliest", "random", "random:42", `era:${ERA}`, `chapter:${ERA}`]) {
      expect(buildPeriodSpec(parsePeriodSpec(spec, TODAY)).spec).toBe(spec);
    }
    expect(parsePeriodSpec("season:2017-fall", TODAY).season).toBe("autumn");
    expect(parsePeriodSpec("decade:2010s", TODAY).decade).toBe("2010");
    // Anything else starts from this year
    expect(buildPeriodSpec(parsePeriodSpec("year:2017,year:2018", TODAY)).spec).toBe("year:2026");
    expect(buildPeriodSpec(parsePeriodSpec(null, TODAY)).spec).toBe("year:2026");
    expect(defaultDraft("season", "2027-01-15")).toMatchObject({ season: "winter", year: "2026" });
  });

  it("knows ISO weeks and calendar days", () => {
    expect(isoWeekOf(new Date(Date.UTC(2017, 5, 12)))).toEqual({ year: 2017, week: 24 });
    expect(mondayOfIsoWeek(2017, 24).toISOString().slice(0, 10)).toBe("2017-06-12");
    expect(mondayOfIsoWeek(2020, 1).toISOString().slice(0, 10)).toBe("2019-12-30");
    expect(isoWeeksIn(2020)).toBe(53);
    expect(isoWeeksIn(2021)).toBe(52);
    expect(parseDay("2024-02-29")).not.toBeNull();
    expect(parseDay("2023-02-29")).toBeNull();
    expect(Number(newSeed(() => 0))).toBe(1);
    expect(newSeed(() => 0.999999999).length).toBeLessThanOrEqual(9);
  });
});
