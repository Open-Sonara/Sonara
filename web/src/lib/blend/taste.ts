/**
 * Sonara Blend (Phase 42), W3: your own taste profile (`GET /blends/taste`), building it again, the taste document
 * (`POST /blends/taste/export`) and the extensions that add to your own taste (`GET /blends/extensions`, `modules` in your
 * Blend preferences). Only you can read any of it; what a Blend gets is decided by your switches there.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { ISODateTime } from "@/lib/api/types";
import { blendKeys } from "./keys";
import type { BlendItem, BlendJob, BlendWarning } from "./types";

/** `{ id, name, share }`: the part of the plays (0–1). Albums also carry their artist. */
export interface TasteShare {
  id: string;
  name: string;
  share: number;
  artist?: string | null;
}

export interface TasteSound {
  energy?: number;
  danceability?: number;
  bpm?: number;
  loudness?: number;
  /** The part of the plays whose audio was analyzed (0–1). */
  analyzed: number;
}

export const TASTE_DIMENSIONS = ["artists", "albums", "genres", "subgenres", "decades", "languages", "moods", "version_types"] as const;
export type TasteDimension = (typeof TASTE_DIMENSIONS)[number];

export type TasteWindow = Record<TasteDimension, TasteShare[]> & { plays: number; listened_ms: number; sound: TasteSound };

export const HABITS = ["completion", "skips", "repeats", "discovery", "diversity", "plays_per_day"] as const;
export type TasteHabit = (typeof HABITS)[number];

export interface TasteProfile {
  summary: string[];
  basis: {
    source: "time_machine" | "recent_plays" | "chosen";
    description: string;
    plays: number | null;
    plays_year: number | null;
    likes: number | null;
    first_on: string | null;
    last_on: string | null;
    imported: boolean;
    warnings: BlendWarning[];
  };
  now: TasteWindow & { days: number };
  long_term: TasteWindow;
  chosen: Record<"artists" | "albums" | "genres" | "subgenres", TasteShare[]>;
  /** For which part of your music this is known at all (0–1). */
  known: Record<"genres" | "decades" | "languages" | "moods", number>;
  habits: Record<TasteHabit, number | null>;
  versions: { mode: string; explicit: string | null; preferred: { id: string; name: string }[]; excluded: { id: string; name: string }[] };
  likes: Record<"tracks" | "albums" | "artists" | "genres", number>;
  dislikes: Record<"tracks" | "albums" | "artists" | "genres", number>;
  tracks: Record<"strongest" | "discovered" | "forgotten", BlendItem[]>;
}

export interface TasteAnswer {
  status: "none" | "building" | "ready" | "failed";
  built_at: ISODateTime | null;
  /** Newer listening isn't counted yet. */
  stale: boolean;
  confidence: number;
  /** From 0.5 on (about 50 plays or 10 likes) your taste counts in scores. */
  enough: boolean;
  hint: { code: "not_built" | "nothing" | "little"; message: string } | null;
  profile: TasteProfile | null;
}

/** What goes into the taste document. Everything not ticked stays out; one of the first three is needed. */
export interface TasteIncludes {
  artists: boolean;
  tracks: boolean;
  genres: boolean;
  history: boolean;
  historical: boolean;
  explicit_preference: boolean;
}

export const EXPORT_DEFAULT_DAYS = 30;
export const EXPORT_MAX_DAYS = 366;

export interface BlendExtensionKind {
  id: string;
  label: string;
  description: string;
  /** A Blend uses at most one of these. */
  single: boolean;
  /** Each person turns it on for themselves (taste profiles). */
  personal: boolean;
}

/** A setting of an extension, as in a module's `config_schema`. */
export interface ExtensionField {
  type?: string;
  title?: string;
  description?: string;
  default?: unknown;
  enum?: unknown[];
  minimum?: number;
  maximum?: number;
  maxLength?: number;
  required?: boolean;
  [key: string]: unknown;
}

export interface OfferedExtension {
  module_id: string;
  module_name: string;
  key: string;
  kind: string;
  label: string;
  description: string;
  fields: Record<string, ExtensionField>;
  /** For `taste_profile`: whether you turned it on for yourself; null for the others. */
  on: boolean | null;
}

export interface ExtensionListing {
  kinds: BlendExtensionKind[];
  items: OfferedExtension[];
}

export const tasteKeys = {
  mine: blendKeys.taste,
  /** What enabled modules offer for Blends (the same for every Blend). */
  extensions: [...blendKeys.all, "extensions"] as const,
};

export const tasteApi = {
  get: () => api.get<TasteAnswer>("/blends/taste"),
  rebuild: () => api.post<{ job: BlendJob }>("/blends/taste/rebuild"),
  /** The document itself (the server also names it as a download). */
  export: (include: TasteIncludes, days: number) => api.post<Record<string, unknown>>("/blends/taste/export", { include, days }),
  extensions: () => api.get<ExtensionListing>("/blends/extensions"),
};

/** 0.4567 → "46%"; anything under half a percent that isn't 0 → "under 1%". */
export function percent(share: number): string {
  const value = Math.max(0, Math.min(1, share));
  if (value > 0 && value < 0.005) return "under 1%";
  return `${Math.round(value * 100)}%`;
}

/** The words for a habit and its value, or null when there's too little to say. */
export function habitText(habit: TasteHabit, value: number | null): { label: string; value: string; description: string } | null {
  if (value === null || value === undefined || !Number.isFinite(value)) return null;
  switch (habit) {
    case "completion":
      return { label: "Finished", value: percent(value), description: "Of what you play, how much you play to the end." };
    case "skips":
      return { label: "Skipped", value: percent(value), description: "Plays you skipped early." };
    case "repeats":
      return { label: "Played again", value: percent(value), description: "Plays of music you had already played on an earlier day." };
    case "discovery":
      return { label: "New to you", value: percent(value), description: "Plays of music you heard for the first time that year." };
    case "diversity":
      return { label: "Spread over artists", value: percent(value), description: "Higher means your plays spread over more artists." };
    case "plays_per_day":
      return { label: "Plays a day", value: (Math.round(value * 10) / 10).toLocaleString("en-US"), description: "On days you listened at all." };
  }
}

export const VERSION_MODES: Record<string, string> = {
  include_all: "No preference: every version counts",
  prefer_original: "The original first",
  prefer_types: "The kinds of versions you chose first",
};

export const DIMENSION_LABELS: Record<TasteDimension, string> = {
  artists: "Artists",
  albums: "Albums",
  genres: "Genres",
  subgenres: "Subgenres",
  decades: "Decades",
  languages: "Languages",
  moods: "Moods",
  version_types: "Kinds of recordings",
};

/** What the plays rest on, in a sentence: "4,210 plays from Mar 3, 2021 to Dec 15, 2026, 320 in the last 12 months, 48 likes." */
export function basisFacts(basis: TasteProfile["basis"]): string[] {
  const out: string[] = [];
  const n = (value: number) => value.toLocaleString("en-US");
  if (basis.plays !== null && basis.plays > 0) out.push(`${n(basis.plays)} ${basis.plays === 1 ? "play" : "plays"} in all`);
  if (basis.plays_year !== null && basis.plays_year > 0) out.push(`${n(basis.plays_year)} in the last 12 months`);
  if (basis.likes !== null && basis.likes > 0) out.push(`${n(basis.likes)} ${basis.likes === 1 ? "like or good rating" : "likes and good ratings"}`);
  if (basis.imported) out.push("imported listening history included");
  return out;
}

/** The download's file name, as the server names it. */
export function tasteFileName(today: Date = new Date()): string {
  const pad = (v: number) => String(v).padStart(2, "0");
  return `sonara-taste-${today.getFullYear()}-${pad(today.getMonth() + 1)}-${pad(today.getDate())}.json`;
}

/** Whether a taste document can be made with these choices (the server asks for artists, tracks or genres). */
export function includesSomething(include: TasteIncludes): boolean {
  return include.artists || include.tracks || include.genres;
}

/** The ids of the taste extensions you turned on, after switching one. */
export function withModule(current: readonly string[], moduleId: string, on: boolean): string[] {
  const rest = current.filter((id) => id !== moduleId);
  return on ? [...rest, moduleId] : rest;
}
