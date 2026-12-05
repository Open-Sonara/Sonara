/**
 * Sonara Quality (Phase 36), QU: upgrade candidates, the watchlist, temporary fallbacks, the review queue and the
 * monitoring budget (docs/API.md, "Upgrades, watchlist and review"), with the labels the pages show. What a source
 * says about its file is a claim until the downloaded file is measured; the pages say so. Query keys sit under the
 * roots the real-time handler refreshes (`candidates`, `reviews`, `overview`, a recording's `track`). Not
 * desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { User, UUID } from "@/lib/api/types";
import { hasPermission } from "@/lib/auth/permissions";
import { qualityKeys, qualityQuery } from "./api";
import type { QualityJob, QualityJobAccepted, TierKind } from "./types";

const enc = encodeURIComponent;

export const CANDIDATE_SOURCES = ["provider", "inbox", "library", "duplicate", "module"] as const;
export type CandidateSource = (typeof CANDIDATE_SOURCES)[number];

export const CANDIDATE_STATES = ["found", "excluded", "requested", "staged", "verified", "review", "approved", "promoting", "promoted", "rejected", "failed", "expired"] as const;
export type CandidateState = (typeof CANDIDATE_STATES)[number];

export const REVIEW_REASONS = ["low_confidence", "version", "mastering_different", "mastering_unknown", "profile", "ask_before_fallback", "inbox"] as const;
export type ReviewReason = (typeof REVIEW_REASONS)[number];

export const WATCH_STATUSES = ["active", "paused", "satisfied", "stopped", "exhausted"] as const;
export type WatchStatus = (typeof WATCH_STATUSES)[number];

export const WATCH_REASONS = ["requested", "collection", "flow", "integrity", "suspected_transcode", "mastering", "temporary_fallback", "below_target"] as const;
export type WatchReason = (typeof WATCH_REASONS)[number];

export type Monitoring = "off" | "manual" | "auto";
export type ReviewDecision = "approve" | "reject" | "reject_permanently" | "keep_both" | "use_for_collection";

export interface TierRef {
  key: string;
  label: string;
  rank: number;
  kind: TierKind;
}

/** What a source claims about the file it would deliver (normalized; never measured). */
export interface CandidateClaims {
  codec?: string | null;
  codec_profile?: string | null;
  container?: string | null;
  bitrate_kbps?: number | null;
  sample_rate_hz?: number | null;
  bit_depth?: number | null;
  channels?: number | null;
  lossless?: boolean | null;
  size_bytes?: number | null;
  duration_ms?: number | null;
  format?: string | null;
  source?: string | null;
  provider?: string | null;
}

/** Identity first: the same recording or not, and whether it's the same mastering. */
export interface CandidateMatch {
  verdict?: "same" | "review" | "different";
  confidence?: number | null;
  mastering?: "same" | "different" | "unknown";
  method?: string;
  reasons?: string[];
}

/** The comparison with the current asset under the recording's effective profile. */
export interface CandidateImprovement {
  assessed?: boolean;
  eligible?: boolean;
  tier_steps?: number | null;
  requires_approval?: boolean;
  reasons?: string[];
  codes?: string[];
  tier?: TierRef | null;
  desired_tier?: TierRef | null;
  current_tier?: TierRef | null;
  fallback_mode?: string | null;
  shared?: boolean;
  review_reason?: ReviewReason | null;
  /** Significant under the profile's `significant_only` monitoring policy (enough tiers better, or a repair). */
  significant?: boolean;
  monitoring_policy?: string | null;
  mastering_preference_setting?: string | null;
  /** The profile's mastering preference applied to this candidate (absent: it changes nothing). */
  mastering_preference?: MasteringPreferenceNote;
}

export interface MasteringPreferenceNote {
  preference: "original" | "remastered";
  /** What the candidate is known to be (null: not known). */
  candidate: "original" | "remastered" | null;
  current: "original" | "remastered" | null;
  wanted: boolean | null;
  effect: "exclude" | "review" | "preferred" | "none";
  note: string;
}

export interface TrackRef {
  id: UUID;
  title: string;
  artist: string | null;
  primary_audio_file_id?: UUID | null;
}

export interface UpgradeCandidate {
  id: UUID;
  track_id: UUID;
  track: TrackRef | null;
  watch_id: UUID | null;
  source: CandidateSource;
  provider: string | null;
  source_key: string;
  url: string | null;
  title: string | null;
  claimed: CandidateClaims;
  match: CandidateMatch;
  measured: Record<string, unknown>;
  improvement: CandidateImprovement;
  state: CandidateState;
  reason: string | null;
  review_reason: ReviewReason | null;
  /** Its upgrade waits for a person to approve the downloaded file: only people who manage Quality decide then. */
  awaiting_approval: boolean;
  rejected_permanently: boolean;
  decided_by_id: UUID | null;
  decided_at: string | null;
  audio_file_id: UUID | null;
  related_track_id: UUID | null;
  download_job_id: UUID | null;
  inbox_item_id: UUID | null;
  expires_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface CandidatePage {
  items: UpgradeCandidate[];
  next_cursor: string | null;
}

export interface WatchEntry {
  id: UUID;
  track_id: UUID;
  track: TrackRef | null;
  status: WatchStatus;
  reason: WatchReason;
  target_tier_rank: number | null;
  requested_by_id: UUID | null;
  requested_profile_id: UUID | null;
  collection_id: UUID | null;
  request_only: boolean;
  attempts: number;
  empty_searches: number;
  last_searched_at: string | null;
  next_search_at: string | null;
  failure: { at?: string; reason?: string; providers?: Record<string, string>; problems?: string[] } | null;
  deferred_reason: string | null;
  stopped_reason: string | null;
  monitoring: Monitoring;
  upgrade_available: boolean;
  created_at: string;
  updated_at: string;
}

export interface WatchPage {
  items: WatchEntry[];
  next_cursor: string | null;
}

export interface FallbackEntry {
  track_id: UUID;
  title: string;
  tier_key: string | null;
  tier_rank: number | null;
  tier_kind: TierKind | null;
  desired_tier_rank: number | null;
  compliance: string;
  monitoring: Monitoring;
  watch_status: WatchStatus | null;
  upgrade_available: boolean;
  assessed_audio_file_id: UUID | null;
  assessed_at: string | null;
  created_at: string;
}

export interface FallbackPage {
  items: FallbackEntry[];
  next_cursor: string | null;
}

/** A recording's upgrade state (its Quality section). */
export interface TrackUpgrades {
  track_id: UUID;
  monitoring: Monitoring;
  pinned_mastering: string | null;
  upgrade_available: boolean;
  accepted_permanently: boolean;
  watch: WatchEntry | null;
}

export interface ReviewDecisionResult {
  candidate: UpgradeCandidate;
  job: QualityJob | null;
}

export interface ProviderBudget {
  searches_today: number;
  searchable: boolean;
  blocked_until: string | null;
  last_outcome: "ok" | "rate_limited" | "error" | null;
}

export interface MonitoringBudget {
  searches_left: number;
  searches_per_day: number;
  used_today: number;
  searches_per_run: number;
  monitoring_enabled: boolean;
  auto_upgrade_enabled: boolean;
  per_provider: Record<string, ProviderBudget>;
  resets_at: string;
}

export interface CandidateListParams {
  state?: CandidateState;
  track_id?: UUID;
  source?: CandidateSource;
  open_only?: boolean;
  limit?: number;
  cursor?: string | null;
}

export interface ReviewListParams {
  reason?: ReviewReason;
  limit?: number;
  cursor?: string | null;
}

export interface WatchListParams {
  status?: WatchStatus;
  reason?: WatchReason;
  collection_id?: UUID;
  limit?: number;
  cursor?: string | null;
}

export const upgradesApi = {
  list: (params: CandidateListParams = {}) => api.get<CandidatePage>(`/quality/upgrades${qualityQuery(params)}`),
  get: (id: UUID) => api.get<UpgradeCandidate>(`/quality/upgrades/${enc(id)}`),
  approve: (id: UUID) => api.post<QualityJobAccepted>(`/quality/upgrades/${enc(id)}/approve`),
  reject: (id: UUID, body: { permanently?: boolean; reason?: string | null } = {}) => api.post<UpgradeCandidate>(`/quality/upgrades/${enc(id)}/reject`, body),
  reviews: (params: ReviewListParams = {}) => api.get<CandidatePage>(`/quality/reviews${qualityQuery(params)}`),
  decide: (id: UUID, body: { decision: ReviewDecision; collection_id?: UUID | null; note?: string | null }) => api.post<ReviewDecisionResult>(`/quality/reviews/${enc(id)}`, body),
  watchlist: (params: WatchListParams = {}) => api.get<WatchPage>(`/quality/watchlist${qualityQuery(params)}`),
  fallbacks: (params: { limit?: number; cursor?: string | null } = {}) => api.get<FallbackPage>(`/quality/fallbacks${qualityQuery(params)}`),
  budget: () => api.get<MonitoringBudget>("/quality/monitoring/budget"),
  trackCandidates: (trackId: UUID, params: { open_only?: boolean; limit?: number; cursor?: string | null } = {}) =>
    api.get<CandidatePage>(`/tracks/${enc(trackId)}/quality/candidates${qualityQuery(params)}`),
  track: (trackId: UUID) => api.get<TrackUpgrades>(`/tracks/${enc(trackId)}/quality/upgrades`),
  search: (trackId: UUID) => api.post<QualityJobAccepted>(`/tracks/${enc(trackId)}/quality/search-upgrades`),
  request: (trackId: UUID, body: { profile_id?: UUID | null; target_tier_rank?: number | null } = {}) => api.post<WatchEntry>(`/tracks/${enc(trackId)}/quality/request-upgrade`, body),
  monitor: (trackId: UUID, mode: Exclude<Monitoring, "off">) => api.put<WatchEntry>(`/tracks/${enc(trackId)}/quality/monitor`, { mode }),
  unmonitor: (trackId: UUID) => api.delete<void>(`/tracks/${enc(trackId)}/quality/monitor`),
  pinMastering: (trackId: UUID, mastering: string | null) => api.put<TrackUpgrades>(`/tracks/${enc(trackId)}/quality/pinned-mastering`, { mastering }),
};

/**
 * Query keys, under the roots `quality.*` events refresh: candidates and the watchlist with `candidates_changed`, the
 * review queue with `review_changed`, temporary fallbacks with `status_changed` (the overview root), a recording's
 * part with its `track` key.
 */
export const upgradeKeys = {
  list: (params: CandidateListParams) => [...qualityKeys.candidates, "list", params] as const,
  watchlist: (params: WatchListParams) => [...qualityKeys.candidates, "watchlist", params] as const,
  budget: [...qualityKeys.candidates, "budget"] as const,
  reviews: (params: ReviewListParams) => [...qualityKeys.reviews, params] as const,
  fallbacks: [...qualityKeys.overview, "fallbacks"] as const,
  trackCandidates: (trackId: UUID) => [...qualityKeys.track(trackId), "candidates"] as const,
  track: (trackId: UUID) => [...qualityKeys.track(trackId), "upgrades"] as const,
};

// --- labels ----------------------------------------------------------------------------------------------------------

export const SOURCE_LABELS: Record<CandidateSource, string> = {
  provider: "Download",
  inbox: "Inbox",
  library: "In your library",
  duplicate: "Another track",
  module: "Module",
};

const PROVIDER_NAMES: Record<string, string> = {
  youtube: "YouTube",
  internet_archive: "Internet Archive",
  jamendo: "Jamendo",
  soundcloud: "SoundCloud",
  feed: "Podcast feed",
  inbox: "Inbox",
  library: "Library",
};

export function providerName(provider: string | null | undefined): string | null {
  if (!provider) return null;
  return PROVIDER_NAMES[provider] ?? provider.replace(/_/g, " ");
}

export const STATE_LABELS: Record<CandidateState, string> = {
  found: "Available",
  excluded: "Not an upgrade",
  requested: "Downloading",
  staged: "Downloaded",
  verified: "Verified",
  review: "Needs review",
  approved: "Approved",
  promoting: "Replacing",
  promoted: "Upgraded",
  rejected: "Rejected",
  failed: "Failed",
  expired: "Expired",
};

export const REVIEW_REASON_LABELS: Record<ReviewReason, string> = {
  low_confidence: "Uncertain match",
  version: "Unknown version",
  mastering_different: "Another mastering",
  mastering_unknown: "Mastering unknown",
  profile: "Profile asks for approval",
  ask_before_fallback: "Below preferred quality",
  inbox: "From the Inbox",
};

export const WATCH_STATUS_LABELS: Record<WatchStatus, string> = {
  active: "Watching",
  paused: "Paused",
  satisfied: "Target reached",
  stopped: "Stopped",
  exhausted: "Gave up",
};

export const WATCH_REASON_LABELS: Record<WatchReason, string> = {
  requested: "Requested",
  collection: "For a collection",
  flow: "By a workflow",
  integrity: "Integrity problem",
  suspected_transcode: "Suspected transcode",
  mastering: "Mastering",
  temporary_fallback: "Temporary fallback",
  below_target: "Below its target",
};

export const MONITORING_LABELS: Record<Monitoring, string> = {
  off: "Not monitored",
  manual: "Monitored: offers what it finds",
  auto: "Monitored: may upgrade automatically",
};

const STOPPED_LABELS: Record<string, string> = {
  disabled: "Monitoring was turned off",
  accepted: "The current file was accepted",
  target_reached: "The target quality was reached",
  acceptable_reached: "An acceptable quality was reached (the profile stops there)",
  max_attempts: "Searched as often as allowed",
  merged: "Merged into another track",
  profile_monitoring_off: "Its quality profile no longer looks for upgrades",
  profile_never: "Its quality profile never looks for upgrades",
};

export function stoppedLabel(reason: string | null): string | null {
  return reason ? (STOPPED_LABELS[reason] ?? reason.replace(/_/g, " ")) : null;
}

const CODEC_NAMES: Record<string, string> = { mp3: "MP3", aac: "AAC", alac: "ALAC", flac: "FLAC", opus: "Opus", vorbis: "Vorbis", pcm: "PCM", wavpack: "WavPack", ape: "APE" };

/** A one-line description of what a source claims ("FLAC · 24-bit · 96 kHz", "Opus · 160 kbps"). */
export function claimsSummary(claimed: CandidateClaims | null | undefined): string | null {
  if (!claimed) return null;
  const parts: string[] = [];
  if (claimed.codec) parts.push(CODEC_NAMES[claimed.codec] ?? claimed.codec.toUpperCase());
  if (claimed.lossless && !claimed.codec) parts.push("Lossless");
  if (claimed.bit_depth) parts.push(`${claimed.bit_depth}-bit`);
  if (claimed.sample_rate_hz) parts.push(`${Number((claimed.sample_rate_hz / 1000).toFixed(1))} kHz`);
  if (claimed.bitrate_kbps && !claimed.lossless) parts.push(`${claimed.bitrate_kbps} kbps`);
  return parts.length ? parts.join(" · ") : null;
}

/** Whether a candidate is still something a person can act on (approve, reject, keep both). */
export function isOpen(candidate: Pick<UpgradeCandidate, "state">): boolean {
  return candidate.state === "found" || candidate.state === "review";
}

/** "Same mastering", "Another mastering" or "Mastering not compared yet" (provider files: once downloaded). */
export function masteringLabel(match: CandidateMatch | null | undefined): string {
  switch (match?.mastering) {
    case "same":
      return "Same mastering";
    case "different":
      return "Another mastering";
    default:
      return "Mastering not compared yet";
  }
}

/** The side-by-side comparison (QX's `/quality/compare`) of the current asset and a candidate that is a file here. */
export function compareHref(candidate: Pick<UpgradeCandidate, "audio_file_id" | "track">): string | null {
  const current = candidate.track?.primary_audio_file_id;
  if (!current || !candidate.audio_file_id || current === candidate.audio_file_id) return null;
  return `/quality/compare${qualityQuery({ audio_file_id: [current, candidate.audio_file_id] })}`;
}

/**
 * Whether a person may turn a recording's monitoring off (the server checks the same): people who manage Quality
 * always; anyone else only their own request, and not once automatic upgrades are allowed for it.
 */
export function canDisableMonitoring(user: Pick<User, "id" | "permissions"> | null | undefined, state: Pick<TrackUpgrades, "monitoring" | "watch">): boolean {
  if (state.monitoring === "off" && !state.watch) return false;
  if (hasPermission(user, "quality.manage")) return true;
  if (!user || state.monitoring === "auto") return false;
  return !state.watch || state.watch.requested_by_id === user.id;
}
