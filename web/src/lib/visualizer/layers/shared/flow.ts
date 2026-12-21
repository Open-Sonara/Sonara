/**
 * Currents that swirl (curl noise): the curl of a smooth, slowly changing noise. Such a field has no sources and no
 * sinks, so what follows it winds about without bunching up. The noise is worked out on a coarse grid once per frame;
 * points take the curl of a smooth (quadratic B-spline) surface through it, which keeps the field free of sources
 * between the grid's points too, and its speeds without jumps. The cost hardly depends on how many follow it.
 */
import { Random } from "./random";

/** Beyond the picture's edges, so that what enters from outside is moved too. */
const MARGIN = 0.35;

export class FlowField {
  cols = 0;
  rows = 0;
  /** Picture units (the picture is 2 high) per cell. */
  cell = 1;
  /** What `sample` found: the current's x and y (an array, so that reading it makes nothing new). */
  readonly at = new Float64Array(2);
  private left = 0;
  private bottom = 0;
  private readonly psi: Float32Array;
  /** Speed per unit of noise slope. */
  private gain = 0;
  private readonly perm = new Uint8Array(512);
  private readonly point = new Float64Array(3);

  constructor(
    seed: number,
    private readonly maxCols = 64,
    private readonly maxRows = 40,
  ) {
    this.psi = new Float32Array((maxCols + 2) * (maxRows + 2));
    const random = new Random(seed);
    const order = Array.from({ length: 256 }, (_, i) => i);
    for (let i = 255; i > 0; i -= 1) {
      const j = Math.floor(random.next() * (i + 1));
      [order[i], order[j]] = [order[j], order[i]];
    }
    for (let i = 0; i < 512; i += 1) this.perm[i] = order[i & 255];
  }

  /**
   * The field at a moment. `scale`: the size of the eddies in picture units; `time`: seconds, they change shape about
   * every few seconds. Speeds are about 1 unit per second on average, whatever the scale.
   */
  update(aspect: number, scale: number, time: number): void {
    const s = Math.max(0.05, scale);
    const wide = 2 * (aspect + MARGIN);
    const high = 2 * (1 + MARGIN);
    this.cell = Math.max(s / 3, wide / (this.maxCols - 1), high / (this.maxRows - 1));
    const cols = (this.cols = Math.min(this.maxCols, Math.ceil(wide / this.cell) + 1));
    const rows = (this.rows = Math.min(this.maxRows, Math.ceil(high / this.cell) + 1));
    this.left = -aspect - MARGIN;
    this.bottom = -1 - MARGIN;
    const { psi, cell, point } = this;
    const stride = cols + 2;
    const t = time * 0.13;
    for (let j = 0; j < rows + 2; j += 1) {
      const y = (this.bottom + (j - 1) * cell) / s;
      for (let i = 0; i < cols + 2; i += 1) {
        const x = (this.left + (i - 1) * cell) / s;
        psi[j * stride + i] = 0;
        point[0] = x;
        point[1] = y;
        point[2] = t;
        this.add(psi, j * stride + i, 2);
      }
    }
    // The curl of s × noise(p / s): the speeds don't grow with the eddies.
    this.gain = (0.9 * s) / cell;
  }

  /** The current at a place (picture units), into `at`. */
  sample(px: number, py: number): void {
    this.at[0] = px;
    this.at[1] = py;
    this.sampleAt();
  }

  /**
   * The same for the place written into `at` before: for loops over many points, where passing fractions to a call
   * could cost an object each. The current is (∂ψ/∂y, −∂ψ/∂x) of the spline through the grid.
   */
  sampleAt(): void {
    const { cols, rows, psi, at } = this;
    const px = at[0];
    const py = at[1];
    if (cols < 2 || rows < 2) {
      at[0] = at[1] = 0;
      return;
    }
    // In the grid's own units, where node i is at i (the border row and column of `psi` included).
    let fx = (px - this.left) / this.cell + 1;
    let fy = (py - this.bottom) / this.cell + 1;
    fx = fx < 1 ? 1 : fx > cols ? cols : fx;
    fy = fy < 1 ? 1 : fy > rows ? rows : fy;
    const i = Math.round(fx);
    const j = Math.round(fy);
    const u = fx - i;
    const v = fy - j;
    // Quadratic B-spline weights of the nodes before, at and after, and their slopes.
    const wx0 = 0.5 * (0.5 - u) * (0.5 - u);
    const wx1 = 0.75 - u * u;
    const wx2 = 0.5 * (0.5 + u) * (0.5 + u);
    const dx0 = u - 0.5;
    const dx1 = -2 * u;
    const dx2 = 0.5 + u;
    const wy0 = 0.5 * (0.5 - v) * (0.5 - v);
    const wy1 = 0.75 - v * v;
    const wy2 = 0.5 * (0.5 + v) * (0.5 + v);
    const dy0 = v - 0.5;
    const dy1 = -2 * v;
    const dy2 = 0.5 + v;
    const stride = cols + 2;
    const r0 = (j - 1) * stride + i;
    const r1 = r0 + stride;
    const r2 = r1 + stride;
    const a0 = psi[r0 - 1] * wx0 + psi[r0] * wx1 + psi[r0 + 1] * wx2;
    const a1 = psi[r1 - 1] * wx0 + psi[r1] * wx1 + psi[r1 + 1] * wx2;
    const a2 = psi[r2 - 1] * wx0 + psi[r2] * wx1 + psi[r2 + 1] * wx2;
    const b0 = psi[r0 - 1] * dx0 + psi[r0] * dx1 + psi[r0 + 1] * dx2;
    const b1 = psi[r1 - 1] * dx0 + psi[r1] * dx1 + psi[r1 + 1] * dx2;
    const b2 = psi[r2 - 1] * dx0 + psi[r2] * dx1 + psi[r2 + 1] * dx2;
    at[0] = (a0 * dy0 + a1 * dy1 + a2 * dy2) * this.gain;
    at[1] = -(b0 * wy0 + b1 * wy1 + b2 * wy2) * this.gain;
  }

  /** Gradient noise in three dimensions, about −1…1 (Perlin’s improved noise, written here). Makes an array: not for frames. */
  noise(x: number, y: number, z: number): number {
    const one = new Float32Array(1);
    this.point[0] = x;
    this.point[1] = y;
    this.point[2] = z;
    this.add(one, 0, 1);
    return one[0];
  }

  /**
   * Adds noise at `point` (one octave, or two) to `into[index]`. The place comes in an array and nothing is returned:
   * fractions passed to or from a call that isn't merged into its caller would each be a new object.
   */
  private add(into: Float32Array, index: number, octaves: number): void {
    const { perm, point } = this;
    const x0 = point[0];
    const y0 = point[1];
    const z0 = point[2];
    for (let octave = 0; octave < octaves; octave += 1) {
      const weight = octave === 0 ? 1 : 0.45;
      let x = octave === 0 ? x0 : x0 * 2.1 + 5.2;
      let y = octave === 0 ? y0 : y0 * 2.1 + 1.3;
      let z = octave === 0 ? z0 : z0 * 1.7 + 3.1;
      const fx = Math.floor(x);
      const fy = Math.floor(y);
      const fz = Math.floor(z);
      const X = fx & 255;
      const Y = fy & 255;
      const Z = fz & 255;
      x -= fx;
      y -= fy;
      z -= fz;
      const u = fade(x);
      const v = fade(y);
      const w = fade(z);
      const A = perm[X] + Y;
      const AA = perm[A] + Z;
      const AB = perm[A + 1] + Z;
      const B = perm[X + 1] + Y;
      const BA = perm[B] + Z;
      const BB = perm[B + 1] + Z;
      into[index] +=
        weight *
        lerp(
          w,
          lerp(v, lerp(u, grad(perm[AA], x, y, z), grad(perm[BA], x - 1, y, z)), lerp(u, grad(perm[AB], x, y - 1, z), grad(perm[BB], x - 1, y - 1, z))),
          lerp(v, lerp(u, grad(perm[AA + 1], x, y, z - 1), grad(perm[BA + 1], x - 1, y, z - 1)), lerp(u, grad(perm[AB + 1], x, y - 1, z - 1), grad(perm[BB + 1], x - 1, y - 1, z - 1))),
        );
    }
  }
}

const fade = (t: number) => t * t * t * (t * (t * 6 - 15) + 10);
const lerp = (t: number, a: number, b: number) => a + t * (b - a);
function grad(hash: number, x: number, y: number, z: number): number {
  const h = hash & 15;
  const u = h < 8 ? x : y;
  const v = h < 4 ? y : h === 12 || h === 14 ? x : z;
  return (h & 1 ? -u : u) + (h & 2 ? -v : v);
}
