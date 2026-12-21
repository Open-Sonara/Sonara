/**
 * How much a picture may cost: profiles as data, and a scaler that goes down when frames stay late and carefully up
 * again. What the person chose is never changed; the scaler only works on top of it.
 */
export type ProfileId = "off" | "battery" | "minimal" | "low" | "balanced" | "high" | "ultra" | "custom";

export interface QualitySettings {
  /** Frames per second at most. */
  maxFps: number;
  /** Of the screen's own resolution, 0.25–1. */
  scale: number;
  /** Screens with more dots per CSS pixel are drawn with at most this many. */
  maxRatio: number;
  /** Pixels of the picture at most. */
  maxPixels: number;
  /** Particles of all layers together. */
  particles: number;
  /** Longest side of a texture (covers, images, simulations). */
  textureSize: number;
  /** Multiplies the steps of ray marchers and iterations, 0.25–2. */
  shaderSteps: number;
  /** 0 = none, 1 = cheap ones, 2 = all, 3 = all at full resolution. */
  effects: 0 | 1 | 2 | 3;
  /** Analysis size and analyses per second. */
  fftSize: number;
  analysisRate: number;
  antialias: boolean;
  /** 0–1: meshes, distance, lights of 3D scenes. */
  detail3d: number;
  /** Two presets run at once during a transition; otherwise the old one stands still. */
  liveTransitions: boolean;
}

export const PROFILES: Record<Exclude<ProfileId, "off" | "custom">, QualitySettings> = {
  battery: { maxFps: 24, scale: 0.5, maxRatio: 1, maxPixels: 500_000, particles: 800, textureSize: 512, shaderSteps: 0.35, effects: 0, fftSize: 2048, analysisRate: 24, antialias: false, detail3d: 0.25, liveTransitions: false },
  minimal: { maxFps: 30, scale: 0.6, maxRatio: 1, maxPixels: 700_000, particles: 1500, textureSize: 512, shaderSteps: 0.45, effects: 0, fftSize: 2048, analysisRate: 30, antialias: false, detail3d: 0.35, liveTransitions: false },
  low: { maxFps: 30, scale: 0.75, maxRatio: 1.25, maxPixels: 1_000_000, particles: 5000, textureSize: 1024, shaderSteps: 0.6, effects: 1, fftSize: 2048, analysisRate: 30, antialias: false, detail3d: 0.5, liveTransitions: false },
  balanced: { maxFps: 60, scale: 1, maxRatio: 1.5, maxPixels: 2_100_000, particles: 20_000, textureSize: 1024, shaderSteps: 0.85, effects: 2, fftSize: 4096, analysisRate: 60, antialias: true, detail3d: 0.75, liveTransitions: true },
  high: { maxFps: 60, scale: 1, maxRatio: 2, maxPixels: 4_200_000, particles: 60_000, textureSize: 2048, shaderSteps: 1, effects: 3, fftSize: 4096, analysisRate: 60, antialias: true, detail3d: 1, liveTransitions: true },
  ultra: { maxFps: 144, scale: 1, maxRatio: 3, maxPixels: 8_400_000, particles: 200_000, textureSize: 4096, shaderSteps: 1.5, effects: 3, fftSize: 8192, analysisRate: 120, antialias: true, detail3d: 1, liveTransitions: true },
};

export const PROFILE_LIST: readonly { id: ProfileId; label: string; help: string }[] = [
  { id: "off", label: "Off", help: "No pictures on this device" },
  { id: "battery", label: "Battery saver", help: "The cover, the title and a few bars that move. Presets only where another way of drawing is chosen" },
  { id: "minimal", label: "Minimal", help: "For very old or weak devices" },
  { id: "low", label: "Low", help: "30 frames a second, few effects" },
  { id: "balanced", label: "Balanced", help: "60 frames a second, all effects" },
  { id: "high", label: "High", help: "Full resolution and detail" },
  { id: "ultra", label: "Ultra", help: "4K and more than 60 frames a second, for strong graphics cards" },
  { id: "custom", label: "Custom", help: "Every setting by hand" },
];

/** What each custom setting may be. */
export const QUALITY_LIMITS: { [K in keyof QualitySettings]: { min: number; max: number } } = {
  maxFps: { min: 10, max: 240 },
  scale: { min: 0.25, max: 1 },
  maxRatio: { min: 0.5, max: 4 },
  maxPixels: { min: 100_000, max: 33_000_000 },
  particles: { min: 0, max: 300_000 },
  textureSize: { min: 256, max: 8192 },
  shaderSteps: { min: 0.25, max: 2 },
  effects: { min: 0, max: 3 },
  fftSize: { min: 512, max: 16_384 },
  analysisRate: { min: 10, max: 240 },
  antialias: { min: 0, max: 1 },
  detail3d: { min: 0, max: 1 },
  liveTransitions: { min: 0, max: 1 },
};

/** Settings of a profile; "custom" takes what the person set on top of Balanced. "off" is the app's business. */
export function qualityOf(profile: ProfileId, custom: Partial<QualitySettings> = {}): QualitySettings {
  if (profile !== "custom") return { ...PROFILES[profile === "off" ? "battery" : profile] };
  const out = { ...PROFILES.balanced };
  for (const key of Object.keys(out) as (keyof QualitySettings)[]) {
    const value = custom[key];
    const { min, max } = QUALITY_LIMITS[key];
    if (typeof out[key] === "boolean") {
      if (typeof value === "boolean") Object.assign(out, { [key]: value });
    } else if (typeof value === "number" && Number.isFinite(value)) Object.assign(out, { [key]: Math.max(min, Math.min(max, value)) });
  }
  out.fftSize = 2 ** Math.round(Math.log2(out.fftSize));
  out.effects = Math.round(out.effects) as QualitySettings["effects"];
  return out;
}

/** What a profile asks of the analysis. Few frames a second look calmer when values take longer to fall. */
export function analysisOf(quality: QualitySettings): { fftSize: number; rate: number; smoothing: number } {
  return { fftSize: quality.fftSize, rate: quality.analysisRate, smoothing: quality.analysisRate <= 30 ? 1.4 : 1 };
}

/** The picture's size in pixels for a container of CSS pixels. */
export function pictureSize(cssWidth: number, cssHeight: number, devicePixelRatio: number, quality: QualitySettings, scale = 1, maxTexture = 8192): { width: number; height: number; ratio: number } {
  const wide = Math.max(1, cssWidth);
  const high = Math.max(1, cssHeight);
  let ratio = Math.min(devicePixelRatio || 1, quality.maxRatio) * quality.scale * scale;
  const pixels = wide * high * ratio * ratio;
  if (pixels > quality.maxPixels) ratio *= Math.sqrt(quality.maxPixels / pixels);
  ratio = Math.min(ratio, maxTexture / Math.max(wide, high));
  return { width: Math.max(1, Math.round(wide * ratio)), height: Math.max(1, Math.round(high * ratio)), ratio };
}

/** Steps the scaler may take, cheapest loss first. */
const STEPS: readonly { scale: number; detail: number }[] = [
  { scale: 1, detail: 1 },
  { scale: 0.85, detail: 1 },
  { scale: 0.72, detail: 1 },
  { scale: 0.6, detail: 0.85 },
  { scale: 0.5, detail: 0.7 },
  { scale: 0.5, detail: 0.5 },
];

const DOWN_AFTER_S = 2;
const UP_AFTER_S = 10;
const MAX_WAIT_S = 300;

/**
 * Watches the time between frames. 2 seconds late on average → one step down; 10 good seconds → one step up, and when
 * that was too much, the next try waits twice as long. Judged by real intervals: what the graphics card needs doesn't
 * show in the main thread's time. When smaller pictures don't come any faster, something else sets the pace (a screen
 * or a battery saver at 30 Hz): then the quality goes back up and stays there.
 */
export class QualityScaler {
  step = 0;
  private late = 0;
  private good = 0;
  private wait = UP_AFTER_S;
  private sinceUp = Infinity;
  private average = 0;
  /** The average before the first step down. */
  private before = 0;
  /** An interval that isn't ours to change. */
  private pace = 0;

  get scale(): number {
    return STEPS[this.step].scale;
  }
  get reduced(): boolean {
    return this.step > 0;
  }

  reset(): void {
    this.step = 0;
    this.late = this.good = this.average = this.before = this.pace = 0;
    this.wait = UP_AFTER_S;
    this.sinceUp = Infinity;
  }

  /**
   * `interval`: seconds since the last frame. `busy`: seconds of work in it, where it's known (processor and graphics
   * card). Returns true when the step changed.
   */
  push(interval: number, maxFps: number, busy: number | null = null): boolean {
    // A pause of the page isn't a slow frame.
    if (interval <= 0 || interval > 1) return false;
    const budget = Math.max(1 / maxFps, this.pace);
    this.average = this.average === 0 ? interval : this.average + (interval - this.average) * Math.min(1, interval / 0.5);
    this.sinceUp += interval;
    if (this.average > budget * 1.3 && (busy === null || busy > budget * 0.6)) {
      this.late += interval;
      this.good = 0;
      if (this.late < DOWN_AFTER_S) return false;
      this.late = 0;
      if (this.step === 0) this.before = this.average;
      else if (this.step >= 3 && this.average > this.before * 0.85) {
        this.pace = this.average;
        this.step = 0;
        this.average = 0;
        return true;
      }
      if (this.step >= STEPS.length - 1) return false;
      if (this.sinceUp < 8) this.wait = Math.min(MAX_WAIT_S, this.wait * 2);
      this.step += 1;
      this.average = 0;
      return true;
    }
    this.late = Math.max(0, this.late - interval);
    if (this.step === 0) return false;
    this.good += interval;
    if (this.good < this.wait) return false;
    this.good = 0;
    this.sinceUp = 0;
    this.average = 0;
    this.step -= 1;
    return true;
  }

  /** The person's settings with this step's cuts (a new object; call when the step changes, not per frame). */
  apply(quality: QualitySettings): QualitySettings {
    const { detail } = STEPS[this.step];
    if (detail === 1) return quality;
    return {
      ...quality,
      particles: Math.round(quality.particles * detail),
      shaderSteps: Math.max(0.25, quality.shaderSteps * detail),
      effects: Math.max(0, quality.effects - (detail < 0.6 ? 2 : 1)) as QualitySettings["effects"],
      detail3d: quality.detail3d * detail,
      liveTransitions: false,
    };
  }
}
