/**
 * Sonara Blend (Phase 42), W3: what you hear about one Blend (`/blends/{id}/notifications`), how Blend notifications reach
 * you (`/blends/digest`) and the extensions a Blend uses (`/blends/{id}/extensions`, changed through
 * `PATCH /blends/{id}` `settings.rules.extensions`). Also saving a list of Blend tracks as your own playlist.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import { playlistsApi } from "@/lib/api/endpoints";
import type { UUID } from "@/lib/api/types";
import { playableTracks, unplayableCount } from "./items";
import { blendKeys } from "./keys";
import type { BlendItem } from "./types";

export interface BlendNotificationChoices {
  muted: boolean;
  /** true or false: chosen for this Blend; null: as in your Blend preferences (`defaults`). */
  kinds: Record<string, boolean | null>;
  defaults: Record<string, boolean>;
}

export type DigestFrequency = "instant" | "daily" | "weekly";

export interface BlendDigest {
  frequency: DigestFrequency;
  chosen: DigestFrequency | null;
  server_default: DigestFrequency;
  /** Whether this server makes digests at all. */
  available: boolean;
  /** You muted every Blend notification in your notification settings. */
  muted: boolean;
}

export interface UsedExtension {
  module_id: string;
  module_name: string | null;
  key: string;
  kind: string | null;
  label: string;
  description: string;
  available: boolean;
  /** The module didn't answer for the playlist as it is (or for statistics), so Sonara's own way was used. */
  failed: boolean;
  /** Only for people who may configure the Blend. */
  reason?: "removed" | "disabled" | "permission" | "settings" | null;
  config?: Record<string, unknown>;
}

export interface UsedExtensions {
  items: UsedExtension[];
  can_change: boolean;
}

export interface ExtensionChoice {
  module_id: string;
  key: string;
  config: Record<string, unknown>;
}

export const MAX_EXTENSIONS = 10;

export const notificationKeys = {
  mine: (id: UUID) => blendKeys.notifications(id),
  digest: [...blendKeys.all, "digest"] as const,
  extensions: (id: UUID) => [...blendKeys.one(id), "extensions"] as const,
};

export const notificationsApi = {
  get: (id: UUID) => api.get<BlendNotificationChoices>(`/blends/${id}/notifications`),
  set: (id: UUID, body: { muted?: boolean; kinds?: Record<string, boolean | null> }) => api.put<BlendNotificationChoices>(`/blends/${id}/notifications`, body),
  digest: () => api.get<BlendDigest>("/blends/digest"),
  setDigest: (frequency: DigestFrequency | null) => api.put<BlendDigest>("/blends/digest", { frequency }),
  extensions: (id: UUID) => api.get<UsedExtensions>(`/blends/${id}/extensions`),
};

export const DIGEST_LABELS: Record<DigestFrequency, { label: string; description: string }> = {
  instant: { label: "At once", description: "Each notification as it happens." },
  daily: { label: "Once a day", description: "One summary a day for each Blend." },
  weekly: { label: "Once a week", description: "One summary a week for each Blend." },
};

/** Whether a kind is on for this Blend now. */
export function kindOn(choices: BlendNotificationChoices, kind: string): boolean {
  const own = choices.kinds[kind];
  return own === null || own === undefined ? (choices.defaults[kind] ?? true) : own;
}

/** What a module that can't be used says to someone who may configure the Blend. */
export const EXTENSION_REASONS: Record<string, string> = {
  removed: "The module isn’t installed anymore.",
  disabled: "The module is turned off on this server.",
  permission: "The module no longer has the permission it needs.",
  settings: "Its settings don’t fit what the module asks for now.",
};

/** The list to send after one change (the whole list, as `PATCH` replaces it). */
export function extensionChoices(items: readonly Pick<UsedExtension, "module_id" | "key" | "config">[]): ExtensionChoice[] {
  return items.map((e) => ({ module_id: e.module_id, key: e.key, config: { ...(e.config ?? {}) } }));
}

/** Saves the playable tracks of a list as your own playlist, in order; what can't be played is left out. */
export async function saveItemsAsPlaylist(name: string, items: readonly BlendItem[]): Promise<{ playlist_id: string; name: string; added: number; left_out: number }> {
  const ids = playableTracks(items).map((t) => t.id);
  const made = await playlistsApi.create({ name, track_ids: ids });
  return { playlist_id: made.id, name: made.name, added: ids.length, left_out: unplayableCount(items) };
}
