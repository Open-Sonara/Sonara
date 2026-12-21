/**
 * The cover for layers: soft copies of it with its brightness, textures that all layers of a picture share, how one
 * cover becomes the next, and a picture drawn here for songs that have none (fallback-cover.ts).
 */
import type { GlContext } from "../../render/gl/context";
import { GlScope } from "../../render/gl/scope";
import type { GlTexture } from "../../render/gl/targets";
import type { StageMedia, UpdateContext } from "../../render/types";
import { toLinear } from "../../scene/color";
import type { PaletteState } from "../../scene/palette";
import { drawFallback } from "./fallback-cover";

export type CoverSource = ImageBitmap | HTMLImageElement | HTMLCanvasElement;

const wide = (s: CoverSource) => ("naturalWidth" in s ? s.naturalWidth : s.width) || 1;
const high = (s: CoverSource) => ("naturalHeight" in s ? s.naturalHeight : s.height) || 1;

/** The middle square of a cover as it is drawn onto a canvas: video thumbnails and scans aren't square. */
export function drawSquare(ctx: CanvasRenderingContext2D, source: CoverSource, x: number, y: number, size: number): void {
  const w = wide(source);
  const h = high(source);
  const side = Math.min(w, h);
  ctx.drawImage(source, (w - side) / 2, (h - side) / 2, side, side, x, y, size, size);
}

// Soft copies ---------------------------------------------------------------------------------------------------------

export interface Soft {
  canvas: HTMLCanvasElement;
  /** Relative luminance (0–1) of all of it on average, and of its lightest tenth. */
  mean: number;
  light: number;
}

/** One pass of an average over 2 · radius + 1 pixels; the edge repeats. `step`: 4 along a row, 4 · width down a column. */
export function averaged(from: Float32Array, to: Float32Array, size: number, radius: number, across: boolean): void {
  const step = across ? 4 : 4 * size;
  const next = across ? 4 * size : 4;
  const n = radius * 2 + 1;
  for (let line = 0; line < size; line += 1)
    for (let c = 0; c < 3; c += 1) {
      const start = line * next + c;
      const last = start + (size - 1) * step;
      let sum = from[start] * radius;
      for (let i = 0; i <= radius; i += 1) sum += from[Math.min(last, start + i * step)];
      for (let i = 0; i < size; i += 1) {
        to[start + i * step] = sum / n;
        sum += from[Math.min(last, start + (i + radius + 1) * step)] - from[Math.max(start, start + (i - radius) * step)];
      }
    }
}

const softs = new WeakMap<CoverSource, Map<number, Soft>>();

/**
 * A small, blurred copy. `blur`: 0–1; 0.5 leaves large shapes, 1 only colors. Costs some milliseconds, once per cover
 * and strength.
 */
export function softCover(source: CoverSource, blur: number): Soft | null {
  const key = Math.round(Math.max(0.02, Math.min(1, blur)) * 50);
  let known = softs.get(source);
  if (!known) softs.set(source, (known = new Map()));
  const before = known.get(key);
  if (before) return before;
  // The blur is a few pixels wide in any case; the stronger it is, the smaller the picture.
  const spread = 0.004 + 0.11 * (key / 50) ** 1.6;
  const size = Math.round(Math.max(40, Math.min(256, 4 / spread)));
  const radius = Math.max(1, Math.round(spread * size));
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = size;
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  if (!ctx) return null;
  const soft: Soft = { canvas, mean: 0.2, light: 0.5 };
  try {
    ctx.fillStyle = "#101014";
    ctx.fillRect(0, 0, size, size);
    ctx.imageSmoothingQuality = "high";
    drawSquare(ctx, source, 0, 0, size);
    const picture = ctx.getImageData(0, 0, size, size);
    let a = Float32Array.from(picture.data);
    let b = new Float32Array(a.length);
    for (let pass = 0; pass < 3; pass += 1) {
      averaged(a, b, size, radius, true);
      averaged(b, a, size, radius, false);
    }
    const lights = new Float32Array(size * size);
    let sum = 0;
    for (let i = 0; i < lights.length; i += 1) {
      const at = i * 4;
      for (let c = 0; c < 3; c += 1) picture.data[at + c] = a[at + c];
      lights[i] = 0.2126 * toLinear(a[at] / 255) + 0.7152 * toLinear(a[at + 1] / 255) + 0.0722 * toLinear(a[at + 2] / 255);
      sum += lights[i];
    }
    a = b = new Float32Array(0);
    ctx.putImageData(picture, 0, 0);
    soft.mean = sum / lights.length;
    soft.light = lights.sort()[Math.floor(lights.length * 0.9)];
  } catch {
    // Closed, or its pixels may not be read: what could be drawn is there, small and therefore soft.
  }
  known.set(key, soft);
  return soft;
}

/**
 * How a picture has to be darkened (or lightened) so that its light parts end at `goal`: dark covers get a little
 * brighter, white ones much darker, and text on any of them stays readable. A curve (`power`) and a factor for sRGB
 * values: with a factor alone, pale colors turn into mud.
 */
export function exposure(soft: Pick<Soft, "mean" | "light">, goal: number, out: Exposure): Exposure {
  // Mostly by the light parts; a dark cover with one lamp in it shouldn't vanish.
  const measured = Math.max(0.004, soft.light * 0.7 + soft.mean * 0.3) ** (1 / 2.2);
  const wanted = goal ** (1 / 2.2);
  const plain = wanted / measured;
  out.power = Math.max(1, Math.min(1.6, 1 + (1 - plain) * 1.1));
  out.factor = Math.max(0.12, Math.min(2.2, wanted / measured ** out.power));
  return out;
}
export interface Exposure {
  power: number;
  factor: number;
}

// Textures ------------------------------------------------------------------------------------------------------------

interface Shared {
  texture: GlTexture;
  users: number;
}
/** Per graphics context: the same cover in three layers is one texture. */
class Store {
  readonly held = new Map<CoverSource, Shared>();
  constructor(readonly scope: GlScope) {}
}
const stores = new WeakMap<GlContext, Store>();

/** What one layer holds of the shared textures. Gives back what `keep` doesn't name. */
export class Covers {
  private readonly mine = new Set<CoverSource>();
  constructor(
    private readonly context: GlContext,
    private readonly maxSize: number,
  ) {}

  /** Uploaded when nobody has it yet; the middle square of it. Null when it can't be read. */
  texture(source: CoverSource): GlTexture | null {
    let store = stores.get(this.context);
    if (!store) stores.set(this.context, (store = new Store(new GlScope(this.context, "covers"))));
    let entry = store.held.get(source);
    if (!entry) {
      try {
        entry = { texture: store.scope.image(squared(source, this.maxSize), { maxSize: this.maxSize, mipmaps: true, wrap: "mirror" }), users: 0 };
      } catch {
        return null;
      }
      store.held.set(source, entry);
    }
    if (!this.mine.has(source)) {
      this.mine.add(source);
      entry.users += 1;
    }
    return entry.texture;
  }

  keep(a: CoverSource | null, b: CoverSource | null = null, c: CoverSource | null = null, d: CoverSource | null = null): void {
    for (const source of this.mine) if (source !== a && source !== b && source !== c && source !== d) this.giveBack(source);
  }

  private giveBack(source: CoverSource): void {
    this.mine.delete(source);
    const store = stores.get(this.context);
    const entry = store?.held.get(source);
    if (!store || !entry) return;
    entry.users -= 1;
    if (entry.users > 0) return;
    store.scope.free(entry.texture);
    store.held.delete(source);
    if (store.held.size > 0) return;
    store.scope.dispose();
    stores.delete(this.context);
  }

  dispose(): void {
    this.keep(null);
  }
}

function squared(source: CoverSource, maxSize: number): CoverSource {
  const side = Math.min(wide(source), high(source));
  if (side === Math.max(wide(source), high(source))) return source;
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = Math.min(side, maxSize);
  const ctx = canvas.getContext("2d");
  if (!ctx) return source;
  ctx.imageSmoothingQuality = "high";
  drawSquare(ctx, source, 0, 0, canvas.width);
  return canvas;
}

// From one to the next ------------------------------------------------------------------------------------------------

/** The last few covers drawn here, by song and colors: two layers of a picture show the same one. */
const drawn = new Map<string, HTMLCanvasElement>();

function fallbackFor(track: StageMedia["track"], palette: PaletteState): HTMLCanvasElement {
  // One per album; songs without one get their own.
  const text = track ? `${track.artist}\n${track.album ?? track.title}` : "Sonara";
  const colors: string[] = [];
  const lut = palette.lut();
  for (let i = 0; i < palette.count; i += 1) {
    const at = Math.round((i / palette.count) * 256) * 4;
    colors.push(`rgb(${lut[at]},${lut[at + 1]},${lut[at + 2]})`);
  }
  const { background: g } = palette;
  const ground = `rgb(${Math.round(g[0] * 255)},${Math.round(g[1] * 255)},${Math.round(g[2] * 255)})`;
  const key = [text, ground, ...colors].join("|");
  let canvas = drawn.get(key);
  if (canvas) return canvas;
  canvas = drawFallback(text, colors, ground);
  if (drawn.size >= 4) drawn.delete(drawn.keys().next().value!);
  drawn.set(key, canvas);
  return canvas;
}

export class CoverTurn {
  now: CoverSource | null = null;
  before: CoverSource | null = null;
  /** 0–1, evenly: from `before` to `now`. */
  way = 1;
  /** The song stayed the same and only its drawn cover took new colors, or there was none before: just fade. */
  gentle = false;
  /** `now` was drawn here. */
  fallback = false;
  private track: string | null = null;
  private started = false;

  /** `draws`: with a picture of our own when the song has no cover. Returns true when something changed. */
  update(ctx: Pick<UpdateContext, "media" | "palette" | "wall">, seconds: number, draws: boolean): boolean {
    const { media, palette } = ctx;
    if (this.way < 1) {
      this.way = Math.min(1, this.way + ctx.wall / Math.max(0.05, this.gentle ? 0.5 : seconds));
      if (this.way >= 1) this.before = null;
      return true;
    }
    // Colors that are still on their way would be drawn again in a second; a new song doesn't wait for them.
    const track = media.track?.id ?? null;
    const settled = !palette.gliding || !this.fallback || track !== this.track;
    const wanted = media.artwork ?? (draws ? (settled ? fallbackFor(media.track, palette) : this.now) : null);
    if (wanted === this.now) {
      this.track = track;
      return false;
    }
    const fallback = media.artwork === null && wanted !== null;
    this.gentle = !this.now || !wanted || (fallback && this.fallback && track === this.track);
    this.before = this.now;
    this.now = wanted;
    this.fallback = fallback;
    this.track = track;
    this.way = this.started ? 0 : 1;
    if (!this.started) this.before = null;
    this.started = true;
    return true;
  }
}
