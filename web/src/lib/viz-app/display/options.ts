/**
 * Sonara Visualizer (Phase 44): what a display (`/visualizer-display`, another screen of the person) keeps for itself in
 * this browser. A display isn't a device of Connect, so nothing of it is on the server but what it says over the socket
 * (its id and name, for the Displays page). Everything here is read defensively: whatever doesn't fit falls back alone.
 * Not desktop-synced; no `next/*` imports.
 */
import { idOf, newId } from "../live/protocol";
import type { PresetRef } from "../types";

export type DisplayProfile = "battery" | "minimal" | "low" | "balanced" | "high" | "ultra";
export const DISPLAY_PROFILES: readonly DisplayProfile[] = ["battery", "minimal", "low", "balanced", "high", "ultra"];
export type DisplayBackend = "automatic" | "webgl2" | "canvas2d" | "lite";
export const BACKENDS: readonly DisplayBackend[] = ["automatic", "webgl2", "canvas2d", "lite"];

/** The engine's quality profiles in words (kept here so the settings don't load the engine). */
export const PROFILE_WORDS: Record<DisplayProfile, { label: string; help: string }> = {
  battery: { label: "Battery saver", help: "The cover, the title and a few bars that move" },
  minimal: { label: "Minimal", help: "For very old or weak devices" },
  low: { label: "Low", help: "30 frames a second, few effects" },
  balanced: { label: "Balanced", help: "60 frames a second, all effects" },
  high: { label: "High", help: "Full resolution and detail" },
  ultra: { label: "Ultra", help: "4K and more than 60 frames a second, for strong graphics cards" },
};

export const BACKEND_WORDS: Record<DisplayBackend, string> = {
  automatic: "Automatic",
  webgl2: "Graphics card (WebGL 2)",
  canvas2d: "Without the graphics card (Canvas)",
  lite: "Lightweight picture",
};

export interface DisplayAmbient {
  /** A clock in a corner. */
  clock: boolean;
  /** How much darker the picture is: 0 (not at all) to 0.8. */
  dim: number;
  /** Text and the clock move a little every few minutes, so nothing burns into the screen. */
  shift: boolean;
  /** Minutes without music before the screen goes dark; 0: never. */
  timeout_min: number;
}

export interface DisplayOptions {
  /** This display's id for the server: the same after a reload, so it's the same display in the list. */
  id: string;
  /** What the Displays page calls it. */
  name: string;
  /** A device id; null: whatever plays. */
  follow: string | null;
  /** Its own preset; null: the one the player shows. */
  preset: PresetRef | null;
  profile: DisplayProfile;
  backend: DisplayBackend;
  /** Milliseconds the picture comes later (+) or earlier (−) than the sound, −500 to 500. */
  sync_offset_ms: number;
  /** Ask the browser to keep the screen on while music plays. */
  keep_awake: boolean;
  ambient: DisplayAmbient;
  /** What the Displays page or a workflow set: 0.05 to 1. */
  brightness: number;
}

export const DISPLAY_KEY = "sonara.visualizer.display";
export const DIM_MAX = 0.8;
export const OFFSET_MAX_MS = 500;
export const TIMEOUT_CHOICES = [0, 5, 15, 30, 60, 120] as const;

export function defaultDisplay(id: string = newId()): DisplayOptions {
  return {
    id,
    name: "Display",
    follow: null,
    preset: null,
    profile: "balanced",
    backend: "automatic",
    sync_offset_ms: 0,
    keep_awake: false,
    ambient: { clock: false, dim: 0, shift: true, timeout_min: 0 },
    brightness: 1,
  };
}

const REF = /^(builtin:[a-z0-9][a-z0-9_-]{0,39}|preset:[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12})$/;
const clamp = (x: unknown, lo: number, hi: number, fallback: number) => (typeof x === "number" && Number.isFinite(x) ? Math.min(hi, Math.max(lo, x)) : fallback);
const pick = <T extends string>(x: unknown, list: readonly T[], fallback: T): T => (list.includes(x as T) ? (x as T) : fallback);

/** Anything into options; what doesn't fit is the default. */
export function readDisplay(raw: unknown, fallbackId?: string): DisplayOptions {
  const base = defaultDisplay(fallbackId);
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return base;
  const r = raw as Record<string, unknown>;
  const ambient = r.ambient && typeof r.ambient === "object" ? (r.ambient as Record<string, unknown>) : {};
  const name = typeof r.name === "string" ? r.name.replace(/\s+/g, " ").trim().slice(0, 60) : "";
  return {
    id: idOf(r.id) ?? base.id,
    name: name || base.name,
    follow: idOf(r.follow),
    preset: typeof r.preset === "string" && REF.test(r.preset) ? r.preset : null,
    profile: pick(r.profile, DISPLAY_PROFILES, base.profile),
    backend: pick(r.backend, BACKENDS, base.backend),
    sync_offset_ms: Math.round(clamp(r.sync_offset_ms, -OFFSET_MAX_MS, OFFSET_MAX_MS, 0)),
    keep_awake: r.keep_awake === true,
    ambient: {
      clock: ambient.clock === true,
      dim: clamp(ambient.dim, 0, DIM_MAX, 0),
      shift: ambient.shift !== false,
      timeout_min: TIMEOUT_CHOICES.includes(ambient.timeout_min as (typeof TIMEOUT_CHOICES)[number]) ? (ambient.timeout_min as number) : 0,
    },
    brightness: clamp(r.brightness, 0.05, 1, 1),
  };
}

type Store = Pick<Storage, "getItem" | "setItem">;

function local(): Store | null {
  try {
    return typeof localStorage === "undefined" ? null : localStorage;
  } catch {
    return null;
  }
}

/** What this browser keeps, or new options with a new id (kept at once, so the id stays) and the name given. */
export function loadDisplay(store: Store | null = local(), freshName?: string): DisplayOptions {
  let raw: unknown = null;
  try {
    raw = JSON.parse(store?.getItem(DISPLAY_KEY) ?? "null");
  } catch {
    raw = null;
  }
  const options = readDisplay(raw);
  if (raw) return options;
  const fresh = freshName ? readDisplay({ ...options, name: freshName }) : options;
  saveDisplay(fresh, store);
  return fresh;
}

export function saveDisplay(options: DisplayOptions, store: Store | null = local()): void {
  try {
    store?.setItem(DISPLAY_KEY, JSON.stringify(options));
  } catch {
    // Full or blocked: the display works, it only forgets its choices at the next start.
  }
}

/** A name for a new display from what the browser says about itself: "Display on a TV", "Display in Firefox". */
export function suggestedName(agent: string): string {
  const a = agent.toLowerCase();
  if (/smart-?tv|tizen|webos|hbbtv|bravia|android tv|crkey|aft[a-z]/.test(a)) return "TV";
  if (/ipad|tablet|(android(?!.*mobile))/.test(a)) return "Tablet";
  if (/iphone|android.*mobile/.test(a)) return "Phone";
  if (/firefox\//.test(a)) return "Firefox display";
  if (/edg\//.test(a)) return "Edge display";
  if (/safari\//.test(a) && !/chrome|chromium/.test(a)) return "Safari display";
  return "Display";
}
