/**
 * Sonara Visualizer (Phase 44): the shapes of `/api/v1/visualizer` that several pages share (docs/API.md, "Visualizer";
 * server `schemas/visualizer.py`, `services/visualizer/{preferences,devices}.py`). Each builder keeps the shapes of their own
 * routes in their own module.
 * Not desktop-synced; no `next/*` imports.
 */
import type { UUID } from "@/lib/api/types";
import type { PresetDocument } from "./document";

/** `builtin:<id>` or `preset:<uuid>`: names a preset everywhere (settings, collections, rules, timelines, themes, pins). */
export type PresetRef = string;

// --- what is there --------------------------------------------------------------------------------------------------------

export interface VizCategory {
  id: string;
  label: string;
  description: string;
}

/** `GET /visualizer/capabilities`. The first six: what this server offers you now. Show nothing that is false. */
export interface VizCapabilities {
  stored_analysis: boolean;
  displays: boolean;
  overlays: boolean;
  external_streams: boolean;
  lights: boolean;
  usage: boolean;
  /** You may make, import and share presets (`visualizer.use`). */
  can_edit: boolean;
  /** You may change the server's settings and lights (`system.manage`). */
  can_manage: boolean;
  formats: { preset: number; catalog: number; catalog_etag: string };
  default_preset: PresetRef;
  /** In the order to show them. */
  categories: VizCategory[];
  limits: { max_hz: number; max_presets: number; max_images: number; document: Record<string, number> };
}

// --- settings -------------------------------------------------------------------------------------------------------------

export interface VizPalette {
  source: "preset" | "artwork" | "playlist" | "theme" | "custom" | "genre" | "time" | "procedural";
  /** `#rrggbb`, 2 to 6 with `custom`. */
  colors: string[];
  behavior: "fixed" | "rotate" | "beat";
  /** Neither a preset nor a rule changes the colors. */
  locked: boolean;
  /** All colors as shades of one, or with the strongest contrast, whatever the source. */
  look: "normal" | "monochrome" | "high_contrast";
}

export interface VizLyrics {
  on: boolean;
  style: "line" | "words" | "scroll";
  size: number;
  position: "top" | "middle" | "bottom";
  background: boolean;
}

/** They hold for every picture, also recordings and displays. */
export interface VizSafety {
  flashing: "reduced" | "standard" | "full";
  motion: "reduced" | "standard";
  brightness: number;
  contrast: number;
  intensity: number;
  speed: number;
}

export interface VizPrivacy {
  displays: boolean;
  overlays: boolean;
  waveform_to_apps: boolean;
  usage: boolean;
}

/** A person's settings: they hold on every device. */
export interface VizSettings {
  enabled: boolean;
  start_preset: PresetRef | null;
  palette: VizPalette;
  keep_choice: "song" | "session" | "always";
  rules_enabled: boolean;
  rotation_collection: UUID | null;
  track_info: "always" | "change" | "off";
  lyrics: VizLyrics;
  disabled_categories: string[];
  safety: VizSafety;
  privacy: VizPrivacy;
  artwork_motion: boolean;
}

export interface VizSettingsAnswer {
  settings: VizSettings;
  /** False: the Visualizer is off for everyone here, whatever `settings.enabled` says. */
  server_enabled: boolean;
}

/** What to change: a section changes only what it names; null puts a setting or a whole section back to its default. */
export type VizSettingsChanges = {
  [K in keyof VizSettings]?: (VizSettings[K] extends unknown[] ? VizSettings[K] : VizSettings[K] extends object ? { [P in keyof VizSettings[K]]?: VizSettings[K][P] | null } : VizSettings[K]) | null;
};

export interface VizQuality {
  max_fps: number;
  scale: number;
  max_ratio: number;
  max_pixels: number;
  particles: number;
  texture_size: number;
  shader_steps: number;
  /** 0–3: none, the cheap ones, all, all at full resolution. */
  effects: number;
  fft_size: 512 | 1024 | 2048 | 4096 | 8192 | 16384;
  analysis_rate: number;
  antialias: boolean;
  detail_3d: number;
  live_transitions: boolean;
}

export type VizProfile = "off" | "battery" | "minimal" | "low" | "balanced" | "high" | "ultra" | "custom";

/** How it runs on one device. */
export interface VizDeviceSettings {
  profile: VizProfile;
  /** With the profile `custom`. */
  quality: VizQuality | null;
  backend: "automatic" | "webgl2" | "canvas2d" | "lite";
  adaptive: boolean;
  sync_offset_ms: number;
  keep_awake: boolean;
  ambient: { clock: boolean; dim: number; shift: boolean; timeout_min: number };
  /** Somebody accepted the warning about strong effects here. */
  strong_allowed: boolean;
  default_preset: PresetRef | null;
  open_as: "view" | "immersive" | "ambient";
}

export interface VizDeviceSettingsAnswer {
  device_id: UUID;
  settings: VizDeviceSettings;
  /** Null: nothing was saved for this device, these are the defaults. */
  updated_at: string | null;
}

// --- presets --------------------------------------------------------------------------------------------------------------

export type Flashing = "none" | "mild" | "strong";
export type Motion = "still" | "low" | "medium" | "high";
export type PresetOrigin = "builtin" | "own" | "copy" | "import" | "template" | "module";

/** What you noted about a preset, also one that isn't yours. */
export interface PresetMarks {
  favorite: boolean;
  skip_rotation: boolean;
  /** Your own values of its controls, by the control's id. */
  controls: Record<string, unknown>;
  uses: number;
  last_used_at: string | null;
}

export interface PresetRequirements {
  backends?: string[];
  /** 100: what the profile `balanced` allows at 1080p. */
  cost?: number;
  /** It has shader text of its own. */
  code?: boolean;
  images?: number;
  sources?: string[];
  groups?: string[];
}

export interface VizPreset {
  ref: PresetRef;
  name: string;
  description: string;
  author: string;
  license: string;
  category: string;
  tags: string[];
  origin: PresetOrigin;
  /** You can change it. */
  mine: boolean;
  /** Who shares it, when it isn't yours. */
  shared_by: string | null;
  visibility: "private" | "server";
  flashing: Flashing;
  motion: Motion;
  requirements: PresetRequirements;
  /** A still picture; it may be missing. */
  preview_url: string | null;
  source_format: string | null;
  package: { id: string; version: string | null } | null;
  /** To send back with a change (409 when somebody saved in between). */
  version: number;
  created_at: string | null;
  updated_at: string | null;
  marks: PresetMarks;
}

export interface VizPresetDetail extends VizPreset {
  document: PresetDocument;
  /** What you changed on an installed one, as paths. */
  changed: string[];
}

export interface PresetPage {
  items: VizPreset[];
  next_cursor: string | null;
}

export interface PresetQuery {
  q?: string;
  category?: string;
  tag?: string;
  origin?: "mine" | "shared" | PresetOrigin;
  /** At most this much. */
  flashing?: Flashing;
  /** At most this much. */
  motion?: Motion;
  favorite?: boolean;
  /** Only used ones, the last one first. */
  recent?: boolean;
  /** Also categories you switched off. */
  disabled?: boolean;
  limit?: number;
  cursor?: string;
}

/** Something about a document that was changed when it was saved. */
export interface PresetNote {
  path: string;
  /** `dropped`: this version doesn't know the key. `raised`: it flashes or moves more than it said. */
  code: "dropped" | "raised" | (string & {});
  message: string;
}

export interface PresetSaved {
  preset: VizPresetDetail;
  notes: PresetNote[];
}

export interface PresetChanges {
  version: number;
  document?: PresetDocument;
  name?: string;
  description?: string;
  category?: string;
  tags?: string[];
  visibility?: "private" | "server";
}

export interface MarkChanges {
  favorite?: boolean;
  skip_rotation?: boolean;
  /** Null for one puts it back to the preset's own; null for all of them does that for all. */
  controls?: Record<string, unknown> | null;
}
