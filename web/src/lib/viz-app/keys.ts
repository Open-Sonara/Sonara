/**
 * Sonara Visualizer (Phase 44): the query keys. `./realtime.ts` makes the roots stale when something changed on another
 * device, so pages take the root for what they show and add their own parts behind it: `[...vizKeys.rules, "examples"]`.
 * Not desktop-synced; no `next/*` imports.
 */
import type { PresetQuery, PresetRef } from "./types";

export const vizKeys = {
  all: ["visualizer"] as const,
  capabilities: ["visualizer", "capabilities"] as const,
  /** Your settings (`VizSettingsAnswer`). */
  settings: ["visualizer", "settings"] as const,
  /** How it runs on your devices. */
  devices: ["visualizer", "devices"] as const,
  device: (id: string) => ["visualizer", "devices", id] as const,
  /** Every list of presets, and each preset. */
  presets: ["visualizer", "presets"] as const,
  presetList: (query: PresetQuery) => ["visualizer", "presets", "list", query] as const,
  preset: (ref: PresetRef) => ["visualizer", "presets", "one", ref] as const,
  /** U2. */
  collections: ["visualizer", "collections"] as const,
  rules: ["visualizer", "rules"] as const,
  /** Which preset a song gets (`GET /visualizer/pick`): rests on rules, collections, timelines and your settings. */
  picks: ["visualizer", "picks"] as const,
  /** U3. */
  images: ["visualizer", "images"] as const,
  /** U4, and U1 for what is played. */
  timelines: ["visualizer", "timelines"] as const,
  analysis: ["visualizer", "analysis"] as const,
  palettes: ["visualizer", "palettes"] as const,
  /** U5: what is connected now, overlays, lights. */
  sessions: ["visualizer", "sessions"] as const,
  overlays: ["visualizer", "overlays"] as const,
  lights: ["visualizer", "lights"] as const,
  /** U1: which presets you use, when you have them counted. */
  usage: ["visualizer", "usage"] as const,
};
