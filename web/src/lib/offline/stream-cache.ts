import { safeStorage } from "@/lib/utils/safe-storage";

/**
 * Phase 34: the streaming cache, the page's side. With it on, the service worker (public/sw.js) keeps whole files of
 * tracks this device streamed from Sonara in Cache Storage ("sonara-stream-v1-<account>") and answers later plays of
 * the same file from there once the server confirms it's unchanged (a 304 to the file's media key). It's separate from
 * offline downloads ("sonara-offline-v1"), which the listener chooses and which stay until removed.
 *
 * Here: the settings (per device, in localStorage, for the account signed in), what the worker is told, usage and
 * clearing. The worker's own records live in IndexedDB "sonara-stream", which only the worker reads.
 */

export const STREAM_CACHE_PREFIX = "sonara-stream-v1-";
export const STREAM_DB = "sonara-stream";
const SETTINGS_KEY = "sonara.streamCache.v1";

/** Sent by the worker after it kept or removed files. */
export const STREAM_CACHE_CHANGED = "STREAM_CACHE_CHANGED";

export type StreamCachePolicy = "lru" | "frequent" | "recent";

export interface StreamCacheConfig {
  enabled: boolean;
  /** The most the cache may hold. */
  maxMb: number;
  /** Files not played for this many days go (0: no limit). Protected tracks stay. */
  maxAgeDays: number;
  /** Space this site keeps free (the browser's quota minus usage); below it nothing new is kept and the cache shrinks. */
  minFreeMb: number;
  /** What goes first when the cache is full. */
  policy: StreamCachePolicy;
  /** Keep everything played, or only protected tracks. */
  keep: "all" | "protected";
  /** Keep files of any quality, or only compressed ones (no FLAC, WAV or AIFF). */
  quality: "any" | "compressed";
  /** Keep files only on Wi-Fi or Ethernet (where the browser reports the connection). */
  wifiOnly: boolean;
  /** Keep nothing on a connection reported as cellular or with Data Saver on. */
  avoidMetered: boolean;
  /** Liked songs are protected. */
  favorites: boolean;
  /** Playlists whose tracks are protected. */
  playlists: string[];
}

/** Matches DEFAULT_STREAM_CONFIG in public/sw-lib.js (a unit test checks). */
export const DEFAULT_STREAM_CACHE: StreamCacheConfig = {
  enabled: false,
  maxMb: 1024,
  maxAgeDays: 0,
  minFreeMb: 512,
  policy: "lru",
  keep: "all",
  quality: "any",
  wifiOnly: false,
  avoidMetered: true,
  favorites: true,
  playlists: [],
};

export const STREAM_CACHE_SIZES_MB = [256, 512, 1024, 2048, 5120, 10240] as const;
export const STREAM_CACHE_AGES_DAYS = [0, 7, 30, 90, 365] as const;
export const STREAM_CACHE_FREE_MB = [0, 256, 512, 1024, 2048, 5120] as const;

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function clampInt(v: unknown, min: number, max: number, fallback: number): number {
  return typeof v === "number" && Number.isFinite(v) ? Math.min(max, Math.max(min, Math.round(v))) : fallback;
}

function idList(v: unknown, limit: number): string[] {
  if (!Array.isArray(v)) return [];
  const out: string[] = [];
  for (const id of v) {
    if (typeof id === "string" && UUID.test(id) && !out.includes(id.toLowerCase())) out.push(id.toLowerCase());
    if (out.length >= limit) break;
  }
  return out;
}

/** A valid configuration from stored or posted data (the same rules as the worker's normalizeStreamConfig). */
export function normalizeStreamCacheConfig(raw: unknown): StreamCacheConfig {
  const c = (raw && typeof raw === "object" ? raw : {}) as Partial<Record<keyof StreamCacheConfig, unknown>>;
  const d = DEFAULT_STREAM_CACHE;
  return {
    enabled: c.enabled === true,
    maxMb: clampInt(c.maxMb, 64, 102400, d.maxMb),
    maxAgeDays: clampInt(c.maxAgeDays, 0, 3650, d.maxAgeDays),
    minFreeMb: clampInt(c.minFreeMb, 0, 102400, d.minFreeMb),
    policy: c.policy === "frequent" || c.policy === "recent" ? c.policy : "lru",
    keep: c.keep === "protected" ? "protected" : "all",
    quality: c.quality === "compressed" ? "compressed" : "any",
    wifiOnly: c.wifiOnly === true,
    avoidMetered: c.avoidMetered !== false,
    favorites: c.favorites !== false,
    playlists: idList(c.playlists, 100),
  };
}

export interface StreamCacheSettings {
  config: StreamCacheConfig;
  /** Tracks kept by hand ("Keep in streaming cache"): protected. */
  pinned: string[];
}

const EMPTY_SETTINGS: StreamCacheSettings = { config: DEFAULT_STREAM_CACHE, pinned: [] };

/** This device's settings for the account (another account's, or none: the defaults, with the cache off). */
export function readStreamCacheSettings(account: string | null | undefined): StreamCacheSettings {
  if (!account) return EMPTY_SETTINGS;
  try {
    const raw = JSON.parse(safeStorage.getItem(SETTINGS_KEY) ?? "null") as { account?: unknown; config?: unknown; pinned?: unknown } | null;
    if (!raw || typeof raw !== "object" || raw.account !== account) return EMPTY_SETTINGS;
    return { config: normalizeStreamCacheConfig(raw.config), pinned: idList(raw.pinned, 5000) };
  } catch {
    return EMPTY_SETTINGS;
  }
}

export function writeStreamCacheSettings(account: string, settings: StreamCacheSettings): void {
  safeStorage.setItem(SETTINGS_KEY, JSON.stringify({ account, config: normalizeStreamCacheConfig(settings.config), pinned: idList(settings.pinned, 5000) }));
}

/** The Cache Storage name of an account's streaming cache (the same rule as the worker's). */
export function streamCacheName(account: string | null | undefined): string | null {
  return account && /^[0-9a-zA-Z-]{1,64}$/.test(account) ? STREAM_CACHE_PREFIX + account.toLowerCase() : null;
}

/** The streaming cache needs a secure context (HTTPS or localhost), a service worker and Cache Storage. */
export function streamCacheSupport(): { supported: boolean; reason: string | null } {
  if (typeof window === "undefined") return { supported: false, reason: null };
  if (!window.isSecureContext) return { supported: false, reason: "The streaming cache needs Sonara to be opened over HTTPS (or on localhost)." };
  if (!("serviceWorker" in navigator) || !("caches" in window) || !("indexedDB" in window)) {
    return { supported: false, reason: "This browser doesn’t support a streaming cache for web apps." };
  }
  return { supported: true, reason: null };
}

/** The id a track streams under: a part of a compilation streams its source track's file. */
export function streamIdOf(track: { id: string; segment?: { source_track_id: string } | null }): string {
  return (track.segment?.source_track_id ?? track.id).toLowerCase();
}

/**
 * Liked tracks, from what's known without fetching every like: the server's answer for the tracks held in the cache
 * (`lookup`), the queue's tracks (they carry `liked`), and this session's likes and unlikes (`overrides`, which win).
 */
export function likedTrackIds(input: {
  lookup: Iterable<string>;
  queue: { id: string; liked?: boolean; segment?: { source_track_id: string } | null }[];
  overrides: Record<string, boolean>;
}): Set<string> {
  const liked = new Set<string>();
  for (const id of input.lookup) liked.add(id.toLowerCase());
  for (const t of input.queue) if (t.liked && input.overrides[t.id] !== false) liked.add(streamIdOf(t));
  for (const [id, on] of Object.entries(input.overrides)) {
    if (on) liked.add(id.toLowerCase());
    else liked.delete(id.toLowerCase());
  }
  return liked;
}

/** The protected track ids the worker is told: pinned, liked (when liked songs are protected), from chosen playlists. */
export function protectedTrackIds(input: { config: Pick<StreamCacheConfig, "favorites">; pinned: string[]; liked: Iterable<string>; playlists: string[][] }): string[] {
  const ids = new Set<string>(input.pinned.map((id) => id.toLowerCase()));
  if (input.config.favorites) for (const id of input.liked) ids.add(id.toLowerCase());
  for (const list of input.playlists) for (const id of list) ids.add(id.toLowerCase());
  return [...ids].sort();
}

export interface StreamCacheUsage {
  entries: number;
  bytes: number;
  /** Tracks with a kept file. */
  trackIds: string[];
}

export const NO_USAGE: StreamCacheUsage = { entries: 0, bytes: 0, trackIds: [] };

/** What the account's streaming cache holds, read from Cache Storage. */
export async function streamCacheUsage(account: string | null | undefined): Promise<StreamCacheUsage> {
  const name = streamCacheName(account);
  if (!name || typeof caches === "undefined") return NO_USAGE;
  try {
    if (!(await caches.has(name))) return NO_USAGE;
    const cache = await caches.open(name);
    const requests = await cache.keys();
    let bytes = 0;
    const ids = new Set<string>();
    for (const request of requests) {
      const match = /^\/__stream\/([0-9a-f-]{36})\//.exec(new URL(request.url).pathname);
      if (match) ids.add(match[1]);
      const response = await cache.match(request);
      bytes += Number(response?.headers.get("Content-Length")) || 0;
    }
    return { entries: requests.length, bytes, trackIds: [...ids] };
  } catch {
    return NO_USAGE;
  }
}

export interface StreamCacheMessage {
  type: "STREAM_CACHE_CONFIG";
  /** The account signed in; null: the worker neither reads nor writes the streaming cache. */
  account: string | null;
  config: StreamCacheConfig;
  protectedIds: string[];
}

/** Posts to the service worker: the one controlling this page, else the registration's active one. */
export function tellStreamWorker(message: StreamCacheMessage | { type: "STREAM_CACHE_CLEAR"; account: string }): void {
  if (typeof navigator === "undefined" || !navigator.serviceWorker) return;
  const controller = navigator.serviceWorker.controller;
  if (controller) {
    controller.postMessage(message);
    return;
  }
  void navigator.serviceWorker
    .getRegistration()
    .then((registration) => registration?.active?.postMessage(message))
    .catch(() => undefined);
}

/** "Clear streaming cache": the account's kept files go; the settings stay. */
export async function clearStreamCache(account: string): Promise<void> {
  tellStreamWorker({ type: "STREAM_CACHE_CLEAR", account });
  const name = streamCacheName(account);
  if (!name || typeof caches === "undefined") return;
  try {
    await caches.delete(name);
  } catch {
    // no Cache Storage
  }
}

/**
 * Everything goes, for every account: on sign-out, or when another person signs in on this browser. The worker is
 * told first (it stops reading and writing), then the files, its records and this device's settings are deleted.
 */
export async function clearAllStreamCaches(): Promise<void> {
  tellStreamWorker({ type: "STREAM_CACHE_CONFIG", account: null, config: DEFAULT_STREAM_CACHE, protectedIds: [] });
  safeStorage.removeItem(SETTINGS_KEY);
  try {
    const names = await caches.keys();
    await Promise.all(names.filter((n) => n.startsWith(STREAM_CACHE_PREFIX)).map((n) => caches.delete(n)));
  } catch {
    // no Cache Storage
  }
  if (typeof indexedDB === "undefined") return;
  await new Promise<void>((resolve) => {
    // Blocked while the worker has it open: it closes on "versionchange" and the deletion finishes then.
    const req = indexedDB.deleteDatabase(STREAM_DB);
    req.onsuccess = req.onerror = req.onblocked = () => resolve();
  });
}
