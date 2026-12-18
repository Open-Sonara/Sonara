/** What a chart shows, in one sentence: for screen readers, and for anyone who can't or doesn't want to look at it. */
import { canAdd, named, sumBefore } from "./prepare";
import { parseTimeKey, timeLabel } from "./time";
import type { ChartData, ChartPoint, ChartSeries, ChartType, TimeBucket } from "./types";
import { changeOf, changeText, formatValue } from "./units";

const STEP_WORDS: Record<TimeBucket, string> = { hour: "hour", day: "day", week: "week", month: "month", quarter: "quarter", year: "year" };

export function counted(n: number, one: string, many = `${one}s`): string {
  return `${n.toLocaleString("en-US")} ${n === 1 ? one : many}`;
}

export function pointName(p: ChartPoint): string {
  return p.longLabel ?? p.label;
}

/** "3 h 20 min", "3 h 20 min (estimated)", "Not recorded", or the point's own reason. */
export function pointValue(p: ChartPoint, unit: string, opts?: { noun?: boolean }): string {
  if (p.value === null) return p.missing ?? "Not recorded";
  return `${formatValue(p.value, unit, opts)}${p.estimated ? " (estimated)" : ""}`;
}

function listed(parts: string[]): string {
  return parts.length < 2 ? parts.join("") : `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}`;
}

function extremes(points: readonly ChartPoint[]): { high: ChartPoint; low: ChartPoint } | null {
  const known = points.filter((p) => p.value !== null);
  if (known.length === 0) return null;
  return {
    high: known.reduce((a, b) => (b.value! > a.value! ? b : a)),
    low: known.reduce((a, b) => (b.value! < a.value! ? b : a)),
  };
}

function sum(points: readonly ChartPoint[]): number | null {
  const known = points.map((p) => p.value).filter((v): v is number => v !== null);
  return known.length ? known.reduce((a, b) => a + b, 0) : null;
}

function compared(data: ChartData, s: ChartSeries): string | null {
  if (!s.points.some((p) => typeof p.previous === "number") || !canAdd(data)) return null;
  // The whole when the answer says it: the points may be only the first ten.
  const now = data.total ?? sum(s.points);
  const before = data.totalBefore !== undefined ? data.totalBefore : now === sum(s.points) ? sumBefore(s.points) : null;
  const change = changeOf(now, before);
  if (change.direction === "unknown") return null;
  const than = data.previousLabel ?? "the earlier period";
  const inAll = `${formatValue(now, data.unit)} in all`;
  return change.direction === "same" ? `${inAll}, the same as ${than}` : change.direction === "new" ? `${inAll}, none in ${than}` : `${inAll}, ${changeText(change, data.unit, data.percentages).toLowerCase()} from ${formatValue(before, data.unit)} in ${than}`;
}

/**
 * One sentence for the whole chart. `extra` is what the chart did to the data ("drawn with 400 of 5,000 points").
 */
export function describeChart(type: ChartType, given: ChartData, extra: readonly (string | null | undefined)[] = []): string {
  const data = named(given);
  const what = data.valueLabel;
  const points = data.series.flatMap((s) => s.points);
  const parts: string[] = [];
  const unit = data.unit;
  const only = data.series.length === 1 ? data.series[0] : null;
  const missing = points.filter((p) => p.value === null && p.start === undefined).length;
  const known = points.length - missing;
  let head = what;

  if (type === "sankey" && (data.flow || data.series.length)) {
    const links = data.flow
      ? data.flow.links.map((l) => ({ from: data.flow!.nodes.find((n) => n.key === l.from)?.label ?? l.from, to: data.flow!.nodes.find((n) => n.key === l.to)?.label ?? l.to, value: l.value }))
      : data.series.flatMap((s) => s.points.filter((p) => p.value !== null).map((p) => ({ from: s.label, to: p.label, value: p.value! })));
    links.sort((a, b) => b.value - a.value);
    head = `${what}: ${counted(links.length, "flow")}`;
    if (links.length) parts.push(`largest ${listed(links.slice(0, 3).map((l) => `${l.from} to ${l.to} (${formatValue(l.value, unit)})`))}`);
  } else if (type === "timeline") {
    const dates = points.flatMap((p) => [p.start, p.end ?? p.start]).filter((d): d is string => Boolean(d));
    dates.sort();
    head = `${data.valueLabel}: ${counted(points.length, "entry", "entries")}`;
    if (dates.length) parts.push(`from ${timeLabel(dates[0], true)} to ${timeLabel(dates[dates.length - 1], true)}`);
  } else if (type === "scatter") {
    const xs = extremes(points.filter((p) => typeof p.x === "number").map((p) => ({ ...p, value: p.x! })));
    const ys = extremes(points);
    head = `${what} against ${data.xLabel ?? "the other measure"}: ${counted(known, "point")}`;
    if (xs) parts.push(`${data.xLabel ?? "Across"} from ${formatValue(xs.low.value, data.xUnit ?? "count")} to ${formatValue(xs.high.value, data.xUnit ?? "count")}`);
    if (ys) parts.push(`${what} from ${formatValue(ys.low.value, unit)} to ${formatValue(ys.high.value, unit)}`);
  } else if (type === "progress") {
    const texts = points.map((p) =>
      p.value === null
        ? `${pointName(p)}: ${pointValue(p, unit)}`
        : typeof p.max === "number"
          ? `${pointName(p)} ${formatValue(p.value, unit, { noun: false })} of ${formatValue(p.max, unit)}${p.estimated ? " (estimated)" : ""}`
          : `${pointName(p)} ${pointValue(p, unit)}`,
    );
    head = `${what}: ${texts.slice(0, 6).join("; ")}`;
  } else if (type === "donut" || type === "treemap") {
    const total = Math.max(data.total ?? 0, sum(points) ?? 0);
    const ranked = points.filter((p) => p.value !== null && p.value > 0).sort((a, b) => b.value! - a.value!);
    head = `${what} by ${data.pointLabel.toLowerCase()}`;
    if (ranked.length) parts.push(listed(ranked.slice(0, 3).map((p) => `${pointName(p)} ${formatValue(total > 0 ? p.value! / total : 0, "share")}`)));
    if (ranked.length > 3) parts.push(`${counted(ranked.length, "part")} in all`);
  } else if (type === "histogram") {
    head = `${what}, spread over ${counted(points.length, "range")}`;
    const e = extremes(points);
    if (e) parts.push(`most in ${pointName(e.high)} (${formatValue(e.high.value, unit)})`);
  } else if (data.axis === "time" || type === "calendar") {
    const keys = points.map((p) => p.key).filter((k) => parseTimeKey(k));
    keys.sort((a, b) => parseTimeKey(a)!.t - parseTimeKey(b)!.t);
    const step = data.bucket ? ` by ${STEP_WORDS[data.bucket]}` : "";
    head = `${what}${step}`;
    if (keys.length) head += keys[0] === keys[keys.length - 1] ? `, ${timeLabel(keys[0], true, data.bucket)}` : `, ${timeLabel(keys[0], true, data.bucket)} to ${timeLabel(keys[keys.length - 1], true, data.bucket)}`;
    for (const s of data.series.slice(0, 5)) {
      const e = extremes(s.points);
      const name = only ? "" : `${s.label} `;
      if (!e) parts.push(`${name}${name ? "not recorded" : "nothing recorded"}`);
      else if (e.high.value === e.low.value) parts.push(`${name}${formatValue(e.high.value, unit)} ${s.points.length > 1 ? "throughout" : ""}`.trim());
      else parts.push(`${name}highest ${pointName(e.high)} (${pointValue(e.high, unit)})${only ? `, lowest ${pointName(e.low)} (${pointValue(e.low, unit)})` : ""}`);
    }
  } else {
    const columns = only ? "" : ` and ${(data.seriesLabel ?? "series").toLowerCase()}`;
    head = `${what} by ${data.pointLabel.toLowerCase()}${columns}`;
    const ranked = data.series.flatMap((s) => s.points.filter((p) => p.value !== null).map((p) => ({ p, s })));
    // What has a name says more than how large the rest is.
    const titled = ranked.filter(({ p }) => p.key !== "other" && p.key !== "unknown");
    const best = titled.length ? titled : ranked;
    const most = canAdd(data) ? "most" : "highest";
    if (data.axis === "category") best.sort((a, b) => b.p.value! - a.p.value!);
    if (ranked.length && data.axis === "category") parts.push(`${most} ${listed(best.slice(0, 3).map(({ p, s }) => `${only ? "" : `${s.label}, `}${pointName(p)} (${pointValue(p, unit)})`))}`);
    else if (ranked.length) {
      const top = best.reduce((a, b) => (b.p.value! > a.p.value! ? b : a));
      parts.push(`${most} ${only ? "" : `${top.s.label}, `}${pointName(top.p)} (${pointValue(top.p, unit)})`);
    }
  }
  if (known === 0 && points.length > 0 && type !== "timeline" && type !== "sankey") parts.splice(0, parts.length, "nothing recorded");
  if (only && type !== "donut" && type !== "treemap" && type !== "scatter") {
    const c = compared(data, only);
    if (c) parts.push(c);
  }
  if (missing > 0 && known > 0) parts.push(data.missingLabel ? `${counted(missing, "value")} missing (${data.missingLabel.toLowerCase()})` : `${counted(missing, "value")} not recorded`);
  const estimated = points.filter((p) => p.estimated && p.value !== null).length;
  if (estimated > 0) parts.push(estimated === known ? "all estimated" : `${estimated.toLocaleString("en-US")} estimated`);
  for (const e of extra) if (e) parts.push(e);
  return `${[head, ...(parts.length ? [parts.join("; ")] : [])].join(head.includes(": ") ? "; " : ": ")}.`;
}
