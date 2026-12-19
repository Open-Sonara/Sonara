/**
 * Sonara Time Machine (Phase 41), W1: historical soundtracks (BM's `/timemachine/mixes`), their frozen snapshots, the
 * ten official presets (`/timemachine/presets`) and keeping On This Day (`POST /timemachine/on-this-day/save`); see
 * docs/API.md "Time Machine → Soundtracks, On This Day and sessions". A soundtrack is a definition; generating it makes
 * a numbered snapshot that never changes. Large generations answer 202 with a `mix` job instead of the snapshot.
 * Seeds go up to 2⁶³−1, past what a JavaScript number holds exactly, so they're sent and read as digit strings (the
 * API reads `"123"` as 123).
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { ISODateTime, UUID } from "@/lib/api/types";
import { timeMachineKeys } from "./realtime";
import type { JobAccepted, LocalDay, Period, TimeMachineItem, TimeMachineJob, TimeMachineWarning } from "./types";

export type Strategy =
  | "most_played"
  | "most_listened"
  | "historical_favorites"
  | "first_discoveries"
  | "forgotten_favorites"
  | "representative"
  | "chronological"
  | "deep_cuts"
  | "artist_journey"
  | "custom"
  | "on_this_day"
  | "top_artists"
  | "forgotten_albums"
  | "past_genres";

export const STRATEGIES: { value: Strategy; label: string; description: string }[] = [
  { value: "most_played", label: "Most played", description: "The recordings you played most often in the period." },
  { value: "most_listened", label: "Most listened", description: "The recordings you listened to longest. Plays without a known length don’t count towards it." },
  { value: "historical_favorites", label: "Favorites then", description: "Favorites you had added by the end of the period (when the date is known), then tracks you rate 4 or 5 today that you played then." },
  { value: "first_discoveries", label: "First known listens", description: "Recordings whose first known listen falls in the period, in that order." },
  { value: "forgotten_favorites", label: "Forgotten favorites", description: "Recordings you played a lot and haven’t played for a long time." },
  { value: "representative", label: "Representative", description: "A varied sample of what you played, weighted by plays." },
  { value: "chronological", label: "In the order played", description: "Your plays replayed in the order they happened." },
  { value: "deep_cuts", label: "Deep cuts", description: "Less played recordings by artists you played a lot then." },
  { value: "top_artists", label: "Most played artists", description: "What you played most by the 20 artists you played most then, taking turns." },
  { value: "forgotten_albums", label: "Forgotten albums", description: "Albums you played a lot then, and nothing of them for a long time, in the albums’ order." },
  { value: "past_genres", label: "Genres you used to play", description: "What you played of genres you listened to often then and rarely in the last 12 months." },
  { value: "artist_journey", label: "Artist journey", description: "One artist’s place in your listening history." },
  { value: "custom", label: "Custom", description: "Every recording you played in the period, sorted the way you choose." },
  { value: "on_this_day", label: "On This Day", description: "What you played on one date in earlier years." },
];

export const STRATEGY_LABELS = Object.fromEntries(STRATEGIES.map((s) => [s.value, s.label])) as Record<Strategy, string>;

export function strategyLabel(value: string): string {
  return (STRATEGY_LABELS as Record<string, string>)[value] ?? value;
}

export const JOURNEYS: { value: Journey; label: string; description: string }[] = [
  { value: "history", label: "Your most played by them", description: "Everything of theirs you played in the periods, most played first." },
  { value: "introduction", label: "Your first known listens of them, in order", description: "Their recordings in the order you first listened to them." },
  { value: "favorite_era", label: "Your busiest quarter with them", description: "What you played most in your busiest three months with them." },
  { value: "forgotten", label: "Their recordings you haven’t played for a long time", description: "Their recordings you played a lot and not for a long time." },
  {
    value: "then_and_now",
    label: "Then and now: their later releases, as suggestions",
    description: "Your most played of theirs in the periods (none chosen: your first year with them and the last 90 days), then what they released later, as suggestions.",
  },
];

export type Journey = "history" | "introduction" | "favorite_era" | "forgotten" | "then_and_now";
export type RecommendationMode = "era_discovery" | "then_and_now" | "historical_library" | "extended";

export const RECOMMENDATION_MODES: { value: RecommendationMode; label: string }[] = [
  { value: "era_discovery", label: "Music of that time you didn’t play then" },
  { value: "then_and_now", label: "Later releases by the artists you played then" },
  { value: "historical_library", label: "What was in your library then" },
  { value: "extended", label: "Related artists, covers and versions" },
];

export const REFRESH_LABELS: Record<string, string> = { daily: "Every day", weekly: "Every week", monthly: "Every month" };

export const ORIGIN_LABELS: Record<string, string> = { user: "Made by you", flow: "Made by a workflow", preset: "Official historical playlist", on_this_day: "Kept from On This Day" };

/** The largest seed the API takes (2⁶³−1), as text. */
export const MAX_SEED = "9223372036854775807";
export const MAX_TRACKS = 2000;

/** A soundtrack's configuration as `POST /timemachine/mixes/generate` takes it (unknown fields answer 422). */
export interface MixConfig {
  strategy: Strategy;
  name?: string;
  periods?: string[];
  max_tracks?: number;
  target_minutes?: number | null;
  min_plays?: number;
  min_listened_minutes?: number;
  artist_max?: number | null;
  album_max?: number | null;
  genre_diversity?: number;
  substitution?: { mode?: "exact" | "equivalent" | "related_approved" | null; unavailable?: "reference" | "skip" | null } | null;
  include_repeats?: boolean;
  exclude_recent_days?: number;
  include_forgotten?: boolean;
  include_unavailable?: boolean | null;
  include_discoveries?: boolean;
  include_recommendations?: boolean;
  recommendation_mode?: RecommendationMode;
  chronological?: boolean;
  owned_only?: boolean;
  quality?: "any" | "meets_profile";
  shuffle?: "none" | "shuffle" | "spread_artists";
  explicit?: "any" | "clean_only";
  artist_id?: UUID | null;
  journey?: Journey;
  forgotten?: { min_plays?: number | null; min_days_since?: number | null; max_recent_plays?: number | null; recent_days?: number | null; rediscovered_days?: number | null } | null;
  rediscovered?: boolean;
  artist_scope?: "all" | "previous_favorites";
  sort?: "plays" | "listened" | "first" | "last" | "random";
  day?: LocalDay | null;
  window?: number | null;
  include_nearby?: boolean;
  /** Digits (0–2⁶³−1); leave out for a new one. */
  seed?: string | number | null;
}

export interface SnapshotPeriod {
  spec: string;
  label: string;
  start_day: LocalDay;
  end_day: LocalDay;
  state: string;
  /** Warning codes (the snapshot's own `warnings` carry the messages). */
  warnings: (string | TimeMachineWarning)[];
}

export interface SnapshotCoverage {
  state?: string | null;
  periods?: SnapshotPeriod[];
  warnings?: TimeMachineWarning[];
  /** Plain sentences about what the generation could and couldn't do (e.g. suggestions not available). */
  notes?: (string | { code?: string; message?: string })[];
}

export interface SnapshotCounts {
  entries?: number;
  memories?: number;
  references?: number;
  recommendations?: number;
  owned_then?: number;
  playable?: number;
  substituted?: number;
  hidden?: number;
  skipped?: number;
  filtered?: number;
  candidates?: number;
  known_ms?: number;
}

export interface Snapshot {
  id: UUID;
  mix_id: UUID;
  number: number;
  generated_at: ISODateTime;
  config: MixConfig & Record<string, unknown>;
  seed: string;
  algorithm_version: number;
  data_version: number;
  coverage: SnapshotCoverage;
  counts: SnapshotCounts;
  saved_playlist_id: UUID | null;
}

export interface SnapshotWithItems extends Snapshot {
  items: TimeMachineItem[];
  total: number;
  hidden: number;
}

export interface Mix {
  id: UUID;
  name: string;
  strategy: Strategy | string;
  config: MixConfig & Record<string, unknown>;
  seed: string;
  periods: string[];
  origin: string;
  preset: string | null;
  dynamic: boolean;
  refresh: "daily" | "weekly" | "monthly" | null;
  playlist_id: UUID | null;
  algorithm_version: number;
  /** Made with an earlier version of the generator. */
  outdated: boolean;
  created_at: ISODateTime;
  updated_at: ISODateTime;
  snapshots: number;
  latest: Snapshot | null;
}

export interface MixDetail {
  mix: Mix;
  snapshot: SnapshotWithItems | null;
}

export type Generated = MixDetail | JobAccepted;

export function isJobAccepted(value: unknown): value is JobAccepted {
  return Boolean(value && typeof value === "object" && "job" in value && (value as { job?: unknown }).job);
}

export interface SkippedEntry {
  position: number;
  recording_key: string;
  title: string | null;
  artist: string | null;
  reason: string;
}

/** `POST /timemachine/mixes/{id}/save`. */
export interface SavedMixPlaylist {
  playlist_id: UUID;
  added: number;
  unmatched: number;
  skipped: SkippedEntry[];
  hidden: number;
}

export interface Preset {
  key: string;
  name: string;
  description: string;
  refresh: "daily" | "weekly" | "monthly" | null;
  strategy: string;
  available: boolean;
  reason: string | null;
  mix_id: UUID | null;
  playlist_id: UUID | null;
  dynamic: boolean;
}

/** The overview block `suggested_soundtracks`: ready-made configurations, nothing generated yet. */
export interface SuggestedSoundtrack {
  key: string;
  name: string;
  description: string;
  /** The resolved period (its `label` names it). */
  period: Period;
  plays: number;
  config: MixConfig;
}

export interface MixPage {
  items: Mix[];
  next_cursor: string | null;
}

export interface MixFilters {
  origin?: string;
  preset?: string;
  dynamic?: boolean;
  limit?: number;
  cursor?: string | null;
}

export interface OnThisDaySaveIn {
  date?: LocalDay;
  window?: number | null;
  include_nearby?: boolean;
  max_tracks?: number;
  name?: string;
  save_playlist?: boolean;
  playlist_name?: string;
}

const BASE = "/timemachine";

export const mixesApi = {
  generate: (config: MixConfig) => api.post<Generated>(`${BASE}/mixes/generate`, config),
  list: ({ origin, preset, dynamic, limit, cursor }: MixFilters = {}) =>
    api.get<MixPage>(`${BASE}/mixes`, { query: { origin, preset, dynamic, limit, cursor: cursor ?? undefined } }),
  get: (id: UUID) => api.get<MixDetail>(`${BASE}/mixes/${id}`),
  snapshots: (id: UUID) => api.get<{ items: Snapshot[] }>(`${BASE}/mixes/${id}/snapshots`),
  snapshot: (id: UUID, number: number) => api.get<SnapshotWithItems>(`${BASE}/mixes/${id}/snapshots/${number}`),
  /** A new snapshot: `seed` given (digits), else the configuration's, else a new one. */
  regenerate: (id: UUID, seed?: string | null) => api.post<Generated>(`${BASE}/mixes/${id}/regenerate`, seed ? { seed } : {}),
  update: (id: UUID, changes: { name?: string; dynamic?: boolean; refresh?: "daily" | "weekly" | "monthly" }) => api.patch<Mix>(`${BASE}/mixes/${id}`, changes),
  remove: (id: UUID) => api.delete<void>(`${BASE}/mixes/${id}`),
  save: (id: UUID, body: { snapshot?: number; name?: string } = {}) => api.post<SavedMixPlaylist>(`${BASE}/mixes/${id}/save`, body),
  presets: () => api.get<{ items: Preset[] }>(`${BASE}/presets`),
  makePreset: (key: string, playlist: boolean) => api.post<MixDetail>(`${BASE}/presets/${encodeURIComponent(key)}`, { playlist }),
  saveOnThisDay: (body: OnThisDaySaveIn) => api.post<MixDetail & { playlist: SavedMixPlaylist | null }>(`${BASE}/on-this-day/save`, body),
};

/** Query keys under `timeMachineKeys.mixes`, so `timemachine.mix.ready` and finished `mix` jobs refresh them. */
export const mixKeys = {
  all: timeMachineKeys.mixes,
  list: (filters: MixFilters = {}) => [...timeMachineKeys.mixes, "list", filters] as const,
  detail: (id: UUID) => [...timeMachineKeys.mixes, "detail", id] as const,
  snapshots: (id: UUID) => [...timeMachineKeys.mixes, "detail", id, "snapshots"] as const,
  snapshot: (id: UUID, number: number) => [...timeMachineKeys.mixes, "detail", id, "snapshot", number] as const,
  presets: [...timeMachineKeys.mixes, "presets"] as const,
};

/** The soundtrack a generation made or is making (201: its mix; 202: the job's `params.mix_id`). */
export function generatedMixId(result: Generated): string | null {
  return isJobAccepted(result) ? jobMixId(result.job) : result.mix.id;
}

/** Where a soundtrack's page is. */
export function mixPath(id: string): string {
  return `/time-machine/soundtracks/${id}`;
}

/** Whether `text` is a seed the API takes: digits, 0–2⁶³−1. */
export function isSeed(text: string): boolean {
  if (!/^\d{1,19}$/.test(text)) return false;
  return BigInt(text) <= BigInt(MAX_SEED);
}

/** The mix a `mix` job is generating (its `params.mix_id`), or null. */
export function jobMixId(job: Pick<TimeMachineJob, "params" | "result"> | null | undefined): string | null {
  const fromResult = job?.result?.mix_id;
  if (typeof fromResult === "string" && fromResult) return fromResult;
  const fromParams = job?.params?.mix_id;
  return typeof fromParams === "string" && fromParams ? fromParams : null;
}

/** Plain lines from a snapshot's coverage notes (the API sends sentences, or `{code, message}`). */
export function snapshotNotes(coverage: SnapshotCoverage | null | undefined): string[] {
  return (coverage?.notes ?? [])
    .map((n) => (typeof n === "string" ? n : (n?.message ?? "")))
    .map((n) => n.trim())
    .filter(Boolean);
}

/** "12 recordings · 3 can’t be played now · 2 suggestions" from a snapshot's counts. */
export function countsLine(counts: SnapshotCounts | null | undefined): string {
  const c = counts ?? {};
  const n = (v: number | undefined) => (v ?? 0).toLocaleString("en-US");
  const parts = [`${n(c.entries)} ${c.entries === 1 ? "entry" : "entries"}`];
  if (c.references) parts.push(`${n(c.references)} can’t be played now`);
  if (c.recommendations) parts.push(`${n(c.recommendations)} ${c.recommendations === 1 ? "suggestion" : "suggestions"}`);
  if (c.owned_then) parts.push(`${n(c.owned_then)} in your library then, not played`);
  if (c.substituted) parts.push(`${n(c.substituted)} played as another file or version`);
  return parts.join(" · ");
}

/** Why a saved snapshot entry was left out of the playlist, in words. */
export const SKIPPED_REASON_LABELS: Record<string, string> = {
  not_in_library: "Not in your library, and Sonara knows no reference recording to keep its place",
  not_imported: "Not in your library and not known as a reference recording",
  deleted: "Deleted from your library",
  file_missing: "The file is missing",
  storage_unavailable: "Stored where Sonara can’t read it right now",
  unmatched_reference: "Known from a reference, not matched to a library recording",
  version_missing: "Another version is in your library, not this one",
  hidden: "Hidden by your library restrictions",
  full: "The playlist is full",
};

export function skippedReason(reason: string): string {
  return SKIPPED_REASON_LABELS[reason] ?? reason.replace(/_/g, " ");
}

// --- the generator form ----------------------------------------------------------------------------------------------

export type SubstitutionMode = "exact" | "equivalent" | "related_approved";

/** The generator's form state. Empty numbers (null or NaN) mean "the default". */
export interface MixDraft {
  name: string;
  strategy: Strategy;
  periods: string[];
  max_tracks: number;
  target_minutes: number | null;
  min_plays: number | null;
  min_listened_minutes: number | null;
  artist_max: number | null;
  album_max: number | null;
  /** 0–100 in the form (the API takes 0–1). */
  genre_diversity: number;
  substitution_mode: SubstitutionMode | "";
  unavailable: "reference" | "skip" | "";
  include_repeats: boolean;
  exclude_recent_days: number | null;
  include_forgotten: boolean;
  include_discoveries: boolean;
  include_recommendations: boolean;
  recommendation_mode: RecommendationMode;
  chronological: boolean;
  owned_only: boolean;
  quality: "any" | "meets_profile";
  shuffle: "none" | "shuffle" | "spread_artists";
  explicit: "any" | "clean_only";
  artist_id: string | null;
  artist_name: string | null;
  journey: Journey;
  forgotten: { min_plays: number | null; min_days_since: number | null; max_recent_plays: number | null; recent_days: number | null; rediscovered_days: number | null };
  rediscovered: boolean;
  artist_scope: "all" | "previous_favorites";
  sort: "plays" | "listened" | "first" | "last" | "random";
  day: string;
  window: number | null;
  include_nearby: boolean;
  seed: string;
}

export function defaultDraft(strategy: Strategy = "most_played", periods: string[] = []): MixDraft {
  return {
    name: "",
    strategy,
    periods,
    max_tracks: 50,
    target_minutes: null,
    min_plays: null,
    min_listened_minutes: null,
    artist_max: null,
    album_max: null,
    genre_diversity: 0,
    substitution_mode: "",
    unavailable: "",
    include_repeats: true,
    exclude_recent_days: null,
    include_forgotten: false,
    include_discoveries: false,
    include_recommendations: false,
    recommendation_mode: "era_discovery",
    chronological: false,
    owned_only: false,
    quality: "any",
    shuffle: "none",
    explicit: "any",
    artist_id: null,
    artist_name: null,
    journey: "history",
    forgotten: { min_plays: null, min_days_since: null, max_recent_plays: null, recent_days: null, rediscovered_days: null },
    rediscovered: false,
    artist_scope: "all",
    sort: "plays",
    day: "",
    window: null,
    include_nearby: false,
    seed: "",
  };
}

/** The API's ranges for the generator's numbers. */
export const MIX_RANGES = {
  max_tracks: [1, MAX_TRACKS],
  target_minutes: [1, 6000],
  min_plays: [0, 1_000_000],
  min_listened_minutes: [0, 1_000_000],
  artist_max: [1, MAX_TRACKS],
  album_max: [1, MAX_TRACKS],
  exclude_recent_days: [0, 3650],
  window: [0, 7],
  "forgotten.min_plays": [1, 1000],
  "forgotten.min_days_since": [30, 3650],
  "forgotten.max_recent_plays": [0, 20],
  "forgotten.recent_days": [30, 1825],
  "forgotten.rediscovered_days": [7, 365],
} as const satisfies Record<string, readonly [number, number]>;

const given = (v: number | null): v is number => v !== null && !Number.isNaN(v);

/** Whether the order of play is fixed (a chronological strategy or option): shuffling isn't allowed then. */
export function isOrdered(draft: Pick<MixDraft, "strategy" | "chronological">): boolean {
  return draft.strategy === "chronological" || draft.chronological;
}

/**
 * The configuration `POST /timemachine/mixes/generate` takes for a draft (defaults left out), or the problems, keyed
 * like the API's field errors (`max_tracks`, `forgotten.min_plays`, `artist_id`).
 */
export function buildMixConfig(draft: MixDraft, today?: string): { config: MixConfig; errors: Record<string, string> } {
  const errors: Record<string, string> = {};
  const config: MixConfig = { strategy: draft.strategy };
  const number = (key: keyof typeof MIX_RANGES, value: number | null, required = false): number | undefined => {
    if (!given(value)) {
      if (required) errors[key] = "Enter a number.";
      return undefined;
    }
    const [lo, hi] = MIX_RANGES[key];
    if (!Number.isInteger(value) || value < lo || value > hi) {
      errors[key] = `Enter a whole number from ${lo.toLocaleString("en-US")} to ${hi.toLocaleString("en-US")}.`;
      return undefined;
    }
    return value;
  };
  const name = draft.name.trim();
  if (name) {
    if (name.length > 200) errors.name = "Use at most 200 characters.";
    else config.name = name;
  }
  if (draft.periods.length > 6) errors.periods = "Choose at most 6 periods.";
  if (draft.periods.length) config.periods = [...draft.periods];
  const max = number("max_tracks", draft.max_tracks, true);
  if (max !== undefined && max !== 50) config.max_tracks = max;
  const minutes = number("target_minutes", draft.target_minutes);
  if (minutes !== undefined) config.target_minutes = minutes;
  const minPlays = number("min_plays", draft.min_plays);
  if (minPlays) config.min_plays = minPlays;
  const minListened = number("min_listened_minutes", draft.min_listened_minutes);
  if (minListened) config.min_listened_minutes = minListened;
  const artistMax = number("artist_max", draft.artist_max);
  if (artistMax !== undefined) config.artist_max = artistMax;
  const albumMax = number("album_max", draft.album_max);
  if (albumMax !== undefined) config.album_max = albumMax;
  if (!(draft.genre_diversity >= 0 && draft.genre_diversity <= 100)) errors.genre_diversity = "Choose from 0 to 100.";
  else if (draft.genre_diversity > 0) config.genre_diversity = Math.round(draft.genre_diversity) / 100;
  if (draft.substitution_mode || draft.unavailable) {
    config.substitution = {};
    if (draft.substitution_mode) config.substitution.mode = draft.substitution_mode;
    if (draft.unavailable) config.substitution.unavailable = draft.unavailable;
  }
  if (!draft.include_repeats) config.include_repeats = false;
  const recent = number("exclude_recent_days", draft.exclude_recent_days);
  if (recent) config.exclude_recent_days = recent;
  if (draft.include_forgotten && draft.strategy !== "forgotten_favorites") config.include_forgotten = true;
  if (draft.include_discoveries && draft.strategy !== "first_discoveries") config.include_discoveries = true;
  if (draft.include_recommendations) {
    config.include_recommendations = true;
    config.recommendation_mode = draft.recommendation_mode;
  }
  if (draft.chronological && draft.strategy !== "chronological") config.chronological = true;
  if (draft.owned_only) config.owned_only = true;
  if (draft.quality !== "any") config.quality = draft.quality;
  if (draft.shuffle !== "none") {
    if (isOrdered(draft)) errors.shuffle = "A soundtrack in the order it was played can’t be shuffled.";
    else config.shuffle = draft.shuffle;
  }
  if (draft.explicit !== "any") config.explicit = draft.explicit;
  if (draft.strategy === "artist_journey") {
    if (!draft.artist_id) errors.artist_id = "Choose an artist.";
    else config.artist_id = draft.artist_id;
    config.journey = draft.journey;
  }
  if (draft.strategy === "forgotten_favorites" || draft.include_forgotten) {
    const rule: NonNullable<MixConfig["forgotten"]> = {};
    for (const key of ["min_plays", "min_days_since", "max_recent_plays", "recent_days", "rediscovered_days"] as const) {
      const v = number(`forgotten.${key}`, draft.forgotten[key]);
      if (v !== undefined) rule[key] = v;
    }
    if (Object.keys(rule).length) config.forgotten = rule;
    if (draft.rediscovered) config.rediscovered = true;
    if (draft.artist_scope !== "all") config.artist_scope = draft.artist_scope;
  }
  if (draft.strategy === "custom" && draft.sort !== "plays") config.sort = draft.sort;
  if (draft.strategy === "on_this_day") {
    if (draft.day) {
      if (!/^\d{4}-\d{2}-\d{2}$/.test(draft.day)) errors.day = "Choose a date.";
      else if (today && draft.day > today) errors.day = "Choose a date up to today.";
      else config.day = draft.day;
    }
    const w = number("window", draft.window);
    if (w !== undefined) config.window = w;
    if (draft.include_nearby) config.include_nearby = true;
  }
  const seed = draft.seed.trim();
  if (seed) {
    if (!isSeed(seed)) errors.seed = "Enter a whole number from 0 to 9223372036854775807.";
    else config.seed = seed;
  }
  return { config, errors };
}

/** A draft from a soundtrack's configuration (to make another like it). */
export function draftFromConfig(config: Partial<MixConfig> & Record<string, unknown>): MixDraft {
  const base = defaultDraft((config.strategy as Strategy) ?? "most_played", Array.isArray(config.periods) ? (config.periods as string[]) : []);
  const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
  const f = (config.forgotten ?? {}) as Record<string, unknown>;
  return {
    ...base,
    name: typeof config.name === "string" ? config.name : "",
    max_tracks: num(config.max_tracks) ?? 50,
    target_minutes: num(config.target_minutes),
    min_plays: num(config.min_plays) || null,
    min_listened_minutes: num(config.min_listened_minutes) || null,
    artist_max: num(config.artist_max),
    album_max: num(config.album_max),
    genre_diversity: Math.round((num(config.genre_diversity) ?? 0) * 100),
    substitution_mode: (config.substitution?.mode ?? "") as MixDraft["substitution_mode"],
    unavailable: (config.substitution?.unavailable ?? "") as MixDraft["unavailable"],
    include_repeats: config.include_repeats !== false,
    exclude_recent_days: num(config.exclude_recent_days) || null,
    include_forgotten: config.include_forgotten === true,
    include_discoveries: config.include_discoveries === true,
    include_recommendations: config.include_recommendations === true,
    recommendation_mode: (config.recommendation_mode as RecommendationMode) ?? "era_discovery",
    chronological: config.chronological === true,
    owned_only: config.owned_only === true,
    quality: config.quality === "meets_profile" ? "meets_profile" : "any",
    shuffle: (config.shuffle as MixDraft["shuffle"]) ?? "none",
    explicit: config.explicit === "clean_only" ? "clean_only" : "any",
    artist_id: typeof config.artist_id === "string" ? config.artist_id : null,
    journey: (config.journey as Journey) ?? "history",
    forgotten: { min_plays: num(f.min_plays), min_days_since: num(f.min_days_since), max_recent_plays: num(f.max_recent_plays), recent_days: num(f.recent_days), rediscovered_days: num(f.rediscovered_days) },
    rediscovered: config.rediscovered === true,
    artist_scope: config.artist_scope === "previous_favorites" ? "previous_favorites" : "all",
    sort: (config.sort as MixDraft["sort"]) ?? "plays",
    day: typeof config.day === "string" ? config.day : "",
    window: num(config.window),
    include_nearby: config.include_nearby === true,
    seed: "",
  };
}
