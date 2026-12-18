/**
 * Sonara Insights (Phase 43): the one shape every chart of `components/insights/charts` takes. `fromResult`
 * (from-result.ts) makes it from an answer of the query engine; a page can also build it by hand.
 * No React, no `next/*` imports.
 */

/** What a value counts or measures ("plays", "ms", "bytes", "share", "money:EUR"…): see units.ts. Unknown units show the plain number. */
export type ChartUnit = string;

/** How long one step of a time axis is. */
export type TimeBucket = "hour" | "day" | "week" | "month" | "quarter" | "year";

/** The person's setting, as the server sends it ("monday" or "sunday"). Anything but "sunday" means Monday. */
export type WeekStart = "monday" | "sunday" | (string & {});

/** What the labels are: moments, steps with an order (hours, weekdays, number ranges), or names without one. */
export type ChartAxis = "time" | "ordinal" | "category";

export interface ChartPoint {
  /** Stable within the series: an entity's id, a date ("2026-11-03", also for the week starting then, "2026-11", "2026-Q4"), "0"–"23"… */
  key: string;
  /** Short name, for axes and lists. Empty on a time axis: the date is written from the key. */
  label: string;
  /** The name in full, for tooltips, tables and screen readers ("Monday", "9 PM – 10 PM"). Default: `label`. */
  longLabel?: string;
  /** null: not recorded or not known. Never 0 for "not known". */
  value: number | null;
  /** The same thing in the earlier period: null when it isn't known there, left out when nothing is compared. */
  previous?: number | null;
  /** Why there's no value ("Recorded since 1.15"). Default: "Not recorded". */
  missing?: string;
  /** Estimated rather than measured: drawn with a pattern and said in words. */
  estimated?: boolean;
  /** One more line for the tooltip and the table ("First played Mar 2019"). */
  note?: string;
  /** A second, quieter line of its name: the artist of a track. */
  detail?: string;
  /** Further measures of the same thing, for the tooltip and the table (ScatterPlot's third). */
  also?: { label: string; value: number | null; unit: ChartUnit }[];
  /** Artwork for lists and tables. */
  image?: string | null;
  /** What opens when the point is chosen: the engine's filter for exactly these plays. */
  drill?: unknown;
  /** ScatterPlot: the value across (the other measure is `value`, up). */
  x?: number | null;
  /** Histogram: the range this bar covers, from (inclusive) to (exclusive). */
  from?: number;
  to?: number;
  /** TimelineChart: when it starts and ends ("2024-03-01"); no end = one moment. */
  start?: string;
  end?: string | null;
  /** Progress: the whole or the goal this value is part of. */
  max?: number | null;
  /** RankingTable: its place, and how many places it moved up (+) or down (−); null = it wasn't ranked before. */
  rank?: number;
  rankChange?: number | null;
  /** Made by the chart from several points ("Other", a group of days): can't be opened. */
  grouped?: number;
}

export interface ChartSeries {
  key: string;
  label: string;
  points: ChartPoint[];
  /** Only where series are columns of a table with their own units (RankingTable). */
  unit?: ChartUnit;
  /** 1–7: keeps this series' color when other series are filtered away. Default: its place in the list. */
  slot?: number;
}

/** A flow over several steps, for Sankey diagrams with more than two columns. */
export interface FlowData {
  nodes: { key: string; label: string; layer: number }[];
  links: { from: string; to: string; value: number; estimated?: boolean; drill?: unknown }[];
}

export interface ChartData {
  axis: ChartAxis;
  /** Required for a time axis: the length of one step. */
  bucket?: TimeBucket;
  /** The unit of the values (and of ScatterPlot's upward axis). */
  unit: ChartUnit;
  /** What the values are: "Listening time". */
  valueLabel: string;
  /** What the points are: "Day", "Artist". */
  pointLabel: string;
  /** What the series are, where that needs a name: "Weekday", "Source". */
  seriesLabel?: string;
  series: ChartSeries[];
  /** ScatterPlot: the measure across. */
  xUnit?: ChartUnit;
  xLabel?: string;
  /** What `previous` is: "Nov 1 – Nov 18". Default: "Earlier period". */
  previousLabel?: string;
  /** Whether values may be added up (plays, time, bytes). Shares and averages can't: they never go into "Other". Default: by unit. */
  additive?: boolean;
  /** False: there's too little to take percentages of, so changes are said as amounts ("Up 4 plays"). */
  percentages?: boolean;
  /** What a missing value is called in legends and gaps. Default: "Not recorded". */
  missingLabel?: string;
  /** The whole that parts belong to, when it's more than the sum of the points. */
  total?: number | null;
  /** `total` in the earlier period. */
  totalBefore?: number | null;
  /** How complete and how sure this is, in words: "Known for 812 of 1,204 plays". Shown under the chart. */
  notes?: string[];
  /** Sankey with more than two steps. */
  flow?: FlowData;
}

/** What `onSelect` gets: the point that was chosen and where it belongs. */
export interface ChartSelection {
  series: ChartSeries;
  point: ChartPoint;
  /** "Monday, 9 PM – 10 PM": what was chosen, for a heading. */
  label: string;
  /** `point.drill`, or null. */
  drill: unknown;
}

/** The chart types of the kit, under the widgets' names (decisions §14.1); `column` and `sparkline` are kit-only. */
export type ChartType =
  | "stat"
  | "line"
  | "area"
  | "bar"
  | "column"
  | "stacked"
  | "donut"
  | "scatter"
  | "histogram"
  | "heatmap"
  | "treemap"
  | "radar"
  | "sankey"
  | "table"
  | "timeline"
  | "calendar"
  | "progress";
