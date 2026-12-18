/** Test data for the chart kit: the same shapes for every chart, from ordinary to hostile. Not used by the app. */
import { binPoints } from "./histogram";
import type { InsightsResult, ResultColumn, ResultKey } from "./result";
import { addSteps, parseTimeKey, timeKey, timeLabel } from "./time";
import type { ChartData, ChartPoint, ChartSeries, TimeBucket } from "./types";

/** The same "random" numbers every time, 0–1. */
export function wave(i: number, seed = 1): number {
  const x = Math.sin((i + 1) * 12.9898 * seed + seed * 78.233) * 43_758.5453;
  return x - Math.floor(x);
}

export const MINUTE = 60_000;

/** `n` steps from `start`, with values from `make`. */
export function steps(start: string, n: number, bucket: TimeBucket, make: (i: number) => Partial<ChartPoint>): ChartPoint[] {
  const t = parseTimeKey(start)!.t;
  return Array.from({ length: n }, (_, i) => {
    const key = timeKey(addSteps(t, bucket, i), bucket);
    return { key, label: timeLabel(key), longLabel: timeLabel(key, true), value: null, drill: { field: bucket, op: "eq", value: key }, ...make(i) };
  });
}

export const ARTISTS = ["Boards of Canada", "Burial", "Four Tet", "Aphex Twin", "Floating Points", "Autechre", "Jon Hopkins", "Godspeed You! Black Emperor", "Björk", "坂本龍一", "Nils Frahm", "Objekt"];
const GENRES = ["Ambient", "Electronic", "Post-rock", "Jazz", "Hip-hop"];

const series = (points: ChartPoint[], label = "Listening time", key = "all"): ChartSeries => ({ key, label, points });

export const named = (labels: readonly string[], make: (i: number) => Partial<ChartPoint>): ChartPoint[] => labels.map((label, i) => ({ key: `id-${i}`, label, value: null, drill: { field: "artist", op: "is", value: `id-${i}` }, ...make(i) }));

export const dailyTime = (n = 30, extra: (i: number) => Partial<ChartPoint> = () => ({})): ChartData => ({
  axis: "time",
  bucket: "day",
  unit: "ms",
  valueLabel: "Listening time",
  pointLabel: "Day",
  series: [series(steps("2026-11-01", n, "day", (i) => ({ value: Math.round((20 + wave(i) * 180) * MINUTE), ...extra(i) })))],
});

export const comparedTime = (): ChartData => ({ ...dailyTime(30, (i) => ({ previous: Math.round((15 + wave(i, 3) * 150) * MINUTE) })), previousLabel: "Oct 2 – Oct 31" });

/** Days 8–13 weren't recorded, day 20 is a real zero, the last five are estimated. */
export const gappyTime = (): ChartData => dailyTime(30, (i) => (i >= 8 && i <= 13 ? { value: null } : i === 20 ? { value: 0 } : i >= 25 ? { estimated: true } : {}));

export const genreMonths = (n = 12): ChartData => ({
  axis: "time",
  bucket: "month",
  unit: "plays",
  valueLabel: "Plays",
  pointLabel: "Month",
  seriesLabel: "Genre",
  series: GENRES.slice(0, 4).map((g, k) => series(steps("2025-12", n, "month", (i) => ({ value: Math.round(40 + wave(i, k + 2) * 160 + k * 12) })), g, g)),
});

export const artists = (n = 8, unit = "plays"): ChartData => ({
  axis: "category",
  unit,
  valueLabel: "Plays",
  pointLabel: "Artist",
  series: [series(named(Array.from({ length: n }, (_, i) => ARTISTS[i] ?? `Artist ${i + 1}`), (i) => ({ value: Math.round(420 / (i * 0.6 + 1)), rank: i + 1, rankChange: [2, 0, -1, null, 5, -3][i % 6], image: null })), "Plays")],
});

export const withPrevious = (data: ChartData): ChartData => ({ ...data, previousLabel: "2025", series: data.series.map((s) => ({ ...s, points: s.points.map((p, i) => ({ ...p, previous: p.value === null ? null : Math.round(p.value * (0.5 + wave(i, 5))) })) })) });

/** Values going below zero: the change per month. */
export const changes = (): ChartData => ({
  axis: "time",
  bucket: "month",
  unit: "bytes",
  additive: true,
  valueLabel: "Change in storage",
  pointLabel: "Month",
  series: [series(steps("2026-01", 11, "month", (i) => ({ value: Math.round((wave(i, 2) - 0.45) * 60 * 1024 ** 3) })), "Change in storage")],
});

export const week = (): ChartData => {
  const days = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
  const hour = (h: number) => `${h % 12 || 12} ${h < 12 ? "AM" : "PM"}`;
  return {
    axis: "ordinal",
    unit: "ms",
    valueLabel: "Listening time",
    pointLabel: "Hour",
    seriesLabel: "Weekday",
    series: days.map((d, k) => series(Array.from({ length: 24 }, (_, h) => ({ key: String(h), label: hour(h), longLabel: `${hour(h)} – ${hour((h + 1) % 24)}`, value: h < 6 ? (wave(h, k + 1) > 0.8 ? 4 * MINUTE : 0) : Math.round(wave(h, k + 1) * (h > 16 ? 170 : 60)) * MINUTE, drill: { weekday: k + 1, hour: h } })), d.slice(0, 3), String(k + 1))),
  };
};

export const yearOfDays = (start = "2026-01-01", n = 352): ChartData => ({
  ...dailyTime(1),
  series: [series(steps(start, n, "day", (i) => ({ value: i > 60 && i < 74 ? null : wave(i) < 0.18 ? 0 : Math.round(wave(i, 2) ** 2 * 260) * MINUTE, estimated: i > 300 && i < 310 ? true : undefined })))],
});

export const tempo = (n = 160, groups = 1): ChartData => ({
  axis: "category",
  unit: "index",
  valueLabel: "Energy",
  pointLabel: "Track",
  seriesLabel: "Genre",
  xUnit: "bpm",
  xLabel: "Tempo",
  series: Array.from({ length: groups }, (_, g) =>
    series(
      Array.from({ length: n }, (_, i) => ({ key: `t${g}-${i}`, label: `Track ${i + 1}`, x: Math.round(78 + wave(i, g + 2) * 70 + g * 14), value: Math.round((0.15 + wave(i, g + 2) * 0.5 + wave(i, g + 9) * 0.3) * 100) / 100, drill: { track: i } })),
      GENRES[g],
      GENRES[g],
    ),
  ),
});

export const bpmBins = (): ChartData => ({
  axis: "ordinal",
  unit: "tracks",
  valueLabel: "Tracks",
  pointLabel: "Tempo",
  series: [series(binPoints(Array.from({ length: 12 }, (_, i) => ({ from: 60 + i * 10, to: 70 + i * 10, count: Math.round(140 * Math.exp(-((i - 6) ** 2) / 7)) })), "bpm"), "Tracks")],
});

export const profile = (two = false): ChartData => ({
  axis: "category",
  unit: "share",
  valueLabel: "This year",
  pointLabel: "Trait",
  seriesLabel: "Period",
  series: (two ? ["This year", "Last year"] : ["This year"]).map((s, k) => series(["Energy", "Danceability", "Vocals", "Brightness", "New to you", "Variety"].map((label, i) => ({ key: label, label, value: Math.round((0.25 + wave(i, k + 4) * 0.7) * 100) / 100 })), s, s)),
});

export const flows = (): ChartData => ({
  axis: "category",
  unit: "tracks",
  valueLabel: "Tracks",
  pointLabel: "Quality",
  seriesLabel: "Source",
  series: ["CD rips", "Purchased downloads", "Subscriptions", "Imports"].map((s, k) => series(["Lossless", "Hi-res", "High", "Low"].map((q, i) => ({ key: q, label: q, value: wave(i, k + 3) < 0.25 ? null : Math.round(wave(i, k + 3) * 420), drill: { source: s, quality: q } })), s, s)),
});

export const spans = (): ChartData => ({
  axis: "category",
  unit: "plays",
  valueLabel: "Plays",
  pointLabel: "Artist",
  series: [
    series(
      named(ARTISTS.slice(0, 9), (i) => ({ value: 400 - i * 35, start: timeKey(addSteps(parseTimeKey("2015-03")!.t, "month", Math.round(wave(i, 2) * 110)), "day"), ...(i % 4 === 3 ? {} : { end: timeKey(addSteps(parseTimeKey("2020-03")!.t, "month", Math.round(wave(i, 7) * 80)), "day") }), estimated: i === 5 })),
      "Artists",
    ),
  ],
});

export const coverage = (): ChartData => ({
  axis: "category",
  unit: "tracks",
  valueLabel: "Metadata",
  pointLabel: "Field",
  series: [series([{ key: "genre", label: "Genre", value: 8120, max: 12_040, drill: 1 }, { key: "year", label: "Release year", value: 11_870, max: 12_040, drill: 2 }, { key: "mood", label: "Mood", value: 2400, max: 12_040, estimated: true }, { key: "isrc", label: "Recording code", value: null, max: 12_040, missing: "Not checked yet" }, { key: "lang", label: "Language", value: 0, max: 12_040 }], "Tracks")],
});

type Cell = number | string | null | { value: number | string | null; previous?: number | null };
const GRAINS = ["hour", "day", "week", "month", "quarter", "year"];

/** An answer as the engine writes it: `dims` as [key, type], `metrics` as [key, unit], each with what else the column says. */
export function answer(dims: [string, string, Partial<ResultColumn>?][], metrics: [string, string, Partial<ResultColumn>?][], rows: [(string | null | ResultKey)[], Cell[]][], more: Partial<InsightsResult> = {}): InsightsResult {
  const label = (k: string) => k.charAt(0).toUpperCase() + k.slice(1).replaceAll("_", " ");
  const keyOf = (k: string | null | ResultKey): ResultKey => (typeof k === "object" && k !== null ? k : { id: k, label: k === null ? "Not known" : /^\d/.test(k) ? `the engine's name of ${k}` : k, image: null, detail: null });
  const valuesOf = (cells: Cell[]) => Object.fromEntries(metrics.map(([k], m) => [k, typeof cells[m] === "object" && cells[m] !== null ? (cells[m] as { value: number | null }) : { value: cells[m] as number | string | null }]));
  return {
    query: { dimensions: dims.map(([k]) => k), metrics: metrics.map(([k]) => k) },
    comparison: null,
    columns: [
      ...dims.map(([key, type, extra]) => ({ key, label: label(key), kind: "dimension", unit: null, type, grain: type === "time" && GRAINS.includes(key) ? key : null, basis: "measured", additive: true, ...extra })),
      ...metrics.map(([key, unit, extra]) => ({ key, label: label(key), kind: "metric", unit, type: null, grain: null, basis: "measured", additive: !["percent", "score", "ratio", "bpm", "date"].includes(unit), ...extra })),
    ],
    rows: dims.length ? rows.map(([ids, cells], i) => ({ keys: Object.fromEntries(dims.map(([k], d) => [k, keyOf(ids[d])])), values: valuesOf(cells), rank: dims.length === 1 && dims[0][1] === "entity" && ids[0] !== null ? i + 1 : null, rank_change: null, drill: { row: i } })) : [],
    other: [],
    totals: dims.length || !rows.length ? null : valuesOf(rows[0][1]),
    coverage: [],
    basis: "measured",
    warnings: [],
    ...more,
  };
}
