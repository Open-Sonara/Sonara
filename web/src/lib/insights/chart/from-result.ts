/**
 * From an answer of the query engine to a chart: which column goes on which axis is decided by what the columns are, and
 * an answer a chart type can't show truthfully is refused with the reason, in words a person can act on. The widget
 * builder uses the same check to say which types fit (`chartTypesFor`).
 */
import { formatDay, formatHour, formatHourRange, monthName, weekdayName } from "@/lib/stats/stats";
import { axisOf, columnsOf, type InsightsResult, isDateMetric, overlaps, type ResultColumn, type ResultKey, type ResultRow, type ResultValue } from "./result";
import { addSteps, parseTimeKey, timeKey, timeLabel } from "./time";
import type { ChartAxis, ChartData, ChartPoint, ChartSeries, ChartType, FlowData, TimeBucket, WeekStart } from "./types";
import { countUnit, formatValue, isAdditive, unitFamily, unitOf } from "./units";

export interface FromResultOptions {
  type: ChartType;
  /** Which metric to draw, for charts of one measure. Default: the first. */
  metric?: string;
  /**
   * What a combination without a row means. The engine fills in the steps where nothing happened itself, so what's left
   * is a combination (a genre in a month). Default: zero where the step has other rows and the metric adds up, otherwise
   * missing.
   */
  absent?: "missing" | "zero";
  /** What `previous` is. Default: the name of the answer's earlier period. */
  previousLabel?: string;
  /** Which weekday comes first. Default Monday. */
  weekStarts?: WeekStart;
  /** False: the answer's warnings stay out of the chart's notes, because the page says them once for all its charts. */
  warnings?: boolean;
}

export type FromResult = { ok: true; data: ChartData } | { ok: false; reason: string };

const refuse = (reason: string): FromResult => ({ ok: false, reason });

/** At most this many series are told apart; a query that asks for more needs "other" or a filter. */
export const MAX_SERIES = 7;
const MAX_SIDE_BY_SIDE = 4;
const MAX_SHAPES = 3;

/** A row of the answer; `rest` marks the engine's "Other" rows. */
type Row = ResultRow & { rest?: boolean };

const count = (n: number) => n.toLocaleString("en-US");
const lower = (c: ResultColumn) => c.label.toLowerCase();
const names = (columns: readonly ResultColumn[]) => columns.map((c) => c.label).join(" and ");

function numberOf(v: unknown, metric: ResultColumn): number | null {
  if (typeof v === "number") return Number.isFinite(v) ? v : null;
  if (typeof v !== "string" || v.trim() === "") return null;
  const n = isDateMetric(metric) ? Date.parse(v) : Number(v);
  return Number.isFinite(n) ? n : null;
}

/** A day out of a date metric: the first ten characters of a date, or a moment in milliseconds. */
function dayOf(v: unknown): string | undefined {
  const text = typeof v === "number" && Number.isFinite(v) ? new Date(v).toISOString() : typeof v === "string" ? v : "";
  return parseTimeKey(text.slice(0, 10)) ? text.slice(0, 10) : undefined;
}

const BUCKETS: readonly string[] = ["hour", "day", "week", "month", "quarter", "year"];
const grainOf = (c: ResultColumn): TimeBucket | undefined => (c.grain && BUCKETS.includes(c.grain) ? (c.grain as TimeBucket) : undefined);

interface KeyText {
  key: string;
  label: string;
  longLabel?: string;
}

/** Short names for dates, clock hours, weekdays and months of the year; everything else is called what the engine calls it. */
function keyText(column: ResultColumn, key: ResultKey | undefined, rest = false): KeyText {
  const id = key?.id === null || key?.id === undefined ? "" : String(key.id);
  const given = key?.label?.trim();
  // In an "Other" row the dimension that was cut short has no id either; only its name tells it from "Not known".
  if (id === "") return rest && given !== "Not known" ? { key: "other", label: given || "Other" } : { key: "unknown", label: given || "Not known" };
  if ((axisOf(column) === "time" || grainOf(column)) && parseTimeKey(id)) return { key: id, label: timeLabel(id, false, grainOf(column)), longLabel: timeLabel(id, true, grainOf(column)) };
  const n = Number(id);
  if (Number.isInteger(n)) {
    if (column.key === "hour" && n >= 0 && n < 24) return { key: id, label: formatHour(n, "en-US"), longLabel: formatHourRange(n, "en-US") };
    if (column.key === "weekday" && n >= 1 && n <= 7) return { key: id, label: weekdayName(n, true), longLabel: weekdayName(n) };
    if (column.key === "month_of_year" && n >= 1 && n <= 12) return { key: id, label: monthName(n).slice(0, 3), longLabel: monthName(n) };
  }
  return { key: id, label: given || id };
}

/** Steps that come round again: all of them belong on the axis, also the ones without a single play. */
const CYCLES: Record<string, [number, number]> = { hour: [0, 23], weekday: [1, 7], month_of_year: [1, 12] };

function cycleOf(column: ResultColumn, have: readonly string[]): KeyText[] {
  const range = CYCLES[column.key];
  if (!range || have.length === 0) return [];
  const numbers = new Set(have.map(Number));
  const wide = have.some((id) => /^0\d$/.test(id)); // "07"
  return Array.from({ length: range[1] - range[0] + 1 }, (_, i) => range[0] + i)
    .filter((n) => !numbers.has(n))
    .map((n) => keyText(column, { id: wide ? String(n).padStart(2, "0") : n }));
}

const isNamed = (p: { key: string }) => p.key !== "unknown" && p.key !== "other";

/** Steps in their own order: by number where the ids are numbers, otherwise as the engine ordered them; "Not known" last. */
function inOrder<T extends { key: string }>(list: T[], column: ResultColumn, weekStarts: FromResultOptions["weekStarts"]): T[] {
  if (axisOf(column) !== "ordinal") return list;
  const known = list.filter(isNamed);
  const place = (p: T) => (column.key === "weekday" && weekStarts === "sunday" ? Number(p.key) % 7 : Number(p.key));
  if (known.every((p) => Number.isFinite(place(p)))) known.sort((a, b) => place(a) - place(b));
  return [...known, ...list.filter((p) => !isNamed(p))];
}

/** The range an id or a name spells out: "120..130", "120-129", "120–130 BPM". */
function rangeOf(text: string): { from: number; to: number } | null {
  const m = /^(-?\d+(?:\.\d+)?)\s?(?:\.\.|–|:|-|to)\s?(-?\d+(?:\.\d+)?)(?:\s\D*)?$/.exec(text);
  return m && Number(m[2]) > Number(m[1]) ? { from: Number(m[1]), to: Number(m[2]) } : null;
}

/** Bars of a histogram stand on their ranges when all of them spell one out; "120-129" reaches to where "130-139" begins. */
function onRanges(points: ChartPoint[]): ChartPoint[] {
  const all = points.map((p) => ({ p, range: rangeOf(p.key) ?? rangeOf(p.label) }));
  if (!all.every((a): a is { p: ChartPoint; range: { from: number; to: number } } => a.range !== null)) return points;
  all.sort((a, b) => a.range.from - b.range.from);
  const gap = all.length > 1 ? all[1].range.from - all[0].range.to : 0;
  const touch = gap > 0 && gap <= 1 ? gap : 0;
  return all.map(({ p, range }) => ({ ...p, from: range.from, to: range.to + touch }));
}

/** What a rate, an average or a highest value says where there is none: shares need enough to take them of. */
const nothingOf = (m: ResultColumn): string => (m.unit === "percent" ? "Not enough data" : "No value");

/** Everything the types below are made from: the answer's rows as points, with what is known about each. */
function reader(result: InsightsResult, options: FromResultOptions, dimensions: ResultColumn[], metrics: ResultColumn[], metric: ResultColumn) {
  const unitFor = (m: ResultColumn) => countUnit(m.unit, m.key, m.currency ?? result.currency);
  const addsUp = (m: ResultColumn) => m.additive ?? isAdditive(unitFor(m));
  const adds = addsUp(metric);
  const guessed = dimensions.some((d) => d.basis === "estimated") || (metric.basis === undefined && result.basis === "estimated");
  const isEstimated = (m: ResultColumn) => guessed || m.basis === "estimated";
  const several = metrics.length > 1 && options.metric === undefined;
  const oneUnit = new Set(metrics.map((m) => unitFamily(m.unit))).size <= 1;
  const rows: Row[] = result.rows;
  const withRest: Row[] = [...rows, ...(result.other ?? []).map((r) => ({ ...r, rest: true }))];
  /** Without a grouping the engine answers with the totals alone. */
  const totals = result.totals;
  const whole: Row[] = rows.length > 0 ? rows.slice(0, 1) : totals && metrics.some((m) => totals[m.key]) ? [{ keys: {}, values: totals }] : [];
  const total = numberOf(totals?.[metric.key]?.value, metric);
  const before = totals?.[metric.key]?.previous;

  const pointOf = (text: KeyText, row: Row, m: ResultColumn, named?: ResultKey): ChartPoint => {
    const cell: ResultValue | undefined = row.values[m.key];
    const value = numberOf(cell?.value, m);
    const previous = cell?.previous === undefined ? undefined : numberOf(cell.previous, m);
    const ranked = typeof row.rank === "number";
    return {
      ...text,
      value,
      ...(previous !== undefined ? { previous } : {}),
      // A rate without anything to take it of isn't a gap in the recording.
      ...(value === null && !addsUp(m) ? { missing: nothingOf(m) } : {}),
      ...(isEstimated(m) && value !== null ? { estimated: true } : {}),
      ...(named?.image ? { image: named.image } : {}),
      ...(named?.detail ? { detail: named.detail } : {}),
      ...(ranked ? { rank: row.rank! } : {}),
      // No earlier place: new when there was nothing before; otherwise it's only not known.
      ...(typeof row.rank_change === "number" ? { rankChange: row.rank_change } : ranked && previous === 0 ? { rankChange: null } : {}),
      drill: row.drill ?? null,
    };
  };
  const pointAt = (column: ResultColumn, row: Row, m: ResultColumn): ChartPoint => pointOf(keyText(column, row.keys[column.key], row.rest), row, m, row.keys[column.key]);
  const filled = (text: KeyText, recorded: boolean): ChartPoint => {
    const zero = recorded && (options.absent ?? (adds ? "zero" : "missing")) === "zero";
    return { ...text, value: zero ? 0 : null, ...(adds ? {} : { missing: nothingOf(metric) }), drill: null };
  };

  /** What has no date has no place on a time axis: how much that is. */
  const undated = (column: ResultColumn, points: readonly ChartPoint[]): string[] => {
    const without = points.filter((p) => !isNamed(p) && p.value !== null && p.value !== 0);
    if (without.length === 0) return [];
    const sum = without.reduce((n, p) => n + p.value!, 0);
    return [adds ? `${formatValue(sum, unitFor(metric))} without a known ${lower(column)} ${sum === 1 ? "isn't" : "aren't"} drawn` : `What has no known ${lower(column)} isn't drawn`];
  };

  const base = (column: ResultColumn | undefined, all: ChartSeries[]): ChartData => {
    const axis: ChartAxis = column ? axisOf(column) : "category";
    const dateless = column && axis === "time" ? undated(column, all.flatMap((s) => s.points)) : [];
    const series = axis === "time" ? all.map((s) => ({ ...s, points: s.points.filter(isNamed) })) : all;
    const first = axis === "time" ? series.flatMap((s) => s.points).find((p) => parseTimeKey(p.key)) : undefined;
    const bucket = column && axis === "time" ? (grainOf(column) ?? (first ? parseTimeKey(first.key)!.bucket : undefined)) : undefined;
    const than = options.previousLabel ?? result.comparison?.period?.label;
    return {
      axis: axis === "time" && !bucket ? "category" : axis,
      ...(bucket ? { bucket } : {}),
      unit: unitFor(metric),
      valueLabel: metric.label,
      pointLabel: column?.label ?? "Measure",
      series,
      additive: adds,
      ...(than ? { previousLabel: than } : {}),
      ...(result.comparison?.enough_data === false ? { percentages: false } : {}),
      ...(adds ? {} : { missingLabel: nothingOf(metric) }),
      notes: [...dateless, ...notesOf(result, [...dimensions, ...metrics], options.metric === undefined ? undefined : metric, column, options.warnings !== false)],
    };
  };

  /** `base`, for charts whose points are things side by side whatever the column is. */
  const listed = (column: ResultColumn | undefined, series: ChartSeries[]): ChartData => ({ ...base(column && { ...column, type: "choice" }, series), axis: "category" });

  /** One series over one dimension, or one per metric when they share a unit. */
  const simple = (column: ResultColumn, list: Row[] = rows): ChartData => {
    const shown = several && oneUnit ? metrics : [metric];
    const series = shown.map((m) => {
      const points = list.map((row) => pointAt(column, row, m));
      const steps = cycleOf(column, points.filter(isNamed).map((p) => p.key)).map((step) => filled(step, true));
      return { key: m.key, label: m.label, points: inOrder([...points, ...steps], column, options.weekStarts) };
    });
    return { ...base(column, series), total, ...(before !== undefined ? { totalBefore: numberOf(before, metric) } : {}), ...(shown.length > 1 ? { valueLabel: names(shown), seriesLabel: "Measure", unit: new Set(shown.map(unitFor)).size > 1 ? unitFamily(metric.unit) : unitFor(metric) } : {}) };
  };

  /** Rows of two dimensions as series over points. */
  const matrix = (along: ResultColumn, across: ResultColumn): ChartSeries[] => {
    const series = new Map<string, ChartSeries>();
    const places = new Map<string, KeyText>();
    const recorded = new Set<string>();
    for (const row of withRest) {
      const { key, label } = keyText(across, row.keys[across.key], row.rest);
      const point = pointAt(along, row, metric);
      if (!places.has(point.key)) places.set(point.key, { key: point.key, label: point.label, ...(point.longLabel ? { longLabel: point.longLabel } : {}) });
      if (point.value !== null) recorded.add(point.key);
      const entry = series.get(key) ?? { key, label, points: [] };
      entry.points.push(point);
      series.set(key, entry);
    }
    if (recorded.size > 0) {
      for (const step of cycleOf(along, [...places.values()].filter(isNamed).map((p) => p.key))) {
        places.set(step.key, step);
        recorded.add(step.key);
      }
      for (const step of cycleOf(across, [...series.values()].filter(isNamed).map((s) => s.key))) series.set(step.key, { key: step.key, label: step.label, points: [] });
    }
    const order = inOrder([...places.values()], along, options.weekStarts);
    const all = [...series.values()].map((s) => {
      const have = new Map(s.points.map((p) => [p.key, p]));
      return { ...s, points: order.map((place) => have.get(place.key) ?? filled(place, recorded.has(place.key))) };
    });
    return inOrder(all, across, options.weekStarts);
  };
  const grid = (along: ResultColumn, across: ResultColumn): ChartData => ({ ...base(along, matrix(along, across)), seriesLabel: across.label });

  return { unitFor, addsUp, adds, isEstimated, several, oneUnit, rows, withRest, whole, total, pointOf, pointAt, base, listed, simple, matrix, grid };
}

/** Turns an answer into the data of a chart of `options.type`, or says why that type can't show it. */
export function fromResult(result: InsightsResult, options: FromResultOptions): FromResult {
  const { type } = options;
  const { dimensions, metrics } = columnsOf(result);
  const metric = metrics.find((m) => m.key === options.metric) ?? metrics[0];
  if (!metric) return refuse("Choose something to measure.");
  const r = reader(result, options, dimensions, metrics, metric);
  const { rows, adds } = r;
  const unit = r.unitFor(metric);
  const overlapping = dimensions.find(overlaps);
  const time = dimensions.find((d) => axisOf(d) === "time");
  const steps = time ?? dimensions.find((d) => axisOf(d) === "ordinal");
  /** The best days aren't every day: what lies between them isn't missing. */
  const picked = time !== undefined && dimensions.length === 1 && rows.some((row) => typeof row.rank === "number");
  const notInOrder = () => refuse(`This has only the highest ${lower(time!)}s, not every one in order. Sort by date, or choose bars or a table.`);
  const beside = (along: ResultColumn) => dimensions.find((d) => d !== along)!;

  const otherUnits = (instead: string) => refuse(`${names(metrics)} have different units and can't share one axis. Keep one, or use ${instead}.`);
  const tooMany = (n: number) => refuse(`That would be ${n} series, more than can be told apart. Keep at most ${MAX_SERIES} and turn on "Other", or filter them.`);
  /** Why this can't be drawn as parts of one whole, or null. */
  const notParts = (what: string, instead: string): FromResult | null => {
    if (!adds) return refuse(`${what}, and ${lower(metric)} can't be added up. Choose ${instead}.`);
    if (overlapping) return refuse(`${what}, and one play can count for more than one ${lower(overlapping)}. Choose ${instead}.`);
    return null;
  };

  switch (type) {
    case "stat":
      if (dimensions.length > 1 || (dimensions.length === 1 && !time && rows.length > 1)) return refuse("A number shows one value. Remove the grouping, or choose a list or bars.");
      if (time) {
        if (picked) return notInOrder();
        if (rows.length > 1 && !adds && r.total === null) return refuse(`${metric.label} can't be added up over time. Remove the grouping, or choose a line.`);
        return { ok: true, data: r.simple(time) };
      }
      return { ok: true, data: r.base(undefined, metrics.map((m) => ({ key: m.key, label: m.label, unit: r.unitFor(m), points: r.whole.map((row) => r.pointOf({ key: m.key, label: m.label }, row, m)) }))) };

    case "line":
    case "area": {
      if (!steps) return refuse("A line needs something that runs in order, such as days or months. For names, choose bars.");
      if (dimensions.length > 2) return refuse("A line can show one grouping beside time. Remove one.");
      if (picked) return notInOrder();
      if (dimensions.length === 1) {
        if (r.several && !r.oneUnit) return otherUnits("two charts");
        if (type === "area" && r.several) return refuse("Areas are stacked, and different measures of the same plays can't be added up. Choose lines.");
        return { ok: true, data: r.simple(steps) };
      }
      const no = type === "area" ? notParts("Areas are stacked", "lines") : null;
      if (no) return no;
      const data = r.grid(steps, beside(steps));
      return data.series.length > MAX_SERIES + 1 ? tooMany(data.series.length) : { ok: true, data };
    }

    case "bar":
    case "column": {
      if (dimensions.length === 0) return refuse("Bars compare several things. Group by something, or show a number instead.");
      if (dimensions.length > 2) return refuse("Bars can show two groupings at most. Remove one.");
      if (r.several && !r.oneUnit) return otherUnits("a table");
      if (dimensions.length === 1) return { ok: true, data: r.simple(picked ? { ...dimensions[0], type: "choice" } : dimensions[0], r.withRest) };
      const along = time ?? dimensions[0];
      const data = r.grid(along, beside(along));
      if (data.series.length > MAX_SIDE_BY_SIDE) return refuse(`Side by side, at most ${MAX_SIDE_BY_SIDE} series stay readable; this has ${data.series.length}. Choose stacked bars or filter them.`);
      return { ok: true, data };
    }

    case "stacked": {
      if (dimensions.length !== 2) return refuse("Stacked bars need two groupings: what runs along the axis, and the parts.");
      const no = notParts("Stacked bars show parts of a whole", "lines or a heatmap");
      if (no) return no;
      const along = steps ?? dimensions[0];
      const data = r.grid(along, beside(along));
      return data.series.length > MAX_SERIES + 1 ? tooMany(data.series.length) : { ok: true, data };
    }

    case "donut":
    case "treemap": {
      const name = type === "donut" ? "A donut" : "A treemap";
      const most = type === "donut" ? 1 : 2;
      if (dimensions.length === 0 || dimensions.length > most) return refuse(`${name} shows the parts of one whole. Group by ${most === 1 ? "exactly one thing" : "one or two things"}.`);
      const no = notParts(`${name} shows the parts of one whole`, "bars");
      if (no) return no;
      if (time) return refuse(`${name} shows parts, not a course over time. Choose a line or bars.`);
      const [first, second] = dimensions;
      const points = r.withRest.map((row) => {
        if (!second) return r.pointAt(first, row, metric);
        const p = r.pointAt(second, row, metric);
        const within = keyText(first, row.keys[first.key], row.rest);
        return { ...p, key: `${within.key}|${p.key}`, longLabel: `${p.longLabel ?? p.label} (${within.label})` };
      });
      if (points.some((p) => (p.value ?? 0) < 0)) return refuse(`${name} can't show values below zero. Choose bars.`);
      return { ok: true, data: { ...r.listed(second ?? first, [{ key: metric.key, label: metric.label, points }]), total: r.total } };
    }

    case "scatter": {
      const numbers = metrics.filter((m) => !isDateMetric(m));
      if (numbers.length < 2) return refuse("Scattered points need two measures, one for each direction.");
      if (dimensions.length < 1) return refuse("Scattered points need something to stand for, such as tracks or artists.");
      if (dimensions.length > 2) return refuse("Scattered points can show one grouping besides what they stand for. Remove one.");
      const [x, y, more] = numbers;
      const [thing, group] = dimensions;
      const series = new Map<string, ChartSeries>();
      for (const row of rows) {
        const s = group ? keyText(group, row.keys[group.key]) : { key: y.key, label: y.label };
        const entry = series.get(s.key) ?? { key: s.key, label: s.label, points: [] };
        const point: ChartPoint = { ...r.pointAt(thing, row, y), x: numberOf(row.values[x.key]?.value, x) };
        entry.points.push(more ? { ...point, also: [{ label: more.label, value: numberOf(row.values[more.key]?.value, more), unit: r.unitFor(more) }] } : point);
        series.set(s.key, entry);
      }
      if (series.size > MAX_SHAPES) return refuse(`Scattered points can tell ${MAX_SHAPES} groups apart; this has ${series.size}. Filter them or choose a table.`);
      return { ok: true, data: { ...r.listed(thing, [...series.values()]), unit: r.unitFor(y), valueLabel: y.label, additive: r.addsUp(y), xUnit: r.unitFor(x), xLabel: x.label, ...(group ? { seriesLabel: group.label } : {}) } };
    }

    case "histogram": {
      if (dimensions.length !== 1 || axisOf(dimensions[0]) !== "ordinal") return refuse("A histogram needs ranges of a number, such as tempo in steps of 10 BPM.");
      if (r.several) return refuse("A histogram shows one measure. Keep one.");
      const data = r.simple(dimensions[0]);
      return { ok: true, data: { ...data, series: [{ ...data.series[0], points: onRanges(data.series[0].points) }] } };
    }

    case "heatmap": {
      if (dimensions.length !== 2) return refuse("A heatmap needs two groupings, such as hour and weekday.");
      if (r.several) return refuse("A heatmap shows one measure. Keep one.");
      const reach = (c: ResultColumn) => (c.key === "hour" ? 3 : axisOf(c) === "time" ? 2 : axisOf(c) === "ordinal" ? 1 : 0);
      const along = reach(dimensions[1]) > reach(dimensions[0]) ? dimensions[1] : dimensions[0];
      return { ok: true, data: r.grid(along, beside(along)) };
    }

    case "calendar": {
      if (dimensions.length !== 1 || !time) return refuse("A calendar needs one value per day. Group by day only.");
      if (r.several) return refuse("A calendar shows one measure. Keep one.");
      if (picked) return notInOrder();
      const data = r.simple(time);
      if ((data.bucket ?? "day") !== "day") return refuse(`A calendar needs one value per day, and this is by ${data.bucket}. Group by day.`);
      return { ok: true, data };
    }

    case "radar": {
      if (r.several && !r.oneUnit) return refuse("The spokes of a radar share one scale, and these measures have different units. Choose bars or a table.");
      const [along, across] = dimensions;
      if (r.several && metrics.length >= 3 && !across) {
        // The measures are the spokes, each row a shape.
        if (rows.length > MAX_SHAPES) return refuse(`A radar can tell ${MAX_SHAPES} shapes apart; this has ${count(rows.length)}. Filter them.`);
        const series = (along ? rows : r.whole).map((row) => {
          const { key, label, longLabel } = along ? keyText(along, row.keys[along.key]) : { key: "all", label: "All", longLabel: undefined };
          return { key, label: longLabel ?? label, points: metrics.map((m) => r.pointOf({ key: m.key, label: m.label }, row, m)) };
        });
        return { ok: true, data: { ...r.base(undefined, series), valueLabel: along?.label ?? "Value", ...(along ? { seriesLabel: along.label } : {}) } };
      }
      if (!along || dimensions.length > 2) return refuse("A radar needs between 3 and 12 spokes: one grouping, or three or more measures on one scale.");
      if (axisOf(along) === "time") return refuse("Time doesn't go round in a circle here. Choose a line.");
      const data = across ? r.grid(along, across) : r.simple(along);
      if (data.series.length > MAX_SHAPES) return refuse(`A radar can tell ${MAX_SHAPES} shapes apart; this has ${data.series.length}. Filter them.`);
      const spokes = new Set(data.series.flatMap((s) => s.points.map((p) => p.key))).size;
      if (rows.length > 0 && (spokes < 3 || spokes > 12)) return refuse(`A radar needs between 3 and 12 spokes; this has ${count(spokes)}. Choose bars.`);
      return { ok: true, data };
    }

    case "sankey": {
      if (dimensions.length < 2 || dimensions.length > 3) return refuse("A flow needs two or three groupings: from, through and to.");
      const no = notParts("A flow splits a whole", "a heatmap");
      if (no) return no;
      const [from, to, last] = dimensions;
      if (!last) return { ok: true, data: { ...r.listed(to, r.matrix(to, from)), seriesLabel: from.label } };
      const nodes = new Map<string, FlowData["nodes"][number]>();
      const links = new Map<string, FlowData["links"][number]>();
      for (const row of r.withRest) {
        const value = numberOf(row.values[metric.key]?.value, metric);
        if (value === null || value <= 0) continue;
        const path = dimensions.map((d, layer) => {
          const k = keyText(d, row.keys[d.key], row.rest);
          const key = `${layer}:${k.key}`;
          if (!nodes.has(key)) nodes.set(key, { key, label: k.label, layer });
          return key;
        });
        path.slice(1).forEach((end, i) => {
          const id = `${path[i]}→${end}`;
          const link = links.get(id) ?? { from: path[i], to: end, value: 0 };
          link.value += value;
          if (r.isEstimated(metric)) link.estimated = true;
          links.set(id, link);
        });
      }
      return { ok: true, data: { ...r.listed(last, []), seriesLabel: from.label, flow: { nodes: [...nodes.values()], links: [...links.values()] } } };
    }

    case "table": {
      if (dimensions.length > 3) return refuse("A table can show three groupings at most. Remove one.");
      const nameOf = (row: Row): KeyText => {
        const parts = dimensions.map((d) => keyText(d, row.keys[d.key], row.rest));
        if (parts.length === 1) return parts[0];
        return parts.length === 0 ? { key: "all", label: "All" } : { key: parts.map((p) => p.key).join("|"), label: parts.map((p) => p.label).join(" · "), longLabel: parts.map((p) => p.longLabel ?? p.label).join(" · ") };
      };
      const pictured = (row: Row) => dimensions.map((d) => row.keys[d.key]).find((k) => k?.image || k?.detail);
      const list = dimensions.length ? r.withRest : r.whole;
      const data = r.listed(dimensions[0], metrics.map((m) => ({ key: m.key, label: m.label, unit: r.unitFor(m), points: list.map((row) => r.pointOf(nameOf(row), row, m, pictured(row))) })));
      return { ok: true, data: { ...data, pointLabel: dimensions.map((d) => d.label).join(" · ") || "Everything" } };
    }

    case "timeline": {
      const dates = metrics.filter(isDateMetric);
      const thing = dimensions.find((d) => d !== time);
      if (dates.length === 0 && !time) return refuse("A timeline needs dates: group by a day, or choose first and last played.");
      if (!thing) return refuse("A timeline needs something to place in time, such as artists or albums. For values over time, choose a line.");
      if (dimensions.length > (time ? 2 : 1)) return refuse("A timeline places one kind of thing in time. Remove a grouping.");
      const number = metrics.find((m) => !isDateMetric(m));
      const points = time ? spansOf(rows, time, (row) => r.pointAt(thing, row, number ?? metric), Boolean(number), adds) : rows.map((row): ChartPoint => {
        const start = dayOf(row.values[dates[0].key]?.value);
        const end = dates[1] ? dayOf(row.values[dates[1].key]?.value) : undefined;
        return { ...r.pointAt(thing, row, number ?? dates[0]), ...(number ? {} : { value: null }), missing: start ? undefined : "Not known", ...(start ? { start } : {}), ...(end ? { end } : {}) };
      });
      return { ok: true, data: { ...r.listed(thing, [{ key: "all", label: thing.label, points }]), unit: number ? r.unitFor(number) : "count", valueLabel: number?.label ?? thing.label } };
    }

    case "progress": {
      if (dimensions.length > 1) return refuse("Progress shows one grouping at most. Remove one.");
      const inParts = ["share", "percent", "score"].includes(unitOf(unit));
      const goal = metrics.find((m) => m !== metric && unitFamily(m.unit) === unitFamily(metric.unit));
      const ofAll = dimensions.length > 0 && adds && !overlapping ? r.total : null;
      if (!inParts && !goal && ofAll === null) return refuse("Progress needs a whole or a goal: a percentage, or a second measure with the same unit.");
      const top = unitOf(unit) === "share" ? 1 : 100;
      const points = (dimensions.length ? rows : r.whole).map((row) => ({
        ...(dimensions[0] ? r.pointAt(dimensions[0], row, metric) : r.pointOf({ key: metric.key, label: metric.label }, row, metric)),
        max: inParts ? top : goal ? numberOf(row.values[goal.key]?.value, goal) : ofAll,
      }));
      return { ok: true, data: r.base(dimensions[0], [{ key: metric.key, label: metric.label, points }]) };
    }
  }
}

/** Each thing from the first step it's in to the last, with everything it adds up to on the way. */
function spansOf(rows: readonly Row[], time: ResultColumn, pointAt: (row: Row) => ChartPoint, counted: boolean, adds: boolean): ChartPoint[] {
  const spans = new Map<string, { p: ChartPoint; first: number; last: number; value: number; steps: number }>();
  for (const row of rows) {
    const at = parseTimeKey(String(row.keys[time.key]?.id ?? ""));
    const p = pointAt(row);
    if (!at || (counted && !p.value)) continue;
    const old = spans.get(p.key);
    spans.set(p.key, { p: old?.p ?? p, first: Math.min(old?.first ?? at.t, at.t), last: Math.max(old?.last ?? at.t, at.t), value: (old?.value ?? 0) + (p.value ?? 0), steps: (old?.steps ?? 0) + 1 });
  }
  const bucket = grainOf(time) ?? "day";
  return [...spans.values()].map(({ p, first, last, value, steps }) => {
    // The last step counts to its end: a week to its seventh day.
    const end = timeKey(addSteps(last, bucket, 1) - 1, "day");
    const one = steps === 1;
    return { ...p, previous: undefined, rank: undefined, rankChange: undefined, value: counted && (adds || one) ? value : null, start: timeKey(first, "day"), end: bucket === "day" && first === last ? null : end, drill: one ? p.drill : null };
  });
}

const LONG = ["week", "month", "quarter", "year"];

/**
 * A month of which only a few days are counted looks like a bad month unless somebody says so. The server's charts say
 * the same (`render/results.py`).
 */
function partly(result: InsightsResult, time: ResultColumn): string[] {
  const grain = grainOf(time);
  if (!grain || !LONG.includes(grain)) return [];
  const steps = result.rows.map((r) => parseTimeKey(String(r.keys[time.key]?.id ?? ""))?.t).filter((t): t is number => t !== undefined);
  if (steps.length === 0) return [];
  const from = parseTimeKey(result.period?.from ?? "")?.t;
  const to = parseTimeKey(result.period?.to ?? "")?.t;
  const first = Math.min(...steps);
  const last = Math.max(...steps);
  const early = from !== undefined && first < from;
  const late = to === undefined ? Boolean(result.period?.running) : addSteps(last, grain, 1) > addSteps(to, "day", 1);
  const running = late && Boolean(result.period?.running);
  if (early && late && !running) return [first === last ? `The ${grain} is only partly in this period` : `The first and the last ${grain} are only partly in this period`];
  return [...(early ? [`The first ${grain} is only partly in this period`] : []), ...(late ? [running ? `The last ${grain} isn't over yet` : `The last ${grain} is only partly in this period`] : [])];
}

/** How complete and how sure the answer is, in short sentences. */
function notesOf(result: InsightsResult, columns: readonly ResultColumn[], only: ResultColumn | undefined, along: ResultColumn | undefined, warnings: boolean): string[] {
  const notes: string[] = [];
  for (const c of result.coverage ?? []) {
    if (c.known >= c.total) continue;
    const about = columns.find((column) => column.key === c.key);
    // Nothing about a measure this chart doesn't show.
    if (only && about && about.kind !== "dimension" && about !== only) continue;
    const name = about?.label;
    const amount = c.of === "bytes" ? `${formatValue(c.known, "bytes")} of ${formatValue(c.total, "bytes")}` : `${count(c.known)} of ${count(c.total)} ${c.of}`;
    notes.push(`${name ? `${name}: known` : "Known"} for ${amount}${c.since ? `, recorded since ${formatDay(c.since)}` : ""}`);
  }
  if (result.basis === "incomplete" && notes.length === 0) notes.push("Incomplete: not everything was recorded");
  if (along) notes.push(...partly(result, along));
  if (warnings) for (const w of result.warnings ?? []) notes.push(w.message.replace(/\.$/, ""));
  return notes;
}

export const WIDGET_TYPES: readonly ChartType[] = ["stat", "line", "area", "bar", "stacked", "donut", "scatter", "histogram", "heatmap", "treemap", "radar", "sankey", "table", "timeline", "calendar", "progress"];

/** Every type with whether it fits this answer, and why not. For the widget builder's list of types. */
export function chartTypesFor(result: InsightsResult): { type: ChartType; ok: boolean; reason: string | null }[] {
  return WIDGET_TYPES.map((type) => {
    const made = fromResult(result, { type });
    return { type, ok: made.ok, reason: made.ok ? null : made.reason };
  });
}
