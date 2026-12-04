/**
 * Sonara Collections (Phase 35): the shapes of `/api/v1/collections` (docs/API.md "Sonara Collections").
 * Kept apart from the desktop-synced `lib/api/types.ts`; builders add fields here.
 */
import type { UUID } from "@/lib/api/types";

export const COLLECTION_KINDS = ["artist", "release", "release_group", "recording_set", "version_set", "video_set", "dynamic", "custom"] as const;
/** Built-in kinds; module kinds look like `module:<module id>:<key>` (not offered yet). */
export type CollectionKind = (typeof COLLECTION_KINDS)[number] | (string & {});
export type CollectionScope = "personal" | "shared" | "system";
export type CollectionState = "active" | "paused" | "archived";
export type CollectionAccess = "owner" | "manage" | "edit" | "view";
export const MONITORING_MODES = ["disabled", "manual", "selected", "studio", "existing", "future", "full", "completionist", "custom"] as const;
export type MonitoringMode = (typeof MONITORING_MODES)[number];
/** The acquisition vocabulary Discover already uses: off, suggest, ask (request approval), wishlist, automatic. */
export const ACQUISITION_MODES = ["disabled", "suggest", "ask", "wishlist", "auto"] as const;
export type AcquisitionMode = (typeof ACQUISITION_MODES)[number];

export interface CollectionStats {
  eligible: number;
  satisfied: number;
  owned: number;
  playable: number;
  quality_ok: number;
  replicated: number;
  unverified: number;
  missing: number;
  excluded: number;
  /** Satisfied / eligible in %, or null: not applicable (nothing eligible). */
  completion: number | null;
  provisional: boolean;
  extra: Record<string, unknown>;
  computed_at: string | null;
}

export interface Collection {
  id: UUID;
  kind: CollectionKind;
  name: string;
  description: string | null;
  scope: CollectionScope;
  owner_id: UUID | null;
  owner_name: string | null;
  access: CollectionAccess;
  state: CollectionState;
  state_changed_at: string | null;
  definition: Record<string, unknown>;
  artist_id: UUID | null;
  album_id: UUID | null;
  release_group_id: UUID | null;
  edition_id: UUID | null;
  profile_id: UUID | null;
  monitoring: MonitoringMode;
  acquisition_mode: AcquisitionMode;
  artwork_id: UUID | null;
  artwork_url: string | null;
  origin: string;
  needs_review: boolean;
  stats: CollectionStats;
  refreshed_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface CollectionPage {
  items: Collection[];
  next_cursor: string | null;
}

export type CollectionListScope = "all" | "mine" | "personal" | "shared" | "system";
export type CollectionStateFilter = "current" | "active" | "paused" | "archived" | "all";
export type CollectionSort = "name" | "updated" | "completion";

export interface CollectionListParams {
  scope?: CollectionListScope;
  state?: CollectionStateFilter;
  kind?: string;
  q?: string;
  sort?: CollectionSort;
  limit?: number;
  cursor?: string | null;
}

export interface CollectionInput {
  kind: CollectionKind;
  name: string;
  description?: string | null;
  scope?: "personal" | "system";
  definition?: Record<string, unknown>;
  profile_id?: UUID | null;
  monitoring?: MonitoringMode;
  acquisition_mode?: AcquisitionMode;
  artwork_url?: string | null;
}

export interface CollectionPatch {
  name?: string;
  description?: string | null;
  definition?: Record<string, unknown>;
  profile_id?: UUID | null;
  monitoring?: MonitoringMode;
  acquisition_mode?: AcquisitionMode;
  artwork_url?: string | null;
}

export interface CollectionDeleted {
  id: UUID;
  name: string;
  requirements_removed: number;
  /** Always 0: deleting a definition never deletes media. */
  media_removed: number;
}

/** `GET /collections/config`: the server's switches (the limits and weights stay with administrators). */
export interface CollectionConfig {
  enabled: boolean;
  monitoring_enabled: boolean;
  auto_acquire_enabled: boolean;
  enrollment_enabled: boolean;
  max_collections_per_user: number;
}

export type CollectionJobKind = "scan" | "refresh" | "preview" | "complete" | "replicate" | "report" | "import" | "export" | "cleanup_preview" | "cleanup" | "reconcile";
export type CollectionJobState = "queued" | "running" | "ready" | "completed" | "failed" | "cancelled";

export interface CollectionJob {
  id: UUID;
  kind: CollectionJobKind;
  collection_id: UUID | null;
  state: CollectionJobState;
  progress: number | null;
  params: Record<string, unknown>;
  result: Record<string, unknown>;
  error: string | null;
  expires_at: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

/** Real-time events on the `collection` channel (snapshots; refetch on reconnect). */
export type CollectionEventType = "collection.progress" | "collection.updated" | "collection.review_changed" | "collection.monitoring_changed";
