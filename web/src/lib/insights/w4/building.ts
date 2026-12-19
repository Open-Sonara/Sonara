/**
 * Sonara Insights (Phase 43, 58.36): a widget while somebody builds it: what it asks, how it's drawn, and what becomes a
 * stored widget. Nothing here knows React or the server.
 * Not desktop-synced; no `next/*` imports.
 */
import { type ChartType, fromResult, WIDGET_TYPES } from "../chart";
import type { CompareTo, DatasetInfo, DimensionInfo, FilterNode, InsightsResult, MetricInfo, Period } from "../types";
import { DEFAULT_SIZE, sizeOf } from "./dashboard";
import type { Widget, WidgetPreset, WidgetQuery, WidgetSize } from "./types";

export type Source = "ready" | "question" | "text" | "module";

/** A question as the form has it. */
export interface Question {
  dataset: string;
  metrics: string[];
  dimensions: string[];
  filters: FilterNode | null;
  /** null: the usual order (dates in order, otherwise the most first). */
  sort: { by: string; direction: "asc" | "desc" } | null;
  /** null: as many as fit. */
  limit: number | null;
  /** Add one row for everything after the last. */
  other: boolean;
}

export interface Building {
  source: Source;
  preset: string | null;
  question: Question | null;
  /** Besides a ready-made widget's own question. */
  filters: FilterNode | null;
  /** What somebody picked; null: what fits best. */
  type: ChartType | null;
  metric: string | null;
  title: string;
  note: string;
  text: string;
  module: { module_id: string; key: string } | null;
  /** null: the usual size for what it shows. */
  size: WidgetSize | null;
  period: Period | null;
  compare: CompareTo | "none" | null;
}

const EMPTY: Building = { source: "ready", preset: null, question: null, filters: null, type: null, metric: null, title: "", note: "", text: "", module: null, size: null, period: null, compare: null };

export function questionOf(query: WidgetQuery): Question {
  const sort = query.sort?.[0];
  return {
    dataset: query.dataset,
    metrics: [...query.metrics],
    dimensions: [...(query.dimensions ?? [])],
    filters: query.filters ?? null,
    sort: sort ? { by: sort.by, direction: sort.direction ?? "desc" } : null,
    limit: query.limit ?? null,
    other: query.other ?? false,
  };
}

export function buildingOf(widget: Widget | undefined): Building {
  if (!widget) return EMPTY;
  const { type, options = {} } = widget;
  return {
    source: type === "text" ? "text" : type === "module" ? "module" : widget.preset ? "ready" : "question",
    preset: widget.preset ?? null,
    question: widget.query ? questionOf(widget.query) : null,
    filters: widget.filters ?? null,
    type: type === "text" || type === "module" ? null : type,
    metric: options.metric ?? null,
    title: widget.title,
    note: options.note ?? "",
    text: options.text ?? "",
    module: options.module ?? null,
    size: sizeOf(widget),
    period: widget.period ?? null,
    compare: typeof widget.compare === "string" ? widget.compare : null,
  };
}

/** A dataset's question to start with: its first number, not split. */
export const startQuestion = (dataset: DatasetInfo): Question => ({ dataset: dataset.key, metrics: dataset.metrics.slice(0, 1).map((m) => m.key), dimensions: [], filters: null, sort: null, limit: null, other: false });

/** Changed measures and groupings; what is sorted by one that's gone goes back to the usual order. */
export function changeQuestion(question: Question, change: Partial<Question>, dataset: DatasetInfo | null | undefined): Question {
  const next = { ...question, ...change };
  const before = question.dimensions[0];
  const first = next.dimensions[0];
  if (next.sort && !next.metrics.includes(next.sort.by) && !next.dimensions.includes(next.sort.by)) next.sort = null;
  if (next.dimensions.length === 0) return { ...next, limit: null, other: false, sort: null };
  // Ten of a list of things is a good start; a course over time is shown whole.
  if (first !== before && change.limit === undefined) next.limit = dataset?.dimensions.find((d) => d.key === first)?.kind === "entity" ? 10 : null;
  if (next.limit === null) next.other = false;
  return next;
}

export function queryOf(question: Question): WidgetQuery {
  const { dataset, metrics, dimensions, filters, sort, limit, other } = question;
  return { dataset, metrics, ...(dimensions.length ? { dimensions } : {}), ...(filters ? { filters } : {}), ...(sort ? { sort: [sort] } : {}), ...(limit ? { limit } : {}), ...(other ? { other } : {}) };
}

/** Draws one of several numbers. */
export const ONE_NUMBER: ReadonlySet<ChartType> = new Set(["stacked", "donut", "treemap", "sankey", "progress", "calendar", "heatmap", "histogram"]);

export interface TypeChoice {
  type: ChartType;
  ok: boolean;
  reason: string | null;
}

export function typesFor(result: InsightsResult, metric: string | null): TypeChoice[] {
  return WIDGET_TYPES.map((type) => {
    const made = fromResult(result, { type, metric: metric && ONE_NUMBER.has(type) ? metric : undefined });
    return { type, ok: made.ok, reason: made.ok ? null : made.reason };
  });
}

/** What fits an answer best: a number, a course over time, bars, or a table when nothing else does. */
export function bestType(result: InsightsResult, choices: readonly TypeChoice[]): ChartType {
  const dims = result.columns.filter((c) => c.kind === "dimension");
  const time = dims.some((d) => d.type === "time");
  const order: ChartType[] = dims.length === 0 ? ["stat"] : time ? ["line", "bar"] : dims.length > 1 ? ["stacked", "heatmap", "bar"] : ["bar", "line"];
  return order.find((t) => choices.find((c) => c.type === t)?.ok) ?? "table";
}

const usualSize = (type: ChartType): WidgetSize => (type === "stat" || type === "progress" ? { w: 1, h: 1 } : type === "calendar" ? { w: 4, h: 1 } : DEFAULT_SIZE);

/** The widget as it's stored; null while something is missing. `type`: what it's drawn as. */
export function widgetOf(b: Building, type: ChartType, presets: readonly WidgetPreset[]): Widget | null {
  const note = b.note.trim() ? { note: b.note.trim() } : {};
  const base = { id: "new", title: b.title.trim() };
  if (b.source === "text") return b.text.trim() ? { ...base, type: "text", size: b.size ?? DEFAULT_SIZE, options: { text: b.text, ...note } } : null;
  if (b.source === "module") return b.module ? { ...base, type: "module", size: b.size ?? DEFAULT_SIZE, options: { module: b.module, ...note } } : null;
  const preset = b.source === "ready" ? presets.find((p) => p.key === b.preset) : undefined;
  if (b.source === "ready" && !preset) return null;
  if (b.source === "question" && !b.question?.metrics.length) return null;
  const metric = b.metric ?? preset?.options.metric ?? null;
  const several = (preset?.query.metrics ?? b.question?.metrics ?? []).length > 1;
  return {
    ...base,
    type,
    ...(preset ? { preset: preset.key } : { query: queryOf(b.question!) }),
    ...(preset && b.filters ? { filters: b.filters } : {}),
    ...(b.period ? { period: b.period } : {}),
    ...(b.compare ? { compare: b.compare } : {}),
    size: b.size ?? (preset && type === preset.type ? preset.size : usualSize(type)),
    options: { ...(metric && several && ONE_NUMBER.has(type) ? { metric } : {}), ...note },
  };
}

/** "Plays, the most first": the orders a question can have. */
export function orders(question: Question, dataset: DatasetInfo): { value: string; label: string }[] {
  const out = [{ value: "", label: dataset.dimensions.find((d) => d.key === question.dimensions[0])?.kind === "time" ? "As usual: dates in order" : "As usual: the most first" }];
  for (const key of question.metrics) {
    const label = dataset.metrics.find((m) => m.key === key)?.label ?? key;
    out.push({ value: `${key}:desc`, label: `${label}, highest first` }, { value: `${key}:asc`, label: `${label}, lowest first` });
  }
  for (const key of question.dimensions) {
    const found = dataset.dimensions.find((d) => d.key === key);
    const [up, down] = found?.kind === "time" ? ["earliest first", "latest first"] : found?.kind === "entity" ? ["A to Z", "Z to A"] : ["in order", "in reverse"];
    out.push({ value: `${key}:asc`, label: `${found?.label ?? key}, ${up}` }, { value: `${key}:desc`, label: `${found?.label ?? key}, ${down}` });
  }
  return out;
}

export function orderOf(value: string): Question["sort"] {
  const at = value.lastIndexOf(":");
  return at < 0 ? null : { by: value.slice(0, at), direction: value.slice(at + 1) === "asc" ? "asc" : "desc" };
}

/** The module a measure or a grouping comes from ("Insight"); null for Sonara's own. */
export const externalOf = (info: MetricInfo | DimensionInfo | object): string | null => (info as { external?: string | null }).external ?? null;

const SCOPES: Record<string, string> = { personal: "Yours", library: "The library", administrative: "This server" };

/** Datasets as a list to choose from: yours first. */
export function datasetGroups(datasets: readonly DatasetInfo[]): { label: string; datasets: DatasetInfo[] }[] {
  const groups = new Map<string, DatasetInfo[]>();
  for (const scope of ["personal", "library", "administrative"]) groups.set(SCOPES[scope], []);
  for (const d of datasets) {
    const label = SCOPES[d.scope] ?? "More";
    groups.set(label, [...(groups.get(label) ?? []), d]);
  }
  return [...groups].filter(([, list]) => list.length).map(([label, list]) => ({ label, datasets: list }));
}
