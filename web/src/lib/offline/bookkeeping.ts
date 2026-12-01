import type { StreamingQuality } from "@/lib/api/types";

/** What a saved collection is: an album, a playlist or Liked Songs. */
export type OfflineKind = "album" | "playlist" | "liked";

export interface OfflineCollection {
  key: string;
  kind: OfflineKind;
  id: string | null;
  name: string;
  artworkUrl: string | null;
  trackIds: string[];
  savedAt: number;
  syncedAt: number;
}

export interface OfflineTrackRecord {
  id: string;
  size: number;
  quality: OfflineQuality;
  savedAt: number;
  /**
   * Phase 34: the media key of the saved file (`<audio file id>.<content version>.<encoding>`, from the download's
   * `X-Sonara-Media-Key`, else the track's own key). Absent on copies saved before.
   */
  media_key?: string | null;
}

export type OfflineQuality = Exclude<StreamingQuality, "custom">;

export const OFFLINE_QUALITIES: { value: OfflineQuality; label: string; hint: string }[] = [
  { value: "data_saver", label: "Data saver", hint: "Smallest files" },
  { value: "standard", label: "Standard", hint: "A good balance (default)" },
  { value: "high", label: "High", hint: "Larger files" },
  { value: "original", label: "Original", hint: "The files as stored; can be very large" },
];

export const DEFAULT_OFFLINE_QUALITY: OfflineQuality = "standard";

export function collectionKey(kind: OfflineKind, id: string | null): string {
  return kind === "liked" ? "liked" : `${kind}:${id}`;
}

/**
 * The download URL for a track: a whole file (no Range) at the chosen quality and playable formats. Always through
 * Sonara (`proxy=1`, Phase 31): a redirect to a storage URL on another origin would need that bucket's CORS.
 * `purpose=offline` (Phase 34) lets the server count it as an offline download rather than playback.
 */
export function offlineDownloadUrl(streamUrl: string, quality: OfflineQuality, formats: string[]): string {
  const [path, query = ""] = streamUrl.split("?");
  const params = new URLSearchParams(query);
  params.set("quality", quality);
  if (formats.length) params.set("formats", formats.join(","));
  params.set("proxy", "1");
  params.set("purpose", "offline");
  return `${path}?${params.toString()}`;
}

/**
 * Phase 34: the source part of a media key (`<audio file id>.<content version>`, its first two parts). It changes
 * when the file's content changes, whatever encoding a copy was made in. Null for anything else.
 */
export function mediaSource(key: string | null | undefined): string | null {
  if (!key) return null;
  const parts = key.split(".");
  return parts.length >= 3 && parts[0] && parts[1] ? `${parts[0]}.${parts[1]}` : null;
}

/**
 * Phase 34: saved tracks whose file changed on the server since (the source of the saved copy's key differs from the
 * track's). Copies or tracks without a key are left alone: nothing tells they changed.
 */
export function changedTracks(stored: Map<string, Pick<OfflineTrackRecord, "media_key">>, current: { id: string; media_key?: string | null }[]): string[] {
  const out: string[] = [];
  for (const track of current) {
    const now = mediaSource(track.media_key);
    const saved = mediaSource(stored.get(track.id)?.media_key);
    if (now && saved && now !== saved && !out.includes(track.id)) out.push(track.id);
  }
  return out;
}

/**
 * What syncing a collection means: tracks to fetch now (missing ones, and `changed` ones whose file changed on the
 * server), and tracks no collection needs any more.
 */
export function planSync(
  collections: Pick<OfflineCollection, "key" | "trackIds">[],
  key: string,
  nextTrackIds: string[],
  stored: Set<string>,
  changed: Iterable<string> = [],
): { download: string[]; orphaned: string[] } {
  const others = new Set(collections.filter((c) => c.key !== key).flatMap((c) => c.trackIds));
  const next = new Set(nextTrackIds);
  const stale = new Set(changed);
  const download = [...next].filter((id) => !stored.has(id) || stale.has(id));
  const previous = collections.find((c) => c.key === key)?.trackIds ?? [];
  const orphaned = previous.filter((id) => !next.has(id) && !others.has(id));
  return { download, orphaned };
}

/** Tracks only `key` uses: removed with the collection. */
export function tracksOnlyIn(collections: Pick<OfflineCollection, "key" | "trackIds">[], key: string): string[] {
  const others = new Set(collections.filter((c) => c.key !== key).flatMap((c) => c.trackIds));
  const mine = collections.find((c) => c.key === key)?.trackIds ?? [];
  return [...new Set(mine)].filter((id) => !others.has(id));
}

/** Bytes a collection takes (each track counted once; tracks shared with other collections included). */
export function collectionBytes(collection: Pick<OfflineCollection, "trackIds">, tracks: Map<string, Pick<OfflineTrackRecord, "size">>): number {
  return [...new Set(collection.trackIds)].reduce((sum, id) => sum + (tracks.get(id)?.size ?? 0), 0);
}

export function totalBytes(tracks: Iterable<Pick<OfflineTrackRecord, "size">>): number {
  let sum = 0;
  for (const t of tracks) sum += t.size;
  return sum;
}

/** How many of a collection's tracks are saved. */
export function savedCount(collection: Pick<OfflineCollection, "trackIds">, stored: Set<string>): number {
  return collection.trackIds.filter((id) => stored.has(id)).length;
}

/**
 * Whether there's room for roughly `needBytes` more, from navigator.storage.estimate().
 * Unknown quotas are given the benefit of the doubt; a 10 % margin is kept.
 */
export function hasRoom(estimate: { usage?: number; quota?: number } | null, needBytes: number): boolean {
  if (!estimate?.quota) return true;
  return (estimate.usage ?? 0) + needBytes <= estimate.quota * 0.9;
}
