/**
 * The specks without WebGL: at most 1500, placed by the same cloudAt, added as light. Small ones are squares, larger
 * ones a dot with a faint halo. Drawn color by color (16 steps of the gradient), so the color is set 16 times a
 * frame rather than once a speck.
 */
import { glide } from "../../analysis/features";
import { hash2, project } from "../../render/gl3d/math";
import type { LayerEnv, LayerInstance, Size, UpdateContext } from "../../render/types";
import { bandOf, cloudAt, colorOf, SHAPES } from "./cloud";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

const MOST = 1500;
const BANDS = 16;
const STEPS = 15;

export class Particles2d implements LayerInstance {
  target = { scale: 1 };
  private ctx: UpdateContext | null = null;
  private clock: number;
  private breathe = 0;
  private readonly bands = new Float32Array(BANDS);
  private readonly band = new Float32Array(MOST);
  private readonly hue = new Float32Array(MOST);
  private hueShape = -1;
  /** The specks in the order of their color. */
  private readonly order = new Uint16Array(MOST);
  private readonly grain = new Float32Array(MOST);
  private readonly blink = new Float32Array(MOST * 2);
  private readonly at = new Float32Array(4);
  private readonly point = new Float32Array(3);

  constructor(private readonly env: LayerEnv<P>) {
    this.clock = env.seed * 100;
    for (let i = 0; i < MOST; i += 1) {
      this.band[i] = bandOf(i);
      this.grain[i] = 0.5 + hash2(i, 7);
      this.blink[i * 2] = 1.5 + hash2(i, 3) * 3;
      this.blink[i * 2 + 1] = hash2(i, 1) * 50;
    }
  }

  update(ctx: UpdateContext): void {
    this.ctx = ctx;
    const { params } = this.env;
    this.clock += ctx.dt * params.num("speed") * Math.min(1, ctx.motion);
    const f = ctx.frame;
    const live = f.basis !== "none" && f.hasSpectrum;
    for (let i = 0; i < BANDS; i += 1) {
      const value = live ? (f.bands[Math.min(f.bands.length - 1, Math.floor((i / BANDS) * f.bands.length))] ?? 0) : 0;
      this.bands[i] += (value - this.bands[i]) * glide(ctx.dt, value > this.bands[i] ? 0.06 : 0.3);
    }
    this.breathe += ((f.basis !== "none" ? f.bass : 0) - this.breathe) * glide(ctx.dt, 0.25);
    this.target.scale = ctx.quality.scale < 0.7 ? 0.75 : 1;
  }

  draw2d(c: CanvasRenderingContext2D, size: Size): void {
    const ctx = this.ctx;
    const space = ctx?.space;
    if (!ctx || !space) return;
    const { params } = this.env;
    const { width: W, height: H } = size;
    const n = Math.max(0, Math.min(params.num("count"), Math.floor(ctx.quality.particles * 0.5), MOST));
    const shape = Math.max(0, SHAPES.indexOf(params.str("shape") as (typeof SHAPES)[number]));
    if (shape !== this.hueShape) {
      this.hueShape = shape;
      for (let i = 0; i < MOST; i += 1) {
        this.hue[i] = Math.round(colorOf(i, shape) * STEPS) / STEPS;
        this.order[i] = i;
      }
      // Once per shape: a sort that needs no function.
      const { order, hue } = this;
      for (let i = 1; i < MOST; i += 1) {
        const at = order[i];
        let j = i - 1;
        while (j >= 0 && hue[order[j]] > hue[at]) {
          order[j + 1] = order[j];
          j -= 1;
        }
        order[j + 1] = at;
      }
    }
    const spread = params.num("spread");
    const react = params.num("react");
    const twinkle = params.num("twinkle") * Math.min(1, ctx.motion);
    const bright = params.num("brightness");
    const lens = H / 2 / Math.tan((space.fov * Math.PI) / 360);
    const base = params.num("size") * 0.036;
    const colors = params.gradient("colors");
    const m = space.viewProjection;
    c.globalCompositeOperation = "lighter";
    let color = -1;
    for (let o = 0; o < MOST; o += 1) {
      const i = this.order[o];
      if (i >= n) continue;
      cloudAt(this.at, i, this.clock, shape, spread, this.breathe * react, space.eye);
      const fade = this.at[3];
      if (fade <= 0.01) continue;
      const w = project(this.point, m, this.at[0], this.at[1], this.at[2]);
      if (w <= 0.3) continue;
      const x = (this.point[0] * 0.5 + 0.5) * W;
      const y = (0.5 - this.point[1] * 0.5) * H;
      if (x < -20 || y < -20 || x > W + 20 || y > H + 20) continue;
      const b = this.band[i] * 0.85 * (BANDS - 1);
      const k = Math.floor(b);
      const heard = (this.bands[k] + (this.bands[Math.min(k + 1, BANDS - 1)] - this.bands[k]) * (b - k)) * react;
      const pixels = (base * this.grain[i] * (1 + heard * 1.4) * lens) / w;
      const faint = Math.min(1, pixels / 1.2);
      const blink = 1 - twinkle * 0.65 * (0.5 + 0.5 * Math.sin(ctx.time * this.blink[i * 2] + this.blink[i * 2 + 1]));
      const alpha = Math.min(1, fade * faint * faint * blink * bright * (0.55 + heard * 1.3) * Math.min(1, (w - 0.3) / 0.9));
      if (alpha <= 0.01) continue;
      if (this.hue[i] !== color) {
        color = this.hue[i];
        c.fillStyle = colors.css(color);
      }
      c.globalAlpha = alpha;
      const r = Math.max(0.6, pixels * 0.5);
      if (r < 1.5) c.fillRect(x - r, y - r, r * 2, r * 2);
      else {
        c.beginPath();
        c.arc(x, y, r * 0.55, 0, Math.PI * 2);
        c.fill();
        c.globalAlpha = alpha * 0.3;
        c.beginPath();
        c.arc(x, y, r, 0, Math.PI * 2);
        c.fill();
      }
    }
    c.globalAlpha = 1;
    c.globalCompositeOperation = "source-over";
  }

  dispose(): void {
    this.ctx = null;
  }
}
