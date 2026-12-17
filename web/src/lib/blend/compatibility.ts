/**
 * Sonara Blend (Phase 42), W3: musical compatibility (`GET /blends/{id}/compatibility`) and what the participants' tastes
 * have in common (`GET /blends/{id}/analysis`). Both are about music, never about people, and only about participants
 * who allow them; names come from the server as this person may see them.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { blendKeys } from "./keys";
import type { BlendItem, BlendPerson } from "./types";

export interface BlendReasonCode {
  code: string;
  message: string;
}

export interface SharedThing {
  id: string;
  name: string;
  artist?: string | null;
  track_id?: string | null;
  playable?: boolean;
}

export interface CompatibilityCategory {
  id: string;
  label: string;
  description: string;
  score: number | null;
  basis: "measured" | "estimated" | "chosen" | null;
  weight: number;
  reason: BlendReasonCode | null;
  /** What both have, strongest first (pairs only; null where a category names nothing). */
  shared: { kind: string; items: SharedThing[]; hidden: number } | null;
}

export interface CompatibilityPair {
  people: BlendPerson[];
  score: number | null;
  reason: BlendReasonCode | null;
  day: string;
  note: string | null;
  categories: CompatibilityCategory[];
}

export interface Compatibility {
  score: number | null;
  reason: BlendReasonCode | null;
  lowest: number | null;
  highest: number | null;
  day: string | null;
  note: string | null;
  categories: CompatibilityCategory[];
  pairs: CompatibilityPair[];
  /** How many more pairs the score counts than are listed (pairs with someone not named to you). */
  unlisted_pairs: number;
  /** Everyone whose taste may count (viewers aren't). */
  participants: number;
  /** People in the score. */
  compared: number;
  /** Whether your own switch is on. */
  you_allow: boolean;
  /** A new comparison is on its way. */
  updating: boolean;
  algorithm_version: number;
}

/** People as the server may name them to you, and how many more there are (null: it won't say, in a small group). */
export interface Who {
  people: (BlendPerson & { share?: number | null })[];
  others: number | null;
}

export interface Named {
  id: string;
  name: string;
}

export interface AnalysisSection<T> {
  items: T[];
  hidden: number;
  /** How many people share what this section needs. */
  of?: number;
}

export type AnalysisTrack = Who & { item: BlendItem; everyone: boolean };
export type AnalysisValue = Who & Named & { everyone: boolean };
export type AnalysisAlbum = AnalysisValue & { artist: string | null };
export interface AnalysisVersions {
  versions: (Who & { item: BlendItem; types: Named[] })[];
}
export type AnalysisKnown = Who & { item: BlendItem; new_to: Who };
export type AnalysisDiscovery = Who & { item: BlendItem; for: Who; fits: { artists: Named[]; genres: Named[]; moods: Named[] } };
export interface AnalysisBridge {
  kind: "genre" | "artist" | "cover" | "remix" | "collaboration" | "sound";
  text: string;
  about: Named | null;
  sides: (Who & { genre: Named | null; artist: Named | null })[];
  moods: Named[];
  tracks: BlendItem[];
}
export interface AnalysisContrast {
  kind: "genre" | "decade" | "language" | "sound";
  about: Named;
  text: string;
  more: Who;
  less: Who;
}

export interface AnalysisSections {
  tracks: AnalysisSection<AnalysisTrack>;
  artists: AnalysisSection<AnalysisValue>;
  genres: AnalysisSection<AnalysisValue>;
  subgenres: AnalysisSection<AnalysisValue>;
  albums: AnalysisSection<AnalysisAlbum>;
  versions: AnalysisSection<AnalysisVersions>;
  known: AnalysisSection<AnalysisKnown>;
  discoveries: AnalysisSection<AnalysisDiscovery>;
  bridges: AnalysisSection<AnalysisBridge>;
  contrasts: AnalysisSection<AnalysisContrast>;
}

export interface Analysis {
  participants: number;
  /** Whose taste says enough to be in it (null while that isn't known). */
  counted: number | null;
  /** Someone's taste is still being read. */
  waiting: boolean;
  reason: BlendReasonCode | null;
  /** Empty (`{}`) when there's nothing to show. */
  sections: Partial<AnalysisSections>;
}

export const compatibilityKeys = {
  score: (id: UUID) => [...blendKeys.compatibility(id), "score"] as const,
  /** Under the compatibility root, so it's fetched again when a comparison job finishes (`realtime.ts`). */
  analysis: (id: UUID) => [...blendKeys.compatibility(id), "analysis"] as const,
};

export const compatibilityApi = {
  get: (id: UUID) => api.get<Compatibility>(`/blends/${id}/compatibility`),
  analysis: (id: UUID) => api.get<Analysis>(`/blends/${id}/analysis`),
};

/** What a category's number rests on, in words. */
export function basisWords(basis: CompatibilityCategory["basis"]): string | null {
  switch (basis) {
    case "measured":
      return "From listening";
    case "estimated":
      return "Estimated";
    case "chosen":
      return "From likes and choices only";
    default:
      return null;
  }
}

/** The sentence beside the score that says what it is about. */
export const ABOUT_MUSIC = "How similar your music is: artists, tracks, genres, eras, sound and how you listen. It says nothing about the people.";

/** "64 of 100". */
export function scoreText(score: number): string {
  return `${Math.round(score)} of 100`;
}

/** Who is in the score, without saying who isn't or why for anyone but you. */
export function coverageText(c: Pick<Compatibility, "compared" | "participants" | "you_allow">): string | null {
  if (c.participants < 2) return null;
  const missing = Math.max(0, c.participants - c.compared);
  if (missing === 0) return `All ${c.participants.toLocaleString("en-US")} participants are in the score.`;
  const counted = `${c.compared.toLocaleString("en-US")} of ${c.participants.toLocaleString("en-US")} participants are in the score.`;
  return `${counted} Someone isn’t when they turned musical compatibility off or when there isn’t enough of their music to compare yet. Nobody is told which.`;
}

/** "Ana and you", "Ana, Ben and 2 others", "3 people". */
export function whoText(who: Who | null | undefined): string {
  if (!who) return "";
  const names = who.people.map((p) => (p.you ? "you" : p.name));
  const others = who.others ?? 0;
  if (others > 0) names.push(names.length ? `${others.toLocaleString("en-US")} ${others === 1 ? "other" : "others"}` : `${others.toLocaleString("en-US")} ${others === 1 ? "person" : "people"}`);
  if (names.length === 0) return "";
  const text = names.length === 1 ? names[0] : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** The pair's two people as "Ana and you" (you last), for headings and labels. */
export function pairName(pair: Pick<CompatibilityPair, "people">): string {
  const sorted = [...pair.people].sort((a, b) => Number(a.you) - Number(b.you));
  return sorted.map((p) => (p.you ? "you" : p.name)).join(" and ").replace(/^./, (c) => c.toUpperCase());
}

/** The headings of the analysis's sections, in the order they're shown. */
export const ANALYSIS_SECTIONS: { id: keyof AnalysisSections; title: string; description: string }[] = [
  { id: "tracks", title: "Tracks you enjoy together", description: "Recordings two or more of you play and like." },
  { id: "artists", title: "Shared artists", description: "Artists that are a real part of more than one person’s music." },
  { id: "genres", title: "Common genres", description: "Genres more than one of you listens to." },
  { id: "subgenres", title: "Common subgenres", description: "The more specific styles you share." },
  { id: "albums", title: "Shared favorite albums", description: "Albums more than one of you likes." },
  { id: "versions", title: "One song, different recordings", description: "The same song, where people prefer different versions of it." },
  { id: "known", title: "Known to one, new to others", description: "Music one person enjoys that the others don’t know in any version." },
  { id: "discoveries", title: "Possible discoveries", description: "Of those, what fits the others’ taste, and why." },
  { id: "bridges", title: "What connects your tastes", description: "Genres, artists and recordings that link different tastes. Each names both sides." },
  { id: "contrasts", title: "Where your music differs", description: "What one side plays much more of than the other." },
];

/** Under a list of names (artists, genres…): how many more your library restrictions hide. */
export function moreHidden(count: number): string {
  if (count <= 0) return "";
  return `${count === 1 ? "1 more is" : `${count.toLocaleString("en-US")} more are`} hidden by your library restrictions.`;
}

/** Whether the analysis has anything at all to show. */
export function analysisEmpty(a: Pick<Analysis, "sections">): boolean {
  return ANALYSIS_SECTIONS.every((s) => (a.sections[s.id]?.items.length ?? 0) === 0);
}
