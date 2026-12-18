/**
 * Sonara Time Machine (Phase 41): the shapes of the foundation's `/api/v1/timemachine` answers (preferences, overview,
 * coverage, periods and their statistics, the timeline, jobs). Each web builder adds the types of its own pages in its
 * own module next to this one. Dates are local days (`YYYY-MM-DD`, the person's time zone) unless named `*_at`.
 * Not desktop-synced; no `next/*` imports.
 */
import type { ApiTrack, ISODateTime, UUID } from "@/lib/api/types";

export type LocalDay = string;

/** `PUT /timemachine/preferences` takes any subset. */
export interface TimeMachinePreferences {
  enabled: boolean;
  automated: boolean;
  notifications: boolean;
  notify_hour: number;
  quiet_hours: { enabled: boolean; start: string; end: string };
  on_this_day_window: number;
  session_gap_min: number;
  hemisphere: "north" | "south";
  week_starts: "monday" | "sunday";
  era_window: "quarter" | "half" | "year";
  substitution: { mode: "exact" | "equivalent" | "related_approved"; unavailable: "reference" | "skip" };
  forgotten: {
    min_plays: number;
    min_days_since: number;
    max_recent_plays: number;
    recent_days: number;
    min_affinity: number;
    periods: string[];
  };
}

/** `{code, message}`: why numbers may be incomplete (`registry.WARNINGS` on the server). */
export interface TimeMachineWarning {
  code: string;
  message: string;
}

export type JobStatus = "queued" | "running" | "waiting" | "completed" | "failed" | "cancelled";

export interface TimeMachineJob {
  id: UUID;
  kind: string;
  status: JobStatus;
  origin: string;
  step: string | null;
  waiting_for: string | null;
  progress: Record<string, unknown>;
  params: Record<string, unknown>;
  result: Record<string, unknown>;
  error: string | null;
  attempts: number;
  next_attempt_at: ISODateTime | null;
  cancel_requested: boolean;
  created_at: ISODateTime;
  started_at: ISODateTime | null;
  finished_at: ISODateTime | null;
}

export interface JobPage {
  items: TimeMachineJob[];
  next_cursor: string | null;
}

export interface JobAccepted {
  job: TimeMachineJob;
}

/** An active job as the overview and the realtime events show it (`events.job_payload`). */
export interface JobSnapshot {
  job_id: UUID;
  kind: string;
  status: JobStatus;
  step: string | null;
  waiting_for: string | null;
  progress: Record<string, number>;
  error: string | null;
}

export interface CoverageCounts {
  events: number;
  plays: number;
  listened_ms: number;
  unknown_duration: number;
  day_precision: number;
  minute_precision: number;
  unmatched: number;
}

/** One source of listening history: Sonara itself (`native`), an import, or imports whose source was removed. */
export interface SourceSpan extends CoverageCounts {
  key: string;
  kind: "native" | "imported";
  name: string;
  adapter: string | null;
  /** Whether the person's imported-history preference lets it count in Time Machine. */
  included: boolean;
  first_day: LocalDay;
  last_day: LocalDay;
}

export interface AggregateOnly {
  plays: number;
  recordings: number;
  sources: { source_key: string; plays: number; recordings: number; first_played: ISODateTime | null; last_played: ISODateTime | null }[];
}

export interface Gap {
  start: string; // YYYY-MM
  end: string; // YYYY-MM
  months: number;
}

export interface Pause {
  from: ISODateTime;
  to: ISODateTime | null;
}

/** `GET /timemachine/coverage`. `pending` until the first rollup build counted everything: `counts` is null then. */
export interface CoverageSummary {
  pending: boolean;
  status: "empty" | "building" | "ready";
  data_version: number;
  computed_at: ISODateTime | null;
  last_built_at: ISODateTime | null;
  tz: string;
  first_day: LocalDay | null;
  last_day: LocalDay | null;
  sources: SourceSpan[];
  counts: CoverageCounts | null;
  aggregate_only: AggregateOnly;
  gaps: Gap[];
  pauses: Pause[];
  pauses_known_from: string;
  warnings: TimeMachineWarning[];
}

export interface AvailableMonth {
  month: string; // YYYY-MM
  spec: string;
  label: string;
  plays: number;
}

export interface AvailableYear {
  year: number;
  spec: string;
  plays: number;
  months: AvailableMonth[];
}

export interface Preset {
  spec: string;
  label: string;
}

/** `GET /timemachine/periods`: years with activity (newest first), presets and lists other areas add (`extra`). */
export interface AvailablePeriods {
  first_day: LocalDay | null;
  last_day: LocalDay | null;
  today: LocalDay;
  years: AvailableYear[];
  sources: SourceSpan[];
  pending: boolean;
  extra: Record<string, { spec: string; label: string; start_day: LocalDay; end_day: LocalDay }[]>;
  presets: Preset[];
}

export type CoverageState = "sufficient" | "partial" | "aggregate_only" | "none" | "excluded";

/** A resolved period (`Period.out()` on the server). */
export interface Period {
  spec: string;
  kind: string;
  start_day: LocalDay;
  end_day: LocalDay;
  days: number;
  label: string;
  precision: string;
  partial: boolean;
  partial_reasons: string[];
  subject_id: string | null;
}

export interface PeriodCoverage {
  state: CoverageState;
  warnings: TimeMachineWarning[];
  counts: { events: number; plays: number; listened_ms: number; unknown_duration: number; day_precision: number; unmatched: number; active_days: number };
  covered_days: number;
  days: number;
  sources: { key: string; name: string | null; plays: number }[];
}

export interface ResolvedPeriod extends Period {
  coverage: PeriodCoverage;
}

/** A recording in a Time Machine list (`items.resolve`): a library track, or a reference that can't be played. */
export interface TimeMachineItem {
  position: number;
  key: string;
  kind: string;
  track: ApiTrack | null;
  reference: {
    title: string | null;
    artist: string | null;
    album: string | null;
    external_recording_id: UUID | null;
    reason: string;
    reason_label: string;
  } | null;
  evidence: Record<string, unknown>;
  substitution: { mode: string; track_id: UUID; reason: string } | null;
  played_at: ISODateTime | null;
  playable: boolean;
}

export interface RankedEntity {
  id: UUID;
  name: string | null;
  plays: number;
  listened_ms: number;
  recordings: number;
  share: number;
}

/** `GET /timemachine/periods/statistics`. */
export interface PeriodStatistics {
  period: Period;
  coverage: PeriodCoverage;
  totals: {
    events: number;
    plays: number;
    listened_ms: number;
    unknown_duration: number;
    day_precision: number;
    unmatched: number;
    active_days: number;
    recordings: number;
    artists: number;
    albums: number;
    unmatched_plays: number;
  };
  top: { recordings: TimeMachineItem[]; artists: RankedEntity[]; albums: RankedEntity[]; genres: RankedEntity[]; genre_diversity: number | null };
  discoveries: number;
  /** The day with the most listening time (`listened_ms`, since 1.15). */
  busiest_day: { day: LocalDay; plays: number; listened_ms?: number } | null;
  hidden: number;
  warnings: TimeMachineWarning[];
}

export type BucketState = "activity" | "silent" | "no_data" | "paused" | "excluded" | "aggregate_only";

export interface TimelineBucket {
  start: LocalDay;
  end: LocalDay;
  label: string;
  plays: number;
  events: number;
  listened_ms: number;
  unknown_duration: number;
  state: BucketState;
  silent_sources: string[];
}

export interface TimelineMarker {
  kind: string;
  day: LocalDay;
  end_day: LocalDay | null;
  label: string;
  id: string | null;
  count: number | null;
}

/** `GET /timemachine/timeline`. `year` adds `heatmap` (plays per day); `day` adds `day_precision` (plays known only
 * to the day, never put into an hour). */
export interface Timeline {
  zoom: "year" | "month" | "day";
  start: LocalDay;
  end: LocalDay;
  tz: string;
  data_version: number;
  buckets: TimelineBucket[];
  markers: TimelineMarker[];
  heatmap?: { day: LocalDay; plays: number }[];
  day_precision?: { day: LocalDay; plays: number }[];
  warnings: TimeMachineWarning[];
}

/** The foundation's overview blocks; other areas add theirs (W1 types them where it shows them). */
export interface CoverageBlock {
  pending: boolean;
  status: CoverageSummary["status"];
  first_day: LocalDay | null;
  last_day: LocalDay | null;
  counts: CoverageCounts | null;
  gaps: Gap[];
  warnings: TimeMachineWarning[];
  aggregate_only: AggregateOnly;
  sources: SourceSpan[];
}

export interface PeriodsBlock {
  first_day: LocalDay | null;
  last_day: LocalDay | null;
  pending: boolean;
  years: { year: number; spec: string; plays: number }[];
  presets: Preset[];
}

export interface JobsBlock {
  active: JobSnapshot[];
}

export interface OverviewBlock {
  name: string;
  data: unknown;
}

/** `GET /timemachine/overview`: blocks with something to show, in order (never placeholders). */
export interface Overview {
  today: LocalDay;
  tz: string;
  data_version: number;
  status: CoverageSummary["status"];
  /** Time Machine is pinned to the sidebar (`page:time-machine`). */
  pinned: boolean;
  blocks: OverviewBlock[];
}
