/**
 * What the person allows, and the flash limiter that makes sure of it whatever a preset does. It is the last thing that
 * happens to every picture: on screen, in recordings, on displays and overlays.
 *
 * The picture is looked at as 32 × 18 cells. A cell whose relative luminance goes up and down by 0.1 or more (WCAG 2.3's
 * "general flash"; the same for saturated red) collects heat; about two and a half flashes in a second make it hot. Where
 * a fifth of a third of the picture is hot, the picture there may only change slowly: each frame is mixed with the one
 * before, just as much as needed. With "reduced", large areas always change slowly, so slowly that nothing flashes.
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
  /**
   * With "reduced": luminance per second any neighborhood may change, held or not. Below 0.1 per half period at 2 Hz
   * and in all faster flashing, so none of it reaches a flash; slower changes aren't flashes that count.
   */
  calm: 0.3,
  /** Seconds it stays held after the last hot frame, and how long it lets go. */
  hold: 1.5,
  release: 0.5,
} as const;

const luminance = (r: number, g: number, b: number) => 0.2126 * r + 0.7152 * g + 0.0722 * b;

/** Screen value (0–1) → linear light, from a table: the limiter needs it thousands of times in a frame. */
const LIGHT = Float32Array.from({ length: 1025 }, (_, i) => {
  const v = i / 1024;
  return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
});
function toLight(v: number): number {
  const x = Math.max(0, Math.min(1, v)) * 1024;
  const i = Math.min(1023, Math.floor(x));
  return LIGHT[i] + (LIGHT[i + 1] - LIGHT[i]) * (x - i);
}

export class FlashLimiter {
  /** Per cell, 0–1: how much of the previous output stays in this frame. */
  readonly keep = new Float32Array(CELLS);
  /**
   * `keep`, each the largest of its own and its neighbors': what the picture is mixed with when it reads the cells
   * smoothly scaled up. Between the cells it is then never less than either needs; with `keep` itself the edge of a
   * held area would let half a cell flash.
   */
  readonly wide = new Float32Array(CELLS);
  /** Some cell of `keep` isn't 0. */
  active = false;
  /** Any cell is on its way to being hot: worth keeping the last picture. */
  warm = false;
  /** Per signal (each cell's luminance, then its red signal): the value now, turning point, direction, heat. */
  private readonly signals = new Float32Array(CELLS * 2);
  private readonly ref = new Float32Array(CELLS * 2);
  private readonly direction = new Int8Array(CELLS * 2);
  private readonly heat = new Float32Array(CELLS * 2);
  private readonly held = new Float32Array(CELLS);
  /** What was shown, as the cells come: a plane of red, one of green, one of blue. */
  private readonly last = new Float32Array(CELLS * 3);
  private readonly sums = new Float32Array((GRID_W + 1) * (GRID_H + 1));
  private readonly hot = new Float32Array(CELLS);
  private readonly area = new Float32Array(CELLS * 3);
  private readonly before = new Float32Array(CELLS * 3);
  private readonly calm = new Float32Array(CELLS);
  private readonly row = new Float32Array(CELLS);
  private fresh = true;
  /** What `mix` found. */
  private light = 0;
  private red = 0;

  /**
   * `screen`: the cells come as screen values (as pixels are, 0–1) and the held picture is mixed with the new one in
   * screen values, as Canvas 2D does. Otherwise both are in linear light, as in WebGL. The limiter works out how much
   * to keep in the same way the picture is then mixed, or a change would go faster than it allows.
   */
  constructor(private readonly screen = false) {}

  reset(): void {
    this.fresh = true;
    this.heat.fill(0);
    this.held.fill(0);
    this.direction.fill(0);
    this.keep.fill(0);
    this.wide.fill(0);
    this.active = this.warm = false;
  }

  /** `cells`: each cell's mean red, green and blue (`cellsOf`), in planes. */
  step(cells: Float32Array, dt: number, mode: FlashingChoice): void {
    const { keep, signals, ref, direction, heat, held, last, hot } = this;
    for (let i = 0; i < CELLS; i += 1) {
      this.mix(cells, cells, i, 0);
      signals[i] = this.light;
      signals[CELLS + i] = this.red;
    }
    if (this.fresh) {
      this.fresh = false;
      ref.set(signals);
      last.set(cells);
    }
    if (mode === "full") {
      last.set(cells);
      keep.fill(0);
      this.wide.fill(0);
      this.active = this.warm = false;
      return;
    }
    const cool = Math.exp(-dt / FLASH.cooling);
    this.warm = false;
    for (let i = 0; i < CELLS * 2; i += 1) {
      const now = signals[i];
      const from = ref[i];
      let h = heat[i] * cool;
      // `ref` follows the signal to its turning point; a change counts when it's far enough from there the other way.
      // Red counts however light the darker side is.
      if (direction[i] > 0 && now > from) ref[i] = now;
      else if (direction[i] < 0 && now < from) ref[i] = now;
      else if (Math.abs(now - from) >= FLASH.change && (i >= CELLS || Math.min(now, from) < FLASH.darker)) {
        direction[i] = now > from ? 1 : -1;
        ref[i] = now;
        h += 1;
      }
      heat[i] = h;
      if (h > 1.5) this.warm = true;
    }
    for (let i = 0; i < CELLS; i += 1) hot[i] = heat[i] > FLASH.hot || heat[CELLS + i] > FLASH.hot ? 1 : 0;
    this.average(hot, hot);
    for (let i = 0; i < CELLS; i += 1) held[i] = hot[i] >= FLASH.area ? FLASH.hold : Math.max(0, held[i] - dt);

    const most = FLASH.rate * dt;
    const { area, before, calm } = this;
    if (mode === "reduced") {
      // Reduced: no neighborhood changes quickly, in brightness or in red, whether it flashes yet or not. A cell keeps
      // what the strictest neighborhood it is in needs: the edge of a large area would otherwise go faster.
      for (let p = 0; p < 3; p += 1) {
        this.average(cells, area, p * CELLS);
        this.average(last, before, p * CELLS);
      }
      for (let i = 0; i < CELLS; i += 1) calm[i] = this.least(area, before, i, FLASH.calm * dt);
      this.widest(calm);
    }
    this.active = false;
    for (let i = 0; i < CELLS; i += 1) {
      const engaged = Math.min(1, held[i] / FLASH.release);
      let k = engaged > 0 ? engaged * this.least(cells, last, i, most) : 0;
      if (mode === "reduced") k = Math.max(k, calm[i]);
      keep[i] = k;
      if (k > 0.002) this.active = true;
      for (let p = i; p < CELLS * 3; p += CELLS) last[p] = cells[p] + (last[p] - cells[p]) * k;
    }
    if (!this.active) {
      this.wide.fill(0);
      return;
    }
    for (let y = 0; y < GRID_H; y += 1)
      for (let x = 0; x < GRID_W; x += 1) {
        let most = 0;
        for (let j = Math.max(0, y - 1); j <= Math.min(GRID_H - 1, y + 1); j += 1)
          for (let i = Math.max(0, x - 1); i <= Math.min(GRID_W - 1, x + 1); i += 1) most = Math.max(most, keep[j * GRID_W + i]);
        this.wide[y * GRID_W + x] = most;
      }
  }

  /** Luminance and red signal (into `light` and `red`) of cell `i` of `now` mixed with `then`, keeping `k` of it. */
  private mix(now: Float32Array, then: Float32Array, i: number, k: number): void {
    let r = now[i] + (then[i] - now[i]) * k;
    let g = now[CELLS + i] + (then[CELLS + i] - now[CELLS + i]) * k;
    let b = now[2 * CELLS + i] + (then[2 * CELLS + i] - now[2 * CELLS + i]) * k;
    if (this.screen) {
      r = toLight(r);
      g = toLight(g);
      b = toLight(b);
    }
    this.light = luminance(r, g, b);
    this.red = redSignal(r, g, b);
  }

  /**
   * The least of `then` (0–1) that has to stay in cell `i` so that neither its luminance nor its red moves further
   * than `most` from there. Halving the interval: the mix isn't linear in either (screen values, red below 0).
   */
  private least(now: Float32Array, then: Float32Array, i: number, most: number): number {
    this.mix(now, then, i, 1);
    const light = this.light;
    const red = this.red;
    this.mix(now, then, i, 0);
    if (Math.abs(this.light - light) <= most && Math.abs(this.red - red) <= most) return 0;
    let low = 0;
    let high = 1;
    for (let n = 0; n < 12; n += 1) {
      const k = (low + high) / 2;
      this.mix(now, then, i, k);
      if (Math.abs(this.light - light) <= most && Math.abs(this.red - red) <= most) high = k;
      else low = k;
    }
    return high;
  }

  /** The largest value in each cell's neighborhood (the same neighborhoods as `average`), in place. */
  private widest(values: Float32Array): void {
    const { row } = this;
    const wide = 2 * FLASH.reachX + 1;
    const high = 2 * FLASH.reachY + 1;
    for (let y = 0; y < GRID_H; y += 1)
      for (let x = 0; x < GRID_W; x += 1) {
        const x0 = Math.max(0, Math.min(GRID_W - wide, x - FLASH.reachX));
        let most = 0;
        for (let i = x0; i < x0 + wide; i += 1) most = Math.max(most, values[y * GRID_W + i]);
        row[y * GRID_W + x] = most;
      }
    for (let x = 0; x < GRID_W; x += 1)
      for (let y = 0; y < GRID_H; y += 1) {
        const y0 = Math.max(0, Math.min(GRID_H - high, y - FLASH.reachY));
        let most = 0;
        for (let i = y0; i < y0 + high; i += 1) most = Math.max(most, row[i * GRID_W + x]);
        values[y * GRID_W + x] = most;
      }
  }

  /**
   * The mean over each cell's neighborhood (CELLS values of `from` from `offset` on, into the same place of `to`). At
   * the picture's edge the neighborhood moves inside instead of getting smaller: a few cells there aren't a large area.
   */
  private average(from: Float32Array, to: Float32Array, offset = 0): void {
    const { sums } = this;
    const w = GRID_W + 1;
    const wide = 2 * FLASH.reachX + 1;
    const high = 2 * FLASH.reachY + 1;
    for (let y = 0; y < GRID_H; y += 1) {
      let row = 0;
      for (let x = 0; x < GRID_W; x += 1) {
        row += from[offset + y * GRID_W + x];
        sums[(y + 1) * w + x + 1] = sums[y * w + x + 1] + row;
      }
    }
    for (let y = 0; y < GRID_H; y += 1) {
      const y0 = Math.max(0, Math.min(GRID_H - high, y - FLASH.reachY));
      const y1 = y0 + high;
      for (let x = 0; x < GRID_W; x += 1) {
        const x0 = Math.max(0, Math.min(GRID_W - wide, x - FLASH.reachX));
        const x1 = x0 + wide;
        to[offset + y * GRID_W + x] = (sums[y1 * w + x1] - sums[y0 * w + x1] - sums[y1 * w + x0] + sums[y0 * w + x0]) / (high * wide);
      }
    }
  }
}

/**
 * How red a flash would be, scaled so that the same 0.1 counts: WCAG counts a change of (R − G − B) × 320 by more than
 * 20 as a red flash where saturated red (R ≥ 80 % of R + G + B) is involved. Linear components. Not cut off below
 * saturation: the signal must change smoothly when two colors are mixed, or the limiter's own mix (which ends just
 * below the boundary) would look like a jump. So it is a little stricter than WCAG with reds that aren't saturated.
 */
export function redSignal(r: number, g: number, b: number): number {
  return Math.max(0, r - g - b) * 1.6;
}

const LINEAR = Float32Array.from({ length: 256 }, (_, i) => {
  const c = i / 255;
  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
});

/**
 * RGBA8 pixels of a GRID_W × GRID_H picture → the limiter's cells (red, green and blue planes), as on black: linear
 * light, or screen values for a limiter made with `screen`.
 */
export function cellsOf(pixels: Uint8ClampedArray, out: Float32Array, screen = false): Float32Array {
  for (let i = 0; i < CELLS; i += 1) {
    const alpha = pixels[i * 4 + 3] / 255;
    for (let p = 0; p < 3; p += 1) {
      const v = pixels[i * 4 + p];
      out[p * CELLS + i] = (screen ? v / 255 : LINEAR[v]) * alpha;
    }
  }
  return out;
}
