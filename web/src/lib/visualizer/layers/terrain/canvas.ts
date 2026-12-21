/**
 * The landscape without WebGL: the same land seen through the same camera, as rows from far to near. Each row covers
 * what lies behind it, so the ridges stand out as lines; the sky is a gradient with the sun, fog a fade into the
 * horizon's color.
 */
import { glide } from "../../analysis/features";
import { memo, project, renew } from "../../render/gl3d/math";
import type { LayerEnv, LayerInstance, Size, UpdateContext } from "../../render/types";
import { segmentsFor } from "../../render/gl3d/mesh";
import { DEPTH, History, landShape } from "./land";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

const FOG_STEPS = 12;

export class Land2d implements LayerInstance {
  target = { scale: 1 };
  private readonly history = new History();
  private ctx: UpdateContext | null = null;
  private shift: number;
  private cols = 0;
  private rows = 0;
  private detail = -1;
  private xs = new Float32Array(0);
  private ys = new Float32Array(0);
  private ws = new Float32Array(0);
  private hs = new Float32Array(0);
  /** Heights of the land by row, kept while the row is on screen: a new row each step, not every row each frame. */
  private shape = new Float32Array(0);
  private shapeRow = new Float64Array(0);
  private readonly shapeFor = memo();
  private readonly point = new Float32Array(3);
  private glowLevel = 0;
  private colorsFor = -1;
  private readonly fogs: string[] = [];
  private readonly rgba = new Float32Array(4);
  private readonly mix = new Float32Array(8);
  /** Gradients made once in their own coordinates and moved into place, so a frame makes none. */
  private skyFill: CanvasGradient | null = null;
  private discFill: CanvasGradient | null = null;
  private readonly fillsFor = memo();

  constructor(private readonly env: LayerEnv<P>) {
    this.shift = env.seed * 400;
  }

  update(ctx: UpdateContext): void {
    this.ctx = ctx;
    const { params } = this.env;
    this.shift += ctx.dt * params.num("speed") * 4 * Math.min(1, ctx.motion);
    if (ctx.quality.detail3d !== this.detail) {
      this.detail = ctx.quality.detail3d;
      this.cols = segmentsFor(this.detail, 40, 72);
      this.rows = segmentsFor(this.detail, 30, 56);
      this.history.step = DEPTH / this.rows;
      const n = (this.cols + 1) * (this.rows + 1);
      this.xs = new Float32Array(n);
      this.ys = new Float32Array(n);
      this.ws = new Float32Array(n);
      this.hs = new Float32Array(n);
      this.shape = new Float32Array(n);
      this.shapeRow = new Float64Array(this.rows + 1).fill(Number.NaN);
    }
    this.target.scale = ctx.quality.scale < 0.7 ? 0.75 : 1;
    const f = ctx.frame;
    this.glowLevel += (f.treble * 0.6 + f.energy * 0.4 - this.glowLevel) * glide(ctx.dt, 0.3);
    if (ctx.space) this.history.advance(Math.floor((ctx.space.travel + this.shift) / this.history.step) - 2 + this.rows, f, ctx.dt);
  }

  draw2d(c: CanvasRenderingContext2D, size: Size): void {
    const space = this.ctx?.space;
    if (!space) return;
    const { params } = this.env;
    const { width: W, height: H } = size;
    const sky = params.gradient("sky");
    const colors = params.gradient("colors");
    const style = params.str("style");
    this.palette(sky.version + colors.version * 1000 + (style === "land" ? 0.5 : 0));

    // Sky: the horizon is where a far point straight ahead lands.
    const m = space.viewProjection;
    const e = space.eye;
    project(this.point, m, e[0] + space.forward[0] * 200, e[1], e[2] + space.forward[2] * 200);
    const horizon = (0.5 - this.point[1] * 0.5) * H;
    if (renew(this.fillsFor, sky.version, colors.version, H) || !this.skyFill || !this.discFill) {
      this.skyFill = c.createLinearGradient(0, 0, 0, -H * 0.55);
      this.skyFill.addColorStop(0, sky.css(0));
      this.skyFill.addColorStop(1, sky.css(1));
      this.discFill = c.createLinearGradient(0, -1, 0, 1);
      this.discFill.addColorStop(0, colors.css(1));
      this.discFill.addColorStop(1, colors.css(0.45));
    }
    c.save();
    c.translate(0, horizon);
    c.fillStyle = this.skyFill;
    c.fillRect(0, -horizon, W, H);
    c.restore();
    const sun = params.num("sun");
    if (sun > 0) {
      const w = project(this.point, m, e[0], e[1] + 200 * Math.tan((5 * Math.PI) / 180), e[2] - 200);
      if (w > 0) {
        const r = H * (0.05 + 0.16 * sun) * 0.9;
        const x = (this.point[0] * 0.5 + 0.5) * W;
        const y = (0.5 - this.point[1] * 0.5) * H;
        c.save();
        c.translate(x, y);
        c.scale(r, r);
        c.fillStyle = this.discFill;
        c.beginPath();
        c.arc(0, 0, 1, 0, Math.PI * 2);
        c.fill();
        c.restore();
        if (style === "lines") {
          // Stripes through its lower half, in the sky's colors, as in the WebGL version.
          c.save();
          c.translate(0, horizon);
          c.fillStyle = this.skyFill;
          for (let k = 0; k < 4; k += 1) {
            const top = y + r * (0.12 + k * 0.22);
            c.fillRect(x - r, top - horizon, r * 2, r * (0.025 + k * 0.025));
          }
          c.restore();
        }
      }
    }

    // The land, as points on screen.
    const { cols, rows, xs, ys, ws, hs, history } = this;
    const step = history.step;
    const along = space.travel + this.shift;
    const first = Math.floor(along / step) - 2;
    const dx = 160 / cols;
    const x0 = Math.round(e[0] / dx) * dx;
    const mountains = params.num("mountains");
    const music = params.num("music");
    const level = params.num("water") > 0 ? params.num("water") * 2.6 - 0.4 : -99;
    if (renew(this.shapeFor, mountains, music, x0, cols)) this.shapeRow.fill(Number.NaN);
    const { shape, shapeRow } = this;
    for (let j = 0; j <= rows; j += 1) {
      const r = first + j;
      const w = r * step;
      // Each row of land has its own slot, by its number, for as long as it is on screen.
      const slot = ((r % (rows + 1)) + rows + 1) % (rows + 1);
      const at = slot * (cols + 1);
      if (shapeRow[slot] !== r) {
        shapeRow[slot] = r;
        for (let i = 0; i <= cols; i += 1) shape[at + i] = landShape(x0 + (i - cols / 2) * dx, w, step, mountains, music, history);
      }
      for (let i = 0; i <= cols; i += 1) {
        const k = j * (cols + 1) + i;
        const x = x0 + (i - cols / 2) * dx;
        const h = Math.max(level, shape[at + i]);
        const depth = project(this.point, m, x, h, this.shift - w);
        xs[k] = (this.point[0] * 0.5 + 0.5) * W;
        ys[k] = depth > 0.05 ? (0.5 - this.point[1] * 0.5) * H : Number.NaN;
        ws[k] = depth;
        hs[k] = h;
      }
    }
    const lineWidth = Math.max(1, size.ratio * (0.8 + params.num("glow") * 1.6));
    const tall = Math.max(0.5, 7 * mountains + 1.5);
    c.lineJoin = "round";
    for (let j = rows; j >= 0; j -= 1) {
      const row = j * (cols + 1);
      const fog = Math.min(1, Math.max(0, (ws[row + (cols >> 1)] - 6) / (DEPTH * 0.85)));
      if (!(ys[row + (cols >> 1)] === ys[row + (cols >> 1)])) continue;
      c.beginPath();
      let started = false;
      for (let i = 0; i <= cols; i += 1) {
        const y = ys[row + i];
        if (!(y === y)) continue;
        if (!started) c.moveTo(xs[row + i], y);
        else c.lineTo(xs[row + i], y);
        started = true;
      }
      if (!started) continue;
      c.lineTo(xs[row + cols], H + 10);
      c.lineTo(xs[row], H + 10);
      c.closePath();
      c.fillStyle = this.fogs[Math.min(FOG_STEPS - 1, Math.floor(fog * FOG_STEPS))];
      c.fill();
      if (style === "land") continue;
      const fade = 1 - fog;
      if (style === "points") {
        c.globalAlpha = fade;
        for (let i = 0; i <= cols; i += 1) {
          const y = ys[row + i];
          if (!(y === y)) continue;
          c.fillStyle = colors.css(Math.min(1, hs[row + i] / tall));
          c.fillRect(xs[row + i] - lineWidth, y - lineWidth, lineWidth * 2, lineWidth * 2);
        }
        c.globalAlpha = 1;
        continue;
      }
      c.globalAlpha = fade * (0.75 + 0.25 * this.glowLevel);
      c.strokeStyle = colors.css(Math.min(1, hs[row + (cols >> 1)] / tall + 0.25));
      c.lineWidth = lineWidth;
      c.beginPath();
      started = false;
      for (let i = 0; i <= cols; i += 1) {
        const y = ys[row + i];
        if (!(y === y)) continue;
        if (!started) c.moveTo(xs[row + i], y);
        else c.lineTo(xs[row + i], y);
        started = true;
      }
      // Lines across, toward the next row back.
      if (j < rows) {
        const back = row + cols + 1;
        for (let i = 0; i <= cols; i += 1) {
          const y0 = ys[row + i];
          const y1 = ys[back + i];
          if (!(y0 === y0) || !(y1 === y1)) continue;
          c.moveTo(xs[row + i], y0);
          c.lineTo(xs[back + i], y1);
        }
      }
      c.stroke();
      c.globalAlpha = 1;
    }
  }

  /** Ground colors from near (dark) to far (the horizon's), made again when the colors change. */
  private palette(version: number): void {
    if (version === this.colorsFor && this.fogs.length) return;
    this.colorsFor = version;
    const { params } = this.env;
    const ground = this.mix;
    params.gradient("sky").at(0, this.rgba);
    const style = params.str("style");
    params.gradient("colors").at(0.2, ground.subarray(4));
    const bg = this.env.palette.background;
    this.fogs.length = 0;
    for (let i = 0; i < FOG_STEPS; i += 1) {
      const t = i / (FOG_STEPS - 1);
      const near = style === "land" ? 0.85 : 0.06;
      for (let k = 0; k < 3; k += 1) {
        const base = bg[k] * (1 - near) + ground[4 + k] * near;
        ground[k] = base + (this.rgba[k] - base) * t * 0.9;
      }
      this.fogs.push(`rgb(${Math.round(ground[0] * 255)},${Math.round(ground[1] * 255)},${Math.round(ground[2] * 255)})`);
    }
  }

  dispose(): void {
    this.ctx = null;
  }
}
