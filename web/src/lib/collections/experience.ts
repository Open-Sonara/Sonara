/**
 * Sonara Collections (Phase 35, B5): the overview, sharing, history and milestones, listening modes, the matrix,
 * import and export, media cleanup and missing videos (docs/API.md "Storage, sharing, history and the rest").
 * Not desktop-synced; nothing here imports `next/*`.
 */
import { api } from "@/lib/api/client";
import type { ApiTrack, UUID } from "@/lib/api/types";
import type { RequirementQualityState } from "@/lib/quality/automation";
import { collectionQuery } from "./api";
import type { Collection, CollectionJob } from "./types";

const enc = encodeURIComponent;
const base = "/collections";

// --- overview -------------------------------------------------------------------------------------------------------

export const WIDGETS = ["counters", "recently_completed", "recently_discovered", "active_jobs", "milestones"] as const;
export type WidgetId = (typeof WIDGETS)[number];
export const WIDGET_LABELS: Record<WidgetId, string> = {
  counters: "Numbers",
  recently_completed: "Recently completed",
  recently_discovered: "Recently discovered releases",
  active_jobs: "Work in progress",
  milestones: "Milestones",
};

export interface OverviewCounts {
  collections: number;
  monitored_artists: number;
  monitored_releases: number;
  complete_albums: number | null;
  incomplete_albums: number | null;
  provisional_albums: number | null;
  restricted: boolean;
  missing_recordings: number | null;
  missing_originals: number;
  missing_videos: number;
  pending_acquisitions: number;
  awaiting_review: number | null;
  temporarily_unavailable: number;
  temporarily_unavailable_sources: number | null;
  collection_jobs: number;
}

export interface RecentlyCompleted {
  id: UUID;
  name: string;
  kind: string;
  completed_at: string;
  eligible: number;
  satisfied: number;
}

export interface DiscoveredRelease {
  id: UUID;
  title: string;
  artist: string | null;
  artist_id: UUID | null;
  release_type: string | null;
  secondary_types: string[];
  release_date: string | null;
  upcoming: boolean;
  discovered_at: string;
}

export interface ActiveJob {
  id: UUID;
  kind: CollectionJob["kind"];
  state: CollectionJob["state"];
  progress: number | null;
  collection_id: UUID | null;
  collection: string | null;
  created_at: string;
}

export interface Milestone {
  code: string;
  title: string;
  description: string;
  achieved_at: string;
  collection_id: UUID | null;
  name: string | null;
  details: Record<string, unknown>;
  ongoing: boolean;
}

export interface DashboardWidgets {
  widgets: WidgetId[];
  hidden: WidgetId[];
}

export interface Overview {
  counts: OverviewCounts;
  scopes: Record<string, "yours" | "library">;
  recently_completed: RecentlyCompleted[];
  recently_discovered: DiscoveredRelease[];
  active_jobs: ActiveJob[];
  milestones: Milestone[];
  widgets: DashboardWidgets;
  pinned: boolean;
  generated_at: string;
}

/** A counter of the overview: what it counts, where it links, and whether the number is the library's. */
export interface Counter {
  key: keyof OverviewCounts;
  label: string;
  href?: string;
  library?: boolean;
}

export const COUNTERS: Counter[] = [
  { key: "collections", label: "Collections", href: "/collections/mine" },
  { key: "monitored_artists", label: "Monitored artists", href: "/collections/artists" },
  { key: "monitored_releases", label: "Monitored releases", href: "/collections/releases" },
  { key: "complete_albums", label: "Complete albums", href: "/collections/albums", library: true },
  { key: "incomplete_albums", label: "Incomplete albums", href: "/collections/albums", library: true },
  { key: "missing_recordings", label: "Missing recordings", href: "/collections/missing" },
  { key: "missing_originals", label: "Missing originals", href: "/library/missing-originals", library: true },
  { key: "missing_videos", label: "Missing videos", href: "/collections/videos" },
  { key: "pending_acquisitions", label: "Pending acquisitions", href: "/downloads" },
  { key: "awaiting_review", label: "Awaiting review", href: "/collections/review" },
  { key: "temporarily_unavailable", label: "Temporarily unavailable" },
];

/** The widgets in the order chosen, without the hidden ones (unknown ids dropped, new ones appended). */
export function visibleWidgets(config: Partial<DashboardWidgets> | null | undefined): WidgetId[] {
  const known = new Set<string>(WIDGETS);
  const order = (config?.widgets ?? []).filter((w): w is WidgetId => known.has(w));
  const all = [...order, ...WIDGETS.filter((w) => !order.includes(w))];
  const hidden = new Set(config?.hidden ?? []);
  return all.filter((w) => !hidden.has(w));
}

/** Move a widget one place up or down (the order the panel stores). */
export function moveWidget(order: readonly WidgetId[], id: WidgetId, by: -1 | 1): WidgetId[] {
  const list = [...order, ...WIDGETS.filter((w) => !order.includes(w))];
  const from = list.indexOf(id);
  const to = from + by;
  if (from < 0 || to < 0 || to >= list.length) return list;
  [list[from], list[to]] = [list[to], list[from]];
  return list;
}

// --- history --------------------------------------------------------------------------------------------------------

export interface HistoryItem {
  id: UUID;
  collection_id: UUID | null;
  action: string;
  label: string;
  verified: boolean;
  count: number;
  details: Record<string, unknown>;
  actor: { id: UUID; name: string | null } | null;
  created_at: string;
  updated_at: string;
}

// --- sharing --------------------------------------------------------------------------------------------------------

export type ShareAccess = "view" | "edit";

export interface CollectionShare {
  user_id: UUID | null;
  role: string | null;
  access: ShareAccess;
  name: string | null;
  /** False: that person lacks collections.use and can't open it yet. */
  can_use?: boolean | null;
}

export const SHARE_ACCESS: { value: ShareAccess; label: string; description: string }[] = [
  { value: "view", label: "Can view", description: "Sees the collection and what the library has of it; changes nothing." },
  { value: "edit", label: "Can edit", description: "Also changes the name, description and recordings. Monitoring, acquisition and sharing stay yours." },
];

export function shareKey(share: Pick<CollectionShare, "user_id" | "role">): string {
  return share.user_id ? `user:${share.user_id}` : `role:${share.role}`;
}

// --- listening ------------------------------------------------------------------------------------------------------

export const LISTEN_MODES = ["in_order", "album_marathon", "discography_journey", "evolution", "original_and_cover", "version_explorer", "newly_completed", "rediscover"] as const;
export type ListenMode = (typeof LISTEN_MODES)[number];
export const LISTEN_LABELS: Record<ListenMode, { label: string; description: string }> = {
  in_order: { label: "In order", description: "The collection’s recordings in its own order." },
  album_marathon: { label: "Album marathon", description: "Complete albums, one after another, in release order." },
  discography_journey: { label: "Discography journey", description: "Everything you own of it, oldest release first." },
  evolution: { label: "Evolution", description: "A few recordings from each release, earliest to latest." },
  original_and_cover: { label: "Original and cover", description: "Each original followed by covers from your library." },
  version_explorer: { label: "Version explorer", description: "The versions of each song side by side, the original first." },
  newly_completed: { label: "Newly completed", description: "What joined the collection in the last 30 days." },
  rediscover: { label: "Rediscover", description: "Recordings you have rarely or never played." },
};

export interface ListenResult {
  mode: ListenMode;
  label: string;
  description: string;
  tracks: ApiTrack[];
  total: number;
  truncated: boolean;
  skipped_unavailable: number;
  message: string | null;
  context: { type: "collection"; id: UUID; name: string };
}

// --- matrix ---------------------------------------------------------------------------------------------------------

export type CellState = "owned" | "missing" | "awaiting_acquisition" | "review" | "excluded" | "temporarily_unavailable" | "below_quality" | "upgrade_available" | "not_available";

export const CELL_STATES: Record<CellState, { label: string; symbol: string }> = {
  owned: { label: "Owned and available", symbol: "✓" },
  missing: { label: "Missing", symbol: "✕" },
  awaiting_acquisition: { label: "Awaiting acquisition", symbol: "↓" },
  review: { label: "Requires review", symbol: "?" },
  excluded: { label: "Excluded", symbol: "–" },
  temporarily_unavailable: { label: "Temporarily unavailable", symbol: "!" },
  below_quality: { label: "Below the quality wanted", symbol: "▽" },
  upgrade_available: { label: "Upgrade available", symbol: "↑" },
  not_available: { label: "Not available to you", symbol: "·" },
};

export interface MatrixCell {
  requirement_id: UUID;
  label: string | null;
  disc: number | null;
  position: number | null;
  title: string | null;
  artist: string | null;
  state: CellState;
  state_label: string;
  satisfaction: string;
  requirement_state: string;
  exclusion_reason: string | null;
  playable: boolean | null;
  track_id: UUID | null;
  missing_recording_id: UUID | null;
  missing_status: string | null;
  length_ms: number | null;
  kind: string;
  /** Sonara Quality's state of an owned recording under the collection's quality profile (Phase 36; null otherwise). */
  quality_state?: RequirementQualityState | null;
}

export interface MatrixRow {
  id: string;
  edition_id: UUID | null;
  title: string;
  artist: string | null;
  edition_label: string | null;
  release_date: string | null;
  release_types: string[];
  album_id: UUID | null;
  release_group_id: UUID | null;
  catalog_state: string | null;
  requirements: number;
  eligible: number;
  owned: number;
  excluded: number;
  complete: boolean;
  completion: number | null;
  truncated: boolean;
  cells: MatrixCell[];
}

export interface MatrixPage {
  rows: MatrixRow[];
  next_cursor: string | null;
  total_rows: number;
  columns: number;
  release_types: string[];
  states: Record<string, string>;
  statuses: string[];
}

export interface MatrixParams {
  release_type?: string;
  status?: "complete" | "incomplete";
  limit?: number;
  cursor?: string | null;
}

/** "Disc 1 · Track 3" style label for a cell, used in accessible names. */
export function cellName(cell: Pick<MatrixCell, "label" | "position" | "title" | "state">): string {
  const where = cell.label ?? (cell.position ? String(cell.position) : "");
  const state = CELL_STATES[cell.state]?.label ?? cell.state;
  return `${where ? `${where}. ` : ""}${cell.title ?? "Untitled"}: ${state}`;
}

/** Counts of each state in a set of rows (for the legend). */
export function stateCounts(rows: Pick<MatrixRow, "cells">[]): Partial<Record<CellState, number>> {
  const out: Partial<Record<CellState, number>> = {};
  for (const row of rows) for (const cell of row.cells) out[cell.state] = (out[cell.state] ?? 0) + 1;
  return out;
}

// --- import and export ----------------------------------------------------------------------------------------------

export interface ImportReview {
  format: string;
  kind: string;
  kind_in_file: string | null;
  kind_changed: boolean;
  scope: string;
  scope_changed: boolean;
  state: string;
  needs_review: boolean;
  notes: string[];
  automation: { monitoring_in_file: string | null; acquisition_mode_in_file: string | null; monitoring: string; acquisition_mode: string };
  requirements: { in_file: number; added: number; skipped?: number; with_identifiers?: number; exclusions_in_file?: number; exclusions_applied?: number; pending?: string | null; job_id?: UUID };
  catalog_exclusions: { title: string | null; artist: string | null; state: string; reason: string | null }[];
}

export type ImportBody = { content: Record<string, unknown>; name?: string } | { text: string; filename?: string; name?: string } | { url: string; name?: string };

/** What a picked file holds: a collection file (JSON with format sonara-collection) goes as `content`, anything else as text. */
export function importBodyFor(text: string, filename: string, name?: string): ImportBody {
  const trimmed = text.trim();
  if (trimmed.startsWith("{")) {
    try {
      const parsed = JSON.parse(trimmed) as unknown;
      if (parsed && typeof parsed === "object" && (parsed as { format?: unknown }).format === "sonara-collection") {
        return name ? { content: parsed as Record<string, unknown>, name } : { content: parsed as Record<string, unknown> };
      }
    } catch {
      // not JSON after all: the server reads it as a playlist file
    }
  }
  return name ? { text, filename, name } : { text, filename };
}

/** A file name for an export, like the server's (`<name> <date>.sonara-collection.json` or `.csv`). */
export function exportFileName(name: string, format: "json" | "csv", today = new Date()): string {
  const clean = name.replace(/[^A-Za-z0-9._ -]+/g, "").trim().slice(0, 80) || "collection";
  const date = today.toISOString().slice(0, 10);
  return format === "json" ? `${clean} ${date}.sonara-collection.json` : `${clean} ${date}.csv`;
}

// --- cleanup --------------------------------------------------------------------------------------------------------

export const CLEANUP_REASONS: Record<string, string> = {
  other_collections: "Wanted by another collection",
  playlists: "In a playlist",
  favorites: "Someone liked it",
  storage_policy: "Required by a storage policy",
  replica: "Has a verified copy on another storage location",
  backup: "Protected by a backup",
  read_only: "In a read-only library",
  no_files: "No file to move",
};

export interface CleanupItem {
  track_id: UUID;
  title: string;
  artist: string | null;
  reasons: string[];
  removable: boolean;
  size_bytes: number;
}

export interface CleanupPreview {
  total: number;
  removable: number;
  protected: number;
  removable_bytes: number;
  counts: Record<string, number>;
  items: CleanupItem[];
  truncated: boolean;
  notice: string;
}

export interface CleanupResult {
  moved: number;
  files: number;
  bytes: number;
  skipped: { track_id: UUID; reasons: string[] }[];
  where: string;
  restorable: boolean;
  job?: CollectionJob;
}

// --- videos ---------------------------------------------------------------------------------------------------------

export const VIDEO_KINDS = ["official", "lyric", "live", "acoustic", "visualizer", "user", "alternate"] as const;
export type VideoKind = (typeof VIDEO_KINDS)[number];
export type VideoState = "missing" | "suggested" | "no_copy" | "all";

export interface VideoItem {
  track_id: UUID;
  title: string;
  artist: string | null;
  album: string | null;
  album_id: UUID | null;
  state: "missing" | "suggested" | "no_copy" | "complete";
  confirmed: { video_id: UUID; title: string; kind: string; kind_label: string; status: string; source_kind: string; official: boolean; local_copy: boolean }[];
  suggested: number;
}

export interface VideoSummary {
  kinds: string[];
  all_kinds: { kind: VideoKind; label: string }[];
  counts: { recordings: number; with_video: number; missing: number; suggested: number; no_local_copy: number };
  percent: number | null;
  auto_acquire: string;
  limits: { enabled: boolean; quota_bytes: number; used_bytes: number; downloaded_bytes: number; collections_cap_bytes: number | null };
  can_download: boolean;
}

export interface VideoParams {
  state?: VideoState;
  kind?: VideoKind[];
  collection_id?: UUID;
  artist_id?: UUID;
  q?: string;
  limit?: number;
  cursor?: string | null;
}

// --- the client -----------------------------------------------------------------------------------------------------

export const experienceApi = {
  overview: () => api.get<Overview>(`${base}/overview`),
  milestones: () => api.get<{ items: Milestone[] }>(`${base}/milestones`),
  setWidgets: (body: Partial<DashboardWidgets>) => api.put<unknown>("/me/workspace/panels/collections_dashboard", body),
  history: (id: UUID, params: { limit?: number; cursor?: string | null } = {}) => api.get<{ items: HistoryItem[]; next_cursor: string | null }>(`${base}/${enc(id)}/history${collectionQuery(params)}`),
  shares: (id: UUID) => api.get<{ items: CollectionShare[] }>(`${base}/${enc(id)}/shares`),
  setShares: (id: UUID, shares: Pick<CollectionShare, "user_id" | "role" | "access">[]) =>
    api.put<{ items: CollectionShare[] }>(`${base}/${enc(id)}/shares`, { shares: shares.map((s) => (s.user_id ? { user_id: s.user_id, access: s.access } : { role: s.role, access: s.access })) }),
  listen: (id: UUID, mode: ListenMode, limit = 500) => api.get<ListenResult>(`${base}/${enc(id)}/listen${collectionQuery({ mode, limit })}`),
  matrix: (id: UUID, params: MatrixParams = {}) => api.get<MatrixPage>(`${base}/${enc(id)}/matrix${collectionQuery(params)}`),
  exportJson: (id: UUID, publicFile = true) => api.get<Record<string, unknown>>(`${base}/${enc(id)}/export${collectionQuery({ format: "json", public: publicFile })}`),
  exportCsv: (id: UUID) => api.get<string>(`${base}/${enc(id)}/export${collectionQuery({ format: "csv" })}`),
  import: (body: ImportBody) => api.post<{ collection: Collection; review: ImportReview }>(`${base}/import`, body),
  cleanupPreview: (id: UUID) => api.post<{ job: CollectionJob }>(`${base}/${enc(id)}/cleanup-preview`),
  cleanup: (id: UUID, previewJobId: UUID, trackIds: UUID[]) => api.post<CleanupResult>(`${base}/${enc(id)}/cleanup`, { preview_job_id: previewJobId, track_ids: trackIds, confirm: true }),
  videos: (params: VideoParams = {}) => {
    const { kind, ...rest } = params;
    const query = collectionQuery(rest);
    const kinds = (kind ?? []).map((k) => `kind=${enc(k)}`).join("&");
    return api.get<{ items: VideoItem[]; next_cursor: string | null }>(`${base}/videos${query}${kinds ? `${query ? "&" : "?"}${kinds}` : ""}`);
  },
  videoSummary: (params: Pick<VideoParams, "kind" | "collection_id"> = {}) => {
    const { kind, ...rest } = params;
    const query = collectionQuery(rest);
    const kinds = (kind ?? []).map((k) => `kind=${enc(k)}`).join("&");
    return api.get<VideoSummary>(`${base}/videos/summary${query}${kinds ? `${query ? "&" : "?"}${kinds}` : ""}`);
  },
  downloadVideo: (videoId: UUID) => api.post<{ job_id: UUID; state: string; created: boolean }>(`${base}/videos/${enc(videoId)}/download`),
  /** Other builders' endpoints the collection page offers (docs/API.md): refresh, preview and complete, profiles. */
  scan: (id: UUID) => api.post<{ job: CollectionJob }>(`${base}/${enc(id)}/scan`),
  preview: (id: UUID) => api.post<{ job: CollectionJob }>(`${base}/${enc(id)}/preview`, { include_replication: true }),
  complete: (id: UUID, previewJobId?: UUID) => api.post<{ job: CollectionJob }>(`${base}/${enc(id)}/complete`, previewJobId ? { preview_job_id: previewJobId } : {}),
  profiles: () => api.get<{ items: { id: UUID; name: string; scope: string; official_key?: string | null }[] }>("/collection-profiles"),
};

export const experienceKeys = {
  overview: ["collections", "overview"] as const,
  milestones: ["collections", "milestones"] as const,
  history: (id: UUID) => ["collections", "history", id] as const,
  shares: (id: UUID) => ["collections", "shares", id] as const,
  listen: (id: UUID, mode: ListenMode) => ["collections", "listen", id, mode] as const,
  matrix: (id: UUID, params: MatrixParams) => ["collections", "matrix", id, params] as const,
  videos: (params: VideoParams) => ["collections", "videos", params] as const,
  videoSummary: (params: Pick<VideoParams, "kind" | "collection_id">) => ["collections", "videos", "summary", params] as const,
  profiles: ["collections", "profiles"] as const,
};

/** Save a text or JSON value as a file in the browser. */
export function saveFile(contents: string, name: string, type: string): void {
  const blob = new Blob([contents], { type });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** "1.2 GB" for byte counts (estimates are labelled where they're shown). */
export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${unit === 0 ? value : value.toFixed(value >= 10 ? 0 : 1)} ${units[unit]}`;
}
