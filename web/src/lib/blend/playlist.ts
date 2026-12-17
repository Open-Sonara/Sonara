/**
 * Sonara Blend (Phase 42), W2: a Blend's playlist and what people do with it: asking for a new one, previews of other
 * rules, what changed, past playlists, keeping a copy, saving or sharing it, and the tracks people added and pinned
 * (docs/API.md, "Making playlists, discoveries and past playlists" and "Voting, suggestions and curating"; server
 * `api/v1/blends_generation.py` and `api/v1/blends_voting.py`).
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import { isApiError } from "@/lib/api/errors";
import type { ISODateTime, UUID } from "@/lib/api/types";
import { formatDuration } from "@/lib/utils/format";
import type { BlendPlaylist, BlendPlaylistHead, BlendShares, BlendTrackItem } from "./items";
import { blendKeys } from "./keys";
import type { BlendItem, BlendJob, BlendRules, BlendTracks, BlendWarning } from "./types";
import type { By } from "./votes";

const enc = encodeURIComponent;
const base = (id: UUID) => `/blends/${enc(id)}`;

/** A track people added or pinned, with who did and their note. */
export type CuratedItem = BlendItem & {
  note: string | null;
  by: By;
  suggested: boolean;
  /** Yours only: whether your name is hidden beside it. */
  hide_name: boolean | null;
  /** False: a veto, an exclusion or a rule keeps it out at the moment. */
  in_playlist: boolean;
};

/** `GET /blends/{id}/curated`. */
export interface Curated {
  version: number;
  added: CuratedItem[];
  pinned: CuratedItem[];
  hidden: number;
  can_curate: boolean;
}

export type CuratedAdded = Curated & { skipped: { key: string; reason: string }[] };

/** `GET /blends/{id}/snapshots/{s}/changes`. */
export interface PlaylistChanges {
  previous: BlendPlaylistHead | null;
  added: BlendTracks & { items: BlendTrackItem[] };
  left: BlendTracks & { items: BlendTrackItem[] };
}

/** `GET /blends/{id}/snapshots/{s}`: a playlist with the rules it was made with. */
export type SnapshotDetail = BlendPlaylist & { rules: Partial<BlendRules> };

/** `GET /blends/{id}/previews/{job}`. */
export interface PreviewAnswer {
  job: BlendJob;
  playlist: PreviewPlaylist | null;
}

export interface PreviewPlaylist extends BlendTracks {
  made_at: ISODateTime;
  mode: string;
  weighting: string;
  rules: Partial<BlendRules>;
  tracks: number;
  new: number;
  left: number;
  duration_ms: number;
  shares: BlendShares;
  made_warnings: BlendWarning[];
  /** `new`: not in the current playlist. */
  items: BlendTrackItem[];
  /** In the current playlist now and wouldn't stay. */
  leaving: BlendTrackItem[];
}

/** What a preview may change (objects are merged into the Blend's settings, as `PATCH /blends/{id}` does). */
export interface PreviewChanges {
  mode?: string;
  weighting?: string;
  rules?: Record<string, unknown>;
}

export interface KeepAnswer {
  keep_playlist: boolean;
  playlist_id: UUID | null;
  tracks: number;
}

/** `POST /blends/{id}/snapshots/{s}/save-playlist`. */
export interface SavedFromSnapshot {
  playlist_id: UUID;
  name: string;
  added: number;
  substituted: number;
  unmatched: number;
  skipped: { title: string | null; artist: string | null; reason: string }[];
  hidden: number;
}

/** `POST /blends/{id}/playlists`. */
export interface SharedPlaylist {
  playlist_id: UUID;
  name: string;
  tracks: number;
  left_out: number;
  shared_with: number;
}

/** Another version in the library of a recording this Blend knows (`GET /blends/{id}/alternatives`). */
export type Alternative = BlendItem & { versions: { id: string; label: string }[] };

export interface AlternativesAnswer {
  key: string;
  items: Alternative[];
  missing: { id: UUID; status: string } | null;
}

/** Someone in the Blend (`GET /blends/{id}/members`), for choosing whom to share a playlist with. */
export interface BlendMemberRow {
  member_id: UUID;
  name: string;
  color: number | null;
  you: boolean;
  anonymous: boolean;
  kind: "user" | "guest";
  role: string;
  away: boolean;
}

export const playlistApi = {
  refresh: (id: UUID) => api.post<{ job: BlendJob }>(`${base(id)}/refresh`),
  /** A preview: with the Blend's own settings (`generate`), or with other ones (`configure`). Nothing is stored. */
  preview: (id: UUID, changes: PreviewChanges = {}) => api.post<{ job: BlendJob }>(`${base(id)}/generate`, { preview: true, ...changes }),
  readPreview: (id: UUID, jobId: UUID) => api.get<PreviewAnswer>(`${base(id)}/previews/${enc(jobId)}`),
  snapshot: (id: UUID, snapshotId: UUID) => api.get<SnapshotDetail>(`${base(id)}/snapshots/${enc(snapshotId)}`),
  changes: (id: UUID, snapshotId: UUID) => api.get<PlaylistChanges>(`${base(id)}/snapshots/${enc(snapshotId)}/changes`),
  saveSnapshotPlaylist: (id: UUID, snapshotId: UUID, name?: string) =>
    api.post<SavedFromSnapshot>(`${base(id)}/snapshots/${enc(snapshotId)}/save-playlist`, name ? { name } : {}),
  keep: (id: UUID, keep: boolean, remove = false) => api.put<KeepAnswer>(`${base(id)}/keep`, { keep, remove }),
  sharedPlaylist: (id: UUID, body: { name: string; description?: string; share_with: UUID[]; role?: "viewer" | "collaborator" }) =>
    api.post<SharedPlaylist>(`${base(id)}/playlists`, body),
  curated: (id: UUID) => api.get<Curated>(`${base(id)}/curated`),
  add: (id: UUID, body: { recording_keys: string[]; position?: number | null; note?: string | null; hide_name?: boolean }) =>
    api.post<CuratedAdded>(`${base(id)}/curated`, body),
  reorder: (id: UUID, expectedVersion: number, order: string[]) => api.patch<Curated>(`${base(id)}/curated`, { expected_version: expectedVersion, order }),
  changeCurated: (id: UUID, key: string, body: { note?: string | null; hide_name?: boolean }) => api.patch<Curated>(`${base(id)}/curated/${enc(key)}`, body),
  remove: (id: UUID, key: string) => api.delete<Curated>(`${base(id)}/curated/${enc(key)}`),
  pin: (id: UUID, key: string, hideName = false) => api.put<Curated>(`${base(id)}/pins/${enc(key)}`, { hide_name: hideName }),
  unpin: (id: UUID, key: string) => api.delete<Curated>(`${base(id)}/pins/${enc(key)}`),
  alternatives: (id: UUID, key: string) => api.get<AlternativesAnswer>(`${base(id)}/alternatives`, { query: { key } }),
  members: (id: UUID) => api.get<{ items: BlendMemberRow[] }>(`${base(id)}/members`),
};

/** Query keys under the root `blend.playlist.updated` refreshes (`blendKeys.tracks`). */
export const playlistKeys = {
  curated: (id: UUID) => [...blendKeys.tracks(id), "curated"] as const,
  changes: (id: UUID, snapshotId: UUID) => [...blendKeys.snapshots(id), snapshotId, "changes"] as const,
  snapshot: (id: UUID, snapshotId: UUID) => [...blendKeys.snapshots(id), snapshotId] as const,
  preview: (id: UUID, jobId: UUID) => [...blendKeys.one(id), "preview", jobId] as const,
  alternatives: (id: UUID, key: string) => [...blendKeys.tracks(id), "alternatives", key] as const,
  /** Members as the share dialog reads them (`blendKeys.members` is refreshed when people come and go). */
  members: (id: UUID) => [...blendKeys.members(id), "w2-share"] as const,
};

/**
 * Whom a playlist made from the Blend can be shared with: other people with an account whose name you see (the server
 * refuses anyone else). Their member ids stay in memory; the dialog never puts them in the page.
 */
export function shareCandidates(members: readonly BlendMemberRow[]): BlendMemberRow[] {
  return members.filter((m) => !m.you && !m.anonymous && !m.away && m.kind === "user" && Boolean(m.name?.trim()));
}

/** The two sections of a playlist in order: added by people (ordered by hand), then made for everyone. */
export function sections<T extends BlendItem>(items: readonly T[]): { added: T[]; made: T[] } {
  return { added: items.filter((i) => i.section === "curated"), made: items.filter((i) => i.section !== "curated") };
}

/**
 * The added tracks to show, in the server's order: each added track you can see, as the playlist shows it when it's in
 * it (so it plays and carries what plays instead), with who added it and their note.
 */
export function addedRows(curated: Curated | undefined, playlist: readonly BlendTrackItem[]): (BlendTrackItem & Partial<CuratedItem>)[] {
  if (!curated) return sections(playlist).added;
  const shown = new Map(playlist.filter((i) => i.section === "curated").map((i) => [i.key, i]));
  return curated.added.map((c) => {
    const there = shown.get(c.key);
    return there ? { ...there, note: c.note, by: c.by, suggested: c.suggested, hide_name: c.hide_name, in_playlist: true } : { ...c, in_playlist: c.in_playlist };
  });
}

/** Move `key` to `index` (0-based, in the order after it's taken out); null when nothing changes. */
export function moveKey(order: readonly string[], key: string, index: number): string[] | null {
  const from = order.indexOf(key);
  if (from < 0) return null;
  const rest = order.filter((k) => k !== key);
  const to = Math.max(0, Math.min(index, rest.length));
  const next = [...rest.slice(0, to), key, ...rest.slice(to)];
  return next.every((k, i) => k === order[i]) ? null : next;
}

/** Move `key` one place up (-1) or down (1); null at either end. */
export function nudgeKey(order: readonly string[], key: string, direction: -1 | 1): string[] | null {
  const from = order.indexOf(key);
  if (from < 0) return null;
  return moveKey(order, key, from + direction);
}

/** Whether `error` is the 409 of a list somebody changed since it was loaded. */
export function isVersionConflict(error: unknown): boolean {
  return isApiError(error) && error.status === 409 && error.code === "conflict";
}

/** When a new playlist can be asked for again (`details.retry_at` of 409 `blend_refresh_too_soon`), else null. */
export function retryAt(error: unknown): string | null {
  if (!isApiError(error) || error.code !== "blend_refresh_too_soon") return null;
  const at = error.details?.retry_at;
  return typeof at === "string" ? at : null;
}

/**
 * When the next new playlist may be asked for, from the server's cooldown after the last one (null: now). After a
 * failure it's always possible.
 */
export function cooldownUntil(lastGenerated: string | null, cooldownMinutes: number, failed: boolean, now: Date = new Date()): Date | null {
  if (failed || !lastGenerated || cooldownMinutes <= 0) return null;
  const at = new Date(new Date(lastGenerated).getTime() + cooldownMinutes * 60_000);
  return at.getTime() > now.getTime() ? at : null;
}

const tracks = (n: number) => (n === 1 ? "1 track" : `${n.toLocaleString("en-US")} tracks`);

/** "50 tracks · 3:12:04". */
export function sizeText(head: Pick<BlendPlaylistHead, "tracks" | "duration_ms">): string {
  const parts = [tracks(head.tracks)];
  if (head.duration_ms) parts.push(formatDuration(head.duration_ms / 1000));
  return parts.join(" · ");
}

/** "12 new tracks and 9 left since the last playlist." (null: nothing known or nothing changed). */
export function changesText(head: Pick<BlendPlaylistHead, "new" | "left">): string | null {
  const added = head.new ?? null;
  const left = head.left ?? null;
  if (added === null && left === null) return null;
  if (!added && !left) return "Nothing changed since the last playlist.";
  const parts: string[] = [];
  if (added) parts.push(`${tracks(added)} came in`);
  if (left) parts.push(`${tracks(left)} left`);
  return `${parts.join(" and ")} since the last playlist.`;
}

/** "Mostly tracks you know" for the familiarity 0–100. */
export function familiarityText(value: number): string {
  if (value >= 90) return "Only music people know";
  if (value >= 65) return "Mostly music people know";
  if (value >= 35) return "Known and new music in about equal parts";
  if (value >= 10) return "Mostly music that’s new to people";
  return "Music that’s new to people";
}

/** A rule set in plain sentences, for "Why these tracks?" and previews. `label` gives the words for codes. */
export function rulesSummary(rules: Partial<BlendRules>, label: (list: "availability" | "orders", id: string) => string | null): string[] {
  const out: string[] = [];
  if (rules.length) out.push(rules.length.unit === "minutes" ? `About ${rules.length.value} minutes long` : `Up to ${tracks(rules.length.value)}`);
  if (typeof rules.familiarity === "number") out.push(familiarityText(rules.familiarity));
  if (typeof rules.artist_max === "number") out.push(`At most ${tracks(rules.artist_max)} by one artist`);
  if (typeof rules.album_max === "number") out.push(`At most ${tracks(rules.album_max)} from one album`);
  if (rules.versions?.one_per_work) out.push("One version of each song");
  if (rules.content?.explicit === "clean_only") out.push("No explicit music");
  if (typeof rules.no_repeat_days === "number" && rules.no_repeat_days > 0) out.push(`A track that left doesn’t come back for ${rules.no_repeat_days} days`);
  if (rules.availability) {
    const words = label("availability", rules.availability);
    if (words) out.push(`Availability: ${words}`);
  }
  if (rules.order) {
    const words = label("orders", rules.order);
    if (words) out.push(`Order: ${words}`);
  }
  if (rules.external_discoveries) out.push("May include music from outside the library");
  return out;
}
