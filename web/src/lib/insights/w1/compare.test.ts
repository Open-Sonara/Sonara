import { describe, expect, it } from "vitest";
import type { InsightsResult } from "../types";
import { dataOf, isPresetShown, knownOthers, leadOf, libraryRows, nextOther, nothingIn, numberRows, othersOf, othersText, partlyKnown, periodOf, presetsFor, requestOf, signedAmount, signedPercent, soundRows, spansOf, topRows, unequal } from "./compare";
import { answer } from "./fixtures";

const address = (text: string) => new URLSearchParams(text);
const section = (key: string, from = answer("compare")) => from.sections.find((s) => s.key === key);

describe("the periods in the address", () => {
  it("reads who is compared with, at most three, each once", () => {
    expect(othersOf(address("with=year:2025,year:2024"))).toEqual([{ spec: "year:2025" }, { spec: "year:2024" }]);
    expect(othersOf(address("with=2026-01-01..2026-01-31"))).toEqual([{ from: "2026-01-01", to: "2026-01-31" }]);
    expect(othersOf(address("with=previous"))).toEqual(["previous"]);
    expect(othersOf(address("with=year:2025,year:2025,previous,year:2024,year:2023,year:2022"))).toEqual([{ spec: "year:2025" }, { spec: "year:2024" }, { spec: "year:2023" }]);
  });

  it("takes the period before where the address says nothing or nonsense, and what another page compared", () => {
    expect(othersOf(address(""))).toEqual(["previous"]);
    expect(othersOf(address("with=nonsense,%3Cscript%3E"))).toEqual(["previous"]);
    expect(othersOf(address("compare=year_before"))).toEqual(["year_before"]);
    expect(othersOf(address("compare=none"))).toEqual(["previous"]);
  });

  it("writes what it reads", () => {
    for (const text of ["previous", "year:2025,year:2024", "2026-01-01..2026-01-31,month:2025-01", "last_30"]) expect(othersText(othersOf(address(`with=${text}`)))).toBe(text);
  });

  it("asks for nothing that can't be: all time has no period before it", () => {
    expect(requestOf({ preset: "lifetime" }, ["previous"], ["listening"])).toBeNull();
    expect(requestOf({ preset: "lifetime" }, [{ spec: "year:2025" }], ["listening"])).toEqual({ period: { preset: "lifetime" }, to: { spec: "year:2025" }, sections: ["listening"] });
    expect(requestOf({ spec: "year:2026" }, [{ spec: "year:2025" }, { spec: "year:2024" }], [])).toEqual({ period: { spec: "year:2026" }, to: { spec: "year:2025" }, more: [{ spec: "year:2024" }], sections: [] });
  });
});

describe("choosing periods", () => {
  it("offers pairs only as far back as there is listening", () => {
    const keys = (today: string, first: string | null) => presetsFor(today, first).map((p) => p.key);
    expect(keys("2026-12-18", "2014-12-22")).toEqual(["month", "days", "year", "summer", "years"]);
    expect(keys("2026-12-18", "2025-10-01")).toEqual(["month", "days", "year"]);
    expect(keys("2026-12-18", "2026-12-01")).toEqual(["month", "days"]);
    expect(keys("2026-12-18", null)).toEqual(["month", "days"]);
  });

  it("compares the last summer there was before this year's began", () => {
    expect(presetsFor("2026-03-01", "2014-01-01").find((p) => p.key === "summer")).toMatchObject({ label: "Summer 2025 with summer 2024", period: { spec: "season:2025-summer" }, others: [{ spec: "season:2024-summer" }] });
  });

  it("knows which pair is shown", () => {
    const [month, days] = presetsFor("2026-12-18", null);
    expect(isPresetShown(month, { preset: "month" }, ["previous"])).toBe(true);
    expect(isPresetShown(days, { preset: "month" }, ["previous"])).toBe(false);
    expect(isPresetShown(month, { preset: "month" }, ["year_before"])).toBe(false);
  });

  it("adds one period earlier of the same kind", () => {
    expect(nextOther({ spec: "year:2025" }, "2026-12-18")).toEqual({ spec: "year:2024" });
    expect(nextOther({ spec: "month:2026-01" }, "2026-12-18")).toEqual({ spec: "month:2025-12" });
    expect(nextOther({ spec: "month:2026-11" }, "2026-12-18")).toEqual({ spec: "month:2026-10" });
    expect(nextOther({ spec: "season:2025-summer" }, "2026-12-18")).toEqual({ spec: "season:2024-summer" });
    expect(nextOther({ preset: "last_30" }, "2026-12-18")).toEqual({ spec: "year:2025" });
  });

  it("keeps whole months and years as what they are, also when only their first part was counted", () => {
    expect(periodOf({ from: "2026-11-01", to: "2026-11-19", end: "2026-11-30", kind: "month" })).toEqual({ spec: "month:2026-11" });
    expect(periodOf({ from: "2025-01-01", to: "2025-12-19", end: "2025-12-31", kind: "year" })).toEqual({ spec: "year:2025" });
    expect(periodOf({ from: "2026-11-18", to: "2026-11-30", end: "2026-11-30", kind: "days" } as never)).toEqual({ from: "2026-11-18", to: "2026-11-30" });
  });
});

describe("changes", () => {
  it("writes an amount with its sign and unit, points for parts, and never a zero with a sign", () => {
    expect(signedAmount(40, "count")).toBe("+40");
    expect(signedAmount(-3_900_000, "ms")).toBe("−1 h 5 min");
    expect(signedAmount(-20_000, "ms")).toBe("Under a minute less");
    expect(signedAmount(20_000, "ms")).toBe("Under a minute more");
    expect(signedAmount(0, "ms")).toBe("No change");
    expect(signedAmount(-8.9, "percent")).toBe("−8.9 points");
    expect(signedAmount(0.3, "bpm")).toBe("About the same");
    expect(signedAmount(0.02, "percent")).toBe("About the same");
    expect(signedAmount(0.5, "percent")).toBe("+0.5 points");
  });

  it("writes a percentage with its sign", () => {
    expect([signedPercent(78), signedPercent(-21.4), signedPercent(1276), signedPercent(0.4), signedPercent(-0.4)]).toEqual(["+78%", "−21%", "+1,276%", "+under 1%", "−under 1%"]);
  });
});

describe("the answer", () => {
  it("has a row for each number, with the change as an amount and as a percentage", () => {
    const rows = numberRows(answer("compare"));
    expect(rows.map((r) => r.key)).toEqual(["listened_ms", "plays", "completed", "skips", "active_days", "sessions", "average_length_ms", "different", "new", "discovery_rate"]);
    expect(rows[0]).toMatchObject({ value: "6 h 10 min", others: [{ before: "3 h 28 min", amount: "+2 h 42 min", percent: "+78%" }] });
    expect(rows.find((r) => r.key === "different")).toMatchObject({ label: "Different tracks", others: [{ amount: "+16" }] });
    expect(rows.find((r) => r.key === "discovery_rate")?.others[0].percent).toBeNull();
  });

  it("has a column for each period", () => {
    const three = answer("compare_three");
    expect(spansOf(three).map((s) => s.label)).toEqual(["2026", "2025", "2024"]);
    for (const row of numberRows(three)) expect(row.others).toHaveLength(2);
    const [top] = topRows(section("artists", three), "artist");
    expect(top.others).toHaveLength(2);
  });

  it("compares the time a day where the periods aren't equally long", () => {
    const data = answer("compare");
    expect(unequal(spansOf(data))).toBe(false);
    data.to = { ...data.to, from: "2026-01-01", to: "2026-04-10", end: "2026-04-10", days: 100, label: "January to April" };
    expect(unequal(spansOf(data))).toBe(true);
    // 22,245,337 ms in 19 days against 12,493,952 ms in 100
    expect(numberRows(data).find((r) => r.key === "per_day")).toMatchObject({ value: "19 min", others: [{ before: "2 min", amount: "+17 min", percent: "+837%" }] });
  });

  it("says nothing of a period before there was any history, instead of 0", () => {
    const data = answer("compare");
    const listening = dataOf<InsightsResult>(data.sections.find((s) => s.key === "listening"))[0]!;
    for (const value of Object.values(listening.totals!)) Object.assign(value, { previous: null, change: null, percent: null });
    listening.warnings = [{ code: "before_history", message: "The period starts before your first known play." }, { code: "comparison_before_history", message: "The earlier period starts before your first known play." }];
    const songs = data.sections.find((s) => s.key === "tracks")!.data as { different: { previous: number } };
    songs.different.previous = 0;
    expect(knownOthers(data)).toEqual([false]);
    expect(numberRows(data).find((r) => r.key === "different")).toMatchObject({ value: "60", others: [{ before: null, amount: null, percent: null }] });
    expect(leadOf(data)).toBe("This month: 6 h 10 min of listening. Nothing is known of November 2026.");
    expect(partlyKnown(data)).toBe("This month begins before your first known play.");
  });

  it("names the periods that are only partly known", () => {
    const data = answer("compare_three");
    const { data: first, more } = data.sections.find((s) => s.key === "listening")!;
    for (const result of [first, more![0].data] as InsightsResult[]) result.warnings = [{ code: "comparison_before_history", message: "" }];
    expect(partlyKnown(data)).toBe("2025 and 2024 begin before your first known play.");
    expect(partlyKnown(answer("compare_three"))).toBeNull();
  });

  it("leads with how long, and how much more or less than each of the others", () => {
    expect(leadOf(answer("compare"))).toBe("This month: 6 h 10 min of listening. That is 2 h 42 min more than November 2026 (+78%).");
    expect(leadOf(answer("compare_three"))).toMatch(/^2026: 81 h 7 min of listening\. That is 1 h 29 min less than 2025 \(−2%\) and .+ than 2024/);
    const same = answer("compare");
    const total = dataOf<InsightsResult>(same.sections.find((s) => s.key === "listening"))[0]!.totals!.listened_ms;
    Object.assign(total, { previous: (total.value as number) + 10_000, percent: 0 });
    expect(leadOf(same)).toContain("That is about as much as November 2026.");
  });

  it("has nothing where a section couldn't be had, and tells an empty answer from a missing one", () => {
    const data = answer("compare");
    expect(nothingIn(data)).toBe(false);
    const listening = data.sections.find((s) => s.key === "listening")!;
    for (const key of ["starts"]) Object.assign((listening.data as InsightsResult).totals![key], { value: 0, previous: 0 });
    expect(nothingIn(data)).toBe(true);
    Object.assign(listening, { status: "unavailable", data: null });
    expect(nothingIn(data)).toBe(false);
    expect(leadOf(data)).toBeNull();
    expect(numberRows(data).map((r) => r.key)).toEqual(["sessions", "average_length_ms", "different", "new", "discovery_rate"]);
  });

  it("has the sound's averages with their units, and what the library grew by", () => {
    const sound = soundRows(section("sound"));
    expect(sound[0]).toMatchObject({ key: "bpm", estimated: true });
    expect(sound.every((r) => r.others[0].percent === null)).toBe(true);
    const growth = structuredClone(dataOf<InsightsResult>(section("listening"))[0]!);
    growth.columns = [{ ...growth.columns[0], key: "added", unit: "tracks", label: "Added" }, { ...growth.columns[0], key: "tracks", unit: "tracks", label: "Tracks" }] as never;
    growth.totals = { added: { value: 12, previous: 0, change: 12, percent: null, new: true }, tracks: { value: null, previous: null, change: null, percent: null, new: false } } as never;
    const rows = libraryRows({ key: "library", title: "Library", status: "ready", data: { growth }, message: null, more: [] } as never);
    expect(rows).toMatchObject([{ key: "added", label: "Tracks added", value: "12", others: [{ before: "0", amount: "+12", percent: null }] }]);
  });
});
