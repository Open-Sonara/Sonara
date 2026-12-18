import { describe, expect, it } from "vitest";
import { binPoints, histogramBins, rangeText } from "./histogram";
import { bandScale, heatTop, levelOf, valueScale } from "./scale";
import { stackSeries } from "./stack";

const labels = (values: (number | null)[], unit: string, opts?: Parameters<typeof valueScale>[2]) => valueScale(values, unit, opts).ticks.map((t) => t.label);

describe("valueScale", () => {
  it("starts at zero and ends on a clean tick above the highest value", () => {
    const s = valueScale([12, 87], "plays");
    expect(s.min).toBe(0);
    expect(s.max).toBeGreaterThanOrEqual(87);
    expect(s.ticks[0]).toEqual({ value: 0, label: "0" });
    expect(s.at(s.min)).toBe(0);
    expect(s.at(s.max)).toBe(1);
  });

  it("goes below zero on the same steps", () => {
    const s = valueScale([-30, 70], "count");
    expect(s.min).toBeLessThanOrEqual(-30);
    expect(s.ticks.map((t) => t.value)).toContain(0);
    expect(s.ticks[0].label.startsWith("−")).toBe(true);
    const gaps = s.ticks.slice(1).map((t, i) => t.value - s.ticks[i].value);
    expect(new Set(gaps).size).toBe(1);
  });

  it("never shows half a play", () => {
    for (const high of [0, 1, 2, 3]) expect(valueScale([high], "plays").ticks.every((t) => Number.isInteger(t.value))).toBe(true);
    expect(labels([1], "plays")).toContain("1");
  });

  it("writes time in hours or minutes, and bytes in their own steps", () => {
    expect(labels([9 * 3_600_000], "ms").at(-1)).toMatch(/ h$/);
    expect(labels([40 * 60_000], "ms").at(-1)).toMatch(/ min$/);
    expect(labels([3 * 1024 ** 3], "bytes").at(-1)).toMatch(/ GB$/);
    expect(labels([2_400_000], "bytes_per_second").at(-1)).toMatch(/ MB\/s$/);
    expect(labels([48_000], "hz", { zero: false }).at(-1)).toMatch(/ kHz$/);
  });

  it("counts minutes in quarters and halves of an hour", () => {
    const labels = (minutes: number) => valueScale([minutes * 60_000], "ms").ticks.map((t) => t.label);
    expect(labels(45)).toEqual(["0", "15 min", "30 min", "45 min"]);
    expect(labels(90)).toEqual(["0", "30 min", "60 min", "90 min"]);
    expect(labels(170)).toEqual(["0", "60 min", "120 min", "180 min"]);
    expect(labels(8)).toEqual(["0", "2 min", "4 min", "6 min", "8 min"]);
  });

  it("keeps a fixed top for shares and doesn't force zero on levels", () => {
    const share = valueScale([0.2], "share", { max: 1 });
    expect(share.max).toBe(1);
    expect(share.ticks.at(-1)!.label).toBe("100%");
    const tempo = valueScale([118, 131], "bpm", { zero: false });
    expect(tempo.min).toBeGreaterThan(0);
  });

  it("has a usable axis for nothing, for one value and for equal values", () => {
    for (const values of [[], [null], [0, 0], [42], [42, 42]]) {
      const s = valueScale(values, "count");
      expect(s.max).toBeGreaterThan(s.min);
      expect(s.ticks.length).toBeGreaterThanOrEqual(2);
      expect(Number.isFinite(s.at(values[0] ?? 0))).toBe(true);
    }
    const level = valueScale([120], "bpm", { zero: false });
    expect(level.at(120)).toBeGreaterThan(0);
    expect(level.at(120)).toBeLessThan(1);
  });

  it("ignores values that aren't numbers", () => {
    expect(valueScale([Number.NaN, Number.POSITIVE_INFINITY, 5], "count").max).toBeLessThan(100);
  });
});

describe("bandScale", () => {
  it("centers thin marks in equal bands with air between them", () => {
    const b = bandScale(10, 300, { cap: 20 });
    expect(b.step).toBe(30);
    expect(b.width).toBe(20);
    expect(b.center(0)).toBe(15);
    expect(b.center(9)).toBe(285);
    const tight = bandScale(100, 300);
    expect(tight.width).toBeLessThan(tight.step);
    expect(bandScale(0, 300).step).toBe(300);
  });
});

describe("levelOf", () => {
  it("tells nothing from a little, and the highest is the last step", () => {
    expect([0, 1, 25, 26, 75, 100].map((v) => levelOf(v, 100))).toEqual([0, 1, 1, 2, 3, 4]);
    expect(levelOf(-3, 100)).toBe(0);
    expect(levelOf(3, 0)).toBe(0);
  });

  it("is cut at round numbers, so the legend names the cuts as they are", () => {
    const quarter = (high: number, unit: string) => heatTop([null, 0, high], unit) / 4;
    expect([1, 3, 4, 5, 9, 42, 50, 61, 350, 4100].map((v) => quarter(v, "plays"))).toEqual([1, 1, 1, 2, 3, 12, 15, 20, 100, 1200]);
    for (const high of [8, 11, 16, 23, 42, 77, 130, 999]) expect(levelOf(high, heatTop([high], "plays"))).toBe(4);
    expect([40, 90, 170, 200, 500].map((v) => quarter(v * 60_000, "ms") / 60_000)).toEqual([10, 30, 45, 60, 150]);
    expect([quarter(1, "share"), quarter(0.37, "share"), quarter(96, "score")]).toEqual([0.25, 0.1, 25]);
    for (const v of [0.3, 1, 7, 13, 99, 12_345]) for (const unit of ["plays", "ratio", "bytes", "ms"]) expect(heatTop([v], unit)).toBeGreaterThanOrEqual(v);
    expect(heatTop([], "plays")).toBe(0);
    expect(heatTop([null, 0], "plays")).toBe(0);
  });
});

describe("stackSeries", () => {
  const s = (key: string, values: (number | null)[]) => ({ key, label: key, points: values.map((value, i) => ({ key: String(i), label: String(i), value })) });

  it("puts each series where the one before ended", () => {
    const [first] = stackSeries([s("a", [3]), s("b", [4]), s("c", [0])]);
    expect(first.segments.map((x) => [x.from, x.to])).toEqual([[0, 3], [3, 7]]);
    expect(first).toMatchObject({ total: 7, high: 7, low: 0, missing: [] });
  });

  it("stacks values below zero downwards", () => {
    const [first] = stackSeries([s("a", [3]), s("b", [-2]), s("c", [-1])]);
    expect(first.segments.map((x) => [x.from, x.to])).toEqual([[0, 3], [0, -2], [-2, -3]]);
    expect(first).toMatchObject({ total: 0, high: 3, low: -3 });
  });

  it("names what isn't known and has no total when nothing is", () => {
    const [known, unknown] = stackSeries([s("a", [1, null]), s("b", [null, null])]);
    expect(known).toMatchObject({ total: 1, missing: ["b"] });
    expect(unknown).toMatchObject({ total: null, missing: ["a", "b"], segments: [] });
  });
});

describe("histogramBins", () => {
  it("counts every known value exactly once, on round edges", () => {
    const values = [61, 70, 79.9, 80, 120, 121, null, undefined, Number.NaN];
    const bins = histogramBins(values, { width: 10 });
    expect(bins.reduce((n, b) => n + b.count, 0)).toBe(6);
    expect(bins[0]).toEqual({ from: 60, to: 70, count: 1 });
    expect(bins.every((b, i) => i === 0 || b.from === bins[i - 1].to)).toBe(true);
  });

  it("keeps a value on the last edge in the last bin", () => {
    expect(histogramBins([0, 5, 10], { width: 5 })).toEqual([{ from: 0, to: 5, count: 1 }, { from: 5, to: 10, count: 2 }]);
  });

  it("handles one value, equal values, values below zero and nothing", () => {
    expect(histogramBins([])).toEqual([]);
    expect(histogramBins([null])).toEqual([]);
    expect(histogramBins([7, 7]).map((b) => b.count)).toEqual([2]);
    const levels = histogramBins([-14, -9.5, -9], { width: 1 });
    expect(levels[0].from).toBe(-14);
    expect(levels.reduce((n, b) => n + b.count, 0)).toBe(3);
  });

  it("doesn't drown in bins", () => {
    expect(histogramBins([0, 1e9], { width: 1 }).length).toBeLessThanOrEqual(500);
  });

  it("writes ranges once with their unit", () => {
    expect(rangeText(120, 130, "bpm")).toBe("120–130 BPM");
    expect(rangeText(0, 0.1, "share")).toBe("0–10%");
    expect(rangeText(-14, -13, "lufs")).toBe("−14 to −13 LUFS");
    const [p] = binPoints([{ from: 120, to: 130, count: 4 }], "bpm");
    expect(p).toMatchObject({ value: 4, from: 120, to: 130, longLabel: "120–130 BPM" });
  });
});
