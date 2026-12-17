/**
 * Sonara Blend (Phase 42), W2: a Blend's collections and its watchlist (docs/API.md, "Collections, missing music and
 * covers"; server `api/v1/blends_library.py`). A Blend's collection is an ordinary collection of the Blend's owner that
 * the Blend uses for something (`role`); everyone in the Blend reads it here, each person only what they may see. Who
 * added or asked for something is never in an answer.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { blendKeys } from "./keys";
import type { BlendItem, BlendWarning } from "./types";

const enc = encodeURIComponent;
const base = (id: UUID) => `/blends/${enc(id)}`;

export interface BlendCollectionRole {
  id: string;
  label: string;
  description: string;
  /** What making one needs to be about. */
  needs: "album" | "artist" | "genre" | null;
  fills_itself: boolean;
  /** False: the Blend has one of these already (some roles exist once). */
  available: boolean;
}

export interface BlendCollection {
  id: UUID;
  role: string;
  label: string;
  name: string;
  kind: string;
  state: string;
  /** Collections' counts: `eligible` (what it should hold), `owned`, `missing`, `completion`… */
  stats: Record<string, number | string | boolean | null>;
  /** Something didn't fit anymore. */
  full: boolean;
  /** The Blend adds to it by itself. */
  filling: boolean;
  made_for_blend: boolean;
  owned_by_owner: boolean;
  yours: boolean;
  /** Whether you can open it in Collections. */
  can_open: boolean;
  can_add: boolean;
  can_remove: boolean;
  can_unlink: boolean;
}

export interface CollectionsAnswer {
  /** Collections is on for the server. */
  enabled: boolean;
  items: BlendCollection[];
  /** About an album or artist you can't see. */
  hidden: number;
  roles: BlendCollectionRole[];
  can_create: boolean;
  can_link: boolean;
}

export type CollectionItem = BlendItem & {
  state: { code: "in_library" | "unsure" | "missing"; label: string };
  progress: { code: string; label: string } | null;
};

export interface CollectionItemsAnswer {
  collection: BlendCollection;
  items: CollectionItem[];
  hidden: number;
  skipped: number;
  warnings: BlendWarning[];
  next_cursor: string | null;
}

export type WatchlistModeId = "off" | "suggest" | "wishlist" | "ask" | "auto";

export interface WatchlistAnswer {
  enabled: boolean;
  /** Null until someone starts it. */
  collection: BlendCollection | null;
  acquisition: { mode: WatchlistModeId; effective: WatchlistModeId; limited_by: string | null };
  modes: { id: WatchlistModeId; description: string; available: boolean; reason: string | null }[];
  can_change_mode: boolean;
  can_add: boolean;
  items: CollectionItem[];
  hidden: number;
  skipped: number;
  warnings: BlendWarning[];
  next_cursor: string | null;
}

export interface SaveAnswer {
  collection: { id: UUID; name: string };
  added: number;
  skipped: number;
}

export interface MakeCollectionBody {
  role: string;
  name?: string;
  collection_id?: UUID;
  album_id?: UUID;
  artist_id?: UUID;
  genre_id?: UUID;
}

export const collectionsApi = {
  list: (id: UUID) => api.get<CollectionsAnswer>(`${base(id)}/collections`),
  make: (id: UUID, body: MakeCollectionBody) => api.post<BlendCollection>(`${base(id)}/collections`, body),
  unlink: (id: UUID, collectionId: UUID) => api.delete<{ unlinked: true }>(`${base(id)}/collections/${enc(collectionId)}`),
  items: (id: UUID, collectionId: UUID, cursor?: string | null) =>
    api.get<CollectionItemsAnswer>(`${base(id)}/collections/${enc(collectionId)}/items`, { query: { cursor: cursor ?? undefined } }),
  addItems: (id: UUID, collectionId: UUID, keys: string[]) => api.post<{ added: number; skipped: number }>(`${base(id)}/collections/${enc(collectionId)}/items`, { keys }),
  removeItem: (id: UUID, collectionId: UUID, itemId: UUID) => api.delete<{ removed: true }>(`${base(id)}/collections/${enc(collectionId)}/items/${enc(itemId)}`),
  /** Save recordings to a collection of your own (`collection_id`), or to a new one (`name`; without either: named like the Blend). */
  save: (id: UUID, body: { keys: string[]; collection_id?: UUID; name?: string }) => api.post<SaveAnswer>(`${base(id)}/collections/save`, body),
  watchlist: (id: UUID, cursor?: string | null) => api.get<WatchlistAnswer>(`${base(id)}/watchlist`, { query: { cursor: cursor ?? undefined } }),
  watch: (id: UUID, keys: string[]) => api.post<{ added: number; skipped: number }>(`${base(id)}/watchlist`, { keys }),
  setWatchMode: (id: UUID, mode: WatchlistModeId) => api.put<WatchlistAnswer>(`${base(id)}/watchlist`, { mode }),
  unwatch: (id: UUID, itemId: UUID) => api.delete<{ removed: true }>(`${base(id)}/watchlist/${enc(itemId)}`),
};

export const collectionKeys = {
  list: (id: UUID) => [...blendKeys.collections(id), "list"] as const,
  items: (id: UUID, collectionId: UUID) => [...blendKeys.collections(id), "items", collectionId] as const,
  watchlist: (id: UUID) => [...blendKeys.collections(id), "watchlist"] as const,
};

/** The words for the watchlist's modes (the API sends a description of each, not a name). */
export const WATCH_MODE_LABELS: Record<WatchlistModeId, string> = {
  off: "Off",
  suggest: "Suggest sources",
  wishlist: "Wishlist",
  ask: "Request after approval",
  auto: "Request right away",
};

/** Why the watchlist does less than its owner chose (`acquisition.limited_by`), in words. */
export function limitedByText(layer: string | null): string | null {
  switch (layer) {
    case null:
      return null;
    case "server":
      return "The server’s settings allow less.";
    case "permissions":
      return "The owner’s permissions allow less.";
    case "profile":
      return "The collection’s quality profile allows less.";
    case "versions":
      return "The versions it allows limit it.";
    case "actions":
      return "Requests are limited for this collection.";
    case "state":
      return "The collection isn’t active.";
    case "monitoring":
      return "Monitoring is off in Collections, so nothing is searched for.";
    default:
      return "Something on the server allows less.";
  }
}

/** "12 recordings · 9 in the library · 3 missing", from a collection's counts (null when they aren't counted yet). */
export function statsText(stats: BlendCollection["stats"]): string | null {
  const total = stats.eligible;
  if (typeof total !== "number") return null;
  const owned = typeof stats.owned === "number" ? stats.owned : null;
  const missing = typeof stats.missing === "number" ? stats.missing : null;
  const parts = [total === 1 ? "1 recording" : `${total.toLocaleString("en-US")} recordings`];
  if (owned !== null && total > 0) parts.push(`${owned.toLocaleString("en-US")} in the library`);
  if (missing) parts.push(`${missing.toLocaleString("en-US")} missing`);
  return parts.join(" · ");
}
