/**
 * Sonara Time Machine (Phase 41), W3: nostalgia recommendations for a period (`GET /timemachine/recommendations`).
 * Only `authentic` lists are memories (what was played then); every other mode is a list of **suggestions**, each with
 * its reason, and the page says so above the list and on every row ("Suggestion"). New releases are never shown as
 * something that was listened to. Recordings outside the library are references; the only thing the page offers for
 * them is adding them to the wishlist (`POST /me/wishlist`, the wishlist's own route and rules), never a download.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import { timeMachineKeys } from "./realtime";
import type { Period, TimeMachineItem, TimeMachineWarning } from "./types";

export type RecommendationMode = "authentic" | "historical_library" | "era_discovery" | "then_and_now" | "extended";

export const RECOMMENDATION_MODES: { mode: RecommendationMode; label: string; description: string }[] = [
  { mode: "authentic", label: "Authentic memories", description: "Only what you played in this period." },
  { mode: "historical_library", label: "Your library then", description: "What was in your library then, based on when files were added. Suggestions." },
  { mode: "era_discovery", label: "Era discovery", description: "Music released by then that you hadn’t played by then. Suggestions." },
  { mode: "then_and_now", label: "Then and now", description: "What this period’s artists released after it. Suggestions, not memories." },
  { mode: "extended", label: "Extended memories", description: "Other versions, covers and related artists of what you played. Suggestions." },
];

export interface Recommendations {
  period: Period;
  mode: RecommendationMode;
  mode_label: string;
  /** Only `authentic` lists are verified memories. */
  verified: boolean;
  coverage: { state: string; counts: Record<string, number> | null; covered_days: number; days: number };
  items: TimeMachineItem[];
  hidden: number;
  references: number;
  notes: { code: string; message: string }[];
  warnings: TimeMachineWarning[];
}

export const recommendationKeys = {
  list: (spec: string, mode: RecommendationMode, limit: number) => [...timeMachineKeys.all, "recommendations", spec, mode, limit] as const,
};

export const recommendationsApi = {
  get: (spec: string, mode: RecommendationMode = "authentic", limit = 50) =>
    api.get<Recommendations>("/timemachine/recommendations", { query: { period: spec, mode, limit } }),
};

/** What can be added to the wishlist for a reference: an outside recording by id, else its title and artist. */
export function wishlistBody(item: TimeMachineItem): { recording_id: string } | { title: string; artists: string[]; album: string | null } | null {
  const ref = item.reference;
  if (!ref || item.playable) return null;
  if (ref.external_recording_id) return { recording_id: ref.external_recording_id };
  const title = ref.title?.trim();
  if (!title) return null;
  return { title, artists: ref.artist ? [ref.artist] : [], album: ref.album ?? null };
}

/** Where a Watch release came from, in words, for a `then_and_now` reference ("Released 3 March 2021"). */
export function releaseNote(item: TimeMachineItem): string | null {
  const ev = item.evidence ?? {};
  if (ev.source !== "watch") return null;
  const date = typeof ev.release_date === "string" ? ev.release_date : null;
  if (!date) return "A later release, from Sonara Watch";
  return `Released ${date}, from Sonara Watch`;
}
