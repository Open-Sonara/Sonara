/**
 * The history of spectrogram/history.ts on a 2D canvas. The ring of columns is kept as pixels, time from left to right,
 * low notes at the bottom; round layouts bend it onto canvases of their own, where only what is new is drawn.
 */
import type { Size } from "../../render/types";
import { COLUMNS, type History } from "./history";

export interface Shade {
  /** RGBA, 256 steps, not premultiplied. */
  table: Uint8Array;
  css(t: number): string;
  contrast: number;
  brightness: number;
  /** Transparent where it's quiet. */
  clear: boolean;
}

/** How much of `light` (0–1) shows where it's quiet: the smoothstep of the shader. */
const seen = (light: number): number => {
  const t = Math.min(1, light / 0.28);
  return t * t * (3 - 2 * t);
};

const canvas = (width: number, height: number): HTMLCanvasElement => Object.assign(document.createElement("canvas"), { width, height });

/** The tunnel is kept in rings of a few seconds each: every ring is drawn once and only gets larger afterwards. */
const RINGS = 5;
const RING_HALF = 560;
const ARCS = 96;
/** The oldest moment is this far outside (at the corners), in halves of the picture's shorter side. */
export const tunnelEnd = (aspect: number): number => Math.max(aspect, 1 / aspect) * 1.05;

interface Ring {
  canvas: HTMLCanvasElement;
  ctx: CanvasRenderingContext2D | null;
  /** Seconds since its first moment. */
  age: number;
}

export class Painter2d {
  private readonly strip: HTMLCanvasElement;
  private readonly ctx: CanvasRenderingContext2D | null;
  private readonly pixels: ImageData | null;
  private newest: Uint8Array | null = null;

  private record: HTMLCanvasElement | null = null;
  private recordCtx: CanvasRenderingContext2D | null = null;
  private angle = 0;

  private rings: Ring[] = [];
  private current = 0;
  private edge: CanvasGradient | null = null;
  private edgeKey = 0;
  private moved = 0;

  constructor(private readonly rows: number) {
    this.strip = canvas(COLUMNS, rows);
    this.ctx = this.strip.getContext("2d");
    this.pixels = this.ctx?.createImageData(1, rows) ?? null;
  }

  tick(dt: number): void {
    this.moved += dt;
  }

  column(at: number, data: Uint8Array, shade: Shade): void {
    const { pixels, ctx, rows } = this;
    this.newest = data;
    if (!pixels || !ctx) return;
    const { table } = shade;
    const out = pixels.data;
    const more = Math.max(1, shade.brightness);
    const less = Math.min(1, shade.brightness);
    for (let i = 0; i < rows; i += 1) {
      const light = Math.pow(data[rows - 1 - i] / 255, shade.contrast);
      const from = Math.round(light * less * 255) * 4;
      const p = i * 4;
      out[p] = table[from] * more;
      out[p + 1] = table[from + 1] * more;
      out[p + 2] = table[from + 2] * more;
      out[p + 3] = table[from + 3] * (shade.clear ? seen(light) : 1);
    }
    ctx.putImageData(pixels, at, 0);
  }

  /** Time flows to the left. */
  left(ctx: CanvasRenderingContext2D, size: Size, history: History): void {
    this.unroll(ctx, size.width, size.height, history);
  }

  /** Time falls down, low notes on the left. */
  down(ctx: CanvasRenderingContext2D, size: Size, history: History): void {
    ctx.save();
    ctx.transform(0, -1, -1, 0, size.width, size.height);
    this.unroll(ctx, size.height, size.width, history);
    ctx.restore();
  }

  /** The strip with the newest column at the far edge: in two pieces where the ring starts over. */
  private unroll(ctx: CanvasRenderingContext2D, long: number, high: number, history: History): void {
    const { strip } = this;
    const { shown, column, part, rows } = history;
    const step = long / (shown - 1);
    const first = Math.min(column, shown - 1);
    const right = long + step * (1 - part);
    if (first > 0) ctx.drawImage(strip, column - first, 0, first, rows, right - first * step, 0, first * step, high);
    const rest = shown - first;
    if (rest > 0) ctx.drawImage(strip, COLUMNS - rest, 0, rest, rows, right - (first + rest) * step, 0, rest * step + 0.5, high);
  }

  /** A record that turns below a needle at the top: a slice per picture. */
  ring(ctx: CanvasRenderingContext2D, size: Size, history: History, seconds: number, hole: number): void {
    const side = Math.max(2, Math.round(Math.min(size.width, size.height) * 0.96));
    if (!this.record || this.record.width !== side) {
      this.record = canvas(side, side);
      this.recordCtx = this.record.getContext("2d");
    }
    const into = this.recordCtx;
    const half = side / 2;
    const angle = (this.moved / seconds) * Math.PI * 2;
    this.moved = 0;
    if (into && angle > 0) {
      this.angle = (this.angle + angle) % (Math.PI * 2);
      const wide = Math.max(1.2, angle * half * 1.3);
      into.save();
      into.translate(half, half);
      into.rotate(this.angle);
      into.beginPath();
      into.moveTo(0, 0);
      into.arc(0, 0, half, -Math.PI / 2 - angle * 0.65, -Math.PI / 2 + Math.max(0.12, angle));
      into.closePath();
      into.save();
      into.clip();
      into.clearRect(-half, -half, side, side);
      into.restore();
      into.drawImage(this.strip, (history.column + COLUMNS - 1) % COLUMNS, 0, 1, this.rows, -wide / 2, -half, wide, half * (1 - hole));
      into.restore();
    }
    ctx.save();
    ctx.translate(size.width / 2, size.height / 2);
    ctx.rotate(-this.angle);
    ctx.drawImage(this.record, -half, -half);
    ctx.restore();
  }

  /** Out of the center, low notes at the bottom: every moment is a circle that grows evenly. */
  tunnel(ctx: CanvasRenderingContext2D, size: Size, seconds: number, hole: number, shade: Shade): void {
    const half = Math.min(size.width, size.height) / 2;
    const middle = size.height / 2;
    const speed = Math.log(tunnelEnd(size.aspect) / hole) / seconds;
    const dt = this.moved;
    this.moved = 0;
    if (dt > 0) {
      for (const ring of this.rings) ring.age += dt;
      let ring: Ring | undefined = this.rings[this.current];
      if (!ring || ring.age > seconds / (RINGS - 1)) {
        this.current = this.rings.length < RINGS ? this.rings.length : (this.current + 1) % RINGS;
        ring = this.rings[this.current];
        if (!ring) {
          const own = canvas(RING_HALF * 2, RING_HALF * 2);
          this.rings.push((ring = { canvas: own, ctx: own.getContext("2d"), age: 0 }));
        } else ring.ctx?.clearRect(0, 0, RING_HALF * 2, RING_HALF * 2);
        ring.age = dt;
      }
      const outside = RING_HALF * Math.exp(-speed * (ring.age - dt));
      this.arcs(ring.ctx, outside, RING_HALF * Math.exp(-speed * ring.age), shade);
    }
    for (const ring of this.rings) {
      if (ring.age > seconds * 1.3) continue;
      const r = hole * half * Math.exp(speed * ring.age);
      ctx.drawImage(ring.canvas, size.width / 2 - r, middle - r, r * 2, r * 2);
    }
    const key = size.width * 8192 + size.height + hole;
    if (!this.edge || this.edgeKey !== key) {
      this.edgeKey = key;
      const end = half * tunnelEnd(size.aspect);
      this.edge = ctx.createRadialGradient(size.width / 2, middle, 0, size.width / 2, middle, end);
      this.edge.addColorStop(Math.max(0, (hole * half - 1) / end), "rgba(0,0,0,0)");
      this.edge.addColorStop((hole * half + 1) / end, "#000");
      this.edge.addColorStop(Math.min(1, hole * Math.exp(speed * seconds * 0.6) * (half / end)), "#000");
      this.edge.addColorStop(1, "rgba(0,0,0,0)");
    }
    ctx.save();
    ctx.globalCompositeOperation = "destination-in";
    ctx.fillStyle = this.edge;
    ctx.fillRect(0, 0, size.width, size.height);
    ctx.restore();
  }

  /** The newest moment as a thin circle; both sides alike. */
  private arcs(ctx: CanvasRenderingContext2D | null, outside: number, inside: number, shade: Shade): void {
    const { newest, rows } = this;
    if (!ctx || !newest) return;
    ctx.lineWidth = outside - inside + 1;
    const r = (outside + inside) / 2;
    for (let k = 0; k < ARCS; k += 1) {
      let value = 0;
      for (let i = Math.floor((k * rows) / ARCS); i < ((k + 1) * rows) / ARCS; i += 1) value = Math.max(value, newest[i]);
      const light = Math.pow(value / 255, shade.contrast);
      ctx.globalAlpha = shade.clear ? seen(light) : 1;
      if (ctx.globalAlpha < 0.02) continue;
      ctx.strokeStyle = shade.css(light * Math.min(1, shade.brightness));
      const a = (k / ARCS) * Math.PI;
      const b = ((k + 1) / ARCS) * Math.PI + 0.004;
      ctx.beginPath();
      ctx.arc(RING_HALF, RING_HALF, r, Math.PI / 2 + a, Math.PI / 2 + b);
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(RING_HALF, RING_HALF, r, Math.PI / 2 - b, Math.PI / 2 - a);
      ctx.stroke();
    }
  }

  dispose(): void {
    for (const c of [this.strip, this.record, ...this.rings.map((r) => r.canvas)]) if (c) c.width = c.height = 0;
    this.rings = [];
    this.record = this.recordCtx = this.newest = null;
  }
}
