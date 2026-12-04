/**
 * Sonara Collections (Phase 35) and Sonara Storage: a collection's replication completeness (kept apart from what
 * it owns) and replicating it to a storage location (a Sonara Storage replication job). Not desktop-synced.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import type { JobState } from "@/lib/storage/types";

export interface ReplicationByLocation {
  location: { id: UUID; name: string; tier: string; remote: boolean };
  replicated: number;
  percent: number | null;
}

/** A storage replication job asked for a collection. */
export interface CollectionReplicationJob {
  job_id: UUID;
  kind: "storage_replication";
  name: string | null;
  state: JobState;
  items_total: number;
  items_done: number;
  bytes_total: number;
  schedule_at: string | null;
  created_at: string | null;
  location_id: UUID | null;
  estimate: Record<string, unknown> | null;
}

/** `GET /collections/{id}/replication`. `percent` is null when nothing is owned (not applicable). */
export interface CollectionReplication {
  owned: number;
  replicated: number;
  cloud: number;
  percent: number | null;
  by_location: ReplicationByLocation[];
  jobs: CollectionReplicationJob[];
}

export type ReplicaRole = "replica" | "backup" | "secondary";
export type ReplicaMedia = "audio" | "video" | "both";

export interface ReplicateOptions {
  role?: ReplicaRole;
  media?: ReplicaMedia;
  variants?: boolean;
  lossless_only?: boolean;
  defer?: "now" | "billing_period";
}

export interface ReplicateResult extends CollectionReplicationJob {
  url: string;
  starts: "after_review" | "by_itself";
}

const enc = encodeURIComponent;

export const collectionStorageApi = {
  replication: (id: UUID) => api.get<CollectionReplication>(`/collections/${enc(id)}/replication`),
  replicate: (id: UUID, body: { location_id: UUID; options: ReplicateOptions }) =>
    api.post<ReplicateResult>(`/collections/${enc(id)}/replicate`, body),
};

export const collectionStorageKeys = {
  replication: (id: UUID) => ["collections", "replication", id] as const,
};

export const ROLE_OPTIONS: { value: ReplicaRole; label: string; description: string }[] = [
  { value: "replica", label: "Read replica", description: "Used for playback when the original's storage is unavailable, and by network-aware routing." },
  { value: "backup", label: "Backup only", description: "Used only when nothing else can be played." },
  { value: "secondary", label: "Secondary copy", description: "An extra copy, without a special role." },
];

export const MEDIA_OPTIONS: { value: ReplicaMedia; label: string }[] = [
  { value: "audio", label: "Audio files" },
  { value: "video", label: "Music videos" },
  { value: "both", label: "Audio files and music videos" },
];

const count = (n: number) => n.toLocaleString("en-US");

/** "800 of 1,000 owned recordings (80 %)", or why it doesn't apply. */
export function replicationText(r: Pick<CollectionReplication, "owned" | "replicated" | "percent">): string {
  if (r.owned === 0 || r.percent === null) return "Not applicable: the collection doesn’t own any recordings yet";
  const percent = Number.isInteger(r.percent) ? String(r.percent) : r.percent.toFixed(1).replace(/\.0$/, "");
  return `${count(r.replicated)} of ${count(r.owned)} owned recording${r.owned === 1 ? "" : "s"} (${percent} %)`;
}

/** "Read replica on R2: 800 recordings", for one location. */
export function locationText(entry: ReplicationByLocation): string {
  return `${entry.location.name}${entry.location.remote ? " (cloud)" : ""}: ${count(entry.replicated)} recording${entry.replicated === 1 ? "" : "s"}`;
}
