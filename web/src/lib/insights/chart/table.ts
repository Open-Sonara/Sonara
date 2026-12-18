/** A chart's numbers as a table: the same values, units, reasons and estimates, for every row (also those not drawn). */
import { prepare } from "./prepare";
import { pointName, pointValue } from "./summary";
import { timeLabel } from "./time";
import type { ChartData, ChartType } from "./types";
import { changeOf, changeText, formatValue, saysUnit } from "./units";

export interface TableModel {
  columns: { label: string; numeric?: boolean }[];
  rows: { key: string; cells: string[] }[];
}

const capital = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

export function chartTable(type: ChartType, data: ChartData): TableModel {
  const { unit } = data;
  if (type === "sankey") {
    const links = data.flow
      ? data.flow.links.map((l) => ({ from: data.flow!.nodes.find((n) => n.key === l.from)?.label ?? l.from, to: data.flow!.nodes.find((n) => n.key === l.to)?.label ?? l.to, text: `${formatValue(l.value, unit)}${l.estimated ? " (estimated)" : ""}` }))
      : data.series.flatMap((s) => s.points.filter((p) => p.value !== 0).map((p) => ({ from: s.label, to: pointName(p), text: pointValue(p, unit) })));
    return {
      columns: [{ label: data.seriesLabel ?? "From" }, { label: data.flow ? "To" : capital(data.pointLabel) }, { label: data.valueLabel, numeric: true }],
      rows: links.map((l, i) => ({ key: String(i), cells: [l.from, l.to, l.text] })),
    };
  }
  if (type === "timeline") {
    return {
      columns: [{ label: capital(data.pointLabel) }, { label: "From" }, { label: "To" }, { label: "Note" }],
      rows: data.series.flatMap((s) =>
        s.points.map((p) => ({ key: `${s.key}:${p.key}`, cells: [pointName(p), p.start ? timeLabel(p.start, true) : (p.missing ?? "Not recorded"), p.end ? timeLabel(p.end, true) : p.start ? "—" : "", [p.value !== null ? pointValue(p, unit) : null, p.note].filter(Boolean).join(" · ")] })),
      ),
    };
  }
  if (type === "scatter") {
    const several = data.series.length > 1;
    const also = data.series.flatMap((s) => s.points).find((p) => p.also)?.also ?? [];
    return {
      columns: [{ label: capital(data.pointLabel) }, ...(several ? [{ label: data.seriesLabel ?? "Group" }] : []), { label: data.xLabel ?? "Across", numeric: true }, { label: data.valueLabel, numeric: true }, ...also.map((a) => ({ label: a.label, numeric: true }))],
      rows: data.series.flatMap((s) => s.points.map((p) => ({ key: `${s.key}:${p.key}`, cells: [pointName(p), ...(several ? [s.label] : []), formatValue(p.x, data.xUnit ?? "count"), pointValue(p, unit), ...also.map((a, i) => formatValue(p.also?.[i]?.value, a.unit))] }))),
    };
  }
  if (type === "progress") {
    return {
      columns: [{ label: capital(data.pointLabel) }, { label: data.valueLabel, numeric: true }, { label: "Of", numeric: true }, { label: "Share", numeric: true }],
      rows: data.series.flatMap((s) => s.points.map((p) => ({ key: `${s.key}:${p.key}`, cells: [pointName(p), pointValue(p, unit), typeof p.max === "number" ? formatValue(p.max, unit) : "—", typeof p.max === "number" && p.max > 0 && p.value !== null ? formatValue(p.value / p.max, "share") : "—"] }))),
    };
  }
  const { places, series } = prepare(data);
  const only = series.length === 1 ? series[0] : null;
  const compared = series.map((s) => s.points.some((p) => p.previous !== undefined));
  const shares = type === "donut" || type === "treemap";
  const known = series.flatMap((s) => s.points.map((p) => p.value ?? 0));
  const total = Math.max(data.total ?? 0, known.reduce((a, b) => a + b, 0));
  const notes = series.some((s) => s.points.some((p) => p.note));
  const before = data.previousLabel ?? "Earlier period";
  return {
    columns: [
      { label: capital(data.pointLabel) },
      ...series.flatMap((s, i) => [
        { label: only ? data.valueLabel : s.label, numeric: true },
        ...(compared[i] ? [{ label: only ? before : `${s.label}, ${before}`, numeric: true }] : []),
        ...(compared[i] && only ? [{ label: "Change", numeric: true }] : []),
      ]),
      ...(shares ? [{ label: "Share", numeric: true }] : []),
      ...(notes ? [{ label: "Note" }] : []),
    ],
    rows: places.map((place, k) => ({
      key: place.key,
      cells: [
        place.longLabel,
        ...series.flatMap((s, i) => {
          const p = s.points[k];
          const u = s.unit ?? unit;
          const opts = { noun: !saysUnit(only ? data.valueLabel : s.label, u) && !saysUnit(data.valueLabel, u) };
          return [pointValue(p, u, opts), ...(compared[i] ? [formatValue(p.previous, u, opts)] : []), ...(compared[i] && only ? [changeText(changeOf(p.value, p.previous), u, data.percentages)] : [])];
        }),
        ...(shares ? [only && only.points[k].value !== null && total > 0 ? formatValue(only.points[k].value! / total, "share") : "—"] : []),
        ...(notes ? [series.map((s) => s.points[k].note).filter(Boolean).join(" · ")] : []),
      ],
    })),
  };
}
