import { describe, expect, it } from "vitest";
import { answer } from "./fixtures";
import { chartTypesFor, fromResult, type FromResultOptions, WIDGET_TYPES } from "./from-result";
import type { InsightsResult, ResultRow } from "./result";
import type { ChartData, ChartType } from "./types";

const made = (result: InsightsResult, type: ChartType, options: Omit<FromResultOptions, "type"> = {}): ChartData => {
  const r = fromResult(result, { type, ...options });
  if (!r.ok) throw new Error(`refused: ${r.reason}`);
  return r.data;
};
const refused = (result: InsightsResult, type: ChartType): string => {
  const r = fromResult(result, { type });
  if (r.ok) throw new Error(`${type} wasn't refused`);
  return r.reason;
};
const other = (key: string, values: Record<string, number>, more: ResultRow["keys"] = {}): ResultRow => ({ keys: { [key]: { id: null, label: "Other" }, ...more }, values: Object.fromEntries(Object.entries(values).map(([k, value]) => [k, { value }])), drill: null, rank: null, rank_change: null });

const days = answer([["day", "time"]], [["plays", "count"]], [[["2026-11-01"], [3]], [["2026-11-02"], [0]], [["2026-11-03"], [null]]]);
const weeks = answer([["week", "time"]], [["plays", "count"], ["skips", "count"]], [[["2026-11-02"], [40, 4]], [["2026-11-09"], [31, 2]]]);
const artists = answer([["artist", "entity"]], [["plays", "count"], ["listening_time", "ms"], ["skip_rate", "percent"]], [[[{ id: "a1", label: "Burial", image: "/a1.webp" }], [90, 9e6, 12]], [["a2"], [50, 5e6, null]], [[null], [7, 1e5, 3]]]);
const genreMonths = answer([["month", "time"], ["genre", "entity"]], [["plays", "count"]], [[["2026-10", "Ambient"], [12]], [["2026-11", "Ambient"], [4]], [["2026-11", "Jazz"], [8]]]);
const grid = answer([["weekday", "cyclic"], ["hour", "cyclic"]], [["plays", "count"]], [[["1", "09"], [4]], [["7", "21"], [6]]]);

describe("axes follow what the columns are", () => {
  it("draws days on a time axis, with the engine's null as a gap and its 0 as a zero", () => {
    const data = made(days, "line");
    expect(data).toMatchObject({ axis: "time", bucket: "day", unit: "plays", valueLabel: "Plays", pointLabel: "Day" });
    expect(data.series[0].points.map((p) => p.value)).toEqual([3, 0, null]);
    expect(data.series[0].points[0]).toMatchObject({ label: "Nov 1", longLabel: "Sun, Nov 1, 2026", drill: { row: 0 } });
  });

  it("knows a week by its column, as its key is the day it starts on", () => {
    const data = made(weeks, "bar", { metric: "plays" });
    expect(data.bucket).toBe("week");
    expect(data.series).toHaveLength(1);
    expect(data.series[0].points[1].longLabel).toBe("Week of Nov 9, 2026");
  });

  it("draws measures that are both counted as two lines, and refuses different units", () => {
    expect(made(weeks, "line").series.map((s) => s.label)).toEqual(["Plays", "Skips"]);
    expect(made(weeks, "line").unit).toBe("count");
    const mixed = answer([["day", "time"]], [["plays", "count"], ["listening_time", "ms"]], [[["2026-11-01"], [3, 900]]]);
    expect(refused(mixed, "line")).toBe("Plays and Listening time have different units and can't share one axis. Keep one, or use two charts.");
    expect(made(mixed, "line", { metric: "listening_time" })).toMatchObject({ unit: "ms", valueLabel: "Listening time" });
    expect(refused(weeks, "area")).toMatch(/can't be added up/);
  });

  it("puts the time along the axis and the rest into series, also when it was asked for the other way round", () => {
    for (const result of [genreMonths, answer([["genre", "entity"], ["month", "time"]], [["plays", "count"]], [[["Ambient", "2026-10"], [12]], [["Ambient", "2026-11"], [4]], [["Jazz", "2026-11"], [8]]])]) {
      const data = made(result, "stacked");
      expect(data).toMatchObject({ axis: "time", bucket: "month", seriesLabel: "Genre" });
      expect(data.series.map((s) => s.label)).toEqual(["Ambient", "Jazz"]);
      // Jazz wasn't played in October, which was recorded: a real zero.
      expect(data.series[1].points.map((p) => p.value)).toEqual([0, 8]);
    }
    expect(made(genreMonths, "line", { absent: "missing" }).series[1].points[0].value).toBeNull();
  });

  it("shows all hours and weekdays, in their order, whatever the ids look like", () => {
    const data = made(grid, "heatmap");
    expect(data.pointLabel).toBe("Hour");
    expect(data.series.map((s) => s.label)).toEqual(["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]);
    expect(data.series[0].points).toHaveLength(24);
    expect(data.series[0].points[9]).toMatchObject({ key: "09", label: "9 AM", value: 4 });
    expect(data.series[0].points[10]).toMatchObject({ key: "10", value: 0 });
    expect(made(grid, "heatmap", { weekStarts: "sunday" }).series.map((s) => s.key)[0]).toBe("7");
  });

  it("keeps ranges in the engine's order and stands a histogram on them", () => {
    const ranges = answer([["loudness", "bucket"]], [["tracks", "count"]], [[["quiet"], [4]], [["loud"], [9]], [[null], [2]]]);
    expect(made(ranges, "histogram").series[0].points.map((p) => p.label)).toEqual(["quiet", "loud", "Not known"]);
    const tempo = answer([["tempo", "bucket"]], [["tracks", "count"]], [[[{ id: "100-109", label: "100–109 BPM" }], [4]], [[{ id: "90-99", label: "90–99 BPM" }], [9]]]);
    expect(made(tempo, "histogram").series[0].points).toMatchObject([{ from: 90, to: 100, value: 9 }, { from: 100, to: 110, value: 4 }]);
  });

  it("says what a time axis can't place", () => {
    const released = answer([["year", "time"]], [["plays", "count"]], [[["2019"], [3]], [["2020"], [5]], [[null], [31]]]);
    const data = made(released, "bar");
    expect(data.series[0].points.map((p) => p.key)).toEqual(["2019", "2020"]);
    expect(data.notes).toEqual(["31 plays without a known year aren't drawn"]);
    expect(made(released, "table").series[0].points).toHaveLength(3);
  });

  it("doesn't take the best days for every day", () => {
    const best: InsightsResult = { ...days, rows: days.rows.slice(0, 2).map((row, i) => ({ ...row, rank: i + 1 })) };
    expect(made(best, "bar").axis).toBe("category");
    expect(refused(best, "line")).toBe("This has only the highest days, not every one in order. Sort by date, or choose bars or a table.");
    expect(refused(best, "calendar")).toMatch(/only the highest days/);
  });
});

describe("what is known about the values", () => {
  it("compares only when the answer does, and names the earlier period", () => {
    const compared = answer([["artist", "entity"]], [["plays", "count"]], [[["a"], [{ value: 9, previous: 4 }]], [["b"], [{ value: 5, previous: 0 }]], [["c"], [{ value: 3, previous: null }]]], { comparison: { period: { label: "October 2026" }, enough_data: false } });
    compared.rows[0].rank_change = 2;
    const data = made(compared, "table");
    expect(data).toMatchObject({ previousLabel: "October 2026", percentages: false });
    // Up two places; new; and one whose earlier place isn't known, which isn't the same as new.
    expect(data.series[0].points.map((p) => p.rankChange)).toEqual([2, null, undefined]);
    expect(made(artists, "table").series[0].points[0]).not.toHaveProperty("rankChange");
    expect(made(artists, "table").series[0].points[0]).not.toHaveProperty("previous");
    expect(made(compared, "table", { previousLabel: "before" }).previousLabel).toBe("before");
  });

  it("marks estimates by column and tells missing values from rates without anything behind them", () => {
    const result = answer([["artist", "entity"]], [["plays", "count"], ["energy", "percent", { basis: "estimated" }]], [[["a"], [3, 60]], [["b"], [2, null]]], { basis: "estimated" });
    const data = made(result, "table");
    expect(data.series[0].points[0].estimated).toBeUndefined();
    expect(data.series[1].points.map((p) => [p.estimated, p.missing])).toEqual([[true, undefined], [undefined, "Not enough data"]]);
    const length = answer([["artist", "entity"]], [["average_ms", "ms", { additive: false }]], [[["a"], [null]]]);
    expect(made(length, "table").series[0].points[0].missing).toBe("No value");
    const byMood = answer([["mood", "choice", { basis: "estimated" }]], [["plays", "count"]], [[["calm"], [3]]]);
    expect(made(byMood, "bar").series[0].points[0].estimated).toBe(true);
  });

  it("writes coverage, unfinished periods and warnings down, once", () => {
    const result: InsightsResult = {
      ...weeks,
      period: { running: true },
      basis: "incomplete",
      coverage: [{ key: "skips", known: 812, total: 1204, of: "plays", since: "2026-10-06" }, { key: "plays", known: 5, total: 5, of: "plays" }],
      warnings: [{ code: "before_history", message: "The period starts before your first known play." }],
    };
    expect(made(result, "line").notes).toEqual(["Skips: known for 812 of 1,204 plays, recorded since Oct 6, 2026", "The last week isn't over yet", "The period starts before your first known play"]);
    expect(made(result, "line", { metric: "plays", warnings: false }).notes).toEqual(["Incomplete: not everything was recorded", "The last week isn't over yet"]);
  });

  it("keeps Other last, apart from what isn't known", () => {
    const result = { ...artists, other: [other("artist", { plays: 400, listening_time: 1e7 })] };
    const points = made(result, "table").series[0].points;
    expect(points.map((p) => [p.key, p.label, p.rank])).toEqual([["a1", "Burial", 1], ["a2", "a2", 2], ["unknown", "Not known", undefined], ["other", "Other", undefined]]);
    const stacked = made({ ...genreMonths, other: [other("genre", { plays: 5 }, { month: { id: "2026-11", label: "November 2026" } })] }, "stacked");
    expect(stacked.series.at(-1)).toMatchObject({ key: "other", label: "Other" });
    expect(stacked.series.at(-1)!.points.map((p) => p.value)).toEqual([0, 5]);
  });
});

describe("parts of a whole", () => {
  it("are refused where rows don't add up", () => {
    const rate = answer([["artist", "entity"]], [["skip_rate", "percent"]], [[["a"], [12]], [["b"], [8]]]);
    expect(refused(rate, "donut")).toBe("A donut shows the parts of one whole, and skip rate can't be added up. Choose bars.");
    const distinct = answer([["genre", "entity"]], [["artists", "count", { additive: false }]], [[["a"], [12]]]);
    expect(refused(distinct, "treemap")).toMatch(/artists can't be added up/);
    const overlapping = answer([["artist", "entity", { additive: false }]], [["plays", "count"]], [[["a"], [12]]]);
    expect(refused(overlapping, "donut")).toBe("A donut shows the parts of one whole, and one play can count for more than one artist. Choose bars.");
    expect(made(overlapping, "bar").series[0].points).toHaveLength(1);
    const below = answer([["codec", "choice"]], [["change", "bytes"]], [[["flac"], [-5]]]);
    expect(refused(below, "treemap")).toMatch(/below zero/);
  });

  it("flatten two groupings into tiles that still say both", () => {
    const result = answer([["genre", "entity"], ["artist", "entity"]], [["size", "bytes"]], [[["Jazz", "Nubya"], [5]], [["Ambient", "Nubya"], [3]]]);
    const points = made(result, "treemap").series[0].points;
    expect(points.map((p) => [p.label, p.longLabel])).toEqual([["Nubya", "Nubya (Jazz)"], ["Nubya", "Nubya (Ambient)"]]);
    expect(new Set(points.map((p) => p.key)).size).toBe(2);
    expect(refused(result, "donut")).toMatch(/exactly one thing/);
  });

  it("flow between two groupings or through three", () => {
    const two = answer([["source", "choice"], ["quality", "choice"]], [["tracks", "count"]], [[["CD", "Lossless"], [40]], [["Shop", "High"], [9]]]);
    const data = made(two, "sankey");
    // What has no row doesn't flow.
    expect(data.series.map((s) => s.points.map((p) => p.value))).toEqual([[40, 0], [0, 9]]);
    const three = answer([["source", "choice"], ["codec", "choice"], ["quality", "choice"]], [["tracks", "count"]], [[["CD", "flac", "Lossless"], [40]], [["Shop", "flac", "Lossless"], [9]]]);
    const flow = made(three, "sankey").flow!;
    expect(flow.nodes.map((n) => n.layer)).toEqual([0, 1, 2, 0]);
    expect(flow.links.find((l) => l.from === "1:flac")!.value).toBe(49);
  });
});

describe("one value, lists and everything else", () => {
  const totals = answer([], [["plays", "count"], ["skip_rate", "percent"], ["goal", "count"]], [[[], [{ value: 41, previous: 30 }, 12, 100]]]);

  it("reads an answer without a grouping from its totals", () => {
    expect(totals.rows).toEqual([]);
    const data = made(totals, "stat");
    expect(data.series.map((s) => [s.label, s.unit, s.points[0].value])).toEqual([["Plays", "plays", 41], ["Skip rate", "percent", 12], ["Goal", "count", 100]]);
    expect(made(totals, "table").series[0].points[0]).toMatchObject({ label: "All", value: 41, previous: 30 });
    expect(made(totals, "progress").series[0].points[0]).toMatchObject({ value: 41, max: 100 });
    expect(made(totals, "progress", { metric: "skip_rate" }).series[0].points[0]).toMatchObject({ value: 12, max: 100 });
    expect(made(answer([], [["plays", "count"]], []), "stat").series[0].points).toEqual([]);
  });

  it("shows a number with its course, and takes a rate's number from the totals only", () => {
    expect(made({ ...days, totals: { plays: { value: 3, previous: 8 } } }, "stat")).toMatchObject({ total: 3, totalBefore: 8, axis: "time" });
    const rate = answer([["day", "time"]], [["skip_rate", "percent"]], [[["2026-11-01"], [10]], [["2026-11-02"], [20]]]);
    expect(refused(rate, "stat")).toMatch(/can't be added up over time/);
    expect(refused(artists, "stat")).toMatch(/one value/);
  });

  it("lists up to three groupings and keeps pictures, names and dates", () => {
    const tracks = answer([["track", "entity"]], [["plays", "count"], ["last_played", "date"]], [[[{ id: "t", label: "Archangel", image: "/t.webp", detail: "Burial" }], [9, "2026-11-03"]]]);
    const [plays, last] = made(tracks, "table").series;
    expect(plays.points[0]).toMatchObject({ label: "Archangel", detail: "Burial", image: "/t.webp", rank: 1 });
    expect(last.points[0].value).toBe(Date.parse("2026-11-03"));
    const both = made(genreMonths, "table");
    expect(both.pointLabel).toBe("Month · Genre");
    expect(both.series[0].points[0]).toMatchObject({ label: "Oct · Ambient", longLabel: "October 2026 · Ambient" });
  });

  it("scatters two measures and tells a third", () => {
    const result = answer([["track", "entity"], ["genre", "entity"]], [["tempo", "bpm"], ["energy", "percent"], ["plays", "count"]], [[["t1", "Jazz"], [120, 60, 4]], [["t2", "Ambient"], [80, null, 2]]]);
    const data = made(result, "scatter");
    expect(data).toMatchObject({ xUnit: "bpm", xLabel: "Tempo", unit: "percent", valueLabel: "Energy", seriesLabel: "Genre" });
    expect(data.series[0].points[0]).toMatchObject({ x: 120, value: 60, also: [{ label: "Plays", value: 4, unit: "plays" }] });
    const many = answer([["track", "entity"], ["genre", "entity"]], [["tempo", "bpm"], ["energy", "percent"]], ["a", "b", "c", "d"].map((g) => [[`t${g}`, g], [1, 2]]));
    expect(refused(many, "scatter")).toMatch(/3 groups apart; this has 4/);
  });

  it("makes a radar of one grouping, or of three and more measures", () => {
    const moods = answer([["mood", "choice"]], [["plays", "count"]], [[["calm"], [4]], [["happy"], [5]], [["sad"], [6]]]);
    expect(made(moods, "radar").series[0].points).toHaveLength(3);
    const profile = answer([["period", "choice"]], [["energy", "percent"], ["dance", "percent"], ["vocals", "percent"]], [[["This year"], [40, 50, 60]], [["Last year"], [20, 30, 40]]]);
    expect(made(profile, "radar").series.map((s) => [s.label, s.points.map((p) => p.label)])).toEqual([["This year", ["Energy", "Dance", "Vocals"]], ["Last year", ["Energy", "Dance", "Vocals"]]]);
    expect(refused(artists, "radar")).toMatch(/different units/);
    expect(refused(days, "radar")).toMatch(/circle/);
  });

  it("places things in time from dates, or from the steps they appear in", () => {
    const dates = answer([["artist", "entity"]], [["first_played", "date"], ["last_played", "date"]], [[["a"], ["2019-03-04T10:00:00Z", Date.parse("2026-11-03")]], [["b"], [null, null]]]);
    expect(made(dates, "timeline").series[0].points).toMatchObject([{ start: "2019-03-04", end: "2026-11-03", value: null }, { missing: "Not known" }]);
    const monthly = answer([["month", "time"], ["artist", "entity"]], [["plays", "count"]], [[["2026-03", "a"], [4]], [["2026-01", "a"], [1]], [["2026-02", "a"], [0]], [["2026-02", "b"], [3]]]);
    const points = made(monthly, "timeline").series[0].points;
    expect(points).toMatchObject([{ key: "a", start: "2026-01-01", end: "2026-03-31", value: 5, drill: null }, { key: "b", start: "2026-02-01", end: "2026-02-28", value: 3, drill: { row: 3 } }]);
    expect(refused(days, "timeline")).toMatch(/choose a line/);
  });

  it("wants days for a calendar", () => {
    expect(made(days, "calendar").bucket).toBe("day");
    expect(refused(weeks, "calendar")).toMatch(/one measure/);
    expect(refused(answer([["month", "time"]], [["plays", "count"]], [[["2026-11"], [3]]]), "calendar")).toMatch(/by month. Group by day/);
  });

  it("gives money its currency", () => {
    const cost = answer([["provider", "choice"]], [["cost", "money"]], [[["a"], [3.2]]], { currency: "EUR" });
    expect(made(cost, "bar").unit).toBe("money:EUR");
  });
});

describe("too much for a chart", () => {
  const many = answer([["month", "time"], ["genre", "entity"]], [["plays", "count"]], Array.from({ length: 9 }, (_, i) => [["2026-11", `g${i}`], [i + 1]]));

  it("is refused with what to do about it", () => {
    expect(refused(many, "line")).toBe('That would be 9 series, more than can be told apart. Keep at most 7 and turn on "Other", or filter them.');
    expect(refused(many, "bar")).toMatch(/at most 4 series/);
    expect(made(many, "heatmap").series).toHaveLength(9);
  });

  it("is said for every type, so a builder can show which fit", () => {
    const types = chartTypesFor(days);
    expect(types.map((t) => t.type)).toEqual(WIDGET_TYPES);
    expect(types.filter((t) => t.ok).map((t) => t.type)).toEqual(["line", "area", "bar", "table", "calendar", "stat"].sort((a, b) => WIDGET_TYPES.indexOf(a as ChartType) - WIDGET_TYPES.indexOf(b as ChartType)));
    expect(types.every((t) => t.ok === (t.reason === null))).toBe(true);
    for (const t of types) if (t.reason) expect(t.reason).toMatch(/[.]$/);
  });

  it("survives an answer without rows or columns", () => {
    const empty = answer([["artist", "entity"]], [["plays", "count"]], []);
    for (const type of ["bar", "donut", "treemap", "table"] as const) expect(made(empty, type).series[0].points).toEqual([]);
    expect(chartTypesFor({ columns: [], rows: [] }).every((t) => !t.ok)).toBe(true);
  });
});
