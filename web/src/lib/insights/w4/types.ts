/**
 * Sonara Insights (Phase 43): the shapes of dashboards, widgets, reports, exports, playlists and module extensions
 * (docs/API.md, "Insights"; server `schemas/insights_{dashboards,reports,exports,automation}.py`).
 * Not desktop-synced; no `next/*` imports.
 */
import type { ISODateTime, UUID } from "@/lib/api/types";
import type { ChartType } from "../chart";
import type { CompareTo, FilterNode, InsightsJob, InsightsQuery, InsightsResult, Period, Span } from "../types";

// --- widgets ----------------------------------------------------------------------------------------------------------

export type WidgetType = ChartType | "text" | "module";

export interface WidgetSize {
  w: number;
  h: number;
}

export interface WidgetOptions {
  /** Which of several measures is drawn. */
  metric?: string | null;
  text?: string | null;
  /** Shown under the widget. */
  note?: string | null;
  module?: { module_id: string; key: string } | null;
}

/** The question of a widget: without a period and a comparison, which are the page's. */
export type WidgetQuery = Omit<InsightsQuery, "period" | "compare">;

export interface Widget {
  id: string;
  type: WidgetType;
  /** "": its preset's name, or one made from its question. */
  title: string;
  /** One of the two; text and module widgets have neither. */
  preset?: string | null;
  query?: WidgetQuery | null;
  /** Besides the page's. */
  filters?: FilterNode | null;
  /** Instead of the page's. */
  period?: Period | null;
  compare?: CompareTo | Period | "none" | null;
  size?: WidgetSize;
  options?: WidgetOptions;
}

export interface WidgetPreset {
  key: string;
  title: string;
  description: string;
  type: ChartType;
  group: string;
  group_label: string;
  query: WidgetQuery;
  size: WidgetSize;
  options: WidgetOptions;
}

export interface WidgetProblem {
  code: string;
  message: string;
  details?: Record<string, unknown> | null;
}

export interface WidgetMissing {
  /** null: in the page's own filter. */
  widget: string | null;
  field: string;
  entity: string;
  id: string;
}

export interface ModuleBlock {
  type: string;
  chart?: string | null;
  title?: string | null;
  result?: InsightsResult | null;
  [more: string]: unknown;
}

export interface ModuleContent {
  module_id: string;
  module_name: string | null;
  key: string;
  kind: string | null;
  label: string | null;
  status: "ready" | "waiting" | "failed" | "not_allowed" | "off" | "gone" | (string & {});
  title: string | null;
  blocks: ModuleBlock[];
  from: string;
  to: string;
  computed_at: ISODateTime | null;
  stale: boolean;
  warning: { code?: string; message?: string } | null;
  job_id: UUID | null;
}

export interface WidgetAnswer {
  id: string;
  type: WidgetType;
  title: string;
  state: "ready" | "waiting" | "failed";
  /** The whole question, with the page's period, comparison and filters in it. */
  query: InsightsQuery | null;
  result: InsightsResult | null;
  module: ModuleContent | null;
  error: WidgetProblem | null;
  notes: string[];
  missing: WidgetMissing[];
  /** Why it can't be drawn the way it says (any more): show a table. */
  reasons: string[];
}

// --- dashboards -------------------------------------------------------------------------------------------------------

export interface DashboardSection {
  title: string;
  widgets: Widget[];
}

export interface DashboardConfig {
  sections: DashboardSection[];
  period?: Period | null;
  compare?: CompareTo | Period | null;
  filters?: FilterNode | null;
  columns?: number;
}

export interface DashboardSummary {
  id: UUID;
  name: string;
  description: string;
  icon: string | null;
  position: number;
  is_default: boolean;
  template_key: string | null;
  version: number;
  widgets: number;
  administrative: boolean;
  created_at: ISODateTime;
  updated_at: ISODateTime;
}

export interface DashboardList {
  items: DashboardSummary[];
  limit: number;
}

export interface Dashboard extends DashboardSummary {
  config: DashboardConfig;
  titles: Record<string, string>;
  labels: Record<string, string>;
  missing: WidgetMissing[];
  origin: Record<string, unknown> | null;
}

/** What a page or a question for it may ask for this time. */
export interface DashboardAsk {
  widgets?: string[];
  period?: Period | null;
  compare?: CompareTo | Period | "none" | null;
  filters?: FilterNode | null;
  fresh?: boolean;
}

export interface DashboardData {
  dashboard_id: UUID | null;
  version: number | null;
  period: Span;
  widgets: WidgetAnswer[];
  /** Ask for these again: there was no time left for them. */
  waiting: string[];
}

export interface LeftOut {
  title: string;
  reason: string;
}

export interface DashboardTemplate {
  key: string;
  name: string;
  description: string;
  icon: string;
  available: boolean;
  widgets: string[];
  left_out: LeftOut[];
}

export interface PortableFile {
  file: Record<string, unknown>;
  filename: string;
  left_out: { widget: string | null; title: string | null; field: string; kind: string | null }[];
}

export interface PortableReview {
  name: string;
  widgets: number;
  unmatched: { widget: string | null; title: string | null; field: string | null; kind: string | null; name: string | null; reason: "missing" | "several" | "private" }[];
  problems: { widget: string; title: string; reason: string }[];
  schedule?: ReportSchedule | null;
}

// --- reports ----------------------------------------------------------------------------------------------------------

export type Weekday = "mon" | "tue" | "wed" | "thu" | "fri" | "sat" | "sun";
export type ScheduleMode = "daily" | "weekly" | "monthly" | "quarterly" | "yearly" | "cron";

export interface ReportSchedule {
  mode: ScheduleMode;
  time?: string | null;
  days?: Weekday[] | null;
  day_of_month?: number | null;
  month_of_quarter?: number | null;
  month?: number | null;
  cron?: string | null;
  /** null: the person's own. */
  timezone?: string | null;
}

export type ReportFormat = "pdf" | "csv" | "json" | "jsonl";
export type RunStatus = "queued" | "running" | "ready" | "failed" | "cancelled";

export interface ReportPerson {
  id: UUID;
  username: string;
  display_name: string;
}

export interface ReportProblem {
  code: string;
  message: string;
  advice: string;
  at: string | null;
}

export interface RunWarning {
  code: string;
  message: string;
  widget?: string | null;
  title?: string | null;
  reason?: string | null;
}

export interface ReportRunSummary {
  id: UUID;
  /** null: a dashboard's snapshot, or its report was deleted. */
  report_id: UUID | null;
  dashboard_id: UUID | null;
  title: string;
  scope: "personal" | "administrative";
  status: RunStatus;
  period: Span | null;
  warnings: RunWarning[];
  error: ReportProblem | null;
  keep: boolean;
  origin: string;
  created_at: ISODateTime;
  finished_at: ISODateTime | null;
}

export interface RunWidget extends WidgetAnswer {
  size: WidgetSize | null;
  text: string | null;
  note: string | null;
  metric: string | null;
}

/** Everything is counted again for others, as they may see it. */
export interface RunForOthers {
  /** false: the owner hid or deleted something since, so nobody else can open this run any more. */
  open: boolean;
  left_out: { widget: string; title: string; code: string; message: string }[];
  /** Sentences about what isn't in their numbers. */
  hidden: string[];
}

export interface ReportRun extends ReportRunSummary {
  own: boolean;
  owner: ReportPerson | null;
  as_of: ISODateTime | null;
  /** What the people who get it read of it, for its owner; null when it went to nobody. */
  for_others: RunForOthers | null;
  sections: { title: string; widgets: string[] }[];
  widgets: RunWidget[];
  calculation_version: number;
  current_calculation_version: number;
  job_id: UUID | null;
}

export interface ReportSummary {
  id: UUID;
  name: string;
  description: string;
  scope: "personal" | "administrative";
  widgets: number;
  schedule: ReportSchedule | null;
  schedule_text: string | null;
  next_run_at: ISODateTime | null;
  enabled: boolean;
  delivery: { notify: boolean };
  formats: ReportFormat[];
  keep_runs: number;
  recipients: number;
  last_run: ReportRunSummary | null;
  last_good_run: ReportRunSummary | null;
  last_run_at: ISODateTime | null;
  last_error: ReportProblem | null;
  version: number;
  created_at: ISODateTime;
  updated_at: ISODateTime;
}

export interface ReportReceived {
  id: UUID;
  name: string;
  description: string;
  owner: ReportPerson;
  scope: "personal" | "administrative";
  status: "active" | "declined";
  added_at: ISODateTime;
  schedule_text: string | null;
  last_run: ReportRunSummary | null;
}

export interface ReportList {
  items: ReportSummary[];
  received: ReportReceived[];
  limit: number;
}

export interface ReportConfig {
  widgets: Widget[];
  /** null: what had just ended when it runs. */
  period?: Period | null;
  compare?: CompareTo | Period | null;
  filters?: FilterNode | null;
}

export interface Report extends ReportSummary {
  config: ReportConfig;
  automatic_period: Period;
  titles: Record<string, string>;
  labels: Record<string, string>;
  missing: WidgetMissing[];
}

export interface ReportBody {
  name: string;
  description?: string;
  config: ReportConfig;
  schedule?: ReportSchedule | null;
  enabled?: boolean;
  notify?: boolean;
  formats?: ReportFormat[];
  keep_runs?: number;
}

export interface ReportTemplate {
  key: string;
  name: string;
  description: string;
  schedule: ReportSchedule;
  available: boolean;
  widgets: string[];
  left_out: LeftOut[];
}

export interface ReportRunList {
  items: ReportRunSummary[];
  next_cursor: string | null;
}

export interface RunStarted {
  run: ReportRunSummary;
  job: InsightsJob | null;
  created: boolean;
}

export interface ReportRecipient {
  user: ReportPerson;
  status: "active" | "declined";
  can_open: boolean;
  added_at: ISODateTime;
}

export interface ReportRecipientList {
  items: ReportRecipient[];
  limit: number;
}

// --- exports ----------------------------------------------------------------------------------------------------------

export type ExportKind = "history" | "query" | "report" | "comparison" | "taste";
export type ExportFormat = "csv" | "json" | "jsonl" | "png" | "svg" | "pdf" | "module";

export interface ExportAsk {
  kind: ExportKind;
  format: ExportFormat;
  title?: string;
  /** history */
  period?: Period;
  /** query */
  query?: InsightsQuery;
  /** report: a run, or a dashboard as it is now; `widget`: only this one */
  run_id?: UUID;
  dashboard_id?: UUID;
  widget?: string;
  /** comparison */
  compare?: { period: Period; to?: CompareTo | Period; sections?: string[] };
  chart?: { type?: string; metric?: string; dark?: boolean };
  module?: { module_id: string; key: string };
  /** With other people's names instead of Person 1, Person 2. */
  names?: boolean;
  notify?: boolean;
}

export interface ExportFile {
  id: UUID;
  kind: ExportKind | "library" | "administrative";
  format: ExportFormat;
  title: string;
  status: "queued" | "running" | "ready" | "failed" | "cancelled" | "expired";
  filename: string | null;
  size_bytes: number | null;
  sha256: string | null;
  error: { code: string; message: string } | null;
  notes: string[];
  run_id: UUID | null;
  dashboard_id: UUID | null;
  job_id: UUID | null;
  percent: number | null;
  created_at: ISODateTime;
  finished_at: ISODateTime | null;
  expires_at: ISODateTime | null;
}

export interface ExportList {
  items: ExportFile[];
  next_cursor: string | null;
  kept_days: number | null;
  limit: number;
}

export interface ModuleExportFormat {
  module_id: string;
  module_name: string;
  key: string;
  label: string;
  description: string | null;
  file: string | null;
  media_type: string | null;
  allowed: boolean;
}

// --- playlists --------------------------------------------------------------------------------------------------------

export type PlaylistKind = "static" | "collection" | "smart";

/** What it is made of: exactly one of them. */
export type PlaylistSource =
  /** The recordings behind an answer, as `POST /insights/items` lists them. */
  | { items: { dataset: string; filters?: FilterNode | null; period?: Period } }
  /** A question by track alone: its first rows in its order. */
  | { query: InsightsQuery }
  /** What a report listed when it was made. */
  | { run_id: UUID; widget?: string };

export type PlaylistAsk = PlaylistSource & { kind: PlaylistKind; name?: string; description?: string; limit?: number; playable?: boolean; into?: UUID };

export interface PlaylistMade {
  status: "ready" | "queued";
  job_id: UUID | null;
  kind: PlaylistKind;
  name: string | null;
  playlist_id: UUID | null;
  collection_id: UUID | null;
  created: boolean | null;
  changed: boolean | null;
  added: number | null;
  without_file: number | null;
  hidden: number | null;
  skipped: number | null;
  rules: boolean | null;
}

// --- what modules add ---------------------------------------------------------------------------------------------------

export type ExtensionKind = "metric" | "dimension" | "report" | "widget" | "billing" | "export";

export interface InsightsExtension {
  /** `module:<module id>:<key>` */
  id: string;
  module_id: string;
  module_name: string;
  key: string;
  kind: ExtensionKind;
  kind_label: string;
  label: string;
  description: string;
  /** Asked only for people who turn it on, with the totals they tick. */
  personal: boolean;
  inputs: { id: string; label: string; description: string }[];
  /** Its settings, like a module's `config_schema`. */
  fields: Record<string, Record<string, unknown>>;
  allowed: boolean;
  chosen_inputs: string[];
  settings: Record<string, unknown>;
  available: boolean;
  problem: "disabled" | "permission" | null;
  unit: string | null;
  file: string | null;
  can_refresh: boolean;
  computed_at: ISODateTime | null;
  warning: { code: string; message: string } | null;
}
