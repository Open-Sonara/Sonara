/**
 * Sonara Vault (Phase 40), W2: the Explorer (`/vault/explorer`): a recovery point's contents read from its index
 * (`GET /vault/recovery-points/{id}/contents`), one entity as recorded, comparing two points and "what changed
 * between two dates" (API.md, Vault, "Restores and the explorer"; server `services/vault/restore_explorer.py`).
 * Current permissions apply on the server: the answers hold only what the person may see today.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { vaultKeys } from "./realtime";

const enc = encodeURIComponent;

/** The kinds a point's index holds (`restore_index.KINDS`), plus `media` (the files it holds). */
export const EXPLORER_KINDS = ["tracks", "albums", "artists", "playlists", "folders", "collections", "workflows", "blends", "dashboards", "reports", "visualizer_presets", "visualizer_collections", "profiles", "settings", "users"] as const;
export type ExplorerKind = (typeof EXPLORER_KINDS)[number];
export type ExplorerListKind = ExplorerKind | "media";
export const EXPLORER_SECTIONS = ["deleted", "configuration", "operations"] as const;
export type ExplorerSection = (typeof EXPLORER_SECTIONS)[number];

export const KIND_LABELS: Record<ExplorerListKind, string> = {
  tracks: "Recordings",
  albums: "Albums",
  artists: "Artists",
  playlists: "Playlists",
  folders: "Playlist folders",
  collections: "Collections",
  workflows: "Workflows",
  blends: "Blends",
  dashboards: "Dashboards",
  reports: "Reports",
  visualizer_presets: "Visualizer presets",
  visualizer_collections: "Visualizer collections",
  profiles: "Profiles",
  settings: "Settings",
  users: "Accounts",
  media: "Files",
};

/** Kinds only some people see: accounts and settings for `vault.manage`, profiles and files for `vault.restore`. */
export function kindVisible(kind: ExplorerListKind, access: { restore: boolean; manage: boolean }): boolean {
  if (kind === "users" || kind === "settings") return access.manage;
  if (kind === "profiles" || kind === "media") return access.restore || access.manage;
  return true;
}

// --- shapes ----------------------------------------------------------------------------------------------------

/** A point as the Explorer names it (`restore_explorer.point_summary`). */
export interface ExplorerPoint {
  id: UUID;
  kind: string;
  status: string;
  created_at: string;
  completed_at: string | null;
  categories: string[];
  note: string | null;
}

/** The point's index isn't built yet: a `reindex` job reads it; try again when it finishes. */
export interface PreparingAnswer {
  state: "preparing";
  point?: ExplorerPoint;
  job_id?: UUID | null;
  job_ids?: UUID[];
  message: string;
}

/** One entity as the point's catalog recorded it. Optional fields depend on the kind. */
export interface ExplorerItem {
  kind: ExplorerKind;
  id: string;
  name: string;
  owner_id: string | null;
  /** The catalog recorded it as deleted at the time of the point. */
  deleted: boolean;
  /** Profiles: `quality_profile`, `collection_profile`, `monitoring_profile`; playlists: `manual` or `smart`; Blends (Phase 42): `duo` or `group`. */
  type?: string;
  artists?: unknown;
  album?: unknown;
  duration_ms?: number | null;
  isrc?: string | null;
  mbid?: string | null;
  musicbrainz_id?: string | null;
  entry_count?: number | null;
  track_count?: number | null;
  scope?: string | null;
  enabled?: boolean | null;
  is_active?: boolean | null;
  year?: number | null;
  explicit?: boolean | null;
}

/** A file the point holds (incremental points resolve it through their chain). Never an object name. */
export interface ExplorerFile {
  type: string;
  id: string;
  track_id: string | null;
  library_root_id: string | null;
  file_name: string | null;
  relative_path: string | null;
  size: number | null;
  sha256: string | null;
  state: string | null;
  point_id: string;
  track_name?: string | null;
}

export type ExplorerCounts = Partial<Record<ExplorerListKind, number>>;

export interface ContentsReady {
  state: "ready";
  point: ExplorerPoint;
  counts: ExplorerCounts;
  has_catalog: boolean;
  has_database: boolean;
  has_config: boolean;
  items: (ExplorerItem | ExplorerFile)[];
  next_cursor: string | null;
}

export type ContentsAnswer = ContentsReady | PreparingAnswer;

export interface ExplorerEntity extends ExplorerItem {
  state: "ready";
  point: ExplorerPoint;
  /** The full catalog record. */
  data: Record<string, unknown>;
  /** Recordings: the point's files for it. */
  media?: ExplorerFile[];
}

export type EntityAnswer = ExplorerEntity | PreparingAnswer;

export interface DeletedSection {
  point: ExplorerPoint;
  recycle_bin: { id: UUID; entity_type: string; entity_id: string; label: string; deleted_at: string; restorable: boolean; expires_at: string | null }[];
  /** Managers only: permanent deletions since the point, by kind (never their subjects). */
  deletion_records?: Record<string, number>;
}

export interface ConfigurationSection {
  point: ExplorerPoint;
  available: boolean;
  groups: { name: string; values: unknown }[];
}

export interface OperationsSection {
  point: ExplorerPoint;
  items: { id: UUID; kind: string; status: string; summary: string | null; origin: string; created_at: string; finished_at: string | null; this_point: boolean }[];
}

export type Change = "added" | "removed" | "modified";
export const CHANGES: readonly Change[] = ["added", "removed", "modified"];
export const CHANGE_LABELS: Record<Change, string> = { added: "Added", removed: "Removed", modified: "Changed" };

export interface CompareReady {
  state: "ready";
  from: ExplorerPoint;
  to: ExplorerPoint;
  counts: Partial<Record<ExplorerKind, Record<Change, number>>>;
  items: (ExplorerItem & { change: Change })[];
  next_cursor: string | null;
  /** "Changes between dates" only: the dates asked for and how far the points used are from them. */
  requested?: { from: string; to: string };
  offset_s?: { from: number; to: number };
  /** "Changes between dates": the same point is nearest to both dates, so nothing was compared. */
  same_point?: boolean;
  message?: string;
}

export interface ComparePreparing {
  state: "preparing";
  from: ExplorerPoint;
  to: ExplorerPoint;
  job_ids: UUID[];
  message: string;
}

export type CompareAnswer = CompareReady | ComparePreparing;

/** A recovery point in the picker (`GET /vault/recovery-points`, `vault.restore`): only the fields the Explorer uses. */
export interface PointListItem {
  id: UUID;
  kind: string;
  status: string;
  policy_name: string | null;
  categories: string[];
  pinned: boolean;
  legacy: boolean;
  verification: string;
  note: string | null;
  created_at: string;
  completed_at: string | null;
}

export interface PointListPage {
  items: PointListItem[];
  next_cursor: string | null;
}

// --- client ----------------------------------------------------------------------------------------------------

export interface ContentsQuery {
  kind?: ExplorerListKind;
  q?: string;
  include_deleted?: boolean;
  owner_id?: string;
  album_id?: string;
  artist_id?: string;
}

export const explorerApi = {
  points: (cursor?: string | null) => api.get<PointListPage>("/vault/recovery-points", { query: { limit: 50, cursor: cursor ?? undefined } }),
  contents: (pointId: UUID, query: ContentsQuery = {}, cursor?: string | null) =>
    api.get<ContentsAnswer>(`/vault/recovery-points/${enc(pointId)}/contents`, {
      query: {
        kind: query.kind,
        q: query.q?.trim() || undefined,
        include_deleted: query.include_deleted === false ? false : undefined,
        owner_id: query.owner_id,
        album_id: query.album_id,
        artist_id: query.artist_id,
        cursor: cursor ?? undefined,
        limit: 50,
      },
    }),
  section: <T>(pointId: UUID, section: ExplorerSection) => api.get<T | PreparingAnswer>(`/vault/recovery-points/${enc(pointId)}/contents`, { query: { section } }),
  entity: (pointId: UUID, kind: ExplorerKind, id: string) => api.get<EntityAnswer>(`/vault/recovery-points/${enc(pointId)}/contents/${enc(kind)}/${enc(id)}`),
  compare: (from: UUID, to: UUID, kind?: ExplorerKind | null, change?: Change | null, cursor?: string | null) =>
    api.post<CompareAnswer>("/vault/recovery-points/compare", { from_point_id: from, to_point_id: to, kind: kind ?? undefined, change: kind ? (change ?? undefined) : undefined, cursor: cursor ?? undefined, limit: 50 }),
  changes: (from: string, to: string, kind?: ExplorerKind | null, change?: Change | null, cursor?: string | null) =>
    api.get<CompareAnswer>("/vault/changes", { query: { from, to, kind: kind ?? undefined, change: kind ? (change ?? undefined) : undefined, cursor: cursor ?? undefined, limit: 50 } }),
};

/**
 * The Explorer's queries sit under the point's key (`vaultKeys.point(id)`), so the realtime refresh that follows a
 * point's jobs (its index being read) reaches them; comparisons sit under the older point's.
 */
export const explorerKeys = {
  pointList: [...vaultKeys.points, "explorer-list"] as const,
  contents: (pointId: UUID, query: ContentsQuery) => [...vaultKeys.point(pointId), "explorer", "contents", query] as const,
  section: (pointId: UUID, section: ExplorerSection) => [...vaultKeys.point(pointId), "explorer", "section", section] as const,
  entity: (pointId: UUID, kind: string, id: string) => [...vaultKeys.point(pointId), "explorer", "entity", kind, id] as const,
  compare: (from: UUID, to: UUID, kind: string | null, change: string | null) => [...vaultKeys.point(from), "explorer", "compare", to, kind, change] as const,
  changes: (from: string, to: string, kind: string | null, change: string | null) => [...vaultKeys.points, "explorer-changes", from, to, kind, change] as const,
};

// --- logic -----------------------------------------------------------------------------------------------------

export function isPreparing(answer: { state?: string } | null | undefined): answer is PreparingAnswer {
  return answer?.state === "preparing";
}

/** Points whose contents can be read (`restore_points.READABLE_POINTS`). */
export function browsable(point: Pick<PointListItem, "status">): boolean {
  return point.status === "complete" || point.status === "partial";
}

const POINT_KIND_LABELS: Record<string, string> = {
  full: "Full",
  incremental: "Incremental",
  differential: "Differential",
  metadata: "Database and settings",
  media: "Media only",
  configuration: "Settings only",
  operation: "Before an operation",
  upgrade: "Before an upgrade",
  legacy: "From an earlier version",
};

export function pointKindLabel(kind: string): string {
  return POINT_KIND_LABELS[kind] ?? kind;
}

/** "Full backup of 3 Dec 2026, 03:00" style name for a point; the caller formats the date. */
export function pointName(point: Pick<ExplorerPoint, "kind" | "created_at">, format: (iso: string) => string): string {
  return `${pointKindLabel(point.kind)} · ${format(point.created_at)}`;
}

function names(value: unknown): string[] {
  if (!Array.isArray(value)) return typeof value === "string" && value ? [value] : [];
  return value
    .map((v) => (typeof v === "string" ? v : v && typeof v === "object" && typeof (v as { name?: unknown }).name === "string" ? (v as { name: string }).name : null))
    .filter((v): v is string => Boolean(v));
}

function albumTitle(value: unknown): string | null {
  if (typeof value === "string" && value) return value;
  if (value && typeof value === "object") {
    const v = value as { title?: unknown; name?: unknown };
    if (typeof v.title === "string" && v.title) return v.title;
    if (typeof v.name === "string" && v.name) return v.name;
  }
  return null;
}

/** The second line of an item: artists and album for recordings, entries for playlists, and so on. */
export function itemDetails(item: ExplorerItem): string {
  const parts: string[] = [];
  const artists = names(item.artists);
  if (artists.length) parts.push(artists.join(", "));
  const album = albumTitle(item.album);
  if (album) parts.push(album);
  if (typeof item.year === "number") parts.push(String(item.year));
  if (typeof item.entry_count === "number") parts.push(item.entry_count === 1 ? "1 track" : `${item.entry_count.toLocaleString("en-US")} tracks`);
  if (typeof item.track_count === "number") parts.push(item.track_count === 1 ? "1 track" : `${item.track_count.toLocaleString("en-US")} tracks`);
  if (item.type && item.kind === "profiles") parts.push(PROFILE_LABELS[item.type] ?? item.type);
  if (item.type === "smart" && item.kind === "playlists") parts.push("Smart playlist");
  if (item.kind === "blends" && item.type === "duo") parts.push("Duo");
  if (item.explicit) parts.push("Explicit");
  return parts.join(" · ");
}

const PROFILE_LABELS: Record<string, string> = {
  quality_profile: "Quality profile",
  collection_profile: "Collection profile",
  monitoring_profile: "Monitoring profile",
};

/**
 * The restore selection type for an Explorer item (`restore_apply.SPECS`), or null when it isn't restored from a
 * recovery point (artists come back with their recordings and albums; accounts only with a whole-instance restore).
 */
export function restoreType(item: Pick<ExplorerItem, "kind" | "type"> | { kind: "media"; type?: string }): string | null {
  switch (item.kind) {
    case "tracks":
      return "recording";
    case "albums":
      return "album";
    case "playlists":
      return "playlist";
    case "folders":
      return "playlist_folder";
    case "collections":
      return "collection";
    case "workflows":
      return "workflow";
    case "blends":
      return "blend";
    case "dashboards":
      return "insights_dashboard";
    case "reports":
      return "insights_report";
    case "visualizer_presets":
      return "visualizer_preset";
    case "visualizer_collections":
      return "visualizer_collection";
    case "settings":
      return "settings";
    case "profiles":
      return item.type === "quality_profile" || item.type === "collection_profile" ? item.type : null;
    case "media":
      return item.type === "audio" ? "audio_file" : null;
    default:
      return null;
  }
}

/** Why an item can't be selected for a restore (null when it can). */
export function notRestorableReason(item: Pick<ExplorerItem, "kind" | "type">): string | null {
  if (restoreType(item) !== null) return null;
  if (item.kind === "artists") return "Artists come back with their albums and recordings: select those.";
  if (item.kind === "users") return "Accounts come back only with a restore of the whole server (command line).";
  if (item.kind === "profiles") return "This kind of profile can’t be restored from a recovery point.";
  return "This can’t be restored from a recovery point.";
}

export interface RestoreViewer {
  id: string;
  restore: boolean;
  manage: boolean;
}

/**
 * Why the person can't restore an item (null when they can), following the server's rules (`restores._may_type`
 * and `_owner_ok`): library items and files need `vault.restore`, settings `vault.manage`, and personal things
 * (playlists, folders, collections, workflows, Blends) are one's own unless one manages Vault.
 */
export function restoreBlock(item: Pick<ExplorerItem, "kind" | "type" | "owner_id">, viewer: RestoreViewer): string | null {
  const type = restoreType(item);
  if (type === null) return notRestorableReason(item);
  if (viewer.manage) return null;
  if (type === "settings") return "Only Vault managers can restore settings.";
  if (type === "recording" || type === "album" || type === "audio_file" || type === "quality_profile" || type === "collection_profile") {
    return viewer.restore ? null : "Restoring library items needs the vault.restore permission.";
  }
  if (!item.owner_id) return viewer.restore ? null : "It belongs to the whole library: restoring it needs the vault.restore permission.";
  return item.owner_id === viewer.id ? null : "Only its owner or a Vault manager can restore it.";
}

const OPERATION_KIND_LABELS: Record<string, string> = {
  "library_root.remove": "Library removed",
  "tracks.purge": "Recordings deleted permanently",
  "audio_file.purge": "Audio file deleted permanently",
  "duplicates.merge": "Duplicates merged",
  "inbox.rollback": "Inbox import rolled back",
  "inbox.delete_file": "Inbox file deleted",
  "compilations.remove_original": "Compilation original removed",
  "quality.replace": "Quality replacement",
  "storage.delete_source": "Storage source deleted",
  "library.rewrite_tags": "Tags written to files",
  "library.organize": "Library organized",
  "metadata.merge": "Metadata merged",
  "metadata.bulk_edit": "Metadata bulk edit",
  "playlist.replace": "Playlist replaced",
  "migration.import": "Migration import",
  "user.delete": "Account deleted",
  "flow.replace": "Workflow replaced",
  "settings.change": "Settings changed",
  "db.upgrade": "Database upgrade",
  "collections.cleanup": "Collections cleaned up",
  "privacy.delete": "Personal data deleted",
  "flow.checkpoint": "Flow checkpoint",
};

export function operationKindLabel(kind: string): string {
  return OPERATION_KIND_LABELS[kind] ?? kind.replace(/[._]/g, " ");
}

/** "3 hours", "2 days": how far a point used for "changes between dates" is from the date asked for. */
export function offsetText(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return "less than a minute";
  const minutes = Math.round(s / 60);
  if (minutes < 60) return minutes === 1 ? "1 minute" : `${minutes} minutes`;
  const hours = Math.round(s / 3600);
  if (hours < 48) return hours === 1 ? "1 hour" : `${hours} hours`;
  const days = Math.round(s / 86_400);
  return days === 1 ? "1 day" : `${days.toLocaleString("en-US")} days`;
}

/** Sum of a kind's added, removed and changed counts. */
export function changeTotal(counts: Record<Change, number> | undefined): number {
  return counts ? counts.added + counts.removed + counts.modified : 0;
}

/** `datetime-local` value → ISO string (local time), or null for an empty or invalid value. */
export function localToIso(value: string): string | null {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date.toISOString();
}

/** ISO → `datetime-local` value in local time ("2026-12-01T10:00"). */
export function isoToLocal(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}
