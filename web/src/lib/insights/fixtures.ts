/**
 * Sonara Insights (Phase 43): made-up answers for tests, in the server's shapes. Each takes what a test is about and fills
 * in the rest. Not desktop-synced; no `next/*` imports.
 */
import type { InsightsServerSettings } from "./settings";
import type { DatasetInfo, InsightsJob, InsightsPreferences, InsightsResult, InsightsStatus, InsightsVocabulary, Methodology, ResultColumn, ResultRow, ResultValue, Span } from "./types";

export function insightsStatus(over: Partial<InsightsStatus> = {}): InsightsStatus {
  return {
    enabled: true,
    recording: true,
    today: "2026-12-18",
    timezone: "Europe/Berlin",
    timezone_chosen: true,
    week_starts: "monday",
    default_period: "last_30",
    history: { first_day: "2024-05-01", last_day: "2026-12-18", counted_through: "2026-12-01", counting: false },
    features: { diversity_score: false, achievements: true, public_sharing: false },
    can_create: true,
    ...over,
  };
}

export function span(over: Partial<Span> = {}): Span {
  return { from: "2026-11-19", to: "2026-12-18", end: "2026-12-18", days: 30, kind: "rolling", label: "Last 30 days", running: false, ...over };
}

export function metricColumn(key: string, label: string, over: Partial<ResultColumn> = {}): ResultColumn {
  return { key, label, kind: "metric", unit: "count", type: null, entity: null, grain: null, basis: "measured", definition: key, additive: true, external: null, ...over };
}

export function dimensionColumn(key: string, label: string, over: Partial<ResultColumn> = {}): ResultColumn {
  return { key, label, kind: "dimension", unit: null, type: "choice", entity: null, grain: null, basis: "measured", definition: null, additive: true, external: null, ...over };
}

/** A row: `row({ day: ["2026-12-18", "Dec 18"] }, { plays: 3 })`. A plain number or null stands for a whole value. */
export function row(keys: Record<string, [string | null, string]>, values: Record<string, ResultValue | number | null>, over: Partial<ResultRow> = {}): ResultRow {
  return {
    keys: Object.fromEntries(Object.entries(keys).map(([key, [id, label]]) => [key, { id, label, image: null, detail: null }])),
    values: valuesOf(values),
    drill: null,
    rank: null,
    rank_change: null,
    ...over,
  };
}

function valuesOf(values: Record<string, ResultValue | number | null>): Record<string, ResultValue> {
  return Object.fromEntries(Object.entries(values).map(([key, v]) => [key, v === null || typeof v === "number" ? { value: v } : v]));
}

export function insightsResult({ totals = {}, ...over }: Partial<Omit<InsightsResult, "totals">> & { totals?: Record<string, ResultValue | number | null> } = {}): InsightsResult {
  return {
    query: {},
    labels: {},
    period: span(),
    comparison: null,
    columns: [],
    rows: [],
    other: [],
    totals: valuesOf(totals),
    total_rows: null,
    coverage: [],
    currency: null,
    basis: "measured",
    warnings: [],
    computed_at: "2026-12-18T12:00:00Z",
    data_through: "2026-12-18",
    calculation_version: 1,
    cached: false,
    ...over,
  };
}

export const HISTORY_DAYS: DatasetInfo = {
  key: "history_days",
  label: "Listening per day",
  description: "Plays and listening time of each day, from your whole history.",
  scope: "personal",
  listening: true,
  timeless: false,
  has_items: true,
  metrics: [
    { key: "listened_ms", label: "Listening time", unit: "ms", additive: true, basis: "measured", definition: "listened_ms", description: "", external: null },
    { key: "plays", label: "Plays", unit: "count", additive: true, basis: "measured", definition: "plays", description: "", external: null },
  ],
  dimensions: [{ key: "day", label: "Day", kind: "time", entity: null, grain: "day", overlaps: false, basis: "measured", description: "", values: [], external: null }],
  fields: [
    { key: "day", label: "Day", kind: "time", entity: null, grain: "day", ops: ["eq", "gte", "lte"], unit: null, minimum: null, maximum: null, group: "", values: [] },
    {
      key: "weekday",
      label: "Weekday",
      kind: "choice",
      entity: null,
      grain: null,
      ops: ["eq", "ne", "in", "not_in"],
      unit: null,
      minimum: null,
      maximum: null,
      group: "",
      values: [
        { id: "1", label: "Monday" },
        { id: "6", label: "Saturday" },
        { id: "7", label: "Sunday" },
      ],
    },
  ],
};

export function insightsVocabulary(over: Partial<InsightsVocabulary> = {}): InsightsVocabulary {
  return {
    datasets: [HISTORY_DAYS],
    periods: [{ id: "last_30", label: "Last 30 days" }],
    units: [],
    widget_types: [],
    comparison: [],
    limits: { metrics: 6, dimensions: 3, rows: 500, dashboards: 12, reports: 50 },
    ...over,
  };
}

export function methodology(over: Partial<Methodology> = {}): Methodology {
  return {
    calculation_version: 1,
    minimum_plays: 20,
    groups: [
      { id: "listening", label: "Plays and listening time" },
      { id: "library", label: "Library" },
    ],
    definitions: [
      { key: "plays", label: "Plays", unit: "count", sentence: "Starts that were heard for at least 30 seconds.", needs: "", group: "listening", version: 1 },
      { key: "listened_ms", label: "Listening time", unit: "ms", sentence: "The music actually heard.", needs: "A length.", group: "listening", version: 1 },
    ],
    units: [],
    bases: [],
    thresholds: { play_min_seconds: 30, play_min_percent: 50, complete_percent: 90 },
    thresholds_before: [],
    ...over,
  };
}

export function insightsJob(over: Partial<InsightsJob> = {}): InsightsJob {
  return {
    id: "0190a000-0000-7000-8000-000000000001",
    kind: "query",
    label: "Counting a large query",
    status: "queued",
    origin: "user",
    step: null,
    waiting_for: null,
    percent: null,
    result: {},
    has_result: false,
    error: null,
    cancel_requested: false,
    next_attempt_at: null,
    created_at: "2026-12-18T12:00:00Z",
    started_at: null,
    finished_at: null,
    ...over,
  };
}

export function insightsPreferences(over: Partial<InsightsPreferences> = {}): InsightsPreferences {
  return {
    enabled: true,
    default_period: "last_30",
    diversity_score: false,
    achievements: true,
    achievement_notifications: false,
    record_outcomes: true,
    learn_from_outcomes: false,
    diagnostics: true,
    device_names: true,
    share_plays_with_services: false,
    quiet_hours: { enabled: false, start: "22:00", end: "08:00" },
    session_gap_min: 30,
    week_starts: "monday",
    timezone: "Europe/Berlin",
    available: true,
    default_periods: [
      { id: "last_30", label: "Last 30 days" },
      { id: "year", label: "This year" },
    ],
    ...over,
  };
}

export function serverSettings(over: Partial<InsightsServerSettings> = {}): InsightsServerSettings {
  return {
    enabled: true,
    play_min_seconds: 30,
    play_min_percent: 50,
    complete_percent: 90,
    query_timeout_s: 10,
    query_rate_per_minute: 60,
    max_dashboards: 12,
    max_reports: 50,
    max_exports: 3,
    max_concurrent_jobs: 1,
    public_sharing: false,
    link_max_days: 365,
    meter_local_streams: true,
    diagnostics: true,
    record_offers: true,
    aggregation_interval_min: 60,
    digest_frequency: "off",
    completeness_drop_points: 5,
    retention: { play_details: null, raw_plays: null, report_runs: null, sessions: null, offers: 180, exports: 7, metrics: 730, acquisition: 730, transfers: null },
    ...over,
  };
}
