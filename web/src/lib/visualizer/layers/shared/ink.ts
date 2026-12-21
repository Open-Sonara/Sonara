/** Colors of text: a color of the palette is moved, as little as needed, until it can be read on the palette's ground. */
import { contrast, fromOklab, luminance, toOklab } from "../../scene/color";
import type { PaletteState } from "../../scene/palette";
import type { ParamReader } from "../../scene/params";

const STEPS = 16;
const lab = new Float32Array(3);

/** `color` lighter or darker until its contrast to `ground` is at least `ratio`; hue stays. Writes into `out`. */
export function readable(color: ArrayLike<number>, ground: ArrayLike<number>, ratio: number, out: Float32Array): Float32Array {
  out[0] = color[0];
  out[1] = color[1];
  out[2] = color[2];
  out[3] = color[3] ?? 1;
  if (contrast(out, ground) >= ratio) return out;
  toOklab(out[0], out[1], out[2], lab);
  const [L, a, b] = lab;
  const up = luminance(ground) < 0.18;
  for (let i = 1; i <= STEPS; i += 1) {
    const t = i / STEPS;
    const fade = 1 - t * t;
    fromOklab(up ? L + (1 - L) * t : L * (1 - t), a * fade, b * fade, out);
    if (contrast(out, ground) >= ratio) break;
  }
  return out;
}

const beside = new Float32Array(3);

/**
 * Moves `color` away from `other` (text at `alpha` on `ground`) when only its lightness could tell them apart and doesn't:
 * a grey from a black and white cover would mark sung words by making them darker. Colors with a hue stand out by it.
 */
export function apart(color: Float32Array, other: ArrayLike<number>, alpha: number, ground: ArrayLike<number>): Float32Array {
  toOklab(color[0], color[1], color[2], lab);
  const [L, a, b] = lab;
  if (Math.hypot(a, b) >= 0.075) return color;
  for (let i = 0; i < 3; i += 1) beside[i] = ground[i] + (other[i] - ground[i]) * alpha;
  toOklab(beside[0], beside[1], beside[2], lab);
  const goal = lab[0] + (luminance(ground) < 0.18 ? 0.17 : -0.17);
  if (goal > lab[0] ? L >= goal : L <= goal) return color;
  if (goal > 1.02 || goal < 0) return color;
  fromOklab(Math.min(1, goal), a, b, color);
  return color;
}

export class Ink {
  readonly rgba = new Float32Array(4);
  /** Goes up when the color changes. */
  version = 0;
  private readonly seen = new Float32Array(7).fill(-1);

  /** The color parameter `key` for this frame. Colors somebody typed in themselves stay as they are. */
  of(params: ParamReader, key: string, palette: PaletteState, ratio = 4.5): Float32Array {
    const color = params.color(key);
    const ground = palette.background;
    let same = true;
    for (let i = 0; i < 7; i += 1) {
      const x = i < 4 ? color[i] : ground[i - 4];
      if (this.seen[i] !== x) {
        this.seen[i] = x;
        same = false;
      }
    }
    if (same) return this.rgba;
    this.version += 1;
    if (String(params.baseValue(key)).startsWith("#")) this.rgba.set(color);
    else readable(color, ground, ratio, this.rgba);
    return this.rgba;
  }
}

/** Notices whether any of some numbers changed since the last frame, without making anything. */
export class Seen {
  private readonly values: Float64Array;
  private at = 0;
  private differs = true;
  constructor(count: number) {
    this.values = new Float64Array(count).fill(Number.NaN);
  }
  see(value: number): this {
    if (this.values[this.at] !== value) {
      this.values[this.at] = value;
      this.differs = true;
    }
    this.at += 1;
    return this;
  }
  /** True when something was different; starts over. */
  changed(): boolean {
    const { differs } = this;
    this.at = 0;
    this.differs = false;
    return differs;
  }
}

/** Slow at both ends. */
export const ease = (t: number): number => {
  const x = t <= 0 ? 0 : t >= 1 ? 1 : t;
  return x * x * (3 - 2 * x);
};
/** Quick at first, then settling. */
export const settle = (t: number): number => {
  const x = t <= 0 ? 0 : t >= 1 ? 1 : t;
  return 1 - (1 - x) ** 3;
};
