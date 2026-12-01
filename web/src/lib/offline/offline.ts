import type { Track } from "@/lib/player/types";
import { artworkUrl } from "@/lib/library/track-mapping";
import { changedTracks, collectionKey, hasRoom, offlineDownloadUrl, planSync, tracksOnlyIn, type OfflineCollection, type OfflineKind, type OfflineQuality, type OfflineTrackRecord } from "./bookkeeping";
import { clearAllStreamCaches } from "./stream-cache";

/**
 * Offline listening: audio in Cache Storage (read back by the service worker, which also answers Range
 * requests), track and collection records in IndexedDB. No dependencies; every call is best effort and
 * reports failures instead of throwing where a partial result is useful.
 */

export const OFFLINE_CACHE = "sonara-offline-v1";
const DB_NAME = "sonara-offline";
const DB_VERSION = 1;
const QUALITY_KEY = "sonara.offline.quality";

export interface StoredTrack extends OfflineTrackRecord {
  track: Track;
}

export interface OfflineUser {
  id: string;
  username: string;
  display_name: string;
}

export function offlineTrackKey(trackId: string): string {
  return `/__offline/track/${trackId.toLowerCase()}`;
}

/** Offline listening needs a secure context (HTTPS or localhost), a service worker, Cache Storage and IndexedDB. */
export function offlineSupport(): { supported: boolean; reason: string | null } {
  if (typeof window === "undefined") return { supported: false, reason: null };
  if (!window.isSecureContext) return { supported: false, reason: "Offline listening needs Sonara to be opened over HTTPS (or on localhost)." };
  if (!("serviceWorker" in navigator) || !("caches" in window) || !("indexedDB" in window)) {
    return { supported: false, reason: "This browser doesn’t support offline storage for web apps." };
  }
  return { supported: true, reason: null };
}

export function readOfflineQuality(): OfflineQuality {
  try {
    const v = window.localStorage.getItem(QUALITY_KEY);
    return v === "data_saver" || v === "standard" || v === "high" || v === "original" ? v : "standard";
  } catch {
    return "standard";
  }
}

export function writeOfflineQuality(quality: OfflineQuality): void {
  try {
    window.localStorage.setItem(QUALITY_KEY, quality);
  } catch {
    // Not remembered; the default applies next time.
  }
}

// ----- IndexedDB -----------------------------------------------------------------------------------------

let opening: Promise<IDBDatabase> | null = null;

function openDb(): Promise<IDBDatabase> {
  if (opening) return opening;
  opening = new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, DB_VERSION);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains("tracks")) db.createObjectStore("tracks", { keyPath: "id" });
      if (!db.objectStoreNames.contains("collections")) db.createObjectStore("collections", { keyPath: "key" });
      if (!db.objectStoreNames.contains("meta")) db.createObjectStore("meta", { keyPath: "key" });
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => {
      opening = null;
      reject(req.error);
    };
  });
  return opening;
}

function tx<T>(store: string, mode: IDBTransactionMode, run: (s: IDBObjectStore) => IDBRequest<T> | void): Promise<T | undefined> {
  return openDb().then(
    (db) =>
      new Promise<T | undefined>((resolve, reject) => {
        const t = db.transaction(store, mode);
        const req = run(t.objectStore(store));
        t.oncomplete = () => resolve(req ? (req.result as T) : undefined);
        t.onerror = () => reject(t.error);
        t.onabort = () => reject(t.error);
      }),
  );
}

const getAll = <T>(store: string) => tx<T[]>(store, "readonly", (s) => s.getAll() as IDBRequest<T[]>).then((r) => r ?? []);
const put = (store: string, value: unknown) => tx(store, "readwrite", (s) => s.put(value)).then(() => undefined);
const remove = (store: string, key: string) => tx(store, "readwrite", (s) => s.delete(key)).then(() => undefined);

export async function loadOffline(): Promise<{ collections: OfflineCollection[]; tracks: Map<string, StoredTrack> }> {
  const [collections, tracks] = await Promise.all([getAll<OfflineCollection>("collections"), getAll<StoredTrack>("tracks")]);
  return { collections: collections.sort((a, b) => b.savedAt - a.savedAt), tracks: new Map(tracks.map((t) => [t.id, t])) };
}

export async function offlineUser(): Promise<OfflineUser | null> {
  try {
    const row = await tx<{ key: string; value: OfflineUser }>("meta", "readonly", (s) => s.get("user") as IDBRequest<{ key: string; value: OfflineUser }>);
    return row?.value ?? null;
  } catch {
    return null;
  }
}

/** Remembers who the offline copies belong to (so the app can open offline), or clears it all for someone else. */
export async function claimOffline(user: OfflineUser): Promise<void> {
  const current = await offlineUser();
  if (current && current.id !== user.id) await clearOffline();
  await put("meta", { key: "user", value: { id: user.id, username: user.username, display_name: user.display_name } });
}

/**
 * Everything goes: on sign-out, or when another person signs in on this browser. Phase 34: the streaming cache too
 * (every account's, with its settings on this device).
 */
export async function clearOffline(): Promise<void> {
  await clearAllStreamCaches();
  await clearOfflineCopies();
}

/** The offline copies and their records (the streaming cache stays). */
async function clearOfflineCopies(): Promise<void> {
  try {
    await caches.delete(OFFLINE_CACHE);
  } catch {
    // no Cache Storage
  }
  opening?.then((db) => db.close()).catch(() => undefined);
  opening = null;
  await new Promise<void>((resolve) => {
    const req = indexedDB.deleteDatabase(DB_NAME);
    req.onsuccess = req.onerror = req.onblocked = () => resolve();
  });
  // The worker stops answering streams from copies that are gone.
  tellWorker();
}

export async function storageEstimate(): Promise<{ usage?: number; quota?: number; persisted: boolean } | null> {
  try {
    const estimate = await navigator.storage?.estimate?.();
    const persisted = (await navigator.storage?.persisted?.()) ?? false;
    return estimate ? { usage: estimate.usage, quota: estimate.quota, persisted } : null;
  } catch {
    return null;
  }
}

/** Asks the browser not to evict offline music under storage pressure (it may say no). */
export async function requestPersist(): Promise<boolean> {
  try {
    return (await navigator.storage?.persist?.()) ?? false;
  } catch {
    return false;
  }
}

// ----- saving, syncing, removing ------------------------------------------------------------------------

export class StorageFullError extends Error {
  constructor() {
    super("There isn’t enough storage space for more offline music on this device.");
  }
}

async function saveTrack(cache: Cache, track: Track, quality: OfflineQuality, formats: string[]): Promise<number | null> {
  const response = await fetch(offlineDownloadUrl(track.stream_url, quality, formats), { credentials: "same-origin" });
  // A track that's gone, or hidden from this listener (content restrictions), is skipped.
  if (!response.ok) return null;
  const blob = await response.blob();
  const type = response.headers.get("Content-Type") ?? blob.type ?? "audio/mpeg";
  // Phase 34: the key of what was sent. The copy carries it, so the service worker can ask the server whether the copy
  // is still current (If-None-Match) instead of downloading the track again on every play.
  const sentKey = response.headers.get("X-Sonara-Media-Key");
  const headers: Record<string, string> = { "Content-Type": type, "Content-Length": String(blob.size) };
  if (sentKey) headers["X-Sonara-Media-Key"] = sentKey;
  await cache.put(offlineTrackKey(track.id), new Response(blob, { headers }));
  // Artwork at the sizes the rows and the player ask for (best effort).
  if (track.artwork_url) {
    for (const size of [64, 128, 512] as const) {
      const url = artworkUrl(track.artwork_url, size);
      if (url) await cache.add(url).catch(() => undefined);
    }
  }
  // The track's own key is a fallback for telling later whether the file changed (its source part is the same).
  const record: StoredTrack = { id: track.id, size: blob.size, quality, savedAt: Date.now(), media_key: sentKey ?? track.media_key ?? null, track };
  await put("tracks", record);
  tellWorker();
  return blob.size;
}

async function forgetTracks(ids: string[]): Promise<void> {
  if (ids.length === 0) return;
  const cache = await caches.open(OFFLINE_CACHE);
  for (const id of ids) {
    await cache.delete(offlineTrackKey(id));
    await remove("tracks", id);
  }
  tellWorker();
}

/** The service worker answers stream requests only for tracks with an offline copy: it re-reads the list. */
function tellWorker(): void {
  if (typeof navigator === "undefined") return;
  navigator.serviceWorker?.controller?.postMessage({ type: "OFFLINE_CHANGED" });
}

export interface SaveInput {
  kind: OfflineKind;
  id: string | null;
  name: string;
  artworkUrl: string | null;
  tracks: Track[];
}

/**
 * Saves (or re-syncs) a collection: downloads its missing tracks one at a time and forgets tracks that
 * no saved collection uses any more. Returns how many were saved and how many failed.
 */
export async function saveCollection(
  input: SaveInput,
  options: { quality: OfflineQuality; formats: string[]; onProgress?: (done: number, total: number) => void; signal?: AbortSignal },
): Promise<{ saved: number; failed: number }> {
  const key = collectionKey(input.kind, input.id);
  const { collections, tracks } = await loadOffline();
  const trackIds = input.tracks.map((t) => t.id);
  // Phase 34: saved tracks whose file changed on the server since are downloaded again.
  const plan = planSync(collections, key, trackIds, new Set(tracks.keys()), changedTracks(tracks, input.tracks));
  const previous = collections.find((c) => c.key === key);
  // The record first, so a partly saved collection shows up (and can be removed) even if the tab closes.
  await put("collections", {
    key,
    kind: input.kind,
    id: input.id,
    name: input.name,
    artworkUrl: input.artworkUrl,
    trackIds,
    savedAt: previous?.savedAt ?? Date.now(),
    syncedAt: Date.now(),
  } satisfies OfflineCollection);
  await forgetTracks(plan.orphaned);
  const cache = await caches.open(OFFLINE_CACHE);
  const byId = new Map(input.tracks.map((t) => [t.id, t]));
  let saved = 0;
  let failed = 0;
  options.onProgress?.(0, plan.download.length);
  for (const id of plan.download) {
    if (options.signal?.aborted) break;
    const estimate = await storageEstimate();
    if (!hasRoom(estimate, 50 * 1024 * 1024)) throw new StorageFullError();
    try {
      const size = await saveTrack(cache, byId.get(id)!, options.quality, options.formats);
      if (size === null) failed += 1;
      else saved += 1;
    } catch (error) {
      if (error instanceof DOMException && error.name === "QuotaExceededError") throw new StorageFullError();
      failed += 1;
    }
    options.onProgress?.(saved + failed, plan.download.length);
  }
  return { saved, failed };
}

export async function removeCollection(key: string): Promise<void> {
  const { collections } = await loadOffline();
  await forgetTracks(tracksOnlyIn(collections, key));
  await remove("collections", key);
}

/** Removes every offline copy but keeps knowing who the device belongs to (and keeps the streaming cache). */
export async function removeAllOffline(): Promise<void> {
  const user = await offlineUser();
  await clearOfflineCopies();
  if (user) await claimOffline(user);
}
