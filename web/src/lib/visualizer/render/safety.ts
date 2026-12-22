/**
 * The flash limiter that makes sure of what the person allows, whatever a preset does. It is the last thing that happens
 * to every picture: on screen, in recordings, on displays and overlays.
 *
 * WCAG 2.3 counts a flash when an area goes up and down in relative luminance by 0.1 or more (or in saturated red)
 * and the flashes happening at the same time cover a quarter of a 10° field. The limiter looks at the picture as 128 × 72
 * parts, 4 × 4 in each of 32 × 18 cells, and at each cell's neighborhood (11 × 7 cells, about a 10° field at the usual
 * distance):
 *
 * - Each part follows its own highs and lows: a change of 0.1 the other way is a turn, and it remembers how large it is.
 * - A neighborhood flashes when its mean moves far enough with the parts that just turned that way: by `area` of their
 *   size, as that much of it flashing would. A line sweeping through it brightens parts while others darken, and the mean
 *   stays; a thin bright line that crosses its edge moves the mean by little against the size of its parts' turns. A
 *   flash moves it as far as it covers.
 * - Parts of it flashing against each other count too, although its mean stays: much of it turning up and much turning
 *   down at the same moment, a cell counting when nearly all of its parts turn together.
 * - About two and a half such flashes in a second make it hot. Then the picture there may only change slowly: each frame
 *   is mixed with the one before, just as much as needed. With "reduced", large areas always change slowly, so slowly
 *   that nothing flashes.
 *
 * `FlashLimiter` is the reference: Canvas 2D uses it, tests run it, and safety-gl.ts does the same sums in shaders.
 */
export { CALM_MS, cleanSafety, DEFAULT_SAFETY, REDUCED_MOTION, REDUCED_SPEED, seenByOthers } from "./safety-settings";
export type { FlashingChoice, SafetySettings } from "./safety-settings";
import type { FlashingChoice } from "./safety-settings";

export const GRID_W = 32;
export const GRID_H = 18;
/** Parts of a cell each way. */
export const PARTS = 4;
export const SUB_W = GRID_W * PARTS;
export const SUB_H = GRID_H * PARTS;
const CELLS = GRID_W * GRID_H;
const SUBS = SUB_W * SUB_H;

/** Shared with the shaders in safety-gl.ts. */
export const FLASH = {
  /** A change of relative luminance that counts, and how dark the darker side must be. */
  change: 0.1,
  darker: 0.8,
  /** How many of a cell's 16 parts have to turn together for the cell to turn (flashing against other cells). */
  together: 12,
  /** A part still changing at least this fast (per second) is still in the turn it made. */
  slope: 0.25,
  /** Seconds: changes this close count as one moment (a frame and a little). */
  moment: 0.03,
  /** Seconds: parts that turned one way this recently take part in their neighborhood's change that way. */
  recent: 0.25,
  /** Heat: +1 per change of a neighborhood, falling with this time constant; hot from here on. */
  cooling: 0.8,
  hot: 4.3,
  /** Half the width and height of the neighborhood, in cells: together about a third of the picture each way. */
  reachX: 5,
  reachY: 3,
  /** The part of a neighborhood that has to flash. */
  area: 0.18,
  /** The part of it that has to go each way at once when parts flash against each other. */
  against: 0.3,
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

/** What `gathered` holds per cell and signal. */
const MEAN = 0;
const UP = 1;
const UP_SIZE = 2;
const DOWN = 3;
const DOWN_SIZE = 4;
const NOW_UP = 5;
const NOW_DOWN = 6;
const PLANES = 7;
/** First column and row of the neighborhood around a cell: at the picture's edge it moves inside instead of getting smaller. */
const firstX = (x: number) => Math.max(0, Math.min(GRID_W - (2 * FLASH.reachX + 1), x - FLASH.reachX));
const firstY = (y: number) => Math.max(0, Math.min(GRID_H - (2 * FLASH.reachY + 1), y - FLASH.reachY));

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
  /** Some neighborhood is on its way to being hot: worth keeping the last picture. */
  warm = false;
  /** Per part: luminance, then red signal, now and in the frame before. */
  private readonly parts = new Float32Array(SUBS * 2);
  private readonly before = new Float32Array(SUBS * 2);
  /** Each cell's red, green and blue: the means of its parts, as they come. */
  private readonly cells = new Float32Array(CELLS * 3);
  /**
   * Per part and signal (luminance, then red): how far it went back since its last high or low, the direction and size
   * of its last turn, and seconds since it last moved on in it.
   */
  private readonly back = new Float32Array(SUBS * 2);
  private readonly direction = new Int8Array(SUBS * 2);
  private readonly size = new Float32Array(SUBS * 2);
  private readonly since = new Float32Array(SUBS * 2);
  /** Seconds since its last turn began: going on in it doesn't count again. */
  private readonly turned = new Float32Array(SUBS * 2);
  /**
   * Per cell and signal, planes of: its mean change in this frame; of its parts that turned up recently, how many and
   * their sizes; the same down; whether nearly all of it turned up just now, and down. Then the same as neighborhood means.
   */
  private readonly gathered = new Float32Array(CELLS * 2 * PLANES);
  private readonly around = new Float32Array(CELLS * 2 * PLANES);
  /** Per neighborhood (around each cell) and signal: how far its mean went back, the direction it last flashed in, heat. */
  private readonly areaBack = new Float32Array(CELLS * 2);
  private readonly areaDirection = new Int8Array(CELLS * 2);
  private readonly heat = new Float32Array(CELLS * 2);
  private readonly held = new Float32Array(CELLS);
  /** What was shown, as the cells come: a plane of red, one of green, one of blue. */
  private readonly last = new Float32Array(CELLS * 3);
  private readonly sums = new Float32Array((GRID_W + 1) * (GRID_H + 1));
  private readonly area = new Float32Array(CELLS * 3);
  private readonly shown = new Float32Array(CELLS * 3);
  private readonly calm = new Float32Array(CELLS);
  private readonly row = new Float32Array(CELLS);
  private fresh = true;
  /** What `mix` found. */
  private light = 0;
  private red = 0;

  /**
   * `screen`: the parts come as screen values (as pixels are, 0–1) and the held picture is mixed with the new one in
   * screen values, as Canvas 2D does. Otherwise both are in linear light, as in WebGL. The limiter works out how much
   * to keep in the same way the picture is then mixed, or a change would go faster than it allows.
   */
  constructor(private readonly screen = false) {
    this.reset();
  }

  reset(): void {
    this.fresh = true;
    this.back.fill(0);
    this.direction.fill(0);
    this.size.fill(0);
    this.since.fill(99);
    this.turned.fill(99);
    this.areaBack.fill(0);
    this.areaDirection.fill(0);
    this.heat.fill(0);
    this.held.fill(0);
    this.keep.fill(0);
    this.wide.fill(0);
    this.active = this.warm = false;
  }

  /** `parts`: each part's mean red, green and blue (`cellsOf`, SUB_W × SUB_H), in planes. */
  step(parts: Float32Array, dt: number, mode: FlashingChoice): void {
    // "full": nothing to do, and back from it what came before isn't what was shown.
    if (mode === "full") return this.reset();
    const { cells, keep, last } = this;
    this.measure(parts);
    if (this.fresh) {
      this.fresh = false;
      this.before.set(this.parts);
      last.set(cells);
    }
    this.follow(dt);
    this.gather();
    this.before.set(this.parts);
    this.neighborhoods(dt);

    const most = FLASH.rate * dt;
    const { area, shown, calm, held } = this;
    if (mode === "reduced") {
      // Reduced: no neighborhood changes quickly, in brightness or in red, whether it flashes yet or not. A cell keeps
      // what the strictest neighborhood it is in needs: the edge of a large area would otherwise go faster.
      for (let p = 0; p < 3; p += 1) {
        this.average(cells, area, p * CELLS);
        this.average(last, shown, p * CELLS);
      }
      for (let i = 0; i < CELLS; i += 1) calm[i] = this.least(area, shown, i, FLASH.calm * dt);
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

  /** Each part's luminance and red (linear light), and each cell's red, green and blue as the parts come. */
  private measure(input: Float32Array): void {
    const { parts, cells } = this;
    cells.fill(0);
    const share = 1 / (PARTS * PARTS);
    for (let k = 0; k < SUBS; k += 1) {
      let r = input[k];
      let g = input[SUBS + k];
      let b = input[2 * SUBS + k];
      const c = Math.floor(k / (SUB_W * PARTS)) * GRID_W + Math.floor((k % SUB_W) / PARTS);
      cells[c] += r * share;
      cells[CELLS + c] += g * share;
      cells[2 * CELLS + c] += b * share;
      if (this.screen) {
        r = toLight(r);
        g = toLight(g);
        b = toLight(b);
      }
      parts[k] = luminance(r, g, b);
      parts[SUBS + k] = redSignal(r, g, b);
    }
  }

  /** Each part's turns: when it went far enough (0.1) the other way to count, and how large they are. */
  private follow(dt: number): void {
    const { parts, before, back, direction, size, since, turned } = this;
    for (let i = 0; i < SUBS * 2; i += 1) {
      const g = parts[i] - before[i];
      since[i] += dt;
      turned[i] += dt;
      let x = back[i] + g;
      if (direction[i] > 0 && x > 0) {
        // On up past the last high: still the same turn.
        size[i] += x;
        if (g >= FLASH.slope * dt) since[i] = 0;
        x = 0;
      } else if (direction[i] < 0 && x < 0) {
        size[i] -= x;
        if (-g >= FLASH.slope * dt) since[i] = 0;
        x = 0;
      } else if (Math.abs(x) >= FLASH.change && (i >= SUBS || parts[i] - Math.max(x, 0) < FLASH.darker)) {
        // Red counts however light the darker side is.
        direction[i] = x > 0 ? 1 : -1;
        size[i] = Math.abs(x);
        since[i] = turned[i] = 0;
        x = 0;
      }
      back[i] = x;
    }
  }

  /** Per cell what its parts did, then the same summed up over each neighborhood. */
  private gather(): void {
    const { parts, before, direction, size, since, turned, gathered, around } = this;
    gathered.fill(0);
    const share = 1 / (PARTS * PARTS);
    for (let s = 0; s < 2; s += 1)
      for (let k = 0; k < SUBS; k += 1) {
        const i = s * SUBS + k;
        const c = Math.floor(k / (SUB_W * PARTS)) * GRID_W + Math.floor((k % SUB_W) / PARTS);
        const at = (s * PLANES) * CELLS + c;
        gathered[at + MEAN * CELLS] += (parts[i] - before[i]) * share;
        if (since[i] > FLASH.recent || direction[i] === 0) continue;
        const up = direction[i] > 0;
        gathered[at + (up ? UP : DOWN) * CELLS] += 1;
        gathered[at + (up ? UP_SIZE : DOWN_SIZE) * CELLS] += size[i];
        // Turns that began just now: one that goes on adds nothing more.
        if (turned[i] <= FLASH.moment) gathered[at + (up ? NOW_UP : NOW_DOWN) * CELLS] += 1;
      }
    for (let s = 0; s < 2; s += 1) {
      for (const plane of [NOW_UP, NOW_DOWN]) {
        const from = (s * PLANES + plane) * CELLS;
        for (let c = from; c < from + CELLS; c += 1) gathered[c] = gathered[c] >= FLASH.together ? 1 : 0;
      }
      for (let plane = 0; plane < PLANES; plane += 1) this.average(gathered, around, (s * PLANES + plane) * CELLS);
    }
  }

  /** Each neighborhood: does its mean move with its parts' turns (a flash), or do parts of it flash against each other? */
  private neighborhoods(dt: number): void {
    const { around, areaBack, areaDirection, heat, held } = this;
    const cool = Math.exp(-dt / FLASH.cooling);
    this.warm = false;
    for (let c = 0; c < CELLS; c += 1) {
      let hot = false;
      for (let s = 0; s < 2; s += 1) {
        const at = (s * PLANES) * CELLS + c;
        const value = (plane: number) => around[at + plane * CELLS];
        const q = s * CELLS + c;
        let h = heat[q] * cool;
        // The mean's own turning points, as each part's: a change counts when it is at least `area` of the size of the
        // turns its parts just made that way, as that much of the neighborhood flashing would move it.
        let b = areaBack[q] + value(MEAN);
        const up = value(UP);
        const down = value(DOWN);
        if (areaDirection[q] > 0 && b > 0) b = 0;
        else if (areaDirection[q] < 0 && b < 0) b = 0;
        else if (b > 0 && up > 0 && b >= FLASH.area * Math.max(FLASH.change, value(UP_SIZE) / up)) {
          areaDirection[q] = 1;
          h += 1;
          b = 0;
        } else if (b < 0 && down > 0 && -b >= FLASH.area * Math.max(FLASH.change, value(DOWN_SIZE) / down)) {
          areaDirection[q] = -1;
          h += 1;
          b = 0;
        }
        if (value(NOW_UP) >= FLASH.against && value(NOW_DOWN) >= FLASH.against) h += 1;
        areaBack[q] = b;
        heat[q] = h;
        if (h > FLASH.hot) hot = true;
        if (h > 1.5) this.warm = true;
      }
      held[c] = hot ? FLASH.hold : Math.max(0, held[c] - dt);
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
        const x0 = firstX(x);
        let most = 0;
        for (let i = x0; i < x0 + wide; i += 1) most = Math.max(most, values[y * GRID_W + i]);
        row[y * GRID_W + x] = most;
      }
    for (let x = 0; x < GRID_W; x += 1)
      for (let y = 0; y < GRID_H; y += 1) {
        const y0 = firstY(y);
        let most = 0;
        for (let i = y0; i < y0 + high; i += 1) most = Math.max(most, row[i * GRID_W + x]);
        values[y * GRID_W + x] = most;
      }
  }

  /** The mean over each cell's neighborhood (CELLS values of `from` from `offset` on, into the same place of `to`). */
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
      const y0 = firstY(y);
      const y1 = y0 + high;
      for (let x = 0; x < GRID_W; x += 1) {
        const x0 = firstX(x);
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
 * RGBA8 pixels of a SUB_W × SUB_H picture → the limiter's parts (red, green and blue planes), as on black: linear
 * light, or screen values for a limiter made with `screen`.
 */
export function cellsOf(pixels: Uint8ClampedArray, out: Float32Array, screen = false): Float32Array {
  for (let i = 0; i < SUBS; i += 1) {
    const alpha = pixels[i * 4 + 3] / 255;
    for (let p = 0; p < 3; p += 1) {
      const v = pixels[i * 4 + p];
      out[p * SUBS + i] = (screen ? v / 255 : LINEAR[v]) * alpha;
    }
  }
  return out;
}
