/**
 * Helpers for the Canvas 2D side of transitions. The canvases here belong to the module and are small; a transition
 * draws in one go, so two stages can share them.
 */
import type { Size, TransitionScene } from "../render/types";
import { toCss } from "../scene/color";

const canvases: CanvasRenderingContext2D[] = [];

/** A canvas of the module, empty, in this size. */
export function scratch(n: number, width: number, height: number): CanvasRenderingContext2D | null {
  let ctx = canvases[n];
  if (!ctx) {
    const made = document.createElement("canvas").getContext("2d");
    if (!made) return null;
    canvases[n] = ctx = made;
  }
  const w = Math.max(1, Math.round(width));
  const h = Math.max(1, Math.round(height));
  if (ctx.canvas.width !== w || ctx.canvas.height !== h) {
    ctx.canvas.width = w;
    ctx.canvas.height = h;
  }
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.globalAlpha = 1;
  ctx.globalCompositeOperation = "source-over";
  ctx.clearRect(0, 0, w, h);
  return ctx;
}

const color = new Float32Array(4);
/** The next preset's first color, never brighter than `most` (0–1 of its brightness): nobody wants to go through white. */
export function accent(scene: TransitionScene, most = 0.55): string {
  scene.palette.ring(0, color);
  const l = 0.2126 * color[0] + 0.7152 * color[1] + 0.0722 * color[2];
  const k = l > most ? most / l : 1;
  color[0] *= k;
  color[1] *= k;
  color[2] *= k;
  color[3] = 1;
  return toCss(color);
}

/** `to` over `from`, where `mask` (any size, drawn stretched) is opaque. */
export function through(ctx: CanvasRenderingContext2D, from: HTMLCanvasElement, to: HTMLCanvasElement, mask: CanvasImageSource, { width, height }: Size): void {
  ctx.drawImage(from, 0, 0, width, height);
  const top = scratch(9, width, height);
  if (!top) return;
  top.drawImage(to, 0, 0);
  top.globalCompositeOperation = "destination-in";
  top.imageSmoothingEnabled = true;
  top.drawImage(mask, 0, 0, width, height);
  ctx.drawImage(top.canvas, 0, 0, width, height);
}

/** A small picture to use as a mask; `alpha(x, y)` for each of its pixels (0–1 across), 0–1. */
export class Mask {
  private ctx: CanvasRenderingContext2D | null = null;
  private image: ImageData | null = null;

  constructor(
    readonly width: number,
    readonly height: number,
  ) {}

  draw(alpha: (i: number) => number): HTMLCanvasElement | null {
    if (!this.ctx) {
      this.ctx = document.createElement("canvas").getContext("2d");
      if (!this.ctx) return null;
      this.ctx.canvas.width = this.width;
      this.ctx.canvas.height = this.height;
      this.image = this.ctx.createImageData(this.width, this.height);
    }
    const { data } = this.image!;
    for (let i = 0; i < this.width * this.height; i += 1) {
      data[i * 4] = data[i * 4 + 1] = data[i * 4 + 2] = 255;
      data[i * 4 + 3] = Math.round(Math.max(0, Math.min(1, alpha(i))) * 255);
    }
    this.ctx.putImageData(this.image!, 0, 0);
    return this.ctx.canvas;
  }
}

/** Smooth noise at the mask's pixels, made once: values 0–1, about evenly spread. */
export function noiseField(width: number, height: number, seed: number): Float32Array {
  const out = new Float32Array(width * height);
  const hash = (x: number, y: number) => {
    let h = Math.imul(x, 374_761_393) + Math.imul(y, 668_265_263) + Math.imul(seed, 2_147_483_647);
    h = Math.imul(h ^ (h >>> 13), 1_274_126_177);
    return ((h ^ (h >>> 16)) >>> 0) / 4_294_967_296;
  };
  const smooth = (x: number, y: number) => {
    const ix = Math.floor(x);
    const iy = Math.floor(y);
    const fx = x - ix;
    const fy = y - iy;
    const u = fx * fx * (3 - 2 * fx);
    const v = fy * fy * (3 - 2 * fy);
    const a = hash(ix, iy) + (hash(ix + 1, iy) - hash(ix, iy)) * u;
    const b = hash(ix, iy + 1) + (hash(ix + 1, iy + 1) - hash(ix, iy + 1)) * u;
    return a + (b - a) * v;
  };
  for (let y = 0; y < height; y += 1)
    for (let x = 0; x < width; x += 1) {
      let sum = 0;
      let amp = 0.5;
      for (let o = 0, f = 3 / height; o < 4; o += 1, f *= 2, amp /= 2) sum += amp * smooth(x * f + o * 17, y * f + o * 31);
      out[y * width + x] = sum / 0.9375;
    }
  // Spread evenly: noise bunches in the middle, and the change would stand still there.
  const sorted = Float32Array.from(out).sort();
  for (let i = 0; i < out.length; i += 1) {
    let lo = 0;
    let hi = sorted.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (sorted[mid] < out[i]) lo = mid + 1;
      else hi = mid;
    }
    out[i] = lo / (sorted.length - 1);
  }
  return out;
}
