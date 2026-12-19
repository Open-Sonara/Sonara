import { describe, expect, it } from "vitest";
import { artists, bpmBins, changes, comparedTime, coverage, dailyTime, flows, gappyTime, genreMonths, spans, tempo, week, withPrevious } from "./fixtures";
import { describeChart } from "./summary";
import { chartTable } from "./table";
import type { ChartData } from "./types";
import { axisUnit, changeOf, changeText, countUnit, formatValue, isAdditive, rankChangeText, saysUnit, shortValue, tickText, unitOf } from "./units";

describe("values in words", () => {
  it("has a way to write every unit", () => {
    const cases: [number, string, string][] = [
      [1204, "plays", "1,204 plays"],
      [1, "plays", "1 play"],
      [12.5 * 3_600_000, "ms", "12 h 30 min"],
      [0.372, "share", "37%"],
      [37.2, "percent", "37%"],
      [4.25, "percent", "4.3%"],
      [1.5, "ratio", "1.5"],
      [82, "score", "82 of 100"],
      [124, "bpm", "124 BPM"],
      [44_100, "hz", "44.1 kHz"],
      [320, "kbps", "320 kbps"],
      [-14.2, "lufs", "−14.2 LUFS"],
      [4.2, "rating", "4.2 of 5"],
      [2 * 1024 ** 2, "bytes_per_second", "2 MB/s"],
      [3, "days", "3 days"],
      [Date.parse("2026-11-03"), "date", "Nov 3, 2026"],
      [850, "latency_ms", "850 ms"],
      [7, "something_new", "7"],
    ];
    for (const [value, unit, text] of cases) expect(formatValue(value, unit).replace(/\.0 /, " ")).toBe(text);
    expect(formatValue(3.2, "money:EUR")).toContain("3.2");
  });

  it("never writes a missing value as a number, nor a tiny share as 0%", () => {
    expect(formatValue(null, "plays")).toBe("Not recorded");
    expect(formatValue(Number.NaN, "plays")).toBe("Not recorded");
    expect(formatValue(0, "plays")).toBe("0 plays");
    expect(formatValue(0.0004, "share")).toBe("under 0.1%");
    expect(formatValue(0, "share")).toBe("0%");
  });

  it("knows what adds up", () => {
    expect(["plays", "ms", "count", "bytes", "money:EUR"].every(isAdditive)).toBe(true);
    expect(["share", "percent", "score", "bpm", "ratio", "lufs", "date", "rating", "hz", "unheard_of"].some(isAdditive)).toBe(false);
  });

  it("names what is counted from the metric when the engine only says that it's counted", () => {
    expect(countUnit("count", "plays")).toBe("plays");
    expect(countUnit(null, "unique_things")).toBe("count");
    expect(countUnit("money", "cost", "USD")).toBe("money:USD");
    expect(countUnit("ms", "plays")).toBe("ms");
    // Waiting and work are told to the second, listening to the minute.
    expect(formatValue(806, countUnit("ms", "start_time"))).toBe("806 ms");
    expect(formatValue(45_000, countUnit("ms", "average_time"))).toBe("45 s");
    expect(formatValue(45_000, countUnit("ms", "listened_ms"))).toBe("under a minute");
    expect(formatValue(600_000, countUnit("ms", "average_time"))).toBe("10 min");
    expect(unitOf("Duration_ms")).toBe("ms");
    expect(saysUnit("Total plays", "plays")).toBe(true);
    expect(saysUnit("Listening time", "ms")).toBe(false);
  });

  it("shortens for tight places and for ticks", () => {
    expect(shortValue(3.2 * 3_600_000, "ms")).toBe("3.2 h");
    expect(shortValue(12_400, "plays")).toBe("12.4K");
    expect(shortValue(null, "plays")).toBe("");
    const axis = axisUnit("plays", 20_000);
    expect(tickText(20_000, axis, 20_000)).toBe("20K");
    expect(tickText(2019, axisUnit("year", 2019), 2019)).toBe("2019");
  });
});

describe("changes in words", () => {
  const said = (value: number | null, previous: number | null, unit = "plays", percentages = true) => changeText(changeOf(value, previous), unit, percentages);

  it("say a percentage only where there's something to take it of", () => {
    expect(said(112, 100)).toBe("Up 12%");
    expect(said(50, 100)).toBe("Down 50%");
    expect(said(1001, 1000)).toBe("Up under 1%");
    expect(said(5, 5)).toBe("No change");
    expect(said(5, 0)).toBe("New");
    expect(said(5, null)).toBe("Nothing to compare with");
    expect(said(null, 5)).toBe("Nothing to compare with");
    expect(said(9, 5, "plays", false)).toBe("Up 4 plays");
  });

  it("use points for what is a percentage already", () => {
    expect(said(0.12, 0.1, "share")).toBe("Up 2 points");
    expect(said(60, 61, "score")).toBe("Down 1 point");
  });

  it("handle a value that was below zero", () => {
    expect(changeOf(10, -10)).toEqual({ direction: "up", amount: 20, percent: 200 });
  });

  it("tell places", () => {
    expect([3, -2, 0, null].map(rankChangeText)).toEqual(["Up 3", "Down 2", "Same place", "New"]);
  });
});

describe("describeChart", () => {
  it("is one sentence with the span, the highest and the lowest", () => {
    const text = describeChart("line", dailyTime());
    expect(text).toMatch(/^Listening time by day, Sun, Nov 1, 2026 to Mon, Nov 30, 2026: highest .+\(.+\), lowest .+\(.+\)\.$/);
    expect(text.match(/\. /g)).toBeNull();
  });

  it("says what's missing, estimated and compared", () => {
    const text = describeChart("line", gappyTime());
    expect(text).toContain("6 values not recorded");
    expect(text).toContain("5 estimated");
    expect(describeChart("bar", comparedTime())).toMatch(/in all, (up|down) \d+% from .+ in Oct 2 – Oct 31/);
    expect(describeChart("line", { ...gappyTime(), missingLabel: "No value" })).toContain("6 values missing (no value)");
    expect(describeChart("line", dailyTime(), ["Drawn with 300 of 5,000 points"])).toMatch(/; Drawn with 300 of 5,000 points\.$/);
  });

  it("names things rather than Other", () => {
    const data = artists(4);
    data.series[0].points.push({ key: "other", label: "Other", value: 9000 });
    expect(describeChart("bar", data)).toBe("Plays by artist: most Boards of Canada (420 plays), Burial (263 plays) and Four Tet (191 plays).");
  });

  it("names the dates of data made by hand, which has only their keys", () => {
    const data: ChartData = { ...dailyTime(0), series: [{ key: "a", label: "Listening time", points: [{ key: "2026-11-01", label: "", value: 5_400_000 }, { key: "2026-11-02", label: "", value: null }, { key: "2026-11-03", label: "", value: 0 }] }] };
    expect(describeChart("line", data)).toBe("Listening time by day, Sun, Nov 1, 2026 to Tue, Nov 3, 2026: highest Sun, Nov 1, 2026 (1 h 30 min), lowest Tue, Nov 3, 2026 (0 min); 1 value not recorded.");
  });

  it("compares the whole only with a whole", () => {
    const data = (second: number | null | undefined, over: Partial<ChartData> = {}): ChartData => ({ axis: "category", unit: "plays", valueLabel: "Plays", pointLabel: "Artist", series: [{ key: "a", label: "Plays", points: [{ key: "1", label: "One", value: 42, previous: 50 }, { key: "2", label: "Two", value: 31, ...(second === undefined ? {} : { previous: second }) }] }], ...over });
    expect(describeChart("bar", data(23))).toContain("73 plays in all, the same as the earlier period");
    // Known for one of the two: 73 against 50 would be a rise nobody knows of.
    for (const unknown of [null, undefined]) expect(describeChart("bar", data(unknown))).not.toContain("in all");
    // The first two of many: the answer's own totals.
    expect(describeChart("bar", data(null, { total: 400, totalBefore: 320 }))).toContain("400 plays in all, up 25% from 320 plays in the earlier period");
    expect(describeChart("bar", data(23, { total: 400 }))).not.toContain("in all");
    expect(describeChart("bar", data(23, { total: 400, totalBefore: null }))).not.toContain("in all");
  });

  it("says the most of what is counted, and the highest of a rate", () => {
    expect(describeChart("bar", artists(3))).toContain("most ");
    expect(describeChart("bar", { ...artists(3), unit: "percent" })).toContain("highest ");
  });

  it("has words for every type, also without any values", () => {
    expect(describeChart("donut", artists(8))).toMatch(/^Plays by artist: Boards of Canada \d+%, .+ and .+; 8 parts in all\.$/);
    expect(describeChart("scatter", tempo(20))).toMatch(/^Energy against Tempo: 20 points; Tempo from \d+ BPM to \d+ BPM/);
    expect(describeChart("histogram", bpmBins())).toMatch(/12 ranges: most in 120–130 BPM/);
    expect(describeChart("sankey", flows())).toMatch(/flows; largest .+ to .+ \(\d+ tracks\)/);
    expect(describeChart("timeline", spans())).toMatch(/9 entries; from .+ to /);
    expect(describeChart("heatmap", week())).toContain("by hour and weekday");
    expect(describeChart("progress", coverage())).toContain("Genre 8,120 of 12,040 tracks; Release year 11,870 of 12,040 tracks; Mood 2,400 of 12,040 tracks (estimated); Recording code: Not checked yet;");
    const nothing: ChartData = { ...dailyTime(3, () => ({ value: null })) };
    expect(describeChart("line", nothing)).toContain("nothing recorded");
    expect(describeChart("line", { ...dailyTime(1), series: [] })).toBe("Listening time by day.");
  });
});

describe("chartTable", () => {
  it("has the same numbers, reasons and estimates as the chart, also for the gaps", () => {
    const { columns, rows } = chartTable("line", gappyTime());
    expect(columns.map((c) => c.label)).toEqual(["Day", "Listening time"]);
    expect(rows).toHaveLength(30);
    expect(rows[8].cells).toEqual(["Mon, Nov 9, 2026", "Not recorded"]);
    expect(rows[20].cells[1]).toBe("0 min");
    expect(rows[29].cells[1]).toMatch(/\(estimated\)$/);
  });

  it("puts the earlier period and the change beside, without repeating the unit", () => {
    const { columns, rows } = chartTable("bar", withPrevious(artists(3)));
    expect(columns.map((c) => c.label)).toEqual(["Artist", "Plays", "2025", "Change"]);
    expect(rows[0].cells[1]).toBe("420");
    expect(rows[0].cells[3]).toMatch(/^(Up|Down) \d+%$/);
  });

  it("has a column per series and shares for parts", () => {
    expect(chartTable("stacked", genreMonths()).columns).toHaveLength(5);
    const donut = chartTable("donut", artists(3));
    expect(donut.columns.at(-1)!.label).toBe("Share");
    expect(donut.rows.map((r) => r.cells.at(-1))).toEqual(["48%", "30%", "22%"]);
  });

  it("knows the shapes that aren't a list of values", () => {
    expect(chartTable("scatter", tempo(5, 2)).columns.map((c) => c.label)).toEqual(["Track", "Genre", "Tempo", "Energy"]);
    expect(chartTable("timeline", spans()).columns.map((c) => c.label)).toEqual(["Artist", "From", "To", "Note"]);
    const sankey = chartTable("sankey", flows());
    expect(sankey.columns.map((c) => c.label)).toEqual(["Source", "Quality", "Tracks"]);
    const progress = chartTable("progress", coverage());
    expect(progress.rows[0].cells).toEqual(["Genre", "8,120 tracks", "12,040 tracks", "67%"]);
    expect(progress.rows[3].cells[1]).toBe("Not checked yet");
    expect(chartTable("bar", changes()).rows.some((r) => r.cells[1].startsWith("−"))).toBe(true);
  });
});
