/**
 * What the person allows, and the flash limiter that makes sure of it whatever a preset does. It is the last thing that
 * happens to every picture: on screen, in recordings, on displays and overlays.
 *
 * The picture is looked at as 32 × 18 cells. A cell whose relative luminance goes up and down by 0.1 or more (WCAG 2.3's
 * "general flash"; the same for saturated red) collects heat; about two and a half flashes in a second make it hot. Where
 * a fifth of a third of the picture is hot, the picture there may only change slowly: each frame is mixed with the one
 * before, just as much as needed. With "reduced", large areas always change slowly.
 *
 * `FlashLimiter` is the reference: Canvas 2D uses it, tests run it, and safety-gl.ts does the same sums in shaders.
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

/** Speed of everything that moves by itself, with reduced motion. */
export const REDUCED_SPEED = 0.35;
/** What `UpdateContext.motion` is then. */
export const REDUCED_MOTION = 0.15;
/** Attack and release of every connection are at least this long with reduced flashing. */
export const CALM_MS = 400;

export const GRID_W = 32;
export const GRID_H = 18;
const CELLS = GRID_W * GRID_H;

/** Shared with the shaders in safety-gl.ts. */
export const FLASH = {
  /** A change of relative luminance that counts, and how dark the darker side must be. */
  change: 0.1,
  darker: 0.8,
  /** Heat: +1 per counted change, falling with this time constant; hot from here on. */
  cooling: 0.8,
  hot: 4.3,
  /** Half the width and height of the neighborhood, in cells: together about a third of the picture each way. */
  reachX: 5,
  reachY: 3,
  /** The part of it that has to be hot. */
  area: 0.18,
  /** Luminance per second a held cell may change. */
  rate: 0.5,
  /** Seconds it stays held after the last hot frame, and how long it lets go. */
  hold: 1.5,
  release: 0.5,
} as const;

export class FlashLimiter {
  /** Per cell, 0–1: how much of the previous output stays in this frame. */
  readonly keep = new Float32Array(CELLS);
  /** Some cell of `keep` isn't 0. */
  active = false;
  /** Any cell is on its way to being hot: worth keeping the last picture. */
  warm = false;
  private readonly ref = new Float32Array(CELLS * 2);
  private readonly direction = new Int8Array(CELLS * 2);
  private readonly heat = new Float32Array(CELLS * 2);
  private readonly held = new Float32Array(CELLS);
  private readonly last = new Float32Array(CELLS * 2);
  private readonly sums = new Float32Array((GRID_W + 1) * (GRID_H + 1));
  private readonly area = new Float32Array(CELLS);
  private readonly before = new Float32Array(CELLS);
  private fresh = true;

  reset(): void {
    this.fresh = true;
    this.heat.fill(0);
    this.held.fill(0);
    this.direction.fill(0);
    this.keep.fill(0);
    this.active = this.warm = false;
  }

  /** `cells`: relative luminance of each cell (0–1), then its red signal (`redSignal`). */
  step(cells: Float32Array, dt: number, mode: FlashingChoice): void {
    const { keep, ref, direction, heat, held, last } = this;
    if (this.fresh) {
      this.fresh = false;
      ref.set(cells);
      last.set(cells);
    }
    if (mode === "full") {
      last.set(cells);
      keep.fill(0);
      this.active = this.warm = false;
      return;
    }
    const cool = Math.exp(-dt / FLASH.cooling);
    this.warm = false;
    for (let i = 0; i < CELLS * 2; i += 1) {
      const now = cells[i];
      const from = ref[i];
      let h = heat[i] * cool;
      // `ref` follows the signal to its turning point; a change counts when it's far enough from there the other way.
      if (direction[i] > 0 && now > from) ref[i] = now;
      else if (direction[i] < 0 && now < from) ref[i] = now;
      else if (Math.abs(now - from) >= FLASH.change && Math.min(now, from) < FLASH.darker) {
        direction[i] = now > from ? 1 : -1;
        ref[i] = now;
        h += 1;
      }
      heat[i] = h;
      if (h > 1.5) this.warm = true;
    }
    for (let i = 0; i < CELLS; i += 1) this.area[i] = heat[i] > FLASH.hot || heat[CELLS + i] > FLASH.hot ? 1 : 0;
    this.average(this.area, this.area);
    for (let i = 0; i < CELLS; i += 1) held[i] = this.area[i] >= FLASH.area ? FLASH.hold : Math.max(0, held[i] - dt);

    const most = FLASH.rate * dt;
    const excess = (from: number, to: number) => {
      const d = Math.abs(to - from);
      return d > most ? (d - most) / d : 0;
    };
    if (mode === "reduced") {
      this.average(cells, this.area);
      this.average(last, this.before);
    }
    this.active = false;
    for (let i = 0; i < CELLS; i += 1) {
      const engaged = Math.min(1, held[i] / FLASH.release);
      let k = engaged * Math.max(excess(last[i], cells[i]), excess(last[CELLS + i], cells[CELLS + i]));
      if (mode === "reduced") k = Math.max(k, excess(this.before[i], this.area[i]));
      keep[i] = k;
      if (k > 0.002) this.active = true;
      last[i] = cells[i] + (last[i] - cells[i]) * k;
      last[CELLS + i] = cells[CELLS + i] + (last[CELLS + i] - cells[CELLS + i]) * k;
    }
  }

  /**
   * The mean over each cell's neighborhood (the first CELLS values of `from`). At the picture's edge the neighborhood
   * moves inside instead of getting smaller: a few cells there aren't a large area.
   */
  private average(from: Float32Array, to: Float32Array): void {
    const { sums } = this;
    const w = GRID_W + 1;
    const wide = 2 * FLASH.reachX + 1;
    const high = 2 * FLASH.reachY + 1;
    for (let y = 0; y < GRID_H; y += 1) {
      let row = 0;
      for (let x = 0; x < GRID_W; x += 1) {
        row += from[y * GRID_W + x];
        sums[(y + 1) * w + x + 1] = sums[y * w + x + 1] + row;
      }
    }
    for (let y = 0; y < GRID_H; y += 1) {
      const y0 = Math.max(0, Math.min(GRID_H - high, y - FLASH.reachY));
      const y1 = y0 + high;
      for (let x = 0; x < GRID_W; x += 1) {
        const x0 = Math.max(0, Math.min(GRID_W - wide, x - FLASH.reachX));
        const x1 = x0 + wide;
        to[y * GRID_W + x] = (sums[y1 * w + x1] - sums[y0 * w + x1] - sums[y1 * w + x0] + sums[y0 * w + x0]) / (high * wide);
      }
    }
  }
}

/**
 * How red a flash would be, scaled so that the same 0.1 counts: WCAG calls a color saturated red from R ≥ 80 % of
 * R + G + B on, and a change of (R − G − B) × 320 by more than 20 a red flash. Linear components.
 */
export function redSignal(r: number, g: number, b: number): number {
  return r > 0 && r >= 0.8 * (r + g + b) ? Math.max(0, r - g - b) * 1.6 : 0;
}

const LINEAR = Float32Array.from({ length: 256 }, (_, i) => {
  const c = i / 255;
  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
});

/** RGBA8 pixels of a GRID_W × GRID_H picture → the limiter's cells. */
export function cellsOf(pixels: Uint8ClampedArray, out: Float32Array): Float32Array {
  for (let i = 0; i < CELLS; i += 1) {
    const alpha = pixels[i * 4 + 3] / 255;
    const r = LINEAR[pixels[i * 4]] * alpha;
    const g = LINEAR[pixels[i * 4 + 1]] * alpha;
    const b = LINEAR[pixels[i * 4 + 2]] * alpha;
    out[i] = 0.2126 * r + 0.7152 * g + 0.0722 * b;
    out[CELLS + i] = redSignal(r, g, b);
  }
  return out;
}
