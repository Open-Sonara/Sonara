"use client";

/**
 * RankingTable: who or what comes first, with the numbers: place, change of place in words, artwork, and as many
 * measures as the answer has, each in its own unit. It's a real table: no drawing, so no second table under it.
 */
import { ArrowDown, ArrowDownUp, ArrowUp, Minus, Plus } from "lucide-react";
import Link from "next/link";
import { useMemo, useState } from "react";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { changeOf, changeText, type ChartData, type ChartPoint, describeChart, formatValue, named, pointName, rankChangeText } from "@/lib/insights/chart";
import { cn } from "@/lib/utils";
import { ChartFrame, type ChartProps, NO_DATA } from "./chart-frame";

export interface RankingSort {
  /** "rank", "name" or a series' key. */
  by: string;
  direction: "ascending" | "descending";
}

export interface RankingTableProps extends ChartProps {
  /** Where a name leads ("/artists/…"). Without it, `onSelect` makes names buttons. */
  href?: (point: ChartPoint) => string | null;
  /** Rows shown at first and added by "Show more". Default 10. */
  rows?: number;
  /** False: the rows are steps in order (days, weekdays), not places, so they aren't numbered. Default true. */
  numbered?: boolean;
  /** Round artwork for people. */
  round?: boolean;
  /** Sorting by the server: the current order and what to do when a header is chosen. Without `onSort` the rows here are sorted. */
  sort?: RankingSort;
  onSort?: (sort: RankingSort) => void;
}

/** "Up 3" with its arrow: the direction is in the words and in the arrow's shape, not in a color. */
export function RankChange({ change }: { change: number | null | undefined }) {
  const Icon = change === null || change === undefined ? Plus : change === 0 ? Minus : change > 0 ? ArrowUp : ArrowDown;
  return (
    <span className="inline-flex items-center gap-1 text-xs font-normal text-muted-foreground">
      <Icon className="size-3 shrink-0" aria-hidden />
      {rankChangeText(change)}
    </span>
  );
}

/** From which width of the table its second, third… measure gets a column; below that it stands under the name. */
const COLUMNS = ["", "@max-sm:hidden", "@max-xl:hidden", "@max-2xl:hidden", "@max-3xl:hidden", "@max-4xl:hidden"];
const UNDER_NAME = ["hidden", "@sm:hidden", "@xl:hidden", "@2xl:hidden", "@3xl:hidden", "@4xl:hidden"];

function cellText(p: ChartPoint | undefined, unit: string): string {
  return (p?.value ?? null) === null && p?.missing ? p.missing : formatValue(p?.value, unit, { noun: false });
}

function sortRows(data: ChartData, sort: RankingSort | null): { point: ChartPoint; index: number }[] {
  const rows = (data.series[0]?.points ?? []).map((point, index) => ({ point, index }));
  if (!sort) return rows;
  const values = data.series.find((s) => s.key === sort.by)?.points;
  const sign = sort.direction === "ascending" ? 1 : -1;
  return rows.sort((a, b) => {
    // "Other" isn't anyone's place.
    if ((a.point.key === "other") !== (b.point.key === "other")) return a.point.key === "other" ? 1 : -1;
    if (sort.by === "name") return sign * a.point.label.localeCompare(b.point.label);
    if (!values) return sign * ((a.point.rank ?? a.index + 1) - (b.point.rank ?? b.index + 1));
    const x = values[a.index]?.value ?? null;
    const y = values[b.index]?.value ?? null;
    // What isn't known stays at the end either way.
    if (x === null || y === null) return x === y ? a.index - b.index : x === null ? 1 : -1;
    return sign * (x - y) || a.index - b.index;
  });
}

export function RankingTable({ data: given, href, rows: first = 10, numbered = true, round, sort: wanted, onSort, height = 320, onSelect, ...frame }: RankingTableProps) {
  const data = useMemo(() => named(given ?? NO_DATA), [given]);
  const [own, setOwn] = useState<RankingSort>({ by: "rank", direction: "ascending" });
  const [shown, setShown] = useState(first);
  const sort = wanted ?? own;
  const rows = useMemo(() => sortRows(data, onSort ? null : sort), [data, sort, onSort]);
  const points = data.series[0]?.points ?? [];
  const pictures = points.some((p) => p.image !== undefined);
  const more = Math.min(Math.max(10, first), rows.length - shown);
  const choose = (by: string) => {
    const start = by === "rank" || by === "name" ? "ascending" : "descending";
    const next: RankingSort = { by, direction: sort.by !== by ? start : sort.direction === "ascending" ? "descending" : "ascending" };
    if (onSort) onSort(next);
    else setOwn(next);
  };
  const header = (by: string, label: string, numeric = false, className = "") => {
    const on = sort.by === by;
    const Icon = !on ? ArrowDownUp : sort.direction === "ascending" ? ArrowUp : ArrowDown;
    return (
      <th key={by} scope="col" aria-sort={on ? sort.direction : undefined} className={cn("px-1.5 py-1.5 font-medium", numeric && "pl-4 text-right", className)}>
        <button type="button" onClick={() => choose(by)} className={cn("inline-flex min-h-6 min-w-6 cursor-pointer items-center gap-1 rounded-sm outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring", numeric && "flex-row-reverse text-right", on && "text-foreground")}>
          {label}
          <Icon className={cn("size-3 shrink-0", !on && "opacity-50")} aria-hidden />
        </button>
      </th>
    );
  };
  const nameClass = "min-w-0 rounded-sm break-words outline-none focus-visible:ring-2 focus-visible:ring-ring";
  const nameOf = (point: ChartPoint) => {
    const link = href?.(point) ?? null;
    const name = pointName(point);
    if (link)
      return (
        <Link href={link} className={cn(nameClass, "inline-flex min-h-6 items-center justify-self-start hover:underline")}>
          {name}
        </Link>
      );
    if (onSelect && !point.grouped && point.key !== "other")
      return (
        <button type="button" className={cn(nameClass, "min-h-6 cursor-pointer justify-self-start text-left hover:underline")} onClick={() => onSelect({ series: data.series[0], point, label: name, drill: point.drill ?? null })}>
          {name}
        </button>
      );
    return <span className={nameClass}>{name}</span>;
  };
  const main = data.series[0];
  const ranked = points.some((p) => p.rank !== undefined);
  /** "Other" and what isn't known have no place. */
  const placeOf = (point: ChartPoint, index: number) => (point.key === "other" || point.key === "unknown" ? "" : (point.rank ?? (ranked ? "" : index + 1)));
  return (
    <ChartFrame {...frame} type="table" data={data} height={height} grows table={false} summary={describeChart("table", { ...data, series: data.series.slice(0, 1), valueLabel: main?.label ?? data.valueLabel, unit: main?.unit ?? data.unit })}>
      {(ids) => (
        <div className="@container grid min-w-0 gap-2">
          <table className="w-full text-left text-sm" aria-labelledby={ids.title} aria-describedby={ids.summary}>
            <thead className="border-b text-xs text-muted-foreground">
              <tr>
                {numbered && header("rank", "#", false, "w-px")}
                {header("name", data.pointLabel || "Name")}
                {data.series.map((s, i) => header(s.key, s.label, true, COLUMNS[Math.min(i, 5)]))}
              </tr>
            </thead>
            <tbody>
              {rows.slice(0, shown).map(({ point, index }) => (
                <tr key={point.key} className="border-b last:border-b-0" data-testid="ranking-row">
                  {numbered && <td className="px-1.5 py-2 align-middle text-muted-foreground tabular-nums">{placeOf(point, index)}</td>}
                  <th scope="row" className="w-full max-w-0 px-1.5 py-2 font-medium">
                    <div className="flex min-w-0 items-center gap-2.5">
                      {/* Very large text leaves no room for names beside pictures. */}
                      {pictures && (point.key === "other" ? <span className="size-9 shrink-0 @max-3xs:hidden" aria-hidden /> : <Artwork src={point.image} size={128} sizes="36px" className="size-9 @max-3xs:hidden" rounded={round ? "rounded-full" : "rounded-md"} />)}
                      <div className="grid min-w-0 gap-0.5">
                        {nameOf(point)}
                        {point.detail && <span className="text-xs font-normal break-words text-muted-foreground">{point.detail}</span>}
                        {point.rankChange !== undefined && point.key !== "other" && <RankChange change={point.rankChange} />}
                        {point.note && <span className="text-xs font-normal text-muted-foreground">{point.note}</span>}
                        {data.series.length > 1 && (
                          <span className="flex flex-wrap gap-x-3 text-xs font-normal text-muted-foreground tabular-nums">
                            {data.series.map((s, i) => (
                              <span key={s.key} className={UNDER_NAME[Math.min(i, 5)]}>
                                {s.label}: {cellText(s.points[index], s.unit ?? data.unit)}
                              </span>
                            ))}
                          </span>
                        )}
                      </div>
                    </div>
                  </th>
                  {data.series.map((s, i) => {
                    const p = s.points[index];
                    const unit = s.unit ?? data.unit;
                    const change = changeOf(p?.value ?? null, p?.previous);
                    return (
                      <td key={s.key} className={cn("px-1.5 py-2 pl-4 text-right align-middle whitespace-nowrap tabular-nums", COLUMNS[Math.min(i, 5)], (p?.value ?? null) === null && "text-muted-foreground")}>
                        {cellText(p, unit)}
                        {p?.estimated && <span className="block text-xs text-muted-foreground">Estimated</span>}
                        {change.direction !== "unknown" && (
                          <span className="block text-xs text-muted-foreground">
                            {changeText(change, unit, data.percentages)}
                            {(change.direction === "up" || change.direction === "down") && <span className="sr-only"> from {formatValue(p?.previous, unit)}</span>}
                          </span>
                        )}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
          {rows.length > shown && (
            <div className="flex flex-wrap items-center gap-3">
              <Button variant="outline" size="sm" className="ins-screen" onClick={() => setShown(shown + more)}>
                Show {more.toLocaleString("en-US")} more
              </Button>
              <span className="text-xs text-muted-foreground" role="status">
                {shown.toLocaleString("en-US")} of {rows.length.toLocaleString("en-US")}
              </span>
            </div>
          )}
        </div>
      )}
    </ChartFrame>
  );
}
