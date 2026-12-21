/**
 * Sonara Visualizer (Phase 44): made-up answers for tests, in the server's shapes. Each takes what a test is about and
 * fills in the rest. Not desktop-synced; no `next/*` imports.
 */
import type { VisualizerServerSettings } from "@/lib/api/types";
import type { VizCapabilities, VizPreset, VizSettings, VizSettingsAnswer } from "./types";

export function vizSettings(over: Partial<VizSettings> = {}): VizSettings {
  return {
    enabled: true,
    start_preset: null,
    palette: { source: "preset", colors: [], behavior: "fixed", locked: false, look: "normal" },
    keep_choice: "song",
    rules_enabled: true,
    rotation_collection: null,
    track_info: "change",
    lyrics: { on: false, style: "line", size: 1, position: "bottom", background: true },
    disabled_categories: [],
    safety: { flashing: "standard", motion: "standard", brightness: 1, contrast: 1, intensity: 1, speed: 1 },
    privacy: { displays: true, overlays: true, waveform_to_apps: false, usage: false },
    artwork_motion: true,
    ...over,
  };
}

export function vizSettingsAnswer(over: Partial<VizSettings> = {}, server_enabled = true): VizSettingsAnswer {
  return { settings: vizSettings(over), server_enabled };
}

export function vizCapabilities(over: Partial<VizCapabilities> = {}): VizCapabilities {
  return {
    stored_analysis: false,
    displays: false,
    overlays: false,
    external_streams: false,
    lights: false,
    usage: false,
    can_edit: true,
    can_manage: false,
    formats: { preset: 1, catalog: 1, catalog_etag: "0011223344556677" },
    default_preset: "builtin:aurora",
    categories: [
      { id: "spectrum", label: "Spectrum", description: "Bars and lines of the frequencies" },
      { id: "abstract", label: "Abstract", description: "Flowing forms" },
    ],
    limits: { max_hz: 30, max_presets: 500, max_images: 200, document: { layers: 16 } },
    ...over,
  };
}

export function vizPreset(over: Partial<VizPreset> = {}): VizPreset {
  return {
    ref: "builtin:aurora",
    name: "Aurora",
    description: "Slow curtains of light",
    author: "Sonara",
    license: "AGPL-3.0-or-later",
    category: "abstract",
    tags: ["calm"],
    origin: "builtin",
    mine: false,
    shared_by: null,
    visibility: "server",
    flashing: "none",
    motion: "low",
    requirements: { backends: ["webgl2", "canvas2d"], cost: 20, code: false, images: 0, sources: ["bass"], groups: [] },
    preview_url: "/visualizer/aurora.webp",
    source_format: null,
    package: null,
    version: 1,
    created_at: null,
    updated_at: null,
    marks: { favorite: false, skip_rotation: false, controls: {}, uses: 0, last_used_at: null },
    ...over,
  };
}

export function vizServerSettings(over: Partial<VisualizerServerSettings> = {}): VisualizerServerSettings {
  return {
    enabled: true,
    stored_analysis: true,
    stored_analysis_cache_mb: 256,
    displays: true,
    overlays: true,
    external_streams: true,
    max_hz: 30,
    lights_enabled: false,
    usage_statistics: true,
    max_presets: 500,
    max_images: 200,
    ...over,
  };
}
