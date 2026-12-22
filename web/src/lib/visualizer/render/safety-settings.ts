/**
 * What the person allows about flashing and motion, and the numbers the stage needs for it. Apart from safety.ts so that
 * the stage (in every first download) doesn't bring the flash limiter's model, which only the Canvas 2D way of drawing
 * and the lab run.
 */
export type FlashingChoice = "reduced" | "standard" | "full";

export interface SafetySettings {
  /** "full" switches the limiter off: only after the person agreed on this device. */
  flashing: FlashingChoice;
  /** "reduced": slow, no shaking, fades instead of other transitions. The system's setting is the app's to read. */
  motion: "reduced" | "standard";
  /** 0.1–1 */
  brightness: number;
  /** 0.5–1.5 */
  contrast: number;
  /** 0–1: how strongly the picture reacts; 1 = as the preset is meant. */
  intensity: number;
  /** 0.1–2: times the preset's own speed. */
  speed: number;
}

export const DEFAULT_SAFETY: SafetySettings = { flashing: "standard", motion: "standard", brightness: 1, contrast: 1, intensity: 1, speed: 1 };

const within = (value: unknown, min: number, max: number, fallback: number) => (typeof value === "number" && Number.isFinite(value) ? Math.max(min, Math.min(max, value)) : fallback);

/** Settings from storage or a server: whatever isn't clearly allowed is the safe choice. */
export function cleanSafety(value: Partial<Record<keyof SafetySettings, unknown>> | null | undefined): SafetySettings {
  const v = value ?? {};
  const d = DEFAULT_SAFETY;
  return {
    flashing: v.flashing === "reduced" || v.flashing === "full" ? v.flashing : "standard",
    motion: v.motion === "reduced" ? "reduced" : "standard",
    brightness: within(v.brightness, 0.1, 1, d.brightness),
    contrast: within(v.contrast, 0.5, 1.5, d.contrast),
    intensity: within(v.intensity, 0, 1, d.intensity),
    speed: within(v.speed, 0.1, 2, d.speed),
  };
}

/**
 * What others see keeps the limiter: "full" is for the person's own screen only, after a warning. Displays, overlays
 * and recordings never agreed to anything.
 */
export function seenByOthers(safety: SafetySettings): SafetySettings {
  return safety.flashing === "full" ? { ...safety, flashing: "standard" } : safety;
}

/** Speed of everything that moves by itself, with reduced motion. */
export const REDUCED_SPEED = 0.35;
/** What `UpdateContext.motion` is then. */
export const REDUCED_MOTION = 0.15;
/** Attack and release of every connection are at least this long with reduced flashing. */
export const CALM_MS = 400;
