/**
 * Where each solid is, how large, how turned, and how much the music moves it: worked out once per frame on the
 * processor (at most 200), the same for WebGL and Canvas 2D. Per solid, 12 numbers: x, y, z, scale · yaw, pitch, roll,
 * stretch upward · color (0–1), level (0–1), seed, 1 for the one in the middle. Shapes are about 1 across at scale 1.
 */
import { glide } from "../../analysis/features";
import type { AnalysisFrame } from "../../analysis/frame";

export const STRIDE = 12;
export const MAX_SOLIDS = 200;
/** World units of the arrangement's reach at size 1. */
export const REACH = 2.6;

const GOLDEN = Math.PI * (3 - Math.sqrt(5));
const part = (x: number) => x - Math.floor(x);
const random = (n: number) => part(Math.sin(n * 91.345 + 3.17) * 47453.5453);

export interface Arrangement {
  kind: string;
  count: number;
  size: number;
  react: string;
  amount: number;
  spin: number;
  /** One large solid in the middle of a ring, ball or spiral. */
  middle?: boolean;
}

export class Solids {
  readonly levels = new Float32Array(MAX_SOLIDS);
  count = 0;
  /** How far the whole arrangement has turned. */
  turn = 0;
  /** Lowest point the solids can reach with the music at its loudest, for a floor that stays put. */
  bottom = 0;
  /** How far out they can reach on the ground. */
  spread = 1;

  /** `data` may be the instance buffer's own array, so nothing is copied. */
  constructor(
    private readonly seed: number,
    readonly data: Float32Array = new Float32Array(MAX_SOLIDS * STRIDE),
  ) {}

  update(a: Arrangement, frame: AnalysisFrame, dt: number, time: number): void {
    const single = a.kind === "single";
    const extra = a.middle && !single && a.kind !== "grid" ? 1 : 0;
    const n = single ? 1 : Math.max(2, Math.min(MAX_SOLIDS - extra, Math.round(a.count)));
    this.count = n + extra;
    this.turn += dt * a.spin * 0.25;
    const live = frame.basis !== "none";
    const bands = frame.bands;
    const wave = frame.waveform;
    const reach = REACH * a.size;
    const side = Math.ceil(Math.sqrt(n));
    for (let i = 0; i < this.count; i += 1) {
      const core = single || i >= n;
      // Colors run once along a line or spiral, and there and back around a ring, so no two neighbours clash.
      const t = core ? 0.5 : a.kind === "ring" ? 1 - Math.abs((i / n) * 2 - 1) : i / (n - 1);
      // What the music does to this one, slowly enough that nothing blinks.
      let heard = 0;
      if (core) heard = !live || a.react === "none" ? 0 : a.react === "waveform" ? frame.rms * 2.5 : Math.max(frame.bass, frame.mid * 0.8);
      else if (live && a.react === "spectrum" && frame.hasSpectrum) heard = bands[Math.min(bands.length - 1, Math.floor(t * 0.8 * bands.length))] ?? 0;
      else if (live && a.react === "waveform" && frame.hasWaveform && wave.length) heard = Math.abs(wave[Math.min(wave.length - 1, Math.floor(t * (wave.length - 1)))]) * 1.6;
      const level = (this.levels[i] += (Math.min(1, heard) - this.levels[i]) * glide(dt, heard > this.levels[i] ? 0.08 : 0.35));
      const push = level * a.amount;
      let x = 0;
      let y = 0;
      let z = 0;
      let scale = 1;
      if (core) {
        scale = reach * (single ? 0.62 : 0.5) * (1 + push * 0.25);
      } else if (a.kind === "ring") {
        const angle = (i / n) * Math.PI * 2 + this.turn;
        const r = reach * (1 + push * 0.18);
        x = Math.cos(angle) * r;
        z = Math.sin(angle) * r;
        scale = ((reach * 2.4) / n) * (0.7 + push * 1.3);
      } else if (a.kind === "sphere") {
        const yy = 1 - (i / (n - 1)) * 2;
        const r = Math.sqrt(Math.max(0, 1 - yy * yy));
        const angle = i * GOLDEN + this.turn;
        const out = reach * (1 + push * 0.3);
        x = Math.cos(angle) * r * out;
        y = yy * out;
        z = Math.sin(angle) * r * out;
        scale = ((reach * 3.2) / Math.sqrt(n * 4)) * (0.6 + push * 1.2);
      } else if (a.kind === "helix") {
        const angle = i * 0.55 + this.turn * 2;
        const r = reach * 0.75 * (1 + push * 0.25);
        x = Math.cos(angle) * r;
        z = Math.sin(angle) * r;
        y = (t - 0.5) * reach * 2.2;
        scale = ((reach * 3) / Math.sqrt(n * 3)) * (0.6 + push * 1.2);
      } else {
        const col = i % side;
        const row = Math.floor(i / side);
        const gap = (reach * 2.2) / side;
        x = (col - (side - 1) / 2) * gap;
        z = (row - (side - 1) / 2) * gap;
        // Columns grow up with their band: a spectrum one can walk around.
        scale = gap * 0.62;
        y = scale * 0.5 * (1 + push * 3);
      }
      const seed = random(i + this.seed * 100);
      const o = i * STRIDE;
      const d = this.data;
      d[o] = x;
      d[o + 1] = y;
      d[o + 2] = z;
      d[o + 3] = scale;
      d[o + 4] = (time * a.spin * (0.4 + seed) + seed * 6.28) % 6.2832;
      d[o + 5] = core ? time * a.spin * 0.13 : seed * 3.1;
      d[o + 6] = a.kind === "grid" ? 0 : time * a.spin * 0.21 * (seed - 0.5);
      d[o + 7] = a.kind === "grid" ? 1 + push * 3 : 1;
      d[o + 8] = t;
      d[o + 9] = level;
      d[o + 10] = seed;
      // The one whose surface the music may move.
      d[o + 11] = core ? 1 : 0;
    }
    this.reach(a.kind, n, reach);
    if (extra) this.bottom = Math.min(this.bottom, -reach * 0.5 * 1.25 * 0.87 * 1.2);
  }

  /** `bottom` and `spread` with everything pushed out as far as it goes (amount 1), corners of turned boxes included. */
  private reach(kind: string, n: number, reach: number): void {
    const corner = 0.87;
    let bottom = 0;
    let spread = 0;
    if (kind === "single") {
      const s = reach * 0.62 * 1.25;
      bottom = -s * corner * 1.2;
      spread = s * corner;
    } else if (kind === "ring") {
      const s = ((reach * 2.4) / n) * 2;
      bottom = -s * corner;
      spread = reach * 1.18 + s * corner;
    } else if (kind === "sphere" || kind === "helix") {
      const out = kind === "sphere" ? reach * 1.3 : reach * 1.1;
      const s = ((reach * 3.2) / Math.sqrt(n * 3)) * 1.8;
      bottom = -out - s * corner;
      spread = (kind === "sphere" ? out : reach * 0.94) + s * corner;
    } else {
      spread = reach * 1.1 * Math.SQRT2;
    }
    this.bottom = bottom;
    this.spread = Math.max(0.5, spread);
  }
}
