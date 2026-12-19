/** Made-up data for W4's tests: a dataset with a field of every kind. Only tests import it. */
import { insightsResult, metricColumn, span } from "../fixtures";
import type { DatasetInfo, FieldInfo, FilterOp } from "../types";
import type { Dashboard, ExportFile, InsightsExtension, Report, ReportRecipient, ReportRun, ReportRunSummary, WidgetAnswer, WidgetPreset } from "./types";

const CHOICE: FilterOp[] = ["eq", "ne", "in", "not_in", "empty", "not_empty"];
const NUMBER: FilterOp[] = ["eq", "ne", "gt", "gte", "lt", "lte", "between", "empty", "not_empty"];
const TIME: FilterOp[] = ["eq", "ne", "in", "not_in", "gt", "gte", "lt", "lte", "between"];

export function field(key: string, label: string, over: Partial<FieldInfo> = {}): FieldInfo {
  return { key, label, kind: "choice", entity: null, grain: null, ops: CHOICE, unit: null, minimum: null, maximum: null, group: "", values: [], ...over };
}

export const SONGS: DatasetInfo = {
  key: "songs",
  label: "Songs",
  description: "The songs of the tests.",
  scope: "library",
  listening: false,
  timeless: false,
  has_items: true,
  metrics: [
    { key: "tracks", label: "Tracks", unit: "count", additive: true, basis: "measured", definition: null, description: "" },
    { key: "duration_ms", label: "Length", unit: "ms", additive: true, basis: "measured", definition: null, description: "" },
    { key: "score", label: "Score", unit: "percent", additive: false, basis: "measured", definition: null, description: "" },
  ],
  dimensions: [
    { key: "artist", label: "Artist", kind: "entity", entity: "artist", grain: null, overlaps: true, basis: "measured", description: "", values: [] },
    { key: "codec", label: "Codec", kind: "choice", entity: null, grain: null, overlaps: false, basis: "measured", description: "", values: [] },
    { key: "day", label: "Day", kind: "time", entity: null, grain: "day", overlaps: false, basis: "measured", description: "", values: [] },
    { key: "month", label: "Month", kind: "time", entity: null, grain: "month", overlaps: false, basis: "measured", description: "", values: [] },
  ],
  fields: [
    field("artist", "Artist", { kind: "entity", entity: "artist" }),
    field("codec", "Codec"),
    field("decade", "Decade", { values: [{ id: "1990", label: "1990s" }, { id: "2000", label: "2000s" }] }),
    field("year", "Release year", { kind: "number", ops: NUMBER, minimum: 0, maximum: 3000 }),
    field("duration", "Length", { kind: "number", ops: NUMBER, unit: "ms", minimum: 0 }),
    field("size", "Size", { kind: "number", ops: NUMBER, unit: "bytes", minimum: 0 }),
    field("title", "Title", { kind: "text", ops: ["eq", "ne", "contains", "not_contains", "empty", "not_empty"] }),
    field("explicit", "Explicit", { kind: "bool", ops: ["eq"] }),
    field("currency", "Currency", { ops: ["eq"] }),
    field("day", "Day", { kind: "time", grain: "day", ops: TIME }),
    field("week", "Week", { kind: "time", grain: "week", ops: TIME }),
    field("month", "Month", { kind: "time", grain: "month", ops: TIME }),
  ],
};

export const PRESETS: WidgetPreset[] = [
  { key: "plays", title: "Plays", description: "How often something was played.", type: "stat", group: "listening", group_label: "Listening", query: { dataset: "history_days", metrics: ["plays"] }, size: { w: 1, h: 1 }, options: {} },
  { key: "tracks", title: "Tracks in the library", description: "", type: "stat", group: "library", group_label: "Library", query: { dataset: "songs", metrics: ["tracks"] }, size: { w: 1, h: 1 }, options: {} },
];

export const dashboard = (over: Partial<Dashboard> = {}): Dashboard => ({
  id: "d1",
  name: "Mine",
  description: "",
  icon: null,
  position: 0,
  is_default: false,
  template_key: null,
  version: 1,
  widgets: 2,
  administrative: false,
  created_at: "2026-12-01T08:00:00Z",
  updated_at: "2026-12-10T08:00:00Z",
  config: {
    sections: [
      {
        title: "",
        widgets: [
          { id: "a", type: "stat", title: "", preset: "plays", size: { w: 1, h: 1 } },
          { id: "b", type: "text", title: "Notes", options: { text: "Some **words**." }, size: { w: 2, h: 1 } },
        ],
      },
    ],
  },
  titles: { a: "Plays" },
  labels: {},
  missing: [],
  origin: null,
  ...over,
});

/** An answer with one number. */
export const answerOf = (id: string, over: Partial<WidgetAnswer> = {}): WidgetAnswer => ({
  id,
  type: "stat",
  title: "Plays",
  state: "ready",
  query: { dataset: "history_days", metrics: ["plays"], period: { preset: "last_30" } },
  result: insightsResult({ columns: [metricColumn("plays", "Plays")], totals: { plays: 139 } }),
  module: null,
  error: null,
  notes: [],
  missing: [],
  reasons: [],
  ...over,
});

const PERSON = { id: "u2", username: "ben", display_name: "Ben" };

export const runSummary = (over: Partial<ReportRunSummary> = {}): ReportRunSummary => ({
  id: "run1",
  report_id: "r1",
  dashboard_id: null,
  title: "Weekly listening",
  scope: "personal",
  status: "ready",
  period: span({ label: "Last week" }),
  warnings: [],
  error: null,
  keep: false,
  origin: "schedule",
  created_at: "2026-12-14T07:00:00Z",
  finished_at: "2026-12-14T07:00:09Z",
  ...over,
});

export const reportRun = (over: Partial<ReportRun> = {}): ReportRun => ({
  ...runSummary(),
  own: true,
  owner: null,
  as_of: "2026-12-14T07:00:00Z",
  for_others: null,
  sections: [{ title: "", widgets: ["a"] }],
  widgets: [{ ...answerOf("a"), size: { w: 1, h: 1 }, text: null, note: null, metric: null }],
  calculation_version: 1,
  current_calculation_version: 1,
  job_id: null,
  ...over,
});

export const report = (over: Partial<Report> = {}): Report => ({
  id: "r1",
  name: "Weekly listening",
  description: "",
  scope: "personal",
  widgets: 1,
  schedule: { mode: "weekly", time: "07:00", days: ["mon"] },
  schedule_text: "Weekly on Monday at 07:00 (Europe/Berlin)",
  next_run_at: "2026-12-21T06:00:00Z",
  enabled: true,
  delivery: { notify: true },
  formats: [],
  keep_runs: 12,
  recipients: 0,
  last_run: runSummary(),
  last_good_run: runSummary(),
  last_run_at: "2026-12-14T07:00:00Z",
  last_error: null,
  version: 3,
  created_at: "2026-11-01T08:00:00Z",
  updated_at: "2026-12-01T08:00:00Z",
  config: { widgets: [{ id: "a", type: "stat", title: "", preset: "plays", size: { w: 1, h: 1 } }] },
  automatic_period: { preset: "last_week" },
  titles: { a: "Plays" },
  labels: {},
  missing: [],
  ...over,
});

export const recipient = (over: Partial<ReportRecipient> = {}): ReportRecipient => ({ user: PERSON, status: "active", can_open: true, added_at: "2026-12-01T08:00:00Z", ...over });

export const exportFile = (over: Partial<ExportFile> = {}): ExportFile => ({
  id: "f1",
  kind: "query",
  format: "csv",
  title: "Plays",
  status: "ready",
  filename: "plays.csv",
  size_bytes: 2048,
  sha256: null,
  error: null,
  notes: [],
  run_id: null,
  dashboard_id: null,
  job_id: null,
  percent: null,
  created_at: "2026-12-18T10:00:00Z",
  finished_at: "2026-12-18T10:00:01Z",
  expires_at: "2026-12-25T10:00:00Z",
  ...over,
});

/** A number of yours from a module, not turned on. */
export const extension = (over: Partial<InsightsExtension> = {}): InsightsExtension => ({
  id: `module:org.example.module:${over.key ?? "steps"}`,
  module_id: "org.example.module",
  module_name: "Example Module",
  key: "steps",
  kind: "metric",
  kind_label: "A number",
  label: "Steps while listening",
  description: "Counts steps.",
  personal: true,
  inputs: [
    { id: "days", label: "Days", description: "How long you listened on each day." },
    { id: "artists", label: "Artists", description: "Your most played artists." },
  ],
  fields: {},
  allowed: false,
  chosen_inputs: [],
  settings: {},
  available: true,
  problem: null,
  unit: "count",
  file: null,
  can_refresh: true,
  computed_at: null,
  warning: null,
  ...over,
});
