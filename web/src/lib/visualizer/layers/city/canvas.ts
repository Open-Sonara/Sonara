/**
 * The city without WebGL: the same towers through the same camera, drawn from far to near so that nearer ones cover
 * what is behind them. Windows are dots on the faces that are large enough to have them; far towers are a lit haze.
 */
import { glide } from "../../analysis/features";
import { memo, project, renew } from "../../render/gl3d/math";
import { segmentsFor } from "../../render/gl3d/mesh";
import type { LayerEnv, LayerInstance, Size, UpdateContext } from "../../render/types";
import { BEHIND, hash, LOT, towerAt, type Tower } from "./plan";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

/** Corners of a box: x, y, z signs. */
const CORNERS = [-1, 0, -1, 1, 0, -1, 1, 0, 1, -1, 0, 1, -1, 1, -1, 1, 1, -1, 1, 1, 1, -1, 1, 1];
/** Faces as corner indices (outside counter-clockwise) and their normal's x, z. */
const FACES = [
  [3, 2, 6, 7, 0, 1],
  [1, 0, 4, 5, 0, -1],
  [2, 1, 5, 6, 1, 0],
  [0, 3, 7, 4, -1, 0],
];
const WINDOW_BUDGET = 3000;
const FOG_STEPS = 10;
const SIDES = [-1, 1] as const;

export class City2d implements LayerInstance {
  target = { scale: 1 };
  private ctx: UpdateContext | null = null;
  private readonly tower: Tower = { x: 0, z: 0, width: 0, depth: 0, height: 0, band: 0, lit: 0, hue: 0, neon: false };
  private readonly screen = new Float32Array(16);
  private readonly depth = new Float32Array(8);
  private readonly point = new Float32Array(3);
  private readonly bands = new Float32Array(32);
  private stream: number;
  private bg = "#000";
  private bgFor = -1;
  /** Facades from near to lost in the fog, made again when the colors change; the sky's gradient, made once. */
  private readonly fogs: string[] = [];
  private skyFill: CanvasGradient | null = null;
  private readonly fillsFor = memo();
  private readonly rgba = new Float32Array(4);

  constructor(private readonly env: LayerEnv<P>) {
    this.stream = env.seed * 100;
  }

  update(ctx: UpdateContext): void {
    this.ctx = ctx;
    this.stream += ctx.dt;
    const f = ctx.frame;
    const live = f.hasSpectrum && f.basis !== "none";
    for (let i = 0; i < 32; i += 1) {
      const value = live ? f.bands[i] ?? 0 : 0;
      this.bands[i] += (value - this.bands[i]) * glide(ctx.dt, value > this.bands[i] ? 0.18 : 0.7);
    }
    this.target.scale = ctx.quality.scale < 0.7 ? 0.75 : 1;
  }

  draw2d(c: CanvasRenderingContext2D, size: Size): void {
    const space = this.ctx?.space;
    if (!space) return;
    const { params, palette } = this.env;
    const { width: W, height: H } = size;
    const m = space.viewProjection;
    const e = space.eye;
    const sky = params.gradient("sky");
    const colors = params.gradient("colors");
    project(this.point, m, e[0] + space.forward[0] * 300, 0, e[2] + space.forward[2] * 300);
    const horizon = (0.5 - this.point[1] * 0.5) * H;
    if (renew(this.fillsFor, sky.version, palette.version, H) || !this.skyFill) {
      this.skyFill = c.createLinearGradient(0, 0, 0, -H * 0.4);
      this.skyFill.addColorStop(0, sky.css(0));
      this.skyFill.addColorStop(1, sky.css(1));
      this.fogColors();
    }
    c.save();
    c.translate(0, horizon);
    c.fillStyle = this.skyFill;
    c.fillRect(0, -horizon, W, H);
    c.restore();
    if (this.bgFor !== palette.version) {
      const b = palette.background;
      this.bgFor = palette.version;
      this.bg = `rgb(${Math.round(b[0] * 255)},${Math.round(b[1] * 255)},${Math.round(b[2] * 255)})`;
    }
    c.fillStyle = this.bg;
    c.fillRect(0, horizon, W, H - horizon);

    const detail = this.ctx!.quality.detail3d;
    const columns = segmentsFor(detail, 3, 5);
    const lots = segmentsFor(detail, 12, 20);
    const first = Math.floor(-e[2] / LOT) - BEHIND;
    const height = params.num("height");
    const lit = params.num("lit");
    const music = params.num("music");
    const neon = params.num("neon");
    const fogAmount = 0.004 + 0.03 * params.num("fog");
    let budget = WINDOW_BUDGET;
    const t = this.tower;
    for (let j = lots + BEHIND - 1; j >= 0; j -= 1) {
      const lot = first + j;
      for (let k = columns; k >= 1; k -= 1)
        for (let s = 0; s < 2; s += 1) {
          const side = SIDES[s];
          towerAt(t, side * k, lot, columns, this.env.seed, height);
          if (t.height <= 0) continue;
          const dist = Math.hypot(t.x - e[0], t.z - e[2]);
          const fog = Math.min(0.97, 1 - Math.exp(-Math.max(0, dist - 8) * fogAmount));
          if (fog > 0.95) continue;
          if (!this.corners(t, W, H)) continue;
          c.globalAlpha = 1;
          const level = this.bands[Math.min(31, Math.floor(t.band * 0.75 * 32))];
          const bright = 0.55 + music * level * 2.4;
          for (let f = 0; f < FACES.length; f += 1) {
            const face = FACES[f];
            const ax = this.screen[face[0] * 2], ay = this.screen[face[0] * 2 + 1];
            const bx = this.screen[face[1] * 2], by = this.screen[face[1] * 2 + 1];
            const cx = this.screen[face[2] * 2], cy = this.screen[face[2] * 2 + 1];
            const dx = this.screen[face[3] * 2], dy = this.screen[face[3] * 2 + 1];
            // Facing away on screen: not drawn.
            if ((bx - ax) * (cy - ay) - (by - ay) * (cx - ax) >= 0) continue;
            // Opaque, its color going into the fog's: nothing behind it shows through.
            c.fillStyle = this.fogs[Math.min(FOG_STEPS - 1, Math.floor((fog / 0.95) * FOG_STEPS))];
            c.globalAlpha = 1;
            c.beginPath();
            c.moveTo(ax, ay);
            c.lineTo(bx, by);
            c.lineTo(cx, cy);
            c.lineTo(dx, dy);
            c.closePath();
            c.fill();
            const area = Math.abs((cx - ax) * (dy - by) - (dx - bx) * (cy - ay)) / 2;
            const rows = Math.min(28, Math.floor(t.height / 0.82));
            const cols = Math.min(10, Math.floor((face[4] ? t.depth : t.width) / 0.62));
            c.fillStyle = params.css("windows");
            const dot = Math.sqrt(area / Math.max(1, rows * cols)) * 0.38;
            // Windows one by one on the nearest towers where they are large enough to see, a lit haze elsewhere.
            if (dot >= 2.5 && j < BEHIND + 7 && budget > 0) {
              for (let r = 0; r < rows && budget > 0; r += 1)
                for (let q = 0; q < cols; q += 1) {
                  if (hash(r + t.band * 97, q + t.hue * 53 + face[4] * 3 + face[5]) > lit * t.lit) continue;
                  const u = (q + 0.5) / cols;
                  const v = (r + 0.5) / rows;
                  // Along the bottom edge, then up: close enough at this size.
                  const x = ax + (bx - ax) * u + (dx - ax) * v;
                  const y = ay + (by - ay) * u + (dy - ay) * v;
                  c.globalAlpha = (1 - fog) * Math.min(1, bright * 0.7);
                  c.fillRect(x - dot / 2, y - dot / 2, dot, dot);
                  budget -= 1;
                }
            } else {
              c.globalAlpha = (1 - fog) * lit * t.lit * 0.25 * bright;
              c.fill();
            }
            c.globalAlpha = 1 - fog;
            if (t.neon && neon > 0) {
              c.strokeStyle = colors.css(t.hue);
              c.lineWidth = Math.max(1, size.ratio * 1.5);
              c.globalAlpha = (1 - fog) * neon;
              c.beginPath();
              c.moveTo(dx, dy);
              c.lineTo(ax, ay);
              c.moveTo(cx, cy);
              c.lineTo(bx, by);
              c.moveTo(dx, dy);
              c.lineTo(cx, cy);
              c.stroke();
            }
          }
        }
    }
    c.globalAlpha = 1;
    this.traffic(c, W, H, m, space.travel);
    this.rain(c, W, H);
  }

  /** Streaks falling across the picture, all at once in one path. */
  private rain(c: CanvasRenderingContext2D, W: number, H: number): void {
    const rain = this.env.params.num("rain");
    const count = Math.round(160 * rain);
    if (count <= 0) return;
    const long = H * 0.045;
    c.strokeStyle = "#c8dcff";
    c.globalAlpha = 0.22 + 0.15 * rain;
    c.lineWidth = Math.max(1, H / 900);
    c.beginPath();
    for (let i = 0; i < count; i += 1) {
      const x = hash(i, 1.3) * (W + long) - long * 0.3;
      const fall = H * (1.1 + hash(i, 2.7) * 0.6);
      const y = ((hash(i, 4.1) * (H + long) + this.stream * fall) % (H + long)) - long;
      c.moveTo(x, y);
      c.lineTo(x - long * 0.12, y + long * (0.6 + hash(i, 5.9) * 0.4));
    }
    c.stroke();
    c.globalAlpha = 1;
  }

  private fogColors(): void {
    const { params, palette } = this.env;
    const bg = palette.background;
    params.gradient("sky").at(0, this.rgba);
    this.fogs.length = 0;
    for (let i = 0; i < FOG_STEPS; i += 1) {
      const k = i / (FOG_STEPS - 1);
      const mix = (j: number) => {
        const wall = bg[j] * 0.7 + 0.035;
        const fog = this.rgba[j] * 0.55 + bg[j] * 0.45;
        return Math.round((wall + (fog - wall) * k) * 255);
      };
      this.fogs.push(`rgb(${mix(0)},${mix(1)},${mix(2)})`);
    }
  }

  /** Projects the tower's corners; false when part of it is behind the camera. */
  private corners(t: Tower, W: number, H: number): boolean {
    const m = this.ctx!.space!.viewProjection;
    for (let i = 0; i < 8; i += 1) {
      const w = project(this.point, m, t.x + CORNERS[i * 3] * t.width * 0.5, CORNERS[i * 3 + 1] * t.height, t.z + CORNERS[i * 3 + 2] * t.depth * 0.5);
      if (w < 0.1) return false;
      this.depth[i] = w;
      this.screen[i * 2] = (this.point[0] * 0.5 + 0.5) * W;
      this.screen[i * 2 + 1] = (0.5 - this.point[1] * 0.5) * H;
    }
    return true;
  }

  private traffic(c: CanvasRenderingContext2D, W: number, H: number, m: Float32Array, travel: number): void {
    const count = Math.round(80 * this.env.params.num("traffic"));
    const tail = this.env.params.gradient("colors").css(0);
    for (let i = 0; i < count; i += 1) {
      const lane = i % 4;
      const toward = lane < 2;
      const x = toward ? -(1 + lane * 1.3) : 1 + (lane - 2) * 1.3;
      const speed = 6 + 7 * hash(i, 3.1);
      const at = hash(i, 7.7) * 180 + (toward ? 1 : -1) * speed * this.stream;
      const edge = -travel + 20;
      const z = edge - (((edge - at) % 180) + 180) % 180;
      const w = project(this.point, m, x, 0.55, z);
      if (w < 0.3) continue;
      const r = Math.max(1, (H * 0.05) / w);
      c.fillStyle = toward ? "#fff0d8" : tail;
      c.globalAlpha = Math.max(0, 1 - w / 120);
      c.beginPath();
      c.arc((this.point[0] * 0.5 + 0.5) * W, (0.5 - this.point[1] * 0.5) * H, r, 0, Math.PI * 2);
      c.fill();
    }
    c.globalAlpha = 1;
  }

  dispose(): void {
    this.ctx = null;
  }
}
