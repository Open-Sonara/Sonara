/**
 * Sonara Insights (Phase 43): the shapes of the foundation's routes (docs/API.md, "Insights"). A question and a filter are
 * `server/sonara/services/insights/query/{schema,filters}.py`, an answer is `query/result.py`. Each web builder keeps the
 * shapes of their own routes in their own file. Not desktop-synced; no `next/*` imports.
 */
import type { ISODateTime, UUID } from "@/lib/api/types";

// --- a question -------------------------------------------------------------------------------------------------------

export type Preset =
  | "today"
  | "yesterday"
  | "last_7"
  | "last_30"
  | "last_90"
  | "last_365"
  | "week"
  | "month"
  | "quarter"
  | "year"
  | "last_week"
  | "last_month"
  | "last_quarter"
  | "last_year"
  | "lifetime";

/** Exactly one of them. Days are `YYYY-MM-DD` in the person's time zone, both included. `spec`: `year:2015`, `month:2017-06`. */
export type Period = { preset: Preset } | { from: string; to: string } | { spec: string };

export type CompareTo = "previous" | "year_before";

export type FilterOp = "eq" | "ne" | "in" | "not_in" | "gt" | "gte" | "lt" | "lte" | "between" | "contains" | "not_contains" | "empty" | "not_empty";

export type FilterValue = string | number | boolean | (string | number)[];

export interface Condition {
  field: string;
  op: FilterOp;
  /** Not there for `empty` and `not_empty`. */
  value?: FilterValue;
}

export type FilterNode = { all: FilterNode[] } | { any: FilterNode[] } | { not: FilterNode } | Condition;

/** One question (`POST /insights/query`). `M` and `D` are its metrics and dimensions, so an answer knows its own keys. */
export interface InsightsQuery<M extends string = string, D extends string = string> {
  dataset: string;
  metrics: readonly M[];
  dimensions?: readonly D[];
  filters?: FilterNode | null;
  period?: Period;
  compare?: CompareTo | Period | null;
  sort?: readonly { by: M | D; direction?: "asc" | "desc" }[];
  /** With several dimensions: how many of the first ranked one. */
  limit?: number;
  offset?: number;
  /** Add a row for everything below the last one shown. */
  other?: boolean;
}

// --- an answer --------------------------------------------------------------------------------------------------------

export type Basis = "measured" | "estimated" | "incomplete";
export type Unit = "count" | "ms" | "percent" | "ratio" | "score" | "days" | "date" | "bytes" | "bytes_per_second" | "money" | "bpm" | "lufs" | "hz" | "kbps" | "rating" | "text" | (string & {});
export type Grain = "day" | "week" | "month" | "quarter" | "year";
export type DimensionKind = "entity" | "choice" | "time" | "cyclic" | "bucket";

export interface Span {
  from: string;
  /** The last day that has come. */
  to: string;
  /** The day the period ends (later than `to` while it's `running`). */
  end: string;
  days: number;
  kind: string;
  label: string;
  running: boolean;
}

export interface ResultColumn {
  key: string;
  label: string;
  kind: "dimension" | "metric";
  unit: Unit | null;
  type: DimensionKind | null;
  entity: string | null;
  grain: Grain | null;
  basis: Basis;
  /** The key of its definition in `GET /insights/methodology`. */
  definition: string | null;
  /** A metric whose rows add up; a dimension where each thing counts in one row. */
  additive: boolean;
  /** The module a number comes from; null: from Sonara itself. */
  external?: string | null;
}

export interface ResultKey {
  /** null: not known (or the row "Other"). */
  id: string | null;
  label: string;
  image: string | null;
  /** The artist of a track or an album. */
  detail: string | null;
}

export interface ResultValue {
  /** null: not known, never 0. */
  value: number | string | null;
  /** The rest is only there when the question compares. */
  previous?: number | string | null;
  change?: number | null;
  /** null: too little data, or the earlier value was 0. */
  percent?: number | null;
  /** There was nothing before. */
  new?: boolean;
}

export interface ResultRow<M extends string = string, D extends string = string> {
  keys: Record<D, ResultKey>;
  values: Record<M, ResultValue>;
  /** The filter that leads to what's behind the row. */
  drill: FilterNode | null;
  rank: number | null;
  /** Places gained since the earlier period; null also when it had no place there. */
  rank_change: number | null;
}

export interface Coverage {
  /** The metric or dimension it's about. */
  key: string;
  known: number;
  total: number;
  /** What is counted: "plays", "starts", "tracks". */
  of: string;
  since: string | null;
}

export interface ResultWarning {
  code: string;
  message: string;
  [detail: string]: unknown;
}

export interface InsightsResult<M extends string = string, D extends string = string> {
  /** The question as it was understood. */
  query: Record<string, unknown>;
  /** Names of what its filters name, by id. */
  labels: Record<string, string>;
  period: Span;
  comparison: { period: Span; enough_data: boolean; same_part: boolean } | null;
  columns: ResultColumn[];
  rows: ResultRow<M, D>[];
  other: ResultRow<M, D>[];
  totals: Record<M, ResultValue>;
  total_rows: number | null;
  coverage: Coverage[];
  /** What amounts of money are in ("EUR"); null without any. */
  currency: string | null;
  basis: Basis;
  warnings: ResultWarning[];
  computed_at: ISODateTime;
  data_through: string;
  calculation_version: number;
  cached: boolean;
}

// --- the recordings behind a row ---------------------------------------------------------------------------------------

export interface ItemsRequest {
  dataset: string;
  filters?: FilterNode | null;
  period?: Period;
  limit?: number;
  offset?: number;
}

export interface InsightsItem {
  key: string;
  /** null: it isn't in the library (any more). */
  track_id: UUID | null;
  title: string | null;
  artist: string | null;
  album: string | null;
  image: string | null;
  values: Record<string, number | string | null>;
}

export interface InsightsItems {
  items: InsightsItem[];
  total: number | null;
  /** Not shown because of the account's library restrictions. */
  hidden: number;
  /** Older plays were summarized without what the filter asks of them, so they aren't in it. */
  summarized?: boolean;
  period: Span;
  next_offset: number | null;
}

// --- two periods side by side ------------------------------------------------------------------------------------------

export interface CompareRequest {
  period: Period;
  to?: CompareTo | Period;
  /** Up to two more periods beside them, each compared with `period`. */
  more?: Period[];
  sections?: string[];
}

export type SectionStatus = "ready" | "empty" | "too_heavy" | "unavailable" | "failed";

export interface CompareSection {
  key: string;
  title: string;
  status: SectionStatus;
  /** Why it's `unavailable`. */
  message?: string;
  /** What each section holds is its own (`listening`: an `InsightsResult`). */
  data: unknown;
  /** The same for each of the request's `more` periods, in their order. */
  more?: { status: SectionStatus; data: unknown; message?: string }[];
}

export interface InsightsComparison {
  period: Span;
  to: Span;
  same_part: boolean;
  /** The request's `more` periods. */
  more?: { period: Span; same_part: boolean }[];
  sections: CompareSection[];
  computed_at: ISODateTime;
  calculation_version: number;
}

// --- what can be asked ---------------------------------------------------------------------------------------------------

export interface Choice {
  id: string;
  label: string;
  description?: string;
}

export interface MetricInfo {
  key: string;
  label: string;
  unit: Unit;
  additive: boolean;
  basis: Basis;
  definition: string | null;
  description: string;
  /** The module it comes from; null: from Sonara itself. */
  external?: string | null;
}

export interface DimensionInfo {
  key: string;
  label: string;
  kind: DimensionKind;
  entity: string | null;
  grain: Grain | null;
  overlaps: boolean;
  basis: Basis;
  description: string;
  values: Choice[];
  /** The module it comes from; null: from Sonara itself. */
  external?: string | null;
}

export interface FieldInfo {
  key: string;
  label: string;
  kind: "entity" | "choice" | "time" | "number" | "bool" | "text" | (string & {});
  entity: string | null;
  grain: Grain | null;
  ops: FilterOp[];
  unit: Unit | null;
  minimum: number | null;
  maximum: number | null;
  group: string;
  values: Choice[];
}

export interface DatasetInfo {
  key: string;
  label: string;
  description: string;
  scope: "personal" | "library" | "administrative" | (string & {});
  /** Rests on the person's plays (so on their history being on). */
  listening: boolean;
  /** Takes no period. */
  timeless: boolean;
  /** Has recordings behind its rows (`POST /insights/items`). */
  has_items: boolean;
  metrics: MetricInfo[];
  dimensions: DimensionInfo[];
  fields: FieldInfo[];
}

export interface WidgetTypeInfo {
  id: string;
  label: string;
  /** Fewest and most. */
  dimensions: [number, number];
  metrics: [number, number];
  parts: boolean;
  time: boolean;
  query: boolean;
}

export interface InsightsVocabulary {
  datasets: DatasetInfo[];
  periods: { id: Preset; label: string }[];
  units: Choice[];
  widget_types: WidgetTypeInfo[];
  comparison: { key: string; title: string }[];
  limits: { metrics: number; dimensions: number; rows: number; dashboards: number; reports: number };
}

// --- the center -----------------------------------------------------------------------------------------------------------

export interface InsightsStatus {
  enabled: boolean;
  /** Whether plays are recorded in the person's history. */
  recording: boolean;
  today: string;
  timezone: string;
  /** False: nobody chose one yet, so days are UTC days. */
  timezone_chosen: boolean;
  week_starts: "monday" | "sunday" | (string & {});
  default_period: Preset;
  history: {
    /** null: nothing was ever played. */
    first_day: string | null;
    last_day: string | null;
    counted_through: string | null;
    counting: boolean;
  };
  features: { diversity_score: boolean; achievements: boolean; public_sharing: boolean };
  /** Whether the person may make dashboards, reports, exports and shares (`insights.use`). */
  can_create: boolean;
}

export interface Definition {
  key: string;
  label: string;
  unit: Unit;
  sentence: string;
  /** What has to be recorded for it to be known ("": nothing more than a play). */
  needs: string;
  group: string;
  version: number;
}

export interface Thresholds {
  play_min_seconds: number;
  play_min_percent: number;
  complete_percent: number;
}

export interface Methodology {
  calculation_version: number;
  /** Fewer plays than this: no percentages. */
  minimum_plays: number;
  groups: Choice[];
  definitions: Definition[];
  units: Choice[];
  bases: Choice[];
  thresholds: Thresholds;
  /** What they were before, and until when; the latest last. */
  thresholds_before: (Thresholds & { until: string })[];
}

// --- jobs --------------------------------------------------------------------------------------------------------------------

export type JobStatus = "queued" | "running" | "waiting" | "completed" | "failed" | "cancelled";

export interface InsightsJob {
  id: UUID;
  kind: string;
  label: string;
  status: JobStatus;
  origin: string;
  step: string | null;
  waiting_for: string | null;
  percent: number | null;
  result: Record<string, unknown>;
  /** A counted question: `GET /insights/jobs/{id}/result`. */
  has_result: boolean;
  error: string | null;
  cancel_requested: boolean;
  next_attempt_at: ISODateTime | null;
  created_at: ISODateTime;
  started_at: ISODateTime | null;
  finished_at: ISODateTime | null;
}

// --- what people set -----------------------------------------------------------------------------------------------------------

export interface QuietHours {
  enabled: boolean;
  start: string;
  end: string;
}

export interface InsightsPreferences {
  enabled: boolean;
  default_period: Preset;
  diversity_score: boolean;
  achievements: boolean;
  achievement_notifications: boolean;
  record_outcomes: boolean;
  learn_from_outcomes: boolean;
  diagnostics: boolean;
  device_names: boolean;
  share_plays_with_services: boolean;
  quiet_hours: QuietHours;
  /** The same two values Time Machine uses. */
  session_gap_min: number;
  week_starts: string;
  /** For all of Sonara. null: UTC. */
  timezone: string | null;
  /** Whether Insights is on for the server. Not something to send. */
  available: boolean;
  default_periods: { id: Preset; label: string }[];
}

export type InsightsPreferenceChanges = Partial<Omit<InsightsPreferences, "available" | "default_periods">>;

/** A list of recommendations that was on the screen, with the name the server gave it: a mix's id, a section of Discover
 *  ("because:Nena"), `artist:<id>` for the artists related to one, `blend:<id>`, a mode of Time Machine, `radar`. */
export interface ShownList {
  surface: "mix" | "related" | "discover" | "watch" | "blend" | "time_machine";
  set: string;
}

export interface SavedFilter {
  id: UUID;
  name: string;
  dataset: string;
  filters: FilterNode;
  /** False: its data isn't there any more, or not for this person. */
  available: boolean;
  /** What it names that is no longer in the library (it matches nothing). */
  missing: { field: string; entity: string; id: string }[];
  labels: Record<string, string>;
  created_at: ISODateTime;
  updated_at: ISODateTime;
}
