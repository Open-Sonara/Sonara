/**
 * Sonara Time Machine (Phase 41), W2: the historical library (docs/API.md "Time Machine → Historical library"): what
 * your library held at a moment, from Sonara Vault's recovery points (exact: the point's catalog, opened only when you
 * ask, `vault.use`), or approximately around a date from when files were added to Sonara (anyone). Nothing is restored
 * here: restoring is Vault's own flow (its explorer and restores). A playlist can be made from what a point held.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { ISODateTime } from "@/lib/api/types";
import { timeMachineKeys } from "./realtime";
import type { TimeMachineItem, TimeMachineWarning } from "./types";

const BASE = "/timemachine/library";
const enc = encodeURIComponent;

export const LIBRARY_KINDS = ["tracks", "albums", "artists", "playlists"] as const;
export type LibraryKind = (typeof LIBRARY_KINDS)[number];

export const LIBRARY_KIND_LABELS: Record<LibraryKind, string> = { tracks: "Tracks", albums: "Albums", artists: "Artists", playlists: "Your playlists" };

export interface RecoveryPointSummary {
  id: string;
  created_at: ISODateTime;
  /** Vault's point kind (`complete`, `partial`, …). */
  kind: string;
  has_catalog: boolean;
  /** It holds a catalog and a destination holding it can be read now. */
  explorable: boolean;
  /** Its local index is built: its contents can be read. */
  opened: boolean;
  preparing: boolean;
  job_id: string | null;
}

export interface PointsPage {
  items: RecoveryPointSummary[];
  next_cursor: string | null;
  warnings: TimeMachineWarning[];
}

export interface OpenAnswer {
  state: "ready" | "preparing";
  point: RecoveryPointSummary;
  job_id: string | null;
  message: string | null;
}

export interface LibraryRecord {
  id: string;
  name: string | null;
  deleted?: boolean;
  /** As the catalog kept them: names, or `{ id, name }` records. */
  artists?: unknown;
  album?: unknown;
  year?: number | null;
  entry_count?: number | null;
  type?: string | null;
  track_count?: number | null;
  kind: Exclude<LibraryKind, "tracks">;
  /** It's in your library now. */
  exists_now: boolean;
}

export type Counts = Partial<Record<LibraryKind, number>>;

export type ContentsAnswer =
  | { state: "ready"; point: RecoveryPointSummary; counts: Counts; items: (TimeMachineItem | LibraryRecord)[]; hidden: number; next_cursor: string | null; warnings: TimeMachineWarning[] }
  | { state: "not_opened" | "preparing"; point: RecoveryPointSummary; job_id: string | null; message: string };

export type DetailAnswer =
  | { state: "ready"; point: RecoveryPointSummary; kind: LibraryKind; id: string; name: string | null; deleted: boolean; data: Record<string, unknown>; items: TimeMachineItem[]; hidden: number; total: number; warnings: TimeMachineWarning[] }
  | { state: "not_opened" | "preparing"; point: RecoveryPointSummary; job_id: string | null; message: string };

export interface ContentsQuery {
  kind?: LibraryKind;
  q?: string;
  album_id?: string;
  artist_id?: string;
  cursor?: string | null;
  limit?: number;
}

export type PlaylistSource = "tracks" | "album" | "artist" | "playlist";

export interface PointPlaylist {
  playlist_id: string;
  name: string;
  entries: number;
  slots: number;
  hidden: number;
  skipped: number;
}

export interface AroundAnswer {
  date: string;
  instant: ISODateTime;
  approximate: true;
  /** The API's words for how approximate this is. */
  label: string;
  counts: { tracks: number; albums: number; artists: number; added_in_previous_30_days: number; added_since: number };
  items: TimeMachineItem[];
  next_cursor: string | null;
  /** With `vault.use`: the explorable recovery point nearest the day. */
  nearest_point: RecoveryPointSummary | null;
  warnings: TimeMachineWarning[];
}

export const historicalLibraryApi = {
  points: (cursor?: string | null) => api.get<PointsPage>(`${BASE}/points`, { query: { limit: 50, cursor: cursor || undefined } }),
  open: (id: string) => api.post<OpenAnswer>(`${BASE}/points/${enc(id)}/open`),
  contents: (id: string, { kind, q, album_id, artist_id, cursor, limit }: ContentsQuery = {}) =>
    api.get<ContentsAnswer>(`${BASE}/points/${enc(id)}/contents`, { query: { kind, q: q || undefined, album_id, artist_id, cursor: cursor || undefined, limit } }),
  detail: (id: string, kind: LibraryKind, entityId: string) => api.get<DetailAnswer>(`${BASE}/points/${enc(id)}/contents/${kind}/${enc(entityId)}`),
  playlist: (id: string, body: { source: PlaylistSource; ids?: string[]; entity_id?: string; name?: string }) => api.post<PointPlaylist>(`${BASE}/points/${enc(id)}/playlist`, body),
  around: (date: string, cursor?: string | null) => api.get<AroundAnswer>(`${BASE}/around`, { query: { date, limit: 100, cursor: cursor || undefined } }),
};

export const historicalLibraryKeys = {
  all: [...timeMachineKeys.all, "library"] as const,
  points: () => [...timeMachineKeys.all, "library", "points"] as const,
  contents: (id: string, q: ContentsQuery) => [...timeMachineKeys.all, "library", "point", id, "contents", q] as const,
  counts: (id: string) => [...timeMachineKeys.all, "library", "point", id, "counts"] as const,
  detail: (id: string, kind: LibraryKind, entityId: string) => [...timeMachineKeys.all, "library", "point", id, kind, entityId] as const,
  around: (date: string) => [...timeMachineKeys.all, "library", "around", date] as const,
};

/** Track ids of a point's tracks (`t:<catalog id>` keys) for `POST …/playlist` with `source: "tracks"`. */
export function pointTrackIds(items: readonly Pick<TimeMachineItem, "key">[]): string[] {
  return items.map((i) => (i.key.startsWith("t:") ? i.key.slice(2) : null)).filter((id): id is string => Boolean(id));
}

/** Is this a catalog record (album, artist, playlist) rather than a track item? */
export function isRecord(value: TimeMachineItem | LibraryRecord): value is LibraryRecord {
  return "exists_now" in value;
}

function nameOf(value: unknown): string | null {
  if (typeof value === "string") return value || null;
  if (value && typeof value === "object") {
    const v = value as { name?: unknown; title?: unknown };
    if (typeof v.name === "string") return v.name || null;
    if (typeof v.title === "string") return v.title || null;
  }
  return null;
}

/** A record's artists as text (names only: ids the catalog kept without a name are left out). */
export function recordArtists(record: Pick<LibraryRecord, "artists">): string | null {
  const list = Array.isArray(record.artists) ? record.artists : record.artists ? [record.artists] : [];
  const names = list.map(nameOf).filter((n): n is string => Boolean(n) && !/^[0-9a-f-]{36}$/i.test(n as string));
  return names.length ? names.join(", ") : null;
}

/** A record's album as text. */
export function recordAlbum(record: Pick<LibraryRecord, "album">): string | null {
  const name = nameOf(record.album);
  return name && !/^[0-9a-f-]{36}$/i.test(name) ? name : null;
}

/** The playlist source for a record's kind. */
export const RECORD_SOURCE: Record<LibraryRecord["kind"], PlaylistSource> = { albums: "album", artists: "artist", playlists: "playlist" };

/** Today minus `years`, as a local `YYYY-MM-DD`. */
export function yearsAgo(years: number, today: Date = new Date()): string {
  const d = new Date(today.getFullYear() - years, today.getMonth(), today.getDate());
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/** Vault's own pages for restoring: the explorer at a point (restores start there) and the restores list. */
export function vaultExplorerHref(pointId: string): string {
  return `/vault/explorer?point=${enc(pointId)}`;
}
