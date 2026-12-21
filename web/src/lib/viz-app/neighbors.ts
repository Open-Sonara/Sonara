/**
 * Sonara Visualizer (Phase 44): "use this picture for this playlist" on the pages of playlists, Collections, Blends and Time
 * Machine's eras and chapters (docs/API.md, "The Visualizer of a playlist, Collection, Blend, era or chapter").
 *
 * What a page sets is an ordinary rule about this one thing, before the person's other rules, and it's in their list of rules
 * (`/visualizer/rules`) too: changing it there or here is the same.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { VIZ_API } from "./api";
import { vizKeys } from "./keys";
import type { PresetRef } from "./types";

export type NeighborKind = "playlist" | "collection" | "blend" | "era" | "chapter";

/** What the rule does: a preset or a collection of presets, where colors come from, how strong it is. At least one. */
export interface NeighborAction {
  preset?: PresetRef;
  collection?: UUID;
  palette?: "preset" | "artwork" | "playlist" | "theme" | "custom" | "genre" | "time" | "procedural";
  /** Two to six `#rrggbb`, with `palette: "custom"` only: the colors of `VizNeighbor.colors` are a good offer. */
  colors?: string[];
  intensity?: number;
  brightness?: number;
  mode?: "video" | "ambient";
}

export interface VizNeighbor {
  kind: NeighborKind;
  id: UUID;
  name: string;
  /** False: this server can't keep rules; don't offer it. */
  rules_available: boolean;
  rule: {
    id: UUID;
    name: string;
    enabled: boolean;
    action: NeighborAction;
    /** The same in words. */
    then: string | null;
    preset: string | null;
    preset_preview_url: string | null;
    collection: string | null;
    /** Why the rule is passed over: what it names is gone, its category is switched off, or it can't be read. */
    problem: "missing" | "category" | "unreadable" | (string & {}) | null;
  } | null;
  /** How many more of the person's rules name this. */
  other_rules: number;
  /** `artwork`: of its own picture; `covers`: of what is in it. */
  colors: { basis: "artwork" | "covers" | "none"; primary: string | null; vivid: string | null; palette: string[] } | null;
}

/** Behind the rules, so a change of a rule on any device brings it up to date. */
export const neighborKey = (kind: NeighborKind, id: UUID) => [...vizKeys.rules, "for", kind, id] as const;

const path = (kind: NeighborKind, id: UUID) => `${VIZ_API}/for/${kind}/${encodeURIComponent(id)}`;

export const neighborsApi = {
  get: (kind: NeighborKind, id: UUID) => api.get<VizNeighbor>(path(kind, id)),
  /** Makes the rule, or changes what it does. */
  put: (kind: NeighborKind, id: UUID, action: NeighborAction, enabled = true) => api.put<VizNeighbor>(path(kind, id), { action, enabled }),
  clear: (kind: NeighborKind, id: UUID) => api.delete<void>(path(kind, id)),
};

/** The colors as own colors of a rule, or null when there are too few to be a palette. */
export function ownColors(colors: VizNeighbor["colors"]): Pick<NeighborAction, "palette" | "colors"> | null {
  const list = colors?.palette.slice(0, 6) ?? [];
  return list.length >= 2 ? { palette: "custom", colors: list } : null;
}
