/**
 * Sonara Quality (Phase 36), QX: the client of the Quality center's overview, quality history (and its exports) and
 * the comparison, with what the pages compute themselves: metric labels, level-matching gains, switching between
 * assets at the same moment of the music, and the blind test. Query keys live under `["quality"]`, the overview's
 * under `qualityKeys.overview`, so the `quality` channel's live updates refresh them. Not desktop-synced; no `next/*`
 * imports.
 */
import { api, API_BASE } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { qualityKeys, qualityQuery } from "./api";
import type { Compliance, QualityFact, QualityJob, QualityJobKind, QualityWaitingFor, TierKind } from "./types";

const enc = encodeURIComponent;

// --- overview ---------------------------------------------------------------------------------------------------

export const METRIC_KEYS = [
  "analyzed",
  "awaiting_analysis",
  "preferred_compliance",
  "acceptable_compliance",
  "temporary_fallbacks",
  "suspected_transcodes",
  "integrity_failures",
  "available_upgrades",
  "active_upgrades",
  "backup_bytes",
  "estimated_savings_bytes",
] as const;
export type MetricKey = (typeof METRIC_KEYS)[number];

/** The parts of Quality the overview and the comparison read (`overview.parts()` on the server). */
export type QualityFeature = "analysis" | "integrity" | "spectrogram" | "profiles" | "evaluator" | "upgrades" | "lifecycle" | "backups" | "preference" | "optimization" | "streaming";

export interface Metric {
  available: boolean;
  value: number | null;
  /** Why it isn't available: its part isn't built on this server, or hasn't computed it yet. */
  reason?: "not_built" | "not_computed" | null;
  feature?: QualityFeature | null;
  estimated?: boolean | null;
  /** The storage estimate is of the whole library, whatever the filters. */
  unfiltered?: boolean | null;
  total?: number | null;
  not_assessable?: number | null;
  failed?: number | null;
  likely?: number | null;
  possible?: number | null;
  waiting_for_approval?: number | null;
  scope?: "all" | "yours" | null;
  count?: number | null;
  protected_bytes?: number | null;
}

export interface NamedOption {
  id: UUID;
  name: string;
  provider?: string | null;
}

export interface QualityOverview {
  metrics: Record<MetricKey, Metric>;
  filters: Partial<Record<OverviewFilterKey, string>>;
  parts: Record<QualityFeature, boolean>;
  recordings: number;
  compliance: (Record<Compliance, number> & { unassessed: number }) | null;
  formats: { codec: string; lossless: boolean; count: number }[];
  options: { library_roots: NamedOption[]; collections: NamedOption[]; locations: NamedOption[]; tier_kinds: TierKind[] };
}

export const OVERVIEW_FILTER_KEYS = ["library_root_id", "artist_id", "album_id", "collection_id", "codec", "tier_kind", "location_id"] as const;
export type OverviewFilterKey = (typeof OVERVIEW_FILTER_KEYS)[number];
export type OverviewFilters = Partial<Record<OverviewFilterKey, string>>;

/** The filters in a URL's query (unknown keys and empty values left out). */
export function overviewFiltersFrom(params: { get(name: string): string | null }): OverviewFilters {
  const out: OverviewFilters = {};
  for (const key of OVERVIEW_FILTER_KEYS) {
    const value = params.get(key)?.trim();
    if (value) out[key] = value.slice(0, 64);
  }
  return out;
}

export interface MetricInfo {
  label: string;
  /** What the number is, in a sentence. */
  help: string;
  unit: "count" | "bytes";
  /** The Quality center page that lists these (linked only when that page works). */
  section?: "analysis-queue" | "fallbacks" | "suspected-transcodes" | "corrupted" | "upgrades" | "backups" | "storage" | "history" | "audio-health";
}

export const METRICS: Record<MetricKey, MetricInfo> = {
  analyzed: { label: "Recordings analyzed", help: "Recordings whose playing file has a current analysis.", unit: "count", section: "audio-health" },
  awaiting_analysis: { label: "Awaiting analysis", help: "Recordings never analyzed, or whose file changed since.", unit: "count", section: "analysis-queue" },
  preferred_compliance: { label: "Preferred quality", help: "Recordings that meet their profile’s preferred tier.", unit: "count" },
  acceptable_compliance: { label: "Acceptable quality", help: "Recordings at an acceptable tier of their profile.", unit: "count" },
  temporary_fallbacks: { label: "Temporary fallbacks", help: "Recordings kept at a temporary tier until something better is found.", unit: "count", section: "fallbacks" },
  suspected_transcodes: { label: "Suspected transcodes", help: "Files whose analysis suggests a lossy origin. A heuristic, never proof.", unit: "count", section: "suspected-transcodes" },
  integrity_failures: { label: "Integrity failures", help: "Files whose last verification failed (a file that couldn’t be read isn’t counted).", unit: "count", section: "corrupted" },
  available_upgrades: { label: "Available upgrades", help: "Recordings with a better version found.", unit: "count", section: "upgrades" },
  active_upgrades: { label: "Active upgrade jobs", help: "Upgrades running or waiting.", unit: "count", section: "history" },
  backup_bytes: { label: "Backup storage", help: "Space used by backups of replaced audio.", unit: "bytes", section: "backups" },
  estimated_savings_bytes: { label: "Estimated savings", help: "Space Storage Optimization estimates it could free. An estimate, never a promise.", unit: "bytes", section: "storage" },
};

/** What each part of Quality is called in "not available" notes. */
export const FEATURE_LABELS: Record<QualityFeature, string> = {
  analysis: "Audio analysis",
  integrity: "Integrity verification",
  spectrogram: "Spectrograms",
  profiles: "Quality profiles",
  evaluator: "Quality profiles",
  upgrades: "Upgrade discovery",
  lifecycle: "The upgrade pipeline",
  backups: "Backups of replaced audio",
  preference: "Choosing the preferred asset",
  optimization: "Storage optimization",
  streaming: "Playing a specific asset",
};

/** The line under a metric that has no number: never a zero. */
export function unavailableNote(metric: Pick<Metric, "reason" | "feature">): string {
  if (metric.reason === "not_computed") return "Not computed yet.";
  const feature = metric.feature ? FEATURE_LABELS[metric.feature] : "This part of Quality";
  return `${feature} isn’t available on this server yet.`;
}

/** A share as a whole percentage ("62 %"), or null without a total. */
export function percent(value: number | null | undefined, total: number | null | undefined): string | null {
  if (value === null || value === undefined || !total) return null;
  return `${Math.round((value / total) * 100)} %`;
}

export const COMPLIANCE_LABELS: Record<Compliance | "unassessed", string> = {
  preferred: "Preferred",
  acceptable: "Acceptable",
  temporary: "Temporary",
  below_minimum: "Below minimum",
  not_assessable: "Not assessable",
  unavailable: "Unavailable",
  no_profile: "No profile",
  unassessed: "Not assessed yet",
};

export const TIER_KIND_LABELS: Record<TierKind, string> = {
  preferred: "Preferred",
  acceptable: "Acceptable",
  temporary: "Temporary",
  emergency: "Emergency",
  rejected: "Rejected",
};

// --- jobs (the lists' wording) -----------------------------------------------------------------------------------

export const JOB_KIND_LABELS: Record<QualityJobKind, string> = {
  analyze: "Analysis",
  analyze_scan: "Library analysis",
  verify: "Integrity check",
  verify_scan: "Library integrity check",
  spectrogram: "Spectrogram",
  classify: "Quality assessment",
  search: "Upgrade search",
  upgrade: "Upgrade",
  rollback: "Rollback",
  backup: "Backup",
  backup_verify: "Backup check",
  backup_cleanup: "Backup cleanup",
  variant_refresh: "Playback variants",
  optimize_preview: "Storage optimization preview",
  report: "Report",
};

const WAITING_LABELS: Record<QualityWaitingFor, string> = {
  approval: "Waiting for approval",
  backup_location: "Waiting for a backup location",
  backup_capacity: "Waiting for backup space",
  storage: "Waiting for storage",
  window: "Waiting for its time window",
  budget: "Waiting for the daily budget",
  acquisition: "Waiting for the download",
};

/** Where a job is, in words: "Waiting for approval", "Running · 40 %", "Queued" … */
export function jobStatusText(job: Pick<QualityJob, "state" | "waiting_for" | "progress" | "step">): string {
  if (job.state === "waiting" && job.waiting_for) return WAITING_LABELS[job.waiting_for];
  if (job.state === "ready") return "Ready to confirm";
  if (job.state === "running" || job.state === "pausing") {
    const step = job.step ? job.step.replace(/_/g, " ") : null;
    const progress = typeof job.progress === "number" ? `${Math.round(job.progress * 100)} %` : null;
    return ["Running", step, progress].filter(Boolean).join(" · ");
  }
  return job.state.charAt(0).toUpperCase() + job.state.slice(1);
}

// --- history ----------------------------------------------------------------------------------------------------

export const HISTORY_ACTIONS = [
  "analysis_completed",
  "analysis_failed",
  "classified",
  "integrity_verified",
  "integrity_failed",
  "authenticity_overridden",
  "fallback_accepted",
  "fallback_approved",
  "upgrade_requested",
  "upgrade_discovered",
  "upgrade_approved",
  "upgrade_rejected",
  "upgrade_started",
  "upgrade_failed",
  "upgrade_cancelled",
  "asset_attached",
  "asset_replaced",
  "asset_retired",
  "asset_restored",
  "backup_created",
  "backup_verified",
  "backup_failed",
  "backup_expired",
  "backup_deleted",
  "rollback_completed",
  "rollback_failed",
  "preference_changed",
  "mastering_pinned",
  "monitoring_changed",
  "profile_created",
  "profile_changed",
  "profile_deleted",
  "profile_assigned",
  "variant_regenerated",
] as const;
export type HistoryAction = (typeof HISTORY_ACTIONS)[number];

export const ACTION_LABELS: Record<HistoryAction, string> = {
  analysis_completed: "Analyzed",
  analysis_failed: "Analysis failed",
  classified: "Quality tier changed",
  integrity_verified: "Integrity verified",
  integrity_failed: "Integrity check failed",
  authenticity_overridden: "Authenticity set by hand",
  fallback_accepted: "Fallback accepted",
  fallback_approved: "Temporary fallback approved",
  upgrade_requested: "Upgrade requested",
  upgrade_discovered: "Upgrade found",
  upgrade_approved: "Upgrade approved",
  upgrade_rejected: "Upgrade rejected",
  upgrade_started: "Upgrade started",
  upgrade_failed: "Upgrade failed",
  upgrade_cancelled: "Upgrade cancelled",
  asset_attached: "Asset added",
  asset_replaced: "Asset replaced",
  asset_retired: "Asset retired",
  asset_restored: "Asset restored",
  backup_created: "Backup created",
  backup_verified: "Backup verified",
  backup_failed: "Backup failed",
  backup_expired: "Backup expired",
  backup_deleted: "Backup deleted",
  rollback_completed: "Rolled back",
  rollback_failed: "Rollback failed",
  preference_changed: "Preferred asset changed",
  mastering_pinned: "Mastering pinned",
  monitoring_changed: "Upgrade monitoring changed",
  profile_created: "Profile created",
  profile_changed: "Profile changed",
  profile_deleted: "Profile deleted",
  profile_assigned: "Profile assigned",
  variant_regenerated: "Playback variants refreshed",
};

export function actionLabel(action: string): string {
  return (ACTION_LABELS as Record<string, string>)[action] ?? action.replace(/_/g, " ");
}

/** The history filter's groups (each a set of actions; "upgrades" is the Upgrade History page's own view). */
export const ACTION_GROUPS = [
  { key: "upgrades", label: "Upgrades and replacements", actions: ["upgrade_requested", "upgrade_discovered", "upgrade_approved", "upgrade_rejected", "upgrade_started", "upgrade_failed", "upgrade_cancelled", "asset_attached", "asset_replaced"] },
  { key: "rollbacks", label: "Rollbacks and preferred assets", actions: ["rollback_completed", "rollback_failed", "asset_retired", "asset_restored", "preference_changed", "mastering_pinned"] },
  { key: "backups", label: "Backups", actions: ["backup_created", "backup_verified", "backup_failed", "backup_expired", "backup_deleted"] },
  { key: "analysis", label: "Analysis and integrity", actions: ["analysis_completed", "analysis_failed", "integrity_verified", "integrity_failed", "authenticity_overridden", "classified"] },
  { key: "fallbacks", label: "Fallbacks and monitoring", actions: ["fallback_accepted", "fallback_approved", "monitoring_changed"] },
  { key: "profiles", label: "Profile changes", actions: ["profile_created", "profile_changed", "profile_deleted", "profile_assigned"] },
  { key: "variants", label: "Playback variants", actions: ["variant_regenerated"] },
] as const satisfies readonly { key: string; label: string; actions: readonly HistoryAction[] }[];
export type ActionGroup = (typeof ACTION_GROUPS)[number]["key"];

export const HISTORY_OUTCOMES = ["ok", "failed", "cancelled", "skipped", "pending"] as const;
export type HistoryOutcome = (typeof HISTORY_OUTCOMES)[number];
export const OUTCOME_LABELS: Record<HistoryOutcome, string> = { ok: "Done", failed: "Failed", cancelled: "Cancelled", skipped: "Skipped", pending: "Pending" };

export interface HistoryActor {
  kind: "sonara" | "you" | "person";
  id?: UUID | null;
  name?: string | null;
}

/** A compact quality description (`before` / `after`). */
export interface HistorySummary {
  codec?: string | null;
  codec_profile?: string | null;
  bitrate_kbps?: number | null;
  sample_rate_hz?: number | null;
  bit_depth?: number | null;
  lossless?: boolean | null;
  tier?: string | { key?: string; label?: string } | null;
  tier_key?: string | null;
  [key: string]: unknown;
}

export interface HistoryEntry {
  id: UUID;
  created_at: string;
  action: HistoryAction | string;
  outcome: HistoryOutcome | string;
  verified: boolean;
  count: number;
  track_id: UUID | null;
  track_title: string | null;
  artist_name: string | null;
  audio_file_id: UUID | null;
  actor: HistoryActor;
  origin: ({ kind: string } & Record<string, unknown>) | null;
  before: HistorySummary | null;
  after: HistorySummary | null;
  details: Record<string, unknown>;
}

export interface HistoryPage {
  items: HistoryEntry[];
  next_cursor: string | null;
}

export interface HistoryFilters {
  track_id?: UUID;
  action?: readonly string[];
  actor_id?: UUID;
  outcome?: HistoryOutcome;
  verified?: boolean;
  /** ISO date-times; `until` is exclusive. */
  since?: string;
  until?: string;
}

/** The Upgrade History page's choices, as kept in its URL. */
export interface HistoryView {
  group?: ActionGroup;
  outcome?: HistoryOutcome;
  verified?: boolean;
  /** Local calendar days (YYYY-MM-DD), both included. */
  from?: string;
  to?: string;
  mine?: boolean;
  track?: UUID;
}

const DAY = /^\d{4}-\d{2}-\d{2}$/;

export function historyViewFrom(params: { get(name: string): string | null }): HistoryView {
  const view: HistoryView = {};
  const group = params.get("group");
  if (group && ACTION_GROUPS.some((g) => g.key === group)) view.group = group as ActionGroup;
  const outcome = params.get("outcome");
  if (outcome && (HISTORY_OUTCOMES as readonly string[]).includes(outcome)) view.outcome = outcome as HistoryOutcome;
  if (params.get("verified") === "true") view.verified = true;
  if (params.get("mine") === "true") view.mine = true;
  for (const key of ["from", "to"] as const) {
    const day = params.get(key);
    if (day && DAY.test(day)) view[key] = day;
  }
  const track = params.get("track")?.trim();
  if (track) view.track = track.slice(0, 64);
  return view;
}

function startOfDay(day: string, addDays = 0): string {
  const [y, m, d] = day.split("-").map(Number);
  return new Date(y, m - 1, d + addDays).toISOString();
}

/** The API's filters for a view (`to` includes the whole day: `until` is the next midnight, exclusive). */
export function historyFilters(view: HistoryView, userId: UUID | null | undefined): HistoryFilters {
  const filters: HistoryFilters = {};
  if (view.group) filters.action = ACTION_GROUPS.find((g) => g.key === view.group)?.actions ?? [];
  if (view.outcome) filters.outcome = view.outcome;
  if (view.verified) filters.verified = true;
  if (view.from) filters.since = startOfDay(view.from);
  if (view.to) filters.until = startOfDay(view.to, 1);
  if (view.mine && userId) filters.actor_id = userId;
  if (view.track) filters.track_id = view.track;
  return filters;
}

export function actorLabel(actor: HistoryActor): string {
  if (actor.kind === "sonara") return "Sonara";
  if (actor.kind === "you") return "You";
  return actor.name || "Someone";
}

export function originLabel(origin: HistoryEntry["origin"]): string | null {
  if (!origin) return null;
  if (origin.kind === "flow") return "a Sonara Flow workflow";
  if (origin.kind === "schedule") return "a schedule";
  if (origin.kind === "module") return "a module";
  if (origin.kind === "collection") return "Collections";
  return null;
}

function hz(value: number): string {
  const khz = value / 1000;
  return `${Number.isInteger(khz) ? khz : khz.toFixed(1)} kHz`;
}

/** "FLAC 24-bit / 96 kHz", "MP3 320 kbps" (+ the tier), or null when the summary says nothing. */
export function describeQuality(summary: HistorySummary | null | undefined): string | null {
  if (!summary) return null;
  const parts: string[] = [];
  if (summary.codec) parts.push(String(summary.codec).toUpperCase());
  if (summary.lossless) {
    const detail = [summary.bit_depth ? `${summary.bit_depth}-bit` : null, summary.sample_rate_hz ? hz(summary.sample_rate_hz) : null].filter(Boolean).join(" / ");
    if (detail) parts.push(detail);
  } else if (summary.bitrate_kbps) {
    parts.push(`${summary.bitrate_kbps} kbps`);
  }
  const tier = typeof summary.tier === "object" && summary.tier ? (summary.tier.label ?? summary.tier.key) : (summary.tier ?? summary.tier_key);
  if (tier) parts.push(`(${String(tier)})`);
  return parts.length ? parts.join(" ") : null;
}

/** "MP3 320 kbps → FLAC 16-bit / 44.1 kHz", one side alone, or null. */
export function describeChange(entry: Pick<HistoryEntry, "before" | "after">): string | null {
  const before = describeQuality(entry.before);
  const after = describeQuality(entry.after);
  if (before && after) return `${before} → ${after}`;
  return after ?? before;
}

// --- comparison -------------------------------------------------------------------------------------------------

export const COMPARE_DIMENSIONS = ["identity", "mastering", "codec", "bitrate", "sample_rate", "bit_depth", "channel_layout", "duration", "size", "provenance", "integrity", "loudness", "spectrogram", "tier", "storage"] as const;
export type CompareDimension = (typeof COMPARE_DIMENSIONS)[number];
export const MAX_COMPARE = 6;

type F<T> = QualityFact<T>;

export interface StorageCopy {
  kind: "library" | "primary" | "secondary" | "backup" | "replica" | "archive" | string;
  state: string;
  protected: boolean;
  provider_kind: string | null;
  health: string | null;
  playback_allowed: boolean | null;
  location_id?: UUID | null;
  location?: string | null;
}

export interface TierInfo {
  key: string;
  label: string;
  rank: number;
  kind: TierKind;
}

export interface CompareAsset {
  audio_file_id: UUID;
  track_id: UUID;
  status: "present" | "missing" | "unreadable" | "retired" | string;
  primary: boolean;
  preferred: boolean;
  playable: boolean;
  identity: { title: string; artists: string[]; album: string | null; isrc: string | null; version_types: { slug: string; name: string }[]; same_recording: boolean };
  mastering: { state: "reference" | "similar" | "different" | "unknown"; basis?: string | null; loudness_lu?: number; range_lu?: number; peak_db?: number; pinned: string | null };
  codec: { codec: F<string>; codec_profile: F<string>; container: F<string>; encoder: F<string>; lossless: F<boolean>; lossless_basis: string | null; verified_lossless: boolean };
  bitrate: { bitrate_kbps: F<number>; bitrate_mode: F<string> };
  sample_rate: { sample_rate_hz: F<number> };
  bit_depth: { bit_depth: F<number>; effective_bit_depth: F<number> };
  channel_layout: { channels: F<number>; channel_layout: F<string> };
  duration: { duration_ms: F<number>; leading_silence_ms: number | null };
  size: { size_bytes: F<number> };
  provenance: { source: string | null; acquired_at: string | null; added_at: string | null; authenticity: F<string>; analysis_current: boolean };
  integrity: { available: boolean; status: string; level: string | null; checked_at: string | null };
  loudness: { integrated_lufs: F<number>; loudness_range_lu: F<number>; true_peak_dbtp: F<number>; source: LevelSource | null; level_lufs: number | null; gain_db: number | null; sources: LevelSource[] };
  spectrogram: { available: boolean; cutoff_hz: F<number>; summary: string | null };
  tier:
    | { available: false; reason: "not_built" }
    | { available: true; profile: { id: UUID; name: string | null; source: string | null; shared: boolean } | null; tier: TierInfo | null; desired: TierInfo | null; compliance: Compliance; reasons?: string[] };
  storage: { copies: StorageCopy[] };
}

export type LevelSource = "quality_analysis" | "feature_analysis";

export interface Comparison {
  assets: CompareAsset[];
  reference_audio_file_id: UUID;
  same_recording: boolean;
  track_ids: UUID[];
  level_match_lufs: number | null;
  level_match_source: LevelSource | null;
  playback: { available: boolean; reason: "not_built" | "no_permission" | null };
  preference: { available: boolean; allowed: boolean };
  parts: Record<QualityFeature, boolean>;
}

/** What to compare: a recording's own assets, or chosen assets (2-6). */
export type CompareTarget = { track: UUID } | { assets: UUID[] };

/** The target in a URL's query (`?track=` or `?asset=a&asset=b`), or null. */
export function compareTargetFrom(params: { get(name: string): string | null; getAll(name: string): string[] }): CompareTarget | null {
  const assets = [...new Set(params.getAll("asset").map((a) => a.trim()).filter(Boolean))].slice(0, MAX_COMPARE);
  if (assets.length >= 2) return { assets };
  const track = params.get("track")?.trim();
  return track ? { track } : null;
}

export function compareHref(target: CompareTarget): string {
  return "track" in target ? `/quality/compare?track=${enc(target.track)}` : `/quality/compare${qualityQuery({ asset: target.assets })}`;
}

/** An asset in a few words ("FLAC 24-bit / 96 kHz", "MP3 320 kbps"), from its facts. */
export function assetSummary(asset: Pick<CompareAsset, "codec" | "bitrate" | "sample_rate" | "bit_depth">): string {
  return (
    describeQuality({
      codec: asset.codec.codec.value,
      lossless: asset.codec.lossless.value,
      bitrate_kbps: asset.bitrate.bitrate_kbps.value,
      sample_rate_hz: asset.sample_rate.sample_rate_hz.value,
      bit_depth: asset.bit_depth.bit_depth.value,
    }) ?? "Unknown format"
  );
}

/** The letter people know an asset by on the page (A, B, C …). */
export function assetLetter(index: number): string {
  return String.fromCharCode(65 + index);
}

/** Linear gain of a level in decibels. */
export function dbToGain(db: number): number {
  return 10 ** (db / 20);
}

/**
 * The gain each asset plays at: level-matched, every asset turned down to the quietest one's integrated loudness
 * (the server's `gain_db`, never above 0 dB); 1 (as recorded) when matching is off or an asset has no measurement.
 */
export function levelGains(assets: readonly Pick<CompareAsset, "audio_file_id" | "loudness">[], matched: boolean): Record<UUID, number> {
  const out: Record<UUID, number> = {};
  for (const asset of assets) {
    const db = asset.loudness.gain_db;
    out[asset.audio_file_id] = matched && typeof db === "number" ? dbToGain(Math.min(0, db)) : 1;
  }
  return out;
}

/** Whether every asset can be level-matched (the server found one loudness source they all have). */
export function canLevelMatch(comparison: Pick<Comparison, "level_match_lufs" | "assets">): boolean {
  return comparison.level_match_lufs !== null && comparison.assets.every((a) => typeof a.loudness.gain_db === "number");
}

/** "−4.1 dB" (typographic minus), "0 dB". */
export function formatDb(db: number): string {
  const rounded = Math.round(db * 10) / 10;
  if (rounded === 0) return "0 dB";
  return `${rounded < 0 ? "−" : "+"}${Math.abs(rounded).toFixed(1)} dB`;
}

/**
 * The position to continue at when switching from one asset to another, so the music doesn't jump: the same moment
 * of the music, allowing for a different amount of silence before it starts (measured by analysis; none known: 0).
 */
export function switchPosition(seconds: number, from: Pick<CompareAsset, "duration">, to: Pick<CompareAsset, "duration">): number {
  const lead = (a: Pick<CompareAsset, "duration">) => (a.duration.leading_silence_ms ?? 0) / 1000;
  const position = seconds - lead(from) + lead(to);
  const end = to.duration.duration_ms.value ? to.duration.duration_ms.value / 1000 : Number.POSITIVE_INFINITY;
  return Math.max(0, Math.min(position, end));
}

// --- the blind test ---------------------------------------------------------------------------------------------

export type BlindChoice = "X" | "Y" | "same";

export interface BlindRound {
  /** Which asset was X and which Y. */
  x: UUID;
  y: UUID;
  choice: BlindChoice;
}

export interface BlindState {
  phase: "off" | "listening" | "revealed";
  /** The two assets under test. */
  pair: [UUID, UUID] | null;
  x: UUID | null;
  y: UUID | null;
  choice: BlindChoice | null;
  rounds: BlindRound[];
}

export type BlindAction =
  | { type: "start"; pair: [UUID, UUID]; random: number }
  | { type: "choose"; choice: BlindChoice }
  | { type: "reveal" }
  | { type: "next"; random: number }
  | { type: "stop" };

export const BLIND_OFF: BlindState = { phase: "off", pair: null, x: null, y: null, choice: null, rounds: [] };

function assign(pair: [UUID, UUID], random: number): { x: UUID; y: UUID } {
  return random < 0.5 ? { x: pair[0], y: pair[1] } : { x: pair[1], y: pair[0] };
}

/** The blind test: two assets hidden as X and Y in a random order (`random` in [0, 1)); choose, reveal, repeat. */
export function blindReducer(state: BlindState, action: BlindAction): BlindState {
  switch (action.type) {
    case "start":
      if (action.pair[0] === action.pair[1]) return state;
      return { phase: "listening", pair: action.pair, ...assign(action.pair, action.random), choice: null, rounds: [] };
    case "choose":
      return state.phase === "listening" ? { ...state, choice: action.choice } : state;
    case "reveal":
      if (state.phase !== "listening" || !state.choice || !state.x || !state.y) return state;
      return { ...state, phase: "revealed", rounds: [...state.rounds, { x: state.x, y: state.y, choice: state.choice }] };
    case "next":
      if (state.phase !== "revealed" || !state.pair) return state;
      return { ...state, phase: "listening", ...assign(state.pair, action.random), choice: null };
    case "stop":
      return BLIND_OFF;
  }
}

/** Which asset a round's choice picked (null for "can't tell"). */
export function chosenAsset(round: Pick<BlindRound, "x" | "y" | "choice">): UUID | null {
  if (round.choice === "same") return null;
  return round.choice === "X" ? round.x : round.y;
}

/** Times each asset of the pair was preferred, and rounds where no difference was heard. */
export function blindTally(state: Pick<BlindState, "pair" | "rounds">): { picks: Record<UUID, number>; same: number; rounds: number } {
  const picks: Record<UUID, number> = {};
  for (const id of state.pair ?? []) picks[id] = 0;
  let same = 0;
  for (const round of state.rounds) {
    const id = chosenAsset(round);
    if (id === null) same += 1;
    else picks[id] = (picks[id] ?? 0) + 1;
  }
  return { picks, same, rounds: state.rounds.length };
}

// --- client -----------------------------------------------------------------------------------------------------

export const experienceApi = {
  overview: (filters: OverviewFilters = {}) => api.get<QualityOverview>(`/quality/overview${qualityQuery(filters)}`),
  history: (filters: HistoryFilters = {}, cursor?: string | null, limit = 50) => api.get<HistoryPage>(`/quality/history${qualityQuery({ ...filters, cursor, limit })}`),
  trackHistory: (trackId: UUID, cursor?: string | null, limit = 20) => api.get<HistoryPage>(`/tracks/${enc(trackId)}/quality/history${qualityQuery({ cursor, limit })}`),
  compare: (target: CompareTarget) => api.get<Comparison>(`/quality/compare${qualityQuery("track" in target ? { track_id: target.track } : { audio_file_id: target.assets })}`),
  /** QL's endpoint (`quality.manage`): play this asset first; null lets the ranking decide. */
  setPreferred: (trackId: UUID, audioFileId: UUID | null) => api.put<unknown>(`/tracks/${enc(trackId)}/preferred-audio-file`, { audio_file_id: audioFileId }),
};

/** The download link of the filtered history (a streamed file; the browser sends the session cookie). */
export function exportUrl(format: "csv" | "json", filters: HistoryFilters = {}): string {
  return `${API_BASE}/quality/history/export${qualityQuery({ format, ...filters })}`;
}

/** One asset's stream (QS: `quality.use` + `library.stream`), for the comparison's player. */
export function assetStreamUrl(audioFileId: UUID): string {
  return `${API_BASE}/audio-files/${enc(audioFileId)}/stream`;
}

/** A spectrogram: an image (an object URL the caller revokes) or the job still rendering it. */
export type SpectrogramResult = { kind: "image"; url: string } | { kind: "rendering"; jobId: UUID | null };

/** QA's `GET /audio-files/{id}/spectrogram`: a PNG when cached, else 202 with the job rendering it. */
export async function fetchSpectrogram(audioFileId: UUID, signal?: AbortSignal): Promise<SpectrogramResult> {
  const response = await fetch(`${API_BASE}/audio-files/${enc(audioFileId)}/spectrogram?width=1200&height=300`, { credentials: "same-origin", cache: "no-store", signal });
  if (response.status === 202) {
    const body = (await response.json().catch(() => null)) as { job?: { id?: UUID } } | null;
    return { kind: "rendering", jobId: body?.job?.id ?? null };
  }
  if (!response.ok || !(response.headers.get("Content-Type") ?? "").startsWith("image/")) {
    const body = (await response.json().catch(() => null)) as { error?: { message?: string } } | null;
    throw new Error(body?.error?.message ?? "The spectrogram couldn’t be loaded.");
  }
  return { kind: "image", url: URL.createObjectURL(await response.blob()) };
}

export const experienceKeys = {
  overview: (filters: OverviewFilters) => [...qualityKeys.overview, filters] as const,
  history: (filters: HistoryFilters) => ["quality", "history", filters] as const,
  /** Under the recording's key, so its live updates refresh it. */
  trackHistory: (trackId: UUID) => [...qualityKeys.track(trackId), "history"] as const,
  compare: (target: CompareTarget) => ["quality", "compare", target] as const,
  spectrogram: (audioFileId: UUID) => ["quality", "spectrogram", audioFileId] as const,
};
