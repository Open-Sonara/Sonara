/**
 * Sonara Time Machine (Phase 41), W2: historical playlists (docs/API.md "Time Machine → Historical playlists"): your
 * own playlists through Sonara Vault's revisions. A revision holds the playlist as it was until that revision was made
 * (it's captured just before a change), so a version is "from the previous revision until this one"; the oldest kept
 * one began at a time Sonara doesn't know. Versions are kept from Sonara 1.12.0 on, within Vault's retention. A version
 * can be played or saved as a new playlist; the original is never changed here (restoring one is Vault's own flow).
 * Needs `vault.use` (and no demo guests), like Vault.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { ISODateTime } from "@/lib/api/types";
import { formatDate, formatDateTime } from "@/lib/utils/format";
import { timeMachineKeys } from "./realtime";
import type { TimeMachineItem, TimeMachineWarning } from "./types";

const BASE = "/timemachine/playlists";
const enc = encodeURIComponent;

export interface HistoricalPlaylist {
  id: string;
  name: string;
  kind: string;
  smart: boolean;
  entries: number;
  created_at: ISODateTime;
  versions: number;
  oldest_version_at: ISODateTime | null;
  newest_version_at: ISODateTime | null;
}

export interface DeletedPlaylist {
  id: string;
  name: string;
  bin_entry_id: string;
  deleted_at: ISODateTime;
  expires_at: ISODateTime | null;
  restorable: boolean;
  versions: number;
  oldest_version_at: ISODateTime | null;
  newest_version_at: ISODateTime | null;
}

export interface PlaylistListPage {
  items: HistoricalPlaylist[];
  total: number;
  deleted: DeletedPlaylist[];
  warnings: TimeMachineWarning[];
}

export interface PlaylistHead {
  id: string;
  name: string;
  smart: boolean;
  deleted: boolean;
  kind: string | null;
  created_at: ISODateTime | null;
  entries: number | null;
  deleted_at: ISODateTime | null;
  bin_entry_id: string | null;
  restorable: boolean | null;
  expires_at: ISODateTime | null;
}

export interface PlaylistVersion {
  /** The revision's id; null for the playlist as it is now (or as the recycle bin keeps it). */
  id: string | null;
  kind: "current" | "deleted" | "revision";
  number: number | null;
  name: string;
  entries: number | null;
  /** When it began: the previous revision's time; null when Sonara doesn't know. */
  valid_from: ISODateTime | null;
  /** When it was replaced (its revision's time); null for the current state. */
  valid_until: ISODateTime | null;
  from_known: boolean;
  source: string | null;
  summary: string | null;
  significant: boolean | null;
  /** For the current or deleted state: whether its content can be read. */
  available?: boolean;
}

export interface VersionsPage {
  playlist: PlaylistHead;
  /** Newest first: the current (or deleted) state, then each revision. */
  versions: PlaylistVersion[];
  count: number;
  warnings: TimeMachineWarning[];
  notes: string[];
}

export interface VersionContent {
  playlist: PlaylistHead;
  version: PlaylistVersion | null;
  rules_only?: boolean;
  rules?: unknown;
  items: TimeMachineItem[];
  total: number;
  hidden: number;
  references: number;
  warnings: TimeMachineWarning[];
  notes: string[];
}

export interface PlaylistAt extends VersionContent {
  instant: ISODateTime;
  exists: boolean;
  reason: "not_created" | "deleted" | null;
  certain: boolean;
}

export interface RemovedPage {
  playlist: PlaylistHead;
  items: TimeMachineItem[];
  total: number;
  hidden: number;
  references: number;
  steps: { at: ISODateTime; added: number; removed: number; moved: number; fields: string[] }[];
  warnings: TimeMachineWarning[];
  notes: string[];
}

export interface SavedVersion {
  playlist_id: string;
  name: string;
  entries: number;
  slots: number;
  hidden: number;
  skipped: number;
}

export const PAGE_SIZE = 200;

export const historicalPlaylistsApi = {
  list: ({ q, limit, offset }: { q?: string; limit?: number; offset?: number } = {}) => api.get<PlaylistListPage>(BASE, { query: { q: q || undefined, limit, offset } }),
  versions: (id: string) => api.get<VersionsPage>(`${BASE}/${enc(id)}/versions`),
  versionItems: (id: string, revisionId: string, offset = 0) =>
    api.get<VersionContent>(`${BASE}/${enc(id)}/versions/${enc(revisionId)}/items`, { query: { limit: PAGE_SIZE, offset } }),
  at: (id: string, when: { date: string } | { at: string }, offset = 0) => api.get<PlaylistAt>(`${BASE}/${enc(id)}/at`, { query: { ...when, limit: PAGE_SIZE, offset } }),
  removed: (id: string, offset = 0) => api.get<RemovedPage>(`${BASE}/${enc(id)}/removed`, { query: { limit: PAGE_SIZE, offset } }),
  saveVersion: (id: string, revisionId: string, name?: string) => api.post<SavedVersion>(`${BASE}/${enc(id)}/versions/${enc(revisionId)}/save`, { name: name || undefined }),
};

export const historicalPlaylistKeys = {
  all: [...timeMachineKeys.all, "playlists"] as const,
  list: (q: string) => [...timeMachineKeys.all, "playlists", "list", q] as const,
  versions: (id: string) => [...timeMachineKeys.all, "playlists", id, "versions"] as const,
  version: (id: string, revisionId: string) => [...timeMachineKeys.all, "playlists", id, "version", revisionId] as const,
  at: (id: string, when: string) => [...timeMachineKeys.all, "playlists", id, "at", when] as const,
  removed: (id: string) => [...timeMachineKeys.all, "playlists", id, "removed"] as const,
};

/** Versions oldest first (the slider's order). */
export function chronological(versions: readonly PlaylistVersion[]): PlaylistVersion[] {
  return [...versions].reverse();
}

/** A stable key for a version (revisions by id, the current or deleted state by its kind). */
export function versionKey(version: Pick<PlaylistVersion, "id" | "kind">): string {
  return version.id ?? version.kind;
}

/** "From 3 May 2026 until 9 June 2026", "Until 9 June 2026 (when it began isn't known)", "Since 9 June 2026 (now)". */
export function versionSpan(version: Pick<PlaylistVersion, "kind" | "valid_from" | "valid_until">): string {
  const from = version.valid_from ? formatDateTime(version.valid_from) : null;
  const until = version.valid_until ? formatDateTime(version.valid_until) : null;
  if (version.kind === "current") return from ? `Since ${from} (as it is now)` : "As it is now";
  if (version.kind === "deleted") return until ? `As it was when deleted on ${until}` : "As it was when deleted";
  if (from && until) return `From ${from} until ${until}`;
  if (until) return `Until ${until} (when it began isn’t known)`;
  return "When it was kept isn’t known";
}

/** The slider's words for a version: "Version 3 of 5: until 9 Jun 2026, 42 entries". */
export function versionValueText(version: PlaylistVersion, index: number, count: number): string {
  const entries = version.entries === null ? "" : `, ${version.entries === 1 ? "1 entry" : `${version.entries.toLocaleString("en-US")} entries`}`;
  const what = version.kind === "current" ? "As it is now" : version.kind === "deleted" ? "As it was when deleted" : `Until ${version.valid_until ? formatDate(version.valid_until) : "an unknown time"}`;
  return `Version ${index + 1} of ${count}: ${what}${entries}`;
}

/** A short label for a version (buttons, compare labels). */
export function versionLabel(version: Pick<PlaylistVersion, "kind" | "number" | "valid_until">): string {
  if (version.kind === "current") return "The playlist now";
  if (version.kind === "deleted") return "When it was deleted";
  return version.valid_until ? `The version until ${formatDate(version.valid_until)}` : `Version ${version.number ?? ""}`.trim();
}

/** Why a playlist didn't exist at the moment asked about. */
export const NOT_THERE_TEXT: Record<"not_created" | "deleted", string> = {
  not_created: "This playlist hadn’t been made yet then.",
  deleted: "This playlist had been deleted by then.",
};

/** The Vault page to restore a playlist's revision (Vault's own restore flow; never from here). */
export function vaultRevisionsHref(playlist: Pick<PlaylistHead, "id" | "smart">): string {
  return `/vault/revisions?entity_type=${playlist.smart ? "smart_playlist" : "playlist"}&entity_id=${enc(playlist.id)}`;
}

/** "1.12.0" note: what the API warns when history is shorter than the playlist. */
export const REVISIONS_START = "Sonara keeps playlist versions from 1.12.0 on, so earlier changes aren’t known.";

/** What a step changed, in words: "3 added, 1 removed, 2 moved, name changed". */
export function stepText(step: RemovedPage["steps"][number]): string {
  const parts: string[] = [];
  if (step.added) parts.push(`${step.added.toLocaleString("en-US")} added`);
  if (step.removed) parts.push(`${step.removed.toLocaleString("en-US")} removed`);
  if (step.moved) parts.push(`${step.moved.toLocaleString("en-US")} moved`);
  for (const field of step.fields) parts.push(`${field.replace(/_/g, " ")} changed`);
  return parts.length ? parts.join(", ") : "No change to its entries";
}
