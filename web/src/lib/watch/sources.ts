/**
 * Sonara Watch (Phase 37), WS: monitoring targets (labels, compositions, credit roles, discovery searches,
 * announcement feeds, module target types), what they found, label search and an artist's activity
 * (docs/API.md "Monitoring targets (WS)"). Query keys live under `watchKeys.targets`, so the real-time resync refreshes
 * them. Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { formatRelativeTime } from "@/lib/utils/format";
import { watchKeys, watchQuery } from "./api";
import type { ChangeEventView, TargetKind, TargetState, TargetView, WatchPage } from "./types";

// --- vocabularies (server: services/watch/{labels,compositions,collaborations,searches}.py) --------------------------

export const PRIMARY_TYPES = ["album", "single", "ep", "broadcast", "other"] as const;
export type PrimaryType = (typeof PRIMARY_TYPES)[number];
export const PRIMARY_TYPE_LABELS: Record<PrimaryType, string> = { album: "Albums", single: "Singles", ep: "EPs", broadcast: "Broadcasts", other: "Other" };

export const SECONDARY_TYPES = ["compilation", "soundtrack", "spokenword", "interview", "audiobook", "audio drama", "live", "remix", "dj-mix", "mixtape/street", "demo", "field recording"] as const;

export const VERSION_TYPES = ["cover", "nightcore", "daycore", "remix", "acoustic", "instrumental", "live", "slowed", "sped_up", "alternate_mix", "remaster", "re_recording"] as const;
export type VersionType = (typeof VERSION_TYPES)[number];
export const VERSION_TYPE_LABELS: Record<VersionType, string> = {
  cover: "Covers",
  nightcore: "Nightcore",
  daycore: "Daycore",
  remix: "Remixes",
  acoustic: "Acoustic",
  instrumental: "Instrumentals",
  live: "Live",
  slowed: "Slowed",
  sped_up: "Sped up",
  alternate_mix: "Alternate mixes",
  remaster: "Remasters",
  re_recording: "Re-recordings",
};
/** What a new composition target watches unless the person chooses (the server's defaults). */
export const DEFAULT_VERSION_TYPES: readonly VersionType[] = ["cover", "nightcore", "remix", "acoustic", "instrumental", "live", "slowed", "sped_up"];
export const DEFAULT_MIN_CONFIDENCE = 0.75;

export const CREDIT_ROLES = ["featured", "remixer", "producer", "composer", "lyricist", "writer", "performer", "vocalist", "instrumentalist", "arranger", "conductor", "mixer", "engineer"] as const;
export type CreditRole = (typeof CREDIT_ROLES)[number];
export const CREDIT_ROLE_LABELS: Record<CreditRole, string> = {
  featured: "Featured",
  remixer: "Remixer",
  producer: "Producer",
  composer: "Composer",
  lyricist: "Lyricist",
  writer: "Writer",
  performer: "Performer",
  vocalist: "Vocals",
  instrumentalist: "Instruments",
  arranger: "Arranger",
  conductor: "Conductor",
  mixer: "Mixing",
  engineer: "Engineering",
};

export const SEARCH_PROVIDERS = ["musicbrainz", "deezer"] as const;
export type SearchProvider = (typeof SEARCH_PROVIDERS)[number];
/** Filters that narrow a discovery search: at least one is needed (no crawling the whole catalog). */
export const NARROWING_FILTERS = ["genre", "tag", "label", "version_type"] as const;

/** Acquisition modes a target may use; only compositions (and channels) find recordings to acquire. */
export const TARGET_ACQUISITION_LABELS: Record<string, string> = {
  disabled: "Show it in the Discovery Inbox",
  suggest: "Show it in the Discovery Inbox",
  wishlist: "Add to my wishlist",
  auto: "Download automatically (within my limits)",
};

// --- shapes ---------------------------------------------------------------------------------------------------------

/** A module target type's declared field (the module manifest's config field shape). */
export interface ModuleField {
  type: "string" | "integer" | "number" | "boolean";
  title: string;
  description?: string | null;
  default?: unknown;
  enum?: (string | number)[] | null;
  minimum?: number | null;
  maximum?: number | null;
  max_length?: number | null;
  required?: boolean;
}

/** `GET /watch/target-kinds`: a kind (or a module's target type), available or why not, your count and the cap. */
export interface TargetKindInfo {
  kind: TargetKind;
  module_type: string | null;
  label: string;
  description: string;
  available: boolean;
  reason: string | null;
  count: number;
  maximum: number;
  fields: Record<string, ModuleField>;
}

export interface TargetIn {
  kind: TargetKind;
  subject: Record<string, unknown>;
  filters: Record<string, unknown>;
  name?: string | null;
  module_type?: string | null;
  monitoring?: string;
  acquisition_mode?: string;
  priority?: number;
}

export interface TargetPatch {
  name?: string;
  filters?: Record<string, unknown>;
  acquisition_mode?: string;
  priority?: number;
}

export interface LabelHit {
  musicbrainz_label_id: string;
  name: string;
  country: string | null;
  type: string | null;
  disambiguation: string | null;
}

export interface ActivityAppearance {
  release_group_id: UUID | null;
  title: string;
  role: string | null;
  date: string | null;
  source: "musicbrainz" | "library";
  target_type?: string | null;
  track_id?: UUID;
}

/** `GET /watch/artist-activity`: from stored data only. */
export interface ArtistActivity {
  releases: { release_group_id: UUID; title: string; date: string | null; primary_type: string | null }[];
  appearances: ActivityAppearance[];
  compilations: { musicbrainz_release_group_id: string; title: string; date: string | null }[];
  collaborators: { musicbrainz_artist_id: string; name: string | null; count: number }[];
  roles_watched: CreditRole[];
  checked_at: string | null;
  target_id: UUID | null;
  musicbrainz_artist_id: string | null;
}

/** A refresh: a queued job, or the time of a check that just happened (a search runs at most once a day). */
export type RefreshResult = { job: { id: UUID; state: string } } | { checked_at: string };

export interface TargetListQuery {
  kind?: TargetKind;
  state?: TargetState;
  q?: string;
  limit?: number;
  cursor?: string | null;
}

// --- client ---------------------------------------------------------------------------------------------------------

const enc = encodeURIComponent;

export const sourcesApi = {
  kinds: () => api.get<{ items: TargetKindInfo[] }>("/watch/target-kinds"),
  list: (q: TargetListQuery = {}) => api.get<WatchPage<TargetView>>(`/watch/targets${watchQuery(q)}`),
  get: (id: UUID) => api.get<TargetView>(`/watch/targets/${enc(id)}`),
  create: (body: TargetIn) => api.post<TargetView>("/watch/targets", body),
  update: (id: UUID, patch: TargetPatch) => api.patch<TargetView>(`/watch/targets/${enc(id)}`, patch),
  /** Archive: nothing acquired is removed. */
  archive: (id: UUID) => api.delete<void>(`/watch/targets/${enc(id)}`),
  pause: (id: UUID) => api.post<TargetView>(`/watch/targets/${enc(id)}/pause`),
  resume: (id: UUID) => api.post<TargetView>(`/watch/targets/${enc(id)}/resume`),
  refresh: (id: UUID) => api.post<RefreshResult>(`/watch/targets/${enc(id)}/refresh`),
  matches: (id: UUID, q: { limit?: number; cursor?: string | null } = {}) => api.get<WatchPage<ChangeEventView>>(`/watch/targets/${enc(id)}/matches${watchQuery(q)}`),
  labels: (q: string, signal?: AbortSignal) => api.get<{ items: LabelHit[] }>(`/watch/labels/search${watchQuery({ q, limit: 10 })}`, { signal }),
  activity: (artistId: UUID) => api.get<ArtistActivity>(`/watch/artist-activity${watchQuery({ artist_id: artistId })}`),
  /** The server's `watch` settings group (acquisition.manage): read whole, written whole. */
  serverSettings: () => api.get<Record<string, unknown>>("/settings/watch"),
  saveServerSettings: (body: Record<string, unknown>) => api.put<Record<string, unknown>>("/settings/watch", body),
};

export const sourcesKeys = {
  all: watchKeys.targets,
  kinds: [...watchKeys.targets, "kinds"] as const,
  list: (q: TargetListQuery) => [...watchKeys.targets, "list", q.kind ?? "all", q.state ?? "current", q.q ?? ""] as const,
  lists: [...watchKeys.targets, "list"] as const,
  matches: (id: UUID) => [...watchKeys.targets, "matches", id] as const,
  labels: (q: string) => [...watchKeys.targets, "labels", q] as const,
  activity: (artistId: UUID) => [...watchKeys.targets, "activity", artistId] as const,
  server: [...watchKeys.targets, "server-settings"] as const,
};

// --- building requests ----------------------------------------------------------------------------------------------

/** A discovery search's filters as typed: empty values dropped, the provider defaulted, dates and country trimmed. */
export function searchFilters(form: Record<string, string>): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [key, raw] of Object.entries(form)) {
    const value = raw.trim();
    if (!value) continue;
    out[key] = key === "country" ? value.toUpperCase() : value;
  }
  if (!out.provider) out.provider = "musicbrainz";
  return out;
}

/** What's missing before a search can be saved (the server checks the same and more); null when it may be sent. */
export function searchProblem(filters: Record<string, string>): string | null {
  if (!NARROWING_FILTERS.some((k) => filters[k])) return "Give a genre, tag, label or version type: a search without one would crawl the whole catalog.";
  if (filters.label && filters.version_type) return "A label can’t be combined with a version type (recordings carry no label).";
  if (filters.provider === "deezer" && Object.keys(filters).some((k) => !["provider", "label", "version_type"].includes(k))) return "Deezer searches take a label or a version type only.";
  return null;
}

/** A module target type's filters from the form: typed per field, empty optional fields left out. */
export function moduleFilters(fields: Record<string, ModuleField>, form: Record<string, string | boolean>): { filters: Record<string, unknown>; errors: Record<string, string> } {
  const filters: Record<string, unknown> = {};
  const errors: Record<string, string> = {};
  for (const [name, spec] of Object.entries(fields)) {
    const raw = form[name];
    if (spec.type === "boolean") {
      if (typeof raw === "boolean") filters[name] = raw;
      continue;
    }
    const text = typeof raw === "string" ? raw.trim() : "";
    if (!text) {
      if (spec.required) errors[name] = "Required.";
      continue;
    }
    if (spec.type === "integer" || spec.type === "number") {
      const n = Number(text);
      if (!Number.isFinite(n) || (spec.type === "integer" && !Number.isInteger(n))) errors[name] = spec.type === "integer" ? "A whole number." : "A number.";
      else filters[name] = n;
    } else {
      filters[name] = text;
    }
  }
  return { filters, errors };
}

/** Feed keywords typed as a comma-separated list. */
export function keywordList(text: string): string[] {
  const seen = new Map<string, string>();
  for (const word of text.split(",").map((w) => w.trim()).filter(Boolean)) if (!seen.has(word.toLowerCase())) seen.set(word.toLowerCase(), word);
  return [...seen.values()];
}

// --- describing targets ---------------------------------------------------------------------------------------------

function list(values: unknown, labels?: Record<string, string>): string | null {
  if (!Array.isArray(values) || values.length === 0) return null;
  return values.map((v) => (labels && labels[String(v)]) || String(v).replace(/_/g, " ")).join(", ");
}

/** A target's filters in a few words (for its row). */
export function filtersText(target: Pick<TargetView, "kind" | "filters">): string | null {
  const f = target.filters ?? {};
  switch (target.kind) {
    case "label": {
      const parts = [list(f.primary_types, PRIMARY_TYPE_LABELS), f.date_from ? `from ${String(f.date_from)}` : null].filter(Boolean);
      return parts.length ? parts.join(" · ") : "Every release";
    }
    case "composition": {
      const types = list(f.types, VERSION_TYPE_LABELS);
      const confidence = typeof f.min_confidence === "number" ? `at least ${Math.round(f.min_confidence * 100)}% sure` : null;
      return [types, confidence].filter(Boolean).join(" · ") || null;
    }
    case "credit_role":
      return list(f.roles, CREDIT_ROLE_LABELS);
    case "feed":
      return Array.isArray(f.keywords) && f.keywords.length ? `Items mentioning ${f.keywords.join(", ")}` : "Every item";
    case "search": {
      const entries = Object.entries(f).filter(([k]) => k !== "provider");
      const text = entries.map(([k, v]) => `${k.replace(/_/g, " ")}: ${String(v).replace(/_/g, " ")}`).join(" · ");
      return f.provider === "deezer" ? `${text} (Deezer)` : text;
    }
    default: {
      const entries = Object.entries(f);
      return entries.length ? entries.map(([k, v]) => `${k}: ${String(v)}`).join(" · ") : null;
    }
  }
}

/** Matches as a count. */
export function matchesText(n: number | null | undefined): string | null {
  if (n === null || n === undefined) return null;
  return n === 0 ? "Nothing found yet" : n === 1 ? "1 match" : `${n} matches`;
}

/** "3 of 25 labels" for a kind's usage. */
export function usageText(info: Pick<TargetKindInfo, "count" | "maximum">, noun: string): string {
  return `${info.count} of ${info.maximum} ${noun}`;
}

/** What the person is told after asking for a check. */
export function refreshText(result: RefreshResult): string {
  if ("job" in result) return "Checking soon, within the request budget.";
  return `Checked ${formatRelativeTime(result.checked_at)}: the next check comes on schedule.`;
}

/** The page that lists a kind's targets. */
export function targetPage(kind: TargetKind): string {
  return kind === "composition" ? "/watch/compositions" : kind === "search" ? "/watch/searches" : "/watch/targets";
}
