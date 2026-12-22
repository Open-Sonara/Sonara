/**
 * Sonara Visualizer (Phase 44): the calls of the player's picture and its settings (docs/API.md, "Visualizer": pick,
 * palette, analysis, usage, collections). Shapes as the server answers them (p44 `api-s1.md`, `api-s2.md`).
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { presetPath, VIZ_API } from "./api";
import type { CoverColors } from "./palette";
import type { PresetRef, VizCapabilities } from "./types";

/** `GET /capabilities` also says what the look the person uses wants (S1). */
export interface VizThemeWish {
  theme: string | null;
  preset: PresetRef | null;
  /** A preset template the theme names that isn't installed. */
  suggested: string | null;
  palette: string | null;
  transition: string | null;
}

export type VizCapabilitiesAnswer = VizCapabilities & { theme?: VizThemeWish | null };

export interface PickBody {
  track_id?: UUID | null;
  context?: { type: string; id: string } | null;
  device_id?: UUID | null;
  device_type?: string;
  screen?: ("small" | "tv" | "vertical")[];
  timezone?: string;
}

export interface PickedPreset {
  ref: PresetRef;
  name: string;
  category: string;
  flashing: "none" | "mild" | "strong";
  motion: "still" | "low" | "medium" | "high";
  preview_url: string | null;
}

/** `POST /pick`: what shows now, and why. Exactly one of `preset` and `collection`. */
export interface PickAnswer {
  preset: PickedPreset | null;
  collection: { id: UUID; name: string; version: number } | null;
  /** `blend`: the look the Blend it's played from shares. */
  by: "rule" | "blend" | "placed" | "rotation" | "device" | "start" | "theme" | "last" | "default" | string;
  reason: string;
  rule: { id: UUID; name: string } | null;
  /** Instead of the person's settings while this plays; null: theirs. Never stronger than they allow. */
  palette: { source: string; colors: string[] } | null;
  palette_from: "rule" | "blend" | "theme" | null;
  intensity: number | null;
  brightness: number | null;
  /** `video`: the song's music video when it has one; `ambient`: the calm, dim picture. */
  mode: "video" | "ambient" | null;
  /** One of the engine's transitions by name (a rule's or the theme's); its length is the catalog's. */
  transition: string | null;
  skipped: { by: string; reason: "missing" | "category" | "strong" | "empty" | string; name: string | null; ref: PresetRef | null; rule_id: UUID | null }[];
}

export interface ResolvedItem extends PickedPreset {
  weight: number;
  version: number;
  requirements: { backends?: string[]; cost?: number; code?: boolean };
}

/** `GET /collections/{id}/resolved`: what a player needs to take turns by itself. */
export interface ResolvedCollection {
  id: UUID;
  name: string;
  version: number;
  order: "sequential" | "random" | "weighted";
  switch: { on: "track" | "time" | "beat" | "quiet"; seconds?: number; beats?: number };
  transition: { type: string; duration: number } | null;
  items: ResolvedItem[];
  skipped: { ref: PresetRef; name: string | null; reason: string }[];
}

/** What plays, as `GET /palette` asks for its cover's colors. */
export type PaletteContext = "album" | "artist" | "playlist" | "collection" | "blend";
export const PALETTE_CONTEXTS: readonly string[] = ["album", "artist", "playlist", "collection", "blend"];

/** `GET /analysis` while it's being made, or when the file can't be reached now. */
export interface AnalysisPending {
  state: "preparing" | "waiting";
  reason: string | null;
  retry_after_ms: number;
}

export interface UsageAnswer {
  /** False: the server counts nothing now. */
  available: boolean;
  enabled: boolean;
  since: string;
  until: string;
  first_day: string | null;
  presets: { ref: PresetRef; name: string | null; preview_url: string | null; starts: number; seconds: number }[];
  days: { day: string; starts: number; seconds: number }[];
}

export const playerApi = {
  pick: (body: PickBody, signal?: AbortSignal) => api.post<PickAnswer>(`${VIZ_API}/pick`, body, { signal }),
  /** One item per track asked, in that order; songs the person can't see are left out. */
  palettes: (trackIds: readonly UUID[], signal?: AbortSignal) =>
    api.get<{ items: (CoverColors & { kind: string; id: UUID })[] }>(`${VIZ_API}/palette`, { query: { track_id: trackIds }, signal }),
  /** The colors of what plays: the cover of an album, artist, playlist, collection or Blend (one item, or none). */
  contextPalette: (kind: PaletteContext, id: UUID, signal?: AbortSignal) =>
    api.get<{ items: (CoverColors & { kind: string; id: UUID })[] }>(`${VIZ_API}/palette`, { query: { [`${kind}_id`]: id }, signal }),
  /** The stored analysis (200) or `AnalysisPending` (202). */
  analysis: (trackId: UUID, signal?: AbortSignal) => api.get<unknown>(`${VIZ_API}/analysis`, { query: { track_id: trackId }, signal }),
  resolved: (id: UUID, deviceId: UUID | null) => api.get<ResolvedCollection>(`${VIZ_API}/collections/${id}/resolved`, { query: { device_id: deviceId ?? undefined } }),
  used: (ref: PresetRef, body: { starts: number; seconds: number }) => api.post<unknown>(`${presetPath(ref)}/used`, body),
  usage: (days = 30) => api.get<UsageAnswer>(`${VIZ_API}/usage`, { query: { days } }),
  forgetUsage: (recent: boolean) => api.delete<{ deleted: number }>(`${VIZ_API}/usage`, { query: { recent: recent || undefined } }),
};

/** Whether `GET /analysis` answered with the analysis itself. */
export function isAnalysis(answer: unknown): boolean {
  return Boolean(answer && typeof answer === "object" && (answer as { format?: unknown }).format === "sonara.visualizer.analysis");
}

/** Whether `GET /analysis` answered that it's on its way (202). */
export function isPending(answer: unknown): answer is AnalysisPending {
  const state = answer && typeof answer === "object" ? (answer as { state?: unknown }).state : null;
  return state === "preparing" || state === "waiting";
}
