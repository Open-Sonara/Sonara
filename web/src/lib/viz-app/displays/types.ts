/**
 * Sonara Visualizer (Phase 44): the shapes of what follows a person's music from outside (docs/API.md, "Live: other screens,
 * overlays and programs"; server `schemas/visualizer_live.py`, `services/visualizer/overlays.py`).
 * Not desktop-synced; no `next/*` imports.
 */
import type { LyricsLine, UUID } from "@/lib/api/types";
import type { PresetRef } from "../types";

/** A player of the person: one of their devices that plays, or did a moment ago. */
export interface LivePlayer {
  session: UUID;
  name: string;
  device_type: string;
  online: boolean;
  /** The device Connect calls active. */
  active: boolean;
  /** Its page is connected: frames can come. */
  live: boolean;
  playing: boolean;
  track_id: UUID | null;
  basis: string | null;
  mode: "off" | "view" | "immersive" | "ambient";
  preset_ref: PresetRef | null;
  followers: number;
}

/** A display, an overlay or a program that follows a player now. */
export interface Companion {
  id: UUID;
  role: "display" | "overlay" | "reader";
  name: string;
  /** The player it follows now; null: nobody plays. */
  session: UUID | null;
  /** It follows whatever plays. */
  automatic: boolean;
  /** A display in the player's own browser. */
  same_browser: boolean;
  since: string;
  preset_ref: PresetRef | null;
  basis: string | null;
  streams: string[];
  hz: number;
  overlay_id: UUID | null;
  api_key_id: UUID | null;
}

export interface SessionsAnswer {
  players: LivePlayer[];
  companions: Companion[];
  limits: { display: number; overlay: number; reader: number };
  server_time: string;
}

/** What the Displays page may tell a display. */
export interface DisplayChange {
  name?: string;
  /** A device id; null: whatever plays. */
  session?: UUID | null;
  /** Null: the player's preset again. */
  preset_ref?: PresetRef | null;
  brightness?: number;
  reload?: true;
}

// --- overlays -------------------------------------------------------------------------------------------------------------

export type ElementKind = "visual" | "track" | "artwork" | "progress" | "spectrum" | "lyrics";

export interface ElementStyle {
  align: "left" | "center" | "right";
  /** Of the text, times what fits the element (0.25–6). */
  size: number;
  /** Null: from the palette, readable on the background. */
  color: string | null;
  background: string | null;
  background_opacity: number;
  /** Percent of the shorter side (0–50). */
  radius: number;
  /** When the track changes. */
  animation: "none" | "fade" | "slide";
  lyrics: "line" | "words" | "scroll";
}

/** A part of the page. Places and sizes in percent of the page. */
export interface OverlayElement {
  id: string;
  kind: ElementKind;
  x: number;
  y: number;
  width: number;
  height: number;
  opacity: number;
  visible: boolean;
  style: ElementStyle;
}

/** What of the track may leave the server. */
export interface OverlayShow {
  title: boolean;
  artist: boolean;
  album: boolean;
  artwork: boolean;
  progress: boolean;
  lyrics: boolean;
}

export interface OverlayOptions {
  version: 1;
  width: number;
  height: number;
  fps: number;
  quality: "low" | "balanced" | "high";
  transparent: boolean;
  background: string;
  /** Null: what the player shows. */
  preset: PresetRef | null;
  controls: Record<string, boolean | number | string>;
  elements: OverlayElement[];
  show: OverlayShow;
  palette: "player" | "preset" | "custom";
  colors: string[];
  font: "system" | "serif" | "rounded" | "mono";
  /** Null: whatever plays. */
  player: UUID | null;
  hide_explicit: boolean;
  /** When nothing plays or it may not be shown: draw nothing, or go on with the picture only. */
  when_idle: "hide" | "visual";
}

export interface Overlay {
  id: UUID;
  name: string;
  /** `revoked`: it came back with a restored backup; a new address makes it work again. */
  state: "active" | "off" | "revoked";
  reason: "server" | "person" | "permission" | "recovery" | null;
  options: OverlayOptions;
  /** `/overlay#viz_…`; null while revoked. */
  path: string | null;
  /** The same on the server's public address, when it has one. */
  url: string | null;
  /** Pages open now. */
  connected: number;
  created_at: string;
  last_used_on: string | null;
}

export interface OverlayList {
  items: Overlay[];
  limit: number;
}

// --- the overlay's own page -----------------------------------------------------------------------------------------------

/** What plays, as an overlay may know it: a key instead of ids, and only the ticked fields. */
export interface OverlayTrack {
  key: string;
  title?: string;
  artists?: string[];
  album?: string | null;
  artwork?: boolean;
}

export interface OverlayPage {
  id: UUID;
  name: string;
  options: OverlayOptions;
  /** Null when none can be shown. */
  preset: { ref: PresetRef; name: string; flashing: string; motion: string; document: unknown; controls: Record<string, unknown> } | null;
  /** The owner's own limits; they hold here too. */
  safety: { flashing: string; motion: string; brightness: number; contrast: number; intensity: number; speed: number };
  state: {
    track_id: null;
    position: number;
    duration: number;
    playing: boolean;
    rate: number;
    at: number;
    basis: string;
    reason: string | null;
    mode: string;
  } | null;
  track: OverlayTrack | null;
  palette: { colors: string[]; source: string } | null;
  server_time: number;
}

export interface OverlayLyrics {
  key: string;
  synced: boolean;
  word_synced: boolean;
  lines: LyricsLine[];
  plain: string | null;
  offset_ms: number;
  source: string | null;
  source_url: string | null;
}
