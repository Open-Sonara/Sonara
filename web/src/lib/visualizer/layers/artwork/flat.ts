/** The cover on a 2D canvas: the same scene without space; the disc and its light are drawn once and then only turned. */
import type { LayerEnv, Size } from "../../render/types";
import { toCss } from "../../scene/color";
import { drawSquare, softCover, type CoverSource } from "../shared/cover";
import { ease } from "../shared/ink";
import { ARM, edgeAt, PEEK, PIVOT } from "./shape";
import type { PARAMS } from "./spec";
import { RING, type ArtworkState } from "./state";

const TAU = Math.PI * 2;

function canvasOf(size: number): { canvas: HTMLCanvasElement; ctx: CanvasRenderingContext2D | null } {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = Math.max(2, Math.ceil(size));
  return { canvas, ctx: canvas.getContext("2d") };
}

export class FlatArtwork {
  private disc: HTMLCanvasElement | null = null;
  private light: HTMLCanvasElement | null = null;
  private discKey = "";
  private halo: HTMLCanvasElement | null = null;
  private haloOf: CoverSource | null = null;
  private haloKey = "";
  private readonly edge = [0, 0, 0, 0];

  constructor(private readonly env: LayerEnv<typeof PARAMS>) {}

  dispose(): void {
    for (const canvas of [this.disc, this.light, this.halo]) if (canvas) canvas.width = canvas.height = 0;
    this.disc = this.light = this.halo = null;
  }

  draw(ctx: CanvasRenderingContext2D, state: ArtworkState, size: Size): void {
    const { params } = this.env;
    const { now, before, way } = state.cover;
    if (!state.shown || !now) return;
    const half = (state.at.scale * size.height) / 2;
    const { x, y } = state.layout;
    const { style } = state;
    const round = style === "square" ? params.num("rounding") : style === "record" ? 0.015 : 1;
    const glow = params.num("glow") * (0.72 + 0.28 * state.pulse);
    if (glow > 0.01) this.glow(ctx, now, x, y, half, round, glow);
    const ring = params.str("ring");
    if (ring !== "none") this.ring(ctx, state, ring, x, y, half, round);
    if (style === "vinyl" || style === "cd") {
      this.round(ctx, state, before, now, way, x, y, half, style === "cd");
      if (style === "vinyl" && params.bool("arm")) this.arm(ctx, state.arm, x, y, half);
      return;
    }
    if (style === "record" && state.peek > 0.01) this.round(ctx, state, before, now, way < 0.5 ? 0 : 1, x + half * (0.03 + (PEEK - 0.03) * state.peek), y, half * 0.965, false);
    this.square(ctx, state, before, now, style === "record" ? state.sleeve : way, x, y, half, round);
  }

  /** One picture of the light, made again when the cover or the shape changes. */
  private glow(ctx: CanvasRenderingContext2D, now: CoverSource, x: number, y: number, half: number, round: number, amount: number): void {
    const key = String(Math.round(round * 20));
    const reach = 2.1;
    if (!this.halo || this.haloOf !== now || this.haloKey !== key) {
      this.haloOf = now;
      this.haloKey = key;
      const { canvas, ctx: g } = canvasOf(192);
      const soft = softCover(now, 0.6);
      if (g && soft) {
        const s = canvas.width;
        const h = s / 2 / reach;
        g.beginPath();
        g.roundRect(s / 2 - h * 1.12, s / 2 - h * 1.12, h * 2.24, h * 2.24, h * 1.12 * round);
        g.clip();
        g.drawImage(soft.canvas, 0, 0, s, s);
        const { canvas: out, ctx: o } = canvasOf(192);
        if (o) {
          o.filter = "blur(20px) saturate(1.5)";
          o.drawImage(canvas, 0, 0);
          this.halo = out;
        }
      }
    }
    if (!this.halo) return;
    const side = half * 2 * reach;
    ctx.globalAlpha = Math.min(1, amount);
    ctx.imageSmoothingQuality = "high";
    ctx.drawImage(this.halo, x - side / 2, y - side / 2, side, side);
    ctx.globalAlpha = 1;
  }

  private square(ctx: CanvasRenderingContext2D, state: ArtworkState, before: CoverSource | null, now: CoverSource, way: number, x: number, y: number, half: number, round: number): void {
    const { params } = this.env;
    const change = !before || state.cover.gentle ? "fade" : state.change;
    const own = state.style === "square" ? params.num("pieces") : 1;
    if (own > 1 || (change === "pieces" && state.style !== "circle")) return this.pieces(ctx, state, before, now, way, x, y, half, own);
    const t = ease(way);
    const one = (source: CoverSource, cx: number, alpha: number, narrow: number) => {
      if (alpha <= 0.003 || narrow <= 0.01) return;
      ctx.save();
      ctx.globalAlpha = Math.min(1, alpha);
      ctx.translate(cx, y);
      ctx.scale(narrow, 1);
      ctx.beginPath();
      ctx.roundRect(-half, -half, half * 2, half * 2, half * round);
      ctx.clip();
      if (state.style === "circle") ctx.rotate(state.angle);
      ctx.imageSmoothingQuality = "high";
      try {
        drawSquare(ctx, source, -half, -half, half * 2);
      } catch {
        // Closed meanwhile: the next cover is on its way.
      }
      ctx.restore();
    };
    if (change === "slide" && before) {
      one(before, x - 2.3 * half * t, 1 - t, 1);
      one(now, x + 2.3 * half * (1 - t), t, 1);
    } else if (change === "flip" && before) one(t < 0.5 ? before : now, x, 1, Math.abs(Math.cos(t * Math.PI)));
    else {
      if (before) one(before, x, 1, 1);
      one(now, x, before ? t : 1, 1);
    }
  }

  private pieces(ctx: CanvasRenderingContext2D, state: ArtworkState, before: CoverSource | null, now: CoverSource, way: number, x: number, y: number, half: number, own: number): void {
    const { params } = this.env;
    const n = own > 1 ? own : 6;
    const lift = own > 1 ? params.num("lift") : 0;
    const gap = own > 1 ? 0.045 : 0;
    const side = (half * 2) / n;
    ctx.imageSmoothingQuality = "medium";
    for (let i = 0; i < n * n; i += 1) {
      const column = i % n;
      const row = Math.floor(i / n);
      const u = ((column + 0.5) / n) * 2 - 1;
      const v = ((row + 0.5) / n) * 2 - 1;
      const level = state.bands.levels[Math.min(25, Math.floor((Math.hypot(u, v) / 1.25) * 26))];
      const rise = level * level * lift;
      const t = ease(way * 1.6 - ((column + (n - 1 - row)) / Math.max(1, 2 * n - 2)) * 0.55);
      const flip = before && !state.cover.gentle ? Math.abs(Math.cos(t * Math.PI)) : 1;
      const source = before && t < 0.5 ? before : now;
      const w = side * (1 - gap) * (1 + rise * 0.18);
      ctx.globalAlpha = lift > 0 ? Math.min(1, 0.74 + 0.5 * rise) : 1;
      this.cut(ctx, source, column / n, row / n, 1 / n, x + u * half * (1 + rise * 0.14), y + v * half * (1 + rise * 0.14), w * flip, w);
    }
    ctx.globalAlpha = 1;
  }

  private cut(ctx: CanvasRenderingContext2D, source: CoverSource, u: number, v: number, share: number, x: number, y: number, w: number, h: number): void {
    if (w < 0.5) return;
    const width = ("naturalWidth" in source ? source.naturalWidth : source.width) || 1;
    const height = ("naturalHeight" in source ? source.naturalHeight : source.height) || 1;
    const side = Math.min(width, height);
    try {
      ctx.drawImage(source, (width - side) / 2 + u * side, (height - side) / 2 + v * side, side * share, side * share, x - w / 2, y - h / 2, w, h);
    } catch {
      // As above.
    }
  }

  private round(ctx: CanvasRenderingContext2D, state: ArtworkState, before: CoverSource | null, now: CoverSource, way: number, x: number, y: number, half: number, compact: boolean): void {
    const { params } = this.env;
    const label = compact ? 1 : params.num("label");
    this.press(half, label, compact);
    if (!this.disc || !this.light) return;
    const face = (source: CoverSource, alpha: number) => {
      if (alpha <= 0.003) return;
      ctx.save();
      ctx.globalAlpha = alpha;
      ctx.translate(x, y);
      ctx.beginPath();
      ctx.arc(0, 0, half * (compact ? 0.975 : label), 0, TAU);
      if (compact) ctx.arc(0, 0, half * 0.26, 0, TAU, true);
      ctx.clip();
      ctx.rotate(state.angle);
      ctx.imageSmoothingQuality = "high";
      try {
        drawSquare(ctx, source, -half * label, -half * label, half * 2 * label);
      } catch {
        // As above.
      }
      ctx.restore();
    };
    ctx.drawImage(this.disc, x - half, y - half, half * 2, half * 2);
    if (before) face(before, 1);
    face(now, before ? ease(way) : 1);
    ctx.globalCompositeOperation = "lighter";
    ctx.globalAlpha = Math.min(1, (compact ? 0.6 : 0.8) * params.num("shine"));
    ctx.drawImage(this.light, x - half, y - half, half * 2, half * 2);
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = "source-over";
    if (compact) return;
    ctx.fillStyle = "#0a0a0c";
    ctx.beginPath();
    ctx.arc(x, y, half * 0.026, 0, TAU);
    ctx.fill();
    ctx.fillStyle = "#b9bcc4";
    ctx.beginPath();
    ctx.arc(x, y, half * 0.018, 0, TAU);
    ctx.fill();
  }

  /** The disc and the light on it, for this size. */
  private press(half: number, label: number, compact: boolean): void {
    const { params, palette } = this.env;
    // In steps, so that beating with the bass doesn't press a new one every frame.
    const size = Math.ceil((half * 2) / 48) * 48;
    const color = params.css("disc");
    const lampA = new Float32Array(4);
    const lampB = new Float32Array(4);
    palette.ring(0, lampA);
    palette.ring(1 / palette.count, lampB);
    const key = `${size}|${Math.round(label * 50)}|${compact}|${color}|${palette.gliding ? this.discKey.split("|")[4] : toCss(lampA)}|${palette.gliding ? this.discKey.split("|")[5] : toCss(lampB)}`;
    if (this.disc && key === this.discKey) return;
    this.discKey = key;
    const { canvas, ctx } = canvasOf(size);
    const { canvas: light, ctx: l } = canvasOf(size);
    if (!ctx || !l) return;
    const r = size / 2;
    const circle = (c: CanvasRenderingContext2D, radius: number) => {
      c.beginPath();
      c.arc(r, r, radius * r, 0, TAU);
    };
    if (compact) {
      const silver = ctx.createConicGradient(0.4, r, r);
      for (let i = 0; i <= 8; i += 1) silver.addColorStop(i / 8, i % 2 ? "#8e929b" : "#d9dce3");
      ctx.fillStyle = silver;
      circle(ctx, 0.998);
      ctx.arc(r, r, 0.115 * r, 0, TAU, true);
      ctx.fill();
    } else {
      ctx.fillStyle = color;
      circle(ctx, 0.998);
      ctx.fill();
      ctx.lineWidth = Math.max(0.6, r / 260);
      for (let i = 0; i < 90; i += 1) {
        const at = label + 0.05 + ((0.94 - label - 0.05) * i) / 90;
        const loud = Math.abs(Math.sin(i * 12.9898) * 43758.5453) % 1;
        ctx.strokeStyle = i % 23 === 11 ? "rgba(0,0,0,0.6)" : `rgba(255,255,255,${0.015 + 0.045 * loud})`;
        circle(ctx, at);
        ctx.stroke();
      }
    }
    // Two wedges of light, narrow in the middle.
    const lamp = (angle: number, rgb: Float32Array, base: number, wide: number, strength: number) => {
      const fill = l.createConicGradient(angle - wide, r, r);
      const c = (a: number) => `rgba(${Math.round((base + (1 - base) * rgb[0]) * 255)},${Math.round((base + (1 - base) * rgb[1]) * 255)},${Math.round((base + (1 - base) * rgb[2]) * 255)},${a})`;
      const span = (wide * 2) / TAU;
      for (const turn of [0, 0.5]) {
        fill.addColorStop(turn, c(0));
        fill.addColorStop(turn + span * 0.35, c(strength * 0.3));
        fill.addColorStop(turn + span * 0.5, c(strength));
        fill.addColorStop(turn + span * 0.65, c(strength * 0.3));
        fill.addColorStop(turn + span, c(0));
      }
      l.fillStyle = fill;
      circle(l, 0.995);
      l.arc(r, r, (compact ? 0.12 : label < 0.7 ? label : 0) * r, 0, TAU, true);
      l.fill();
    };
    lamp(-0.92, lampA, 0.6, 0.42, compact ? 0.34 : 0.3);
    lamp(-2.72, lampB, 0.2, 0.34, compact ? 0.26 : 0.2);
    this.disc = canvas;
    this.light = light;
  }

  private ring(ctx: CanvasRenderingContext2D, state: ArtworkState, kind: string, x: number, y: number, half: number, round: number): void {
    const { params } = this.env;
    const { edge } = this;
    const { levels } = state.ring;
    const colors = params.gradient("ring_colors");
    const long = params.num("ring_length") * half;
    const out = half * 0.09;
    // As in gl.ts: there would be hardly any bars around sharp corners.
    const bend = Math.max(round, 0.24);
    const share = ((4 * (1 - bend) + Math.PI * bend) / RING) * half;
    ctx.lineCap = "round";
    ctx.lineWidth = kind === "bars" ? Math.max(1.2, share * 0.52) : Math.max(1.5, half * 0.015);
    let px = 0;
    let py = 0;
    for (let k = 0; k < RING * 2; k += 1) {
      const i = k < RING ? k : RING * 2 - 1 - k;
      const side = k < RING ? 1 : -1;
      const t = (i + 0.5) / RING;
      edgeAt(t, bend, edge);
      const from = kind === "bars" ? out : out + levels[i] * long;
      const ax = x + side * (edge[0] * half + edge[2] * from);
      const ay = y - (edge[1] * half + edge[3] * from);
      ctx.strokeStyle = colors.css(t);
      ctx.beginPath();
      if (kind === "bars") {
        ctx.moveTo(ax, ay);
        ctx.lineTo(ax + side * edge[2] * levels[i] * long + 0.01, ay - edge[3] * levels[i] * long);
        ctx.stroke();
      } else {
        if (k > 0) {
          ctx.moveTo(px, py);
          ctx.lineTo(ax, ay);
          ctx.stroke();
        }
        px = ax;
        py = ay;
      }
    }
    if (kind === "bars") return;
    edgeAt(0.5 / RING, bend, edge);
    const from = out + levels[0] * long;
    ctx.beginPath();
    ctx.moveTo(px, py);
    ctx.lineTo(x + edge[0] * half + edge[2] * from, y - (edge[1] * half + edge[3] * from));
    ctx.stroke();
  }

  private arm(ctx: CanvasRenderingContext2D, angle: number, x: number, y: number, half: number): void {
    ctx.save();
    ctx.translate(x + PIVOT.x * half, y - PIVOT.y * half);
    ctx.rotate(-angle);
    ctx.scale(half, half);
    ctx.shadowColor = "rgba(0,0,0,0.55)";
    ctx.shadowBlur = half * 0.05;
    ctx.shadowOffsetX = -half * 0.03;
    ctx.shadowOffsetY = half * 0.045;
    const metal = ctx.createLinearGradient(0, -0.02, 0, 0.02);
    metal.addColorStop(0, "#e8ebf0");
    metal.addColorStop(1, "#6d727c");
    ctx.lineCap = "round";
    ctx.lineWidth = 0.033;
    ctx.strokeStyle = metal;
    ctx.beginPath();
    ctx.moveTo(-0.2, 0);
    ctx.lineTo(ARM - 0.12, -0.055);
    ctx.stroke();
    ctx.fillStyle = "#23252b";
    ctx.beginPath();
    ctx.roundRect(-0.325, -0.062, 0.15, 0.124, 0.016);
    ctx.fill();
    ctx.beginPath();
    ctx.arc(0, 0, 0.115, 0, TAU);
    ctx.fill();
    ctx.shadowColor = "transparent";
    ctx.fillStyle = "#a9aeb8";
    ctx.beginPath();
    ctx.arc(0, 0, 0.045, 0, TAU);
    ctx.fill();
    ctx.translate(ARM - 0.045, -0.045);
    ctx.rotate(-0.36);
    ctx.fillStyle = "#23252b";
    ctx.beginPath();
    ctx.roundRect(-0.088, -0.034, 0.176, 0.068, 0.012);
    ctx.fill();
    ctx.restore();
  }
}
