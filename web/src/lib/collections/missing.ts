/**
 * Sonara Collections (Phase 35), acquisition: missing recordings, the review queue, acquisition history, completion
 * previews and completing a collection (`/api/v1/library/missing-recordings`, `/collections/review`,
 * `/collections/{id}/preview|complete`). Not desktop-synced.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import type { Tone } from "@/components/ui/tone-badge";
import { collectionQuery } from "./api";
import type { CollectionJob } from "./types";

export const MISSING_STATUSES = [
  "missing",
  "searching",
  "candidate_found",
  "review",
  "awaiting_approval",
  "wishlisted",
  "queued",
  "acquiring",
  "processing",
  "verifying",
  "completed",
  "unavailable",
  "temporarily_unavailable",
  "failed",
  "ignored",
  "excluded",
] as const;
export type MissingStatus = (typeof MISSING_STATUSES)[number];
export const MISSING_ACTIONS = ["search", "acquire", "approve", "reject", "ignore", "restore", "wishlist"] as const;
export type MissingAction = (typeof MISSING_ACTIONS)[number];
export type MissingSort = "priority" | "discovered" | "title";

export interface MissingJob {
  id: UUID;
  state: string;
  message: string | null;
  progress: number | null;
  failure_kind: string | null;
  created_at: string | null;
  finished_at: string | null;
}

export interface MissingFailure {
  kind?: string;
  message?: string | null;
  track_id?: string;
  url?: string | null;
  score?: number | null;
  rejected_track_ids?: string[];
  at?: string;
}

export interface MissingRecording {
  id: UUID;
  identity_key: string;
  title: string;
  artist_name: string | null;
  release_title: string | null;
  length_ms: number | null;
  isrc: string | null;
  musicbrainz_recording_id: string | null;
  required_version: string | null;
  quality_constraint: Record<string, unknown>;
  status: MissingStatus;
  /** The override when set, else the score. */
  priority: number;
  priority_score: number;
  priority_override: number | null;
  candidate_confidence: number | null;
  candidates: number;
  authorized_candidates: number;
  discovered_at: string;
  discovery_source: string | null;
  last_searched_at: string | null;
  search_count: number;
  next_retry_at: string | null;
  deferred_reason: string | null;
  failure: MissingFailure | null;
  decision: string | null;
  decided_at: string | null;
  download_job: MissingJob | null;
  resolved_track_id: UUID | null;
  resolved_at: string | null;
  collections: { id: UUID; name: string }[];
  collections_count: number;
}

export interface SourceCandidate {
  url: string;
  provider: string | null;
  provider_name: string | null;
  title: string | null;
  artist: string | null;
  channel: string | null;
  duration_s: number | null;
  score: number;
  authorized: boolean;
  note: string | null;
  fits?: boolean;
  rejected?: boolean;
}

export interface MissingRecordingDetail extends MissingRecording {
  source_candidates: SourceCandidate[];
  matches: { id: UUID; track_id: UUID; title: string; state: string; confidence: number | null; method: string | null }[];
  wishlist: { id: UUID; status: string; message: string | null }[];
  missing_originals: { track_id: UUID; status: string; title: string }[];
  decided_by: string | null;
  priority_factors: { factor: string; points: number }[];
  policies: { collection_id: UUID; name: string; mode: string; source: string }[];
  can: { acquire: boolean; approve: boolean; decide: boolean };
}

export interface MissingPage {
  items: MissingRecording[];
  next_cursor: string | null;
}

export interface MissingParams {
  status?: string;
  collection_id?: UUID;
  q?: string;
  sort?: MissingSort;
  limit?: number;
  cursor?: string | null;
}

export type MissingCounts = Record<MissingStatus | "open" | "total" | "deferred", number>;

export interface MissingActionResult {
  id: UUID;
  status: MissingStatus;
  message: string | null;
  outcome?: string;
  job_id: UUID | null;
}

export interface BulkResult {
  items: { id: UUID; ok: boolean; status: MissingStatus | null; message: string | null }[];
}

export type HistoryAction = "acquisition_requested" | "recording_acquired" | "acquisition_failed" | "duplicate_avoided";

export interface AcquisitionHistoryItem {
  id: UUID;
  action: HistoryAction;
  collection_id: UUID | null;
  collection_name: string | null;
  title: string | null;
  artist: string | null;
  missing_recording_id: UUID | null;
  job_id: UUID | null;
  track_id: UUID | null;
  reason: string | null;
  automatic: boolean | null;
  verified: boolean;
  count: number;
  actor: string | null;
  at: string;
  updated_at: string;
}

export type ReviewKind = "match" | "candidate" | "approval" | "import";

export interface ReviewItem {
  kind: ReviewKind;
  id: UUID;
  collection_id: UUID | null;
  collection_name: string | null;
  title: string;
  detail: string;
  created_at: string;
  actions: string[];
  link: string | null;
  confidence?: number | null;
  source_url?: string | null;
}

export type ReviewCounts = Record<ReviewKind | "total", number>;

export interface PreviewQuota {
  key: string;
  label: string;
  value: number | null;
  maximum: number | null;
  minimum?: number | null;
  unit: string | null;
  applies_to: "automatic" | "all";
  blocks: boolean;
}

/** `result` of a ready preview job (every size, bandwidth and cost is an estimate). */
export interface PreviewResult {
  estimated: true;
  expected: { artists: number; releases: number; recordings: number };
  existing: number;
  quality_upgrades: number;
  missing: number;
  excluded: number;
  unverified: number;
  duplicates_avoided: { total: number; same_recording: number; already_requested: number; already_owned: number };
  to_acquire: number;
  ignored: number;
  storage: {
    estimated: true;
    basis: "acquired" | "library" | "default";
    bytes_per_recording: number;
    local_bytes: number;
    cloud_bytes: number;
    acquisition_bytes: number;
    replication_bytes: number;
    replication_locations: { id: UUID; name: string }[];
    acquisition_seconds: number | null;
    replication_seconds: number | null;
  };
  cost: {
    estimated: true;
    notice: string;
    totals: { currency: string | null; one_time: number; storage_per_month: number }[];
    not_priced: string[];
  };
  quotas: PreviewQuota[];
  unavailable: { count: number; items: { id: UUID; title: string; artist: string | null; status: string }[] };
  policies: {
    mode: string;
    source: string;
    collection_mode: string;
    monitoring: string;
    profile: string | null;
    auto_acquire_enabled: boolean;
    requester_can_request: boolean;
    require_approval: boolean;
    authorized_sources_only: boolean;
    quality_known_before_download: boolean;
  };
  needs_confirmation: boolean;
  thresholds: { confirm_over_requirements: number; confirm_over_gb: number };
  missing_items: { requirement_id: UUID; title: string | null; artist: string | null; release: string | null; length_ms: number | null; status: string }[];
  computed_at: string;
}

const enc = encodeURIComponent;
const base = "/library/missing-recordings";

export const missingApi = {
  list: (params: MissingParams = {}) => api.get<MissingPage>(`${base}${collectionQuery(params)}`),
  counts: (collectionId?: UUID) => api.get<MissingCounts>(`${base}/counts${collectionQuery({ collection_id: collectionId })}`),
  get: (id: UUID) => api.get<MissingRecordingDetail>(`${base}/${enc(id)}`),
  act: (id: UUID, action: MissingAction) => api.post<MissingActionResult>(`${base}/${enc(id)}/${action}`),
  bulk: (ids: UUID[], action: MissingAction) => api.post<BulkResult>(`${base}/actions`, { ids, action }),
  setPriority: (id: UUID, priority_override: number | null) => api.patch<MissingRecordingDetail>(`${base}/${enc(id)}`, { priority_override }),
  history: (params: { collection_id?: UUID; limit?: number; cursor?: string | null } = {}) =>
    api.get<{ items: AcquisitionHistoryItem[]; next_cursor: string | null }>(`${base}/history${collectionQuery(params)}`),
  review: (params: { kind?: ReviewKind; limit?: number; cursor?: string | null } = {}) =>
    api.get<{ items: ReviewItem[]; next_cursor: string | null }>(`/collections/review${collectionQuery(params)}`),
  reviewCounts: () => api.get<ReviewCounts>("/collections/review/counts"),
  preview: (collectionId: UUID, body: { requirement_ids?: UUID[]; include_replication?: boolean } = {}) =>
    api.post<{ job: CollectionJob }>(`/collections/${enc(collectionId)}/preview`, { include_replication: true, ...body }),
  confirm: (jobId: UUID) => api.post<{ job: CollectionJob }>(`/collection-jobs/${enc(jobId)}/confirm`),
  complete: (collectionId: UUID, body: { preview_job_id?: UUID; requirement_ids?: UUID[] } = {}) =>
    api.post<{ job: CollectionJob }>(`/collections/${enc(collectionId)}/complete`, body),
};

export const missingKeys = {
  all: ["collections", "missing"] as const,
  list: (params: MissingParams) => ["collections", "missing", "list", params] as const,
  counts: (collectionId?: UUID) => ["collections", "missing", "counts", collectionId ?? null] as const,
  detail: (id: UUID) => ["collections", "missing", "detail", id] as const,
  history: (collectionId?: UUID) => ["collections", "missing", "history", collectionId ?? null] as const,
  review: (kind?: ReviewKind) => ["collections", "review", kind ?? null] as const,
  reviewCounts: ["collections", "review", "counts"] as const,
};

export const STATUS_LABELS: Record<MissingStatus, { label: string; tone: Tone }> = {
  missing: { label: "Missing", tone: "neutral" },
  searching: { label: "Searching", tone: "neutral" },
  candidate_found: { label: "Source found", tone: "neutral" },
  review: { label: "Needs review", tone: "warning" },
  awaiting_approval: { label: "Awaiting approval", tone: "warning" },
  wishlisted: { label: "On a wishlist", tone: "neutral" },
  queued: { label: "Queued", tone: "neutral" },
  acquiring: { label: "Downloading", tone: "neutral" },
  processing: { label: "Importing", tone: "neutral" },
  verifying: { label: "Verifying", tone: "neutral" },
  completed: { label: "In your library", tone: "good" },
  unavailable: { label: "No source", tone: "neutral" },
  temporarily_unavailable: { label: "Can’t search right now", tone: "warning" },
  failed: { label: "Download failed", tone: "bad" },
  ignored: { label: "Ignored", tone: "neutral" },
  excluded: { label: "Excluded", tone: "neutral" },
};

/** Status filters of the manager: groups people think in, each a list of statuses. */
export const STATUS_FILTERS: { value: string; label: string }[] = [
  { value: "open", label: "Still missing" },
  { value: "review,awaiting_approval", label: "Waiting for a decision" },
  { value: "queued,acquiring,processing,verifying", label: "On their way" },
  { value: "unavailable,temporarily_unavailable,failed", label: "Not found or failed" },
  { value: "completed", label: "Found" },
  { value: "all", label: "Everything" },
];

export const ACTION_LABELS: Record<MissingAction, string> = {
  search: "Search",
  acquire: "Request",
  approve: "Approve",
  reject: "Reject",
  ignore: "Ignore",
  restore: "Restore",
  wishlist: "Add to wishlist",
};

const OPEN: MissingStatus[] = ["missing", "candidate_found", "unavailable", "temporarily_unavailable", "failed", "wishlisted"];

/** What a person can do with a recording now (the server checks again). */
export function rowActions(row: Pick<MissingRecording, "status">, can: { acquire: boolean; approveDownloads: boolean }): MissingAction[] {
  const out: MissingAction[] = [];
  if (OPEN.includes(row.status)) out.push("acquire", "search");
  if (row.status === "review" || row.status === "candidate_found") out.push("approve", "reject");
  if (row.status === "awaiting_approval" && can.approveDownloads) out.push("approve", "reject");
  if (OPEN.includes(row.status) && row.status !== "wishlisted" && !can.acquire) out.splice(out.indexOf("acquire"), 1, "wishlist");
  if (row.status === "ignored" || row.status === "excluded") out.push("restore");
  else if (row.status !== "completed") out.push("ignore");
  return Array.from(new Set(out));
}

/** The label of "acquire" for someone who can't request downloads: it's a wishlist entry for them. */
export function actionLabel(action: MissingAction, canRequest: boolean): string {
  if (action === "acquire" && !canRequest) return "Add to wishlist";
  return ACTION_LABELS[action];
}

export const DEFERRED_LABELS: Record<string, string> = {
  daily_acquisitions: "today’s limit of automatic acquisitions",
  weekly_acquisitions: "this week’s limit of automatic acquisitions",
  concurrent_acquisitions: "downloads already on their way",
  storage_gb: "Collections’ storage limit",
  free_space: "low free disk space",
  cloud_free_space: "the remote library’s storage allowance",
  storage_budget: "Sonara Storage’s budget",
  discovery_quota: "the storage quota for automatic acquisitions",
  daily_version_acquisitions: "today’s limit for other versions",
  weekly_version_acquisitions: "this week’s limit for other versions",
  versions_per_composition: "the number of versions of this song you already have",
};

export function deferredText(reason: string | null | undefined, until: string | null | undefined): string | null {
  if (!reason) return null;
  const what = DEFERRED_LABELS[reason] ?? reason.replace(/_/g, " ");
  if (!until) return `Waiting for ${what}`;
  return `Waiting for ${what} until ${new Date(until).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" })}`;
}

export const MODE_LABELS: Record<string, string> = {
  disabled: "Off",
  suggest: "Suggest only",
  wishlist: "Wishlist",
  ask: "Request approval",
  auto: "Automatic",
};

export const MODE_SOURCE_LABELS: Record<string, string> = {
  collection: "the collection’s setting",
  profile: "its profile",
  versions: "your settings for other versions",
  server: "automatic acquisition is off on this server",
  permissions: "permissions",
  state: "the collection isn’t active",
};

export const FACTOR_LABELS: Record<string, string> = {
  explicit_request: "Someone asked for it",
  favorite_artist: "Your favorite artist",
  almost_complete: "Its collection is almost complete",
  wishlist: "On a wishlist",
  missing_original: "A missing original",
  frequently_played_artist: "An artist you play often",
  frequently_played_release: "A release you play often",
  recent_release: "Released recently",
  collection_importance: "Wanted by several collections",
  high_confidence: "A close source",
  source_available: "An authorized source has it",
  large_file: "A large download",
  low_storage: "Storage is running low",
  low_bandwidth: "Transfers are being held back",
  age: "Days it has waited",
};

export const HISTORY_LABELS: Record<HistoryAction, string> = {
  acquisition_requested: "Requested",
  recording_acquired: "Acquired and verified",
  acquisition_failed: "Download failed",
  duplicate_avoided: "Already on its way (not requested twice)",
};

export const REVIEW_KIND_LABELS: Record<ReviewKind, string> = {
  match: "Recording matches",
  candidate: "Sources and downloads to check",
  approval: "Downloads awaiting approval",
  import: "Imported collections and profiles",
};

/** "1.2 GB" (estimates say so where they're shown). */
export function bytesText(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined) return "Unknown";
  const units = ["bytes", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1000 && unit < units.length - 1) {
    value /= 1000;
    unit += 1;
  }
  return unit === 0 ? `${Math.round(value)} bytes` : `${value.toFixed(value >= 100 ? 0 : 1)} ${units[unit]}`;
}

export function durationText(seconds: number | null | undefined): string | null {
  if (!seconds) return null;
  if (seconds < 90) return `about ${Math.max(1, Math.round(seconds))} seconds`;
  if (seconds < 90 * 60) return `about ${Math.round(seconds / 60)} minutes`;
  return `about ${Math.round(seconds / 3600)} hours`;
}

export function moneyText(amount: number, currency: string | null): string {
  if (!currency) return amount.toFixed(2);
  try {
    return new Intl.NumberFormat("en-US", { style: "currency", currency, maximumFractionDigits: 2 }).format(amount);
  } catch {
    return `${amount.toFixed(2)} ${currency}`;
  }
}

export function lengthText(ms: number | null | undefined): string | null {
  if (!ms) return null;
  const s = Math.round(ms / 1000);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}
