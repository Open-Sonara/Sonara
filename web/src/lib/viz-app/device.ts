/**
 * Sonara Visualizer (Phase 44): how the picture runs on this device. The server keeps it (`/settings/devices/{id}`), the
 * browser a copy, so the picture starts at once and also offline. And what the 10-second test proposes.
 * Not desktop-synced; no `next/*` imports.
 */
import type { VizDeviceSettings, VizProfile } from "./types";

export const DEVICE_DEFAULTS: VizDeviceSettings = {
  profile: "balanced",
  quality: null,
  backend: "automatic",
  adaptive: true,
  sync_offset_ms: 0,
  keep_awake: false,
  ambient: { clock: true, dim: 0.5, shift: true, timeout_min: 0 },
  strong_allowed: false,
  default_preset: null,
  open_as: "view",
};

const KEY = "sonara.visualizer.device";

/** The copy this browser keeps, or the defaults. Anything unreadable falls back alone. */
export function cachedDevice(storage: Pick<Storage, "getItem"> | null = safeLocal()): VizDeviceSettings {
  try {
    const raw = JSON.parse(storage?.getItem(KEY) ?? "null") as Partial<VizDeviceSettings> | null;
    if (!raw || typeof raw !== "object") return DEVICE_DEFAULTS;
    return { ...DEVICE_DEFAULTS, ...raw, ambient: { ...DEVICE_DEFAULTS.ambient, ...(raw.ambient ?? {}) } };
  } catch {
    return DEVICE_DEFAULTS;
  }
}

export function keepDevice(settings: VizDeviceSettings, storage: Pick<Storage, "setItem"> | null = safeLocal()): void {
  try {
    storage?.setItem(KEY, JSON.stringify(settings));
  } catch {
    // Full or blocked: the server still has it.
  }
}

function safeLocal(): Storage | null {
  try {
    return typeof localStorage === "undefined" ? null : localStorage;
  } catch {
    return null;
  }
}

export interface Measured {
  /** Frames a second while the test ran. */
  fps: number;
  /** Main-thread milliseconds per frame. */
  frameMs: number;
  /** Graphics card milliseconds, where the browser tells. */
  gpuMs: number | null;
  backend: "webgl2" | "canvas2d" | "lite" | null;
  /** The engine had to cut the quality during the test. */
  reduced: boolean;
  /** The graphics card is a program on the processor. */
  software: boolean;
}

/**
 * The profile the measured numbers point to. The test runs a preset at High; what this device managed there decides,
 * by frame time rather than by the name of the graphics card (VW25).
 */
export function proposeProfile(m: Measured): Exclude<VizProfile, "off" | "custom"> {
  if (m.backend === "lite") return "battery";
  const ms = Math.max(m.frameMs, m.gpuMs ?? 0);
  if (m.software || m.backend === "canvas2d") return m.fps >= 40 && ms < 10 ? "low" : "minimal";
  if (m.fps >= 55 && ms < 5 && !m.reduced) return "high";
  if (m.fps >= 45 && ms < 9) return "balanced";
  if (m.fps >= 26) return "low";
  return m.fps >= 18 ? "minimal" : "battery";
}

/** Whether this device's settings may keep the screen on, and if not, why (VW24). */
export function wakeLockSupport(): { ok: true } | { ok: false; reason: string } {
  if (typeof window === "undefined") return { ok: false, reason: "" };
  if (!window.isSecureContext)
    return { ok: false, reason: "Browsers keep a screen on only for pages opened over https or on this computer itself (localhost). This server is opened over plain http." };
  if (!("wakeLock" in navigator)) return { ok: false, reason: "This browser can’t keep the screen on." };
  return { ok: true };
}
