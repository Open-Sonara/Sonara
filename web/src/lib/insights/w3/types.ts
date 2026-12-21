/**
 * Sonara Insights (Phase 43): the shapes of the pages about the library and the server (`server/sonara/schemas/
 * insights_library.py` and `insights_infrastructure.py`). Not desktop-synced; no `next/*` imports.
 */
import type { ApiTrack, ISODateTime, UUID } from "@/lib/api/types";
import type { OptimizationReport } from "@/lib/quality/streaming";
import type { Basis, Coverage, FilterNode, InsightsJob, InsightsResult, Span, Unit } from "../types";

// --- the library ------------------------------------------------------------------------------------------------------

/** One number that explains itself. */
export interface LibraryFigure {
  key: string;
  label: string;
  /** null: not known; `note` says why. */
  value: number | null;
  unit: Unit;
  basis: Basis;
  definition: string | null;
  /** What it is part of. */
  of: number | null;
  coverage: Coverage | null;
  /** The list with its tracks (`items({ check })`). */
  check: string | null;
  /** The page of Sonara that deals with it, when this person may open it. */
  page: string | null;
  note: string | null;
}

/** `counting`: nothing is stored yet and a job is at it. `too_large`: it takes too long to count for this person. */
export interface Counted {
  state: "ready" | "counting" | "too_large";
  computed_at: ISODateTime | null;
  /** Counted just now, over the part of the library this person may see. */
  live: boolean;
  counting: boolean;
  percent: number | null;
  message: string | null;
}

export interface LibraryStatistics extends Counted {
  figures: LibraryFigure[];
}

/**
 * Something that can be done about a list, with Sonara's existing routes. `start`: POST `path` with `body`; `tracks`: the
 * same plus `track_ids`; `track`: POST `path` for one track (`{track_id}` in it); `page`: a page of the website.
 */
export interface LibraryRepair {
  key: string;
  label: string;
  sentence: string;
  kind: "start" | "tracks" | "track" | "page";
  path: string;
  body: Record<string, unknown>;
  max_tracks: number | null;
  /** False: it needs something this server has turned off. */
  available: boolean;
}

export interface LibraryCheck {
  key: string;
  label: string;
  sentence: string;
  group: string;
}

export interface LibraryCheckFound extends LibraryCheck {
  found: number;
  repairs: string[];
}

export interface LibraryScorePart {
  key: string;
  label: string;
  weight: number;
  counted: boolean;
  reason: string | null;
  settled: number;
  of: number;
  missing: number;
  share: number | null;
}

export interface LibraryScoreDay {
  day: string;
  score: number | null;
  tracks: number;
  complete: number;
  /** False: made of other parts, or calculated another way, than today's. */
  comparable: boolean;
}

export interface LibraryHealth extends Counted {
  score: number | null;
  tracks: number | null;
  complete: number | null;
  parts: LibraryScorePart[];
  groups: { key: string; label: string; checks: LibraryCheckFound[] }[];
  history: LibraryScoreDay[];
  repairs: LibraryRepair[];
  same_artists: number | null;
  same_albums: number | null;
  drop_points: number;
}

/** What `POST /insights/items` takes to list the tracks. */
export interface TracksRequest {
  dataset: string;
  filters: FilterNode | null;
}

export interface LibraryListItem {
  track: ApiTrack;
  size_bytes: number | null;
  /** Yours. */
  plays: number | null;
  last_played_at: ISODateTime | null;
  notes: string[];
}

export interface LibraryItems {
  check: LibraryCheck;
  items: LibraryListItem[];
  total: number;
  next_offset: number | null;
  sort: string;
  sorts: { id: string; label: string }[];
  /** null: these tracks can't be played. */
  request: TracksRequest | null;
  repairs: LibraryRepair[];
}

export interface LibraryItemsQuery {
  check: string;
  artist?: UUID;
  album?: UUID;
  genre?: UUID;
  folder?: UUID;
  sort?: string;
  limit?: number;
  offset?: number;
}

export type TwinKind = "artists" | "albums";

export interface LibraryTwin {
  id: UUID;
  name: string;
  detail: string | null;
  musicbrainz_id: UUID | null;
  artwork_url: string | null;
  year: number | null;
  tracks: number;
  albums: number | null;
}

export interface LibraryTwinGroup {
  reason: string;
  reason_label: string;
  /** MusicBrainz knows two of them as different. */
  different_ids: boolean;
  entries: LibraryTwin[];
}

export interface LibraryDuplicates {
  kind: TwinKind;
  groups: LibraryTwinGroup[];
  total: number;
  next_offset: number | null;
}

export interface LibraryConversion {
  total: number;
  played: number;
  median_wait_s: number | null;
  within: { days: number; of: number; played: number; share: number | null }[];
  definition: string;
}

export interface LibrarySuggestion extends LibraryCheck {
  tracks: number;
  request: TracksRequest;
}

export interface LibraryUse {
  computed_at: ISODateTime;
  recording: boolean;
  known_since: string | null;
  figures: LibraryFigure[];
  downloads: LibraryConversion;
  missing: { total: number; pending: boolean; items: { title: string | null; artist: string | null; plays: number; reason: string; reason_label: string }[] } | null;
  forgotten: { tracks: number; pending: boolean } | null;
  suggestions: LibrarySuggestion[];
}

/** What anybody on the server plays; `enough` false: too few people for numbers that name nobody. */
export interface LibraryUseByAnybody extends Counted {
  enough: boolean;
  people: number | null;
  minimum_people: number;
  /** Why the numbers are rounded. */
  rounding: string | null;
  figures: LibraryFigure[];
  downloads: LibraryConversion | null;
}

// --- quality -----------------------------------------------------------------------------------------------------------

export interface QualityRow {
  /** null: not known; "other": everything below the last one listed. */
  id: string | null;
  label: string;
  count: number;
  share: number | null;
  request: TracksRequest | null;
}

export interface QualityDistribution {
  key: string;
  label: string;
  /** Steps from small to large; otherwise the most frequent comes first. */
  ordered: boolean;
  rows: (QualityRow & { bytes: number; duration_ms: number | null })[];
}

export interface QualityCounted {
  count: number;
  bytes: number;
  duration_ms: number | null;
  distributions: QualityDistribution[];
}

export interface LibraryQuality extends Counted {
  figures: LibraryFigure[];
  /** The file that plays of each track. Never in one chart with `files`. */
  recordings: QualityCounted | null;
  /** All files that are there. */
  files: QualityCounted | null;
  authenticity: { kind: "lossless" | "lossy" | "unknown"; label: string; count: number; rows: QualityRow[] }[];
  compliance: QualityRow[];
  tiers: QualityRow[];
  analysis: { tracks: number; analyzed: number; not_analyzed: number; failed: number; scanning: boolean } | null;
  repairs: LibraryRepair[];
}

// --- the server's pages ------------------------------------------------------------------------------------------------

/** One part of a page, with its own state, so one that can't be read doesn't take the others with it. */
export interface InsightsSection<T> {
  status: "ok" | "empty" | "stale" | "unavailable" | "not_allowed";
  message: string | null;
  as_of: ISODateTime | null;
  /** There with `ok` and `stale` only. */
  data: T | null;
}

export interface InsightsPageBase {
  period: Span;
  comparison: Span | null;
}

export type Scope = "own" | "everyone";
/** Answers of the query engine under the names a section gives them. */
type Answers<K extends string> = Record<K, InsightsResult>;

export interface StorageRoom {
  kind: "disk" | "location";
  names: string[];
  location_ids: UUID[];
  limit_bytes: number;
  used_bytes: number;
  free_bytes: number;
  percent: number;
  growth_per_day: number | null;
  measured_days: number;
  measured_since: string | null;
  full_on: string | null;
  note: "too_few_days" | "not_growing" | "far" | "full" | null;
  near: boolean;
}

export interface StoragePage extends InsightsPageBase {
  now: InsightsSection<Answers<"by_category" | "by_backend" | "by_provider" | "by_location"> & { measured_on: string }>;
  copies: InsightsSection<{
    replicated: { files: number; copies: number; bytes: number; copies_without_size: number };
    duplicates: { groups: number; files: number; bytes: number };
  }>;
  growth: InsightsSection<Answers<"total" | "over_time" | "by_category" | "by_location">>;
  capacity: InsightsSection<StorageRoom[]>;
  database: InsightsSection<{ bytes: number; parts: { key: string; label: string; bytes: number }[] }>;
}

export interface MeasurementLimit {
  code: string;
  message: string;
  /** How much of the data it concerns, when that is known. */
  percent: number | null;
}

export type Conversions = Answers<"total" | "over_time" | "by_codec" | "by_kind">;

export interface BandwidthPage extends InsightsPageBase {
  traffic: InsightsSection<Answers<"total" | "shares" | "over_time" | "by_way_over_time">>;
  breakdown: InsightsSection<Answers<"by_delivery" | "by_network" | "by_media" | "by_purpose">>;
  places: InsightsSection<Answers<"by_provider" | "by_location" | "by_backend">>;
  people: InsightsSection<Answers<"by_person" | "by_device">>;
  cache: InsightsSection<Answers<"total" | "over_time">>;
  playback: InsightsSection<Answers<"total" | "over_time" | "by_client" | "by_delivery" | "by_network" | "by_error">>;
  conversions: InsightsSection<Conversions>;
  requests: InsightsSection<Answers<"total" | "by_media" | "by_delivery">>;
  limits: InsightsSection<MeasurementLimit[]>;
}

export interface ProviderAccount {
  id: UUID;
  name: string;
  backend: string;
  currency: string | null;
  /** `manual`, `preset` or null (none set). */
  prices: string | null;
  billing_period: { start: string; end: string };
  /** So far, to the end of the period at the same pace, and typed in from the bill: never added up. */
  estimated: number | null;
  projected: number | null;
  billed: number | null;
  earlier: { period_start: string; period_end: string; estimated: number | null; billed: number; currency: string | null }[];
}

export type LimitKind = "budget" | "copies" | "background_requests" | "monthly_cost" | "daily_downloads" | "transfer" | "requests" | "cache_hit_rate";

export interface StorageLimit {
  kind: LimitKind | (string & {});
  unit: "money" | "bytes" | "count" | "percent";
  scope: "installation" | "provider" | "location" | "person";
  scope_id: UUID | null;
  name: string | null;
  limit: number;
  /** null: not known here, or not yet. */
  used: number | null;
  percent: number | null;
  currency: string | null;
  period: { start: string; end: string } | null;
  basis: "measured" | "estimated";
  stopped: boolean;
}

export interface CurrencyCosts extends Answers<"total" | "over_time" | "by_category" | "by_provider" | "by_location"> {
  currency: string;
}

/** What a module says a provider charged. Sonara didn't check it, so it's never added to its own numbers. */
export interface ReportedCharge {
  module_id: string;
  module_name: string;
  key: string;
  label: string;
  /** The provider's id. */
  provider: UUID;
  from: string;
  to: string;
  amount: number;
  currency: string;
  /** False: the period isn't billed yet. */
  final: boolean;
  computed_at: ISODateTime;
}

export interface CostsPage extends InsightsPageBase {
  estimates: InsightsSection<{ notice: string; currencies: CurrencyCosts[] }>;
  accounts: InsightsSection<ProviderAccount[]>;
  usage: InsightsSection<Answers<"total" | "over_time" | "by_provider" | "by_location">>;
  limits: InsightsSection<{ notice: string; warns_at: number[]; suspends_at: number | null; items: StorageLimit[] }>;
}

export interface OptimizationPage {
  report: InsightsSection<OptimizationReport>;
}

export interface AcquisitionPage extends InsightsPageBase {
  scope: Scope;
  downloads: InsightsSection<Answers<"total" | "details" | "over_time">>;
  sources: InsightsSection<Answers<"by_provider" | "by_module" | "by_origin">>;
  failures: InsightsSection<Answers<"by_reason" | "by_provider">>;
  formats: InsightsSection<Answers<"by_quality" | "by_codec" | "by_media">>;
  /** Now, whatever the period. `waiting_to_retry` is part of `queued`. */
  pending: InsightsSection<{ queued: number; running: number; awaiting_approval: number; paused: number; waiting_to_retry: number }>;
  upgrades: InsightsSection<{ downloads: InsightsResult; taken: number; refused: number; failed: number; open: number; decided: number; success_rate: number | null }>;
  matching: InsightsSection<{ reviewed: number; suggestion_taken: number; other_track_chosen: number; refused: number; accuracy: number | null; needed: number }>;
  unplayed: InsightsSection<{ tracks: number; never_played: number; percent: number }>;
  earlier: InsightsSection<{ files: number; bytes: number; first_at: ISODateTime; last_at: ISODateTime }>;
}

export interface AutomationRun {
  id: UUID;
  workflow_id: UUID;
  workflow: string;
  state: string;
  reason: string | null;
  started_by: string;
  test: boolean;
  started_at: ISODateTime | null;
  finished_at: ISODateTime | null;
  running_ms: number;
}

export interface AutomationPage extends InsightsPageBase {
  scope: Scope;
  runs: InsightsSection<Answers<"total" | "times" | "over_time" | "by_trigger">>;
  workflows: InsightsSection<Answers<"most_runs" | "most_failures">>;
  steps: InsightsSection<{
    by_step: InsightsResult | null;
    by_error: InsightsResult | null;
    failing: { node: string; label: string; steps: number; failed: number; failure_rate: number }[] | null;
  }>;
  recent: InsightsSection<AutomationRun[]>;
  effects: InsightsSection<{
    downloads: number;
    downloads_completed: number;
    downloads_failed: number;
    downloaded_bytes: number;
    storage_jobs: number;
    storage_files: number;
    storage_bytes: number;
    quality_jobs: number;
  }>;
}

export interface ServerPart {
  key: string;
  label: string;
  status: "ok" | "degraded" | "down";
  detail: string | null;
  latency_ms: number | null;
  last_heartbeat_at: ISODateTime | null;
}

export interface ServerPage extends InsightsPageBase {
  health: InsightsSection<ServerPart[]>;
  streams: InsightsSection<Answers<"total" | "over_time" | "by_scope"> & { now: { streams: number; remote: number } | null }>;
  conversions: InsightsSection<Conversions>;
  tasks: InsightsSection<Answers<"total" | "over_time" | "by_task" | "slowest"> & { failing_now: { task: string; label: string; last_run_at: ISODateTime | null }[] }>;
  queues: InsightsSection<Answers<"by_queue" | "over_time"> & { now: { queue: string; label: string; waiting: number }[] }>;
  caches: InsightsSection<{ key: string; label: string; files: number; bytes: number; limit_bytes: number; percent: number | null; enabled: boolean }[]>;
  /** Phase 44: pictures of the Visualizer that failed, were too slow or got lost. */
  visualizer: InsightsSection<Answers<"total" | "over_time" | "by_drawing" | "by_client">>;
}

export interface DeviceUse {
  /** Its id in the rows of the dataset `devices`. */
  key: string;
  name: string;
  type: string | null;
  group: string | null;
  /** There for devices that can still be renamed, grouped or removed. */
  device_id: UUID | null;
  app: string | null;
  app_version: string | null;
  last_active_at: ISODateTime | null;
  hidden: boolean;
  quality: string | null;
  remote_quality: string | null;
  plays: number;
  listened_ms: number;
  mostly: "lossless" | "lossy" | "transcoded" | null;
  converted_plays: number | null;
  plays_with_quality: number;
}

export interface DevicesPage extends InsightsPageBase {
  devices: InsightsSection<{ items: DeviceUse[]; more: number; sign_ins: { key: string; name: string; app: string | null; last_used_at: ISODateTime | null }[] }>;
  listening: InsightsSection<Answers<"total" | "over_time" | "by_device" | "by_type" | "by_group" | "by_quality" | "by_source" | "by_network">>;
  traffic: InsightsSection<Answers<"total" | "over_time" | "by_device" | "by_type" | "by_media">>;
  limits: InsightsSection<MeasurementLimit[]>;
}

/** The pages one request answers, by the last part of their address. */
export interface PeriodPages {
  storage: StoragePage;
  bandwidth: BandwidthPage;
  costs: CostsPage;
  acquisition: AcquisitionPage;
  automation: AutomationPage;
  server: ServerPage;
  devices: DevicesPage;
}

export type CheckStarted = { job: InsightsJob };

// --- your data -------------------------------------------------------------------------------------------------------------------

/** Something about a person's numbers that is checked every week (`GET /insights/data`). */
export interface NumbersCheck {
  key: string;
  label: string;
  /** What it is about and what can be done. */
  means: string;
  /** `repaired`: it was wrong and is right now. `found`: the person decides. */
  state: "unchecked" | "good" | "repaired" | "found";
  text: string | null;
  looked_at: number | null;
  found: number | null;
  repaired: number | null;
  /** Which days, months or hours, at most 20 of each. */
  details: {
    days?: string[];
    months?: string[];
    hours?: { day: string; hour: number; plays: number }[];
    why?: Record<string, number>;
    median_ms?: number;
    most_ms?: number;
  };
  /** Opens these plays in the history. */
  drill: FilterNode | null;
  checked_at: string | null;
  found_at: string | null;
}

/** Of `total` plays `known` say this about themselves; `since`: the first month in which one did. */
export interface KnownField {
  key: string;
  label: string;
  known: number;
  total: number;
  since: string | null;
  months: { month: string; known: number; total: number }[];
}

export interface YourData {
  checks: NumbersCheck[];
  checked_at: string | null;
  /** The check or the recount that is running now. */
  job: InsightsJob | null;
  timezone: string;
  calculation_version: number;
  coverage: { total: number; fields: KnownField[] };
  /** `summarized_before`: plays of earlier days are only there as sums. `details_before`: devices, pauses and jumps of earlier plays aren't kept. */
  kept: { summarized_before: string | null; details_before: string | null };
}
