/**
 * Sonara Watch (Phase 37): the shared part of the Watch client — query strings, the query-key roots, the person's
 * Watch preferences and what Sonara Flow's pickers read. Each area adds its own client in its own file
 * (`lib/watch/<area>.ts`) with keys under `watchKeys.all`, so the real-time handler's resync refreshes them.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import type { ReleaseSummary, TargetView, WatchPage, WatchPreferences } from "./types";

/** A query string from defined, non-empty values (arrays repeat the key: `?lifecycle=a&lifecycle=b`). */
export function watchQuery(params: object): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params) as [string, unknown][]) {
    if (value === undefined || value === null || value === "") continue;
    if (Array.isArray(value)) for (const item of value) search.append(key, String(item));
    else search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

/** A Discovery Inbox item key as a path segment (keys contain `:`; the server escaped `/` and `%` already). */
export function itemKeyPath(itemKey: string): string {
  return encodeURIComponent(itemKey);
}

/** Query keys. Every Watch query lives under `["watch"]`; areas add theirs under the roots here. */
export const watchKeys = {
  all: ["watch"] as const,
  preferences: ["watch", "preferences"] as const,
  overview: ["watch", "overview"] as const,
  activity: ["watch", "activity"] as const,
  artists: ["watch", "artists"] as const,
  releases: ["watch", "releases"] as const,
  release: (id: UUID) => ["watch", "releases", "detail", id] as const,
  targets: ["watch", "targets"] as const,
  videos: ["watch", "videos"] as const,
  playlists: ["watch", "playlists"] as const,
  calendar: ["watch", "calendar"] as const,
  upcoming: ["watch", "upcoming"] as const,
  reminders: ["watch", "reminders"] as const,
  radar: ["watch", "radar"] as const,
  discoveries: ["watch", "discoveries"] as const,
  providers: ["watch", "providers"] as const,
  jobs: ["watch", "jobs"] as const,
};

export const watchPreferencesApi = {
  get: () => api.get<WatchPreferences>("/watch/preferences"),
  /** Change some preferences: fields left out keep their value; nested objects are replaced as a whole. */
  update: (changes: Partial<WatchPreferences>) => api.put<WatchPreferences>("/watch/preferences", changes),
};

/** What Sonara Flow's `release_group` and `monitoring_target` pickers read. */
export const watchPickerApi = {
  releases: (q: string, signal?: AbortSignal) => api.get<WatchPage<ReleaseSummary>>(`/watch/releases${watchQuery({ q, limit: 15 })}`, { signal }),
  release: (id: UUID) => api.get<{ summary: ReleaseSummary }>(`/watch/releases/${encodeURIComponent(id)}`),
  targets: () => api.get<WatchPage<TargetView>>(`/watch/targets${watchQuery({ limit: 200 })}`),
};

export const watchPickerKeys = {
  releases: (q: string) => ["watch", "releases", "picker", q] as const,
  release: (id: UUID) => ["watch", "releases", "detail", id] as const,
  targets: ["watch", "targets", "picker"] as const,
};
