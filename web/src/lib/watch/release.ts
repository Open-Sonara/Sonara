/**
 * Sonara Watch (Phase 37), WR: release intelligence for the web app — the release list behind Monitored releases and
 * an artist's Watch panel (`GET /watch/releases`), one release (`/watch/releases/{id}`), its date history and catalog
 * changes (`/history`) and its regional availability (`/availability`), with the words every view uses for a date at
 * its own precision ("22 May 2026", "May 2026", "2026": never a day nobody gave), its confidence and its lifecycle.
 * Keys live under `watchKeys.releases`, so `watch.release_changed` invalidations reach them. Not desktop-synced; no
 * `next/*` imports.
 */
import { api } from "@/lib/api/client";
import { releaseDateText } from "@/lib/collections/monitoring";
import type { UUID } from "@/lib/api/types";
import type { Tone } from "@/components/ui/tone-badge";
import { watchKeys, watchQuery } from "./api";
import {
  CONFIDENCE_LABELS,
  LIFECYCLE_LABELS,
  LIFECYCLES_UPCOMING,
  type ChangeEventView,
  type DateChange,
  type DateConfidence,
  type DatePrecision,
  type Lifecycle,
  type ReleaseSummary,
  type WatchPage,
} from "./types";

// --- shapes (server: services/watch/releases.py, availability.py) ---------------------------------------------------

export type ReleaseSort = "date" | "-date" | "title" | "changed";

/** `GET /watch/releases` filters (all optional, combined). */
export interface ReleaseFilters {
  lifecycle?: Lifecycle[];
  /** True: still to come; false: out (or ended). */
  upcoming?: boolean;
  /** True: a day from the catalog or an official source; false: provisional (a month, a year, unconfirmed, disputed). */
  confirmed?: boolean;
  primary_type?: string[];
  secondary_type?: string[];
  followed?: boolean;
  monitored?: boolean;
  owned?: boolean;
  missing?: boolean;
  artist_id?: UUID;
  musicbrainz_artist_id?: string;
  album_id?: UUID;
  label?: string;
  genre?: string;
  date_from?: string;
  date_to?: string;
  q?: string;
  sort?: ReleaseSort;
  limit?: number;
  cursor?: string;
}

export interface EditionView {
  id: UUID;
  title: string;
  format: string | null;
  country: string | null;
  date: string | null;
  date_precision: DatePrecision;
  label: string | null;
  catalog_number: string | null;
  status: string | null;
  track_count: number | null;
  /** The owned album that is this edition (only when you may see it). */
  album_id: UUID | null;
  providers: string[];
}

export type TrackState = "owned" | "released" | "upcoming" | "requested" | "missing";

export interface TrackAvailability {
  position: number;
  disc: number;
  title: string;
  recording_mbid: string | null;
  /** Out earlier than the edition (a pre-released single). */
  available_since: string | null;
  owned_track_id: UUID | null;
  missing_recording_id: UUID | null;
  state: TrackState;
}

export interface ReleaseSource {
  provider: string;
  kind: "release_group" | "release";
  external_id: string;
  state: string;
  edition_id: UUID | null;
  checked_at: string | null;
  /** The provider's own date for the release (on its release group reference, or its albums' for a provider without groups). */
  date: string | null;
}

export interface ReleaseCompletion {
  owned: number;
  released: number;
  total: number;
  partial: boolean;
  edition_id: UUID;
}

export interface RegionAvailability {
  /** ISO 3166-1 alpha-2, or XW (worldwide) / XE (Europe). */
  region: string;
  state: "available" | "unavailable" | "preorder" | "scheduled";
  available_from: string | null;
  providers: string[];
  edition_ids: UUID[];
  /** One of your regions (Watch preferences). */
  preferred: boolean;
}

export interface ReleaseDetail {
  summary: ReleaseSummary;
  editions: EditionView[];
  sources: ReleaseSource[];
  date_history: DateChange[];
  changes: ChangeEventView[];
  tracks: TrackAvailability[];
  completion: ReleaseCompletion | null;
  collection_id: UUID | null;
  acquisition: { requested: number; in_progress: number; sources_available: number; missing: number } | null;
  quality: { compliance: Record<string, number>; upgrade_available: number; assessed: number; owned: number } | null;
  storage: { owned: number; replicated: number } | null;
  regions: RegionAvailability[] | null;
}

export interface ReleaseHistory {
  dates: DateChange[];
  changes: ChangeEventView[];
}

// --- client --------------------------------------------------------------------------------------------------------

export const releaseKeys = {
  list: (filters: ReleaseFilters) => [...watchKeys.releases, "list", filters] as const,
  forAlbum: (albumId: UUID) => [...watchKeys.releases, "album", albumId] as const,
  detail: (id: UUID) => watchKeys.release(id),
  history: (id: UUID) => [...watchKeys.release(id), "history"] as const,
  availability: (id: UUID) => [...watchKeys.release(id), "availability"] as const,
};

function path(id: UUID, rest = ""): string {
  return `/watch/releases/${encodeURIComponent(id)}${rest}`;
}

export const watchReleaseApi = {
  list: (filters: ReleaseFilters = {}, signal?: AbortSignal) =>
    api.get<WatchPage<ReleaseSummary>>(`/watch/releases${watchQuery(filters)}`, { signal }),
  /** The release groups an owned album is an edition of (usually one). */
  forAlbum: (albumId: UUID) => api.get<WatchPage<ReleaseSummary>>(`/watch/releases${watchQuery({ album_id: albumId, limit: 5 })}`),
  detail: (id: UUID) => api.get<ReleaseDetail>(path(id)),
  history: (id: UUID, limit = 50) => api.get<ReleaseHistory>(path(id, `/history${watchQuery({ limit })}`)),
  availability: (id: UUID) => api.get<{ items: RegionAvailability[] }>(path(id, "/availability")),
};

// --- words ---------------------------------------------------------------------------------------------------------

/** A catalog date at its own precision: "22 May 2026", "May 2026", "2026" (Collections' words, shared). */
export { releaseDateText };

/** How sure the date is, in words ("From the catalog", "Sources disagree"…); null when there's no date. */
export function confidenceText(confidence: DateConfidence | null | undefined): string | null {
  return confidence ? CONFIDENCE_LABELS[confidence] : null;
}

/** "Exact day", "Month only", "Year only"… for a date's precision. */
export function precisionText(precision: DatePrecision): string {
  return { day: "Exact day", month: "Month only", year: "Year only", window: "A time window", unknown: "No date yet" }[precision];
}

export function lifecycleText(lifecycle: Lifecycle): string {
  return LIFECYCLE_LABELS[lifecycle] ?? lifecycle;
}

/** The badge tone of a lifecycle: out is good, delays and disputes warn, cancelled and withdrawn are bad. */
export function lifecycleTone(lifecycle: Lifecycle): Tone {
  if (lifecycle === "released" || lifecycle === "available") return "good";
  if (lifecycle === "delayed" || lifecycle === "pre_release" || lifecycle === "partially_released") return "warning";
  if (lifecycle === "cancelled" || lifecycle === "withdrawn" || lifecycle === "unavailable") return "bad";
  return "neutral";
}

export function isUpcoming(lifecycle: Lifecycle): boolean {
  return LIFECYCLES_UPCOMING.includes(lifecycle);
}

/** "Released 22 May 2026", "Expected May 2026", "Cancelled", "Date not announced yet". */
export function releaseWhenText(summary: Pick<ReleaseSummary, "date" | "lifecycle">): string {
  if (summary.lifecycle === "cancelled" || summary.lifecycle === "withdrawn") return lifecycleText(summary.lifecycle);
  if (!summary.date) return "Date not announced yet";
  return `${isUpcoming(summary.lifecycle) ? "Expected" : "Released"} ${releaseDateText(summary.date)}`;
}

/** One row of the date history: "May 2026 → 22 May 2026 (MusicBrainz)". */
export function dateChangeText(change: DateChange): string {
  const moved = `${releaseDateText(change.old_value)} → ${releaseDateText(change.new_value)}`;
  return change.provider ? `${moved} (${providerName(change.provider)})` : moved;
}

const PROVIDERS: Record<string, string> = { musicbrainz: "MusicBrainz", deezer: "Deezer", spotify: "Spotify", apple: "Apple Music", tidal: "TIDAL", youtube: "YouTube" };

export function providerName(provider: string): string {
  return PROVIDERS[provider] ?? provider.replace(/[_-]+/g, " ").replace(/^\w/, (c) => c.toUpperCase());
}

const FIELDS: Record<string, string> = { date: "date", tracklist: "tracklist", tracks: "tracks", status: "status", artwork: "artwork", label: "label", credits: "credits", listing: "listing", lifecycle: "status" };

/** A catalog change in a sentence (never a URL: change events carry none). */
export function changeText(change: ChangeEventView): string {
  const what = change.field ? FIELDS[change.field] ?? change.field : change.subject_kind.replace(/_/g, " ");
  const by = change.provider ? ` (${providerName(change.provider)})` : "";
  switch (change.change_type) {
    case "lifecycle":
      return `Now ${lifecycleText(String(change.new_value) as Lifecycle).toLowerCase()}${typeof change.old_value === "string" ? `, was ${lifecycleText(change.old_value as Lifecycle).toLowerCase()}` : ""}`;
    case "addition":
      if (change.subject_kind === "release_group") return change.is_new_release ? `Newly listed${by}` : `Older release found${by}`;
      if (change.subject_kind === "edition" && change.field === "tracklist") return `Tracklist listed${by}`;
      if (change.subject_kind === "edition") return `New edition${change.title ? `: ${change.title}` : ""}${by}`;
      return `${typeof change.new_value === "number" ? `${change.new_value} ` : ""}${typeof change.new_value === "number" && change.new_value === 1 ? "track" : "tracks"} added${by}`;
    case "removal":
      return change.field === "listing" ? `No longer listed${by}` : `Removed: ${what}${by}`;
    case "update":
    case "correction": {
      const verb = change.change_type === "update" ? "Changed" : "Corrected";
      if (change.field === "date") return `${verb} date: ${releaseDateText(asText(change.old_value))} → ${releaseDateText(asText(change.new_value))}${by}`;
      if (change.field === "tracks" && typeof change.old_value === "number") return `${change.old_value === 1 ? "A track" : `${change.old_value} tracks`} removed from the tracklist${by}`;
      if (typeof change.old_value === "string" && typeof change.new_value === "string") return `${verb} ${what}: ${change.old_value} → ${change.new_value}${by}`;
      return `${verb} ${what}${by}`;
    }
    default:
      return `${change.change_type.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase())}${by}`;
  }
}

function asText(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

export const TRACK_STATE_LABELS: Record<TrackState, string> = {
  owned: "In your library",
  released: "Out",
  upcoming: "Not out yet",
  requested: "Requested",
  missing: "Missing",
};

export function trackStateTone(state: TrackState): Tone {
  if (state === "owned") return "good";
  if (state === "missing") return "warning";
  return "neutral";
}

/** "1 of 12 tracks out · 0 owned" (a partial release), "12 tracks · 9 owned"… */
export function completionText(completion: ReleaseCompletion): string {
  const out = completion.released < completion.total ? `${completion.released} of ${completion.total} tracks out` : `${completion.total} ${completion.total === 1 ? "track" : "tracks"}`;
  return `${out} · ${completion.owned} owned`;
}

const SPECIAL_REGIONS: Record<string, string> = { XW: "Worldwide", XE: "Europe" };
let regionNames: Intl.DisplayNames | null | undefined;

/** "Japan", "Worldwide"; the code itself when the name isn't known. */
export function regionName(code: string): string {
  const special = SPECIAL_REGIONS[code.toUpperCase()];
  if (special) return special;
  if (regionNames === undefined) {
    try {
      regionNames = new Intl.DisplayNames(["en"], { type: "region", fallback: "none" });
    } catch {
      regionNames = null;
    }
  }
  try {
    return regionNames?.of(code.toUpperCase()) ?? code;
  } catch {
    return code;
  }
}

/** "Available since 20 May 2026", "From 22 May 2026", "Available"… */
export function regionText(region: RegionAvailability): string {
  const when = region.available_from ? releaseDateText(region.available_from) : null;
  if (region.state === "available") return when ? `Available since ${when}` : "Available";
  if (region.state === "preorder") return when ? `Pre-order, out ${when}` : "Pre-order";
  if (region.state === "unavailable") return "Not available";
  return when ? `From ${when}` : "Date not known";
}

/** Labels for release types (MusicBrainz's words). */
export function releaseTypeText(summary: Pick<ReleaseSummary, "primary_type" | "secondary_types">): string {
  const primary = summary.primary_type ? ({ album: "Album", single: "Single", ep: "EP", broadcast: "Broadcast", other: "Other" }[summary.primary_type] ?? summary.primary_type) : "Release";
  const extra = summary.secondary_types.map((s) => s.replace(/_/g, " "));
  return [primary, ...extra].join(" · ");
}
