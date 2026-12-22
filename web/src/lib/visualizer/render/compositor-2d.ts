/**
 * The same scene on a plain 2D canvas, where WebGL 2 is missing or not wanted. Layers and effects without a 2D version
 * are left out (run.ts reports them); placing, masks, blend modes, brightness and the flash limiter are the same.
 */
import { BLENDS } from "../scene/common";
import type { Mask } from "../scene/types";
import { newSurface, sizeSurface, type Compositor, type Drawing, type FrameInput, visible } from "./compositor";
import type { RunEffect, RunLayer, SceneRun, Surface } from "./run";
import { cellsOf, FlashLimiter, GRID_H, GRID_W, SUB_H, SUB_W, type SafetySettings } from "./safety";
import type { Size, StageMedia, TransitionModule, TransitionScene } from "./types";

const OPERATION = new Map<string, GlobalCompositeOperation>(BLENDS.map((b) => [b.id, b.canvas]));

function surface(options?: CanvasRenderingContext2DSettings): Surface {
  if (!options) {
    const plain = newSurface();
    if (plain) return plain;
  }
  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d", options);
  if (!ctx) throw new Error("This browser gives no 2D canvas.");
  return { canvas, ctx, texture: null, drawn: false };
}

/** Starts a surface empty, in this size, with everything at its default. */
function fresh(s: Surface, width: number, height: number): CanvasRenderingContext2D {
  if (!sizeSurface(s, width, height)) {
    s.ctx.setTransform(1, 0, 0, 1, 0, 0);
    s.ctx.clearRect(0, 0, width, height);
  }
  s.ctx.globalAlpha = 1;
  s.ctx.globalCompositeOperation = "source-over";
  return s.ctx;
}

export class Canvas2dCompositor implements Compositor {
  readonly backend = "canvas2d";
  readonly gl = null;
  readonly gpuMs = null;
  private readonly view: CanvasRenderingContext2D;
  private readonly spare: Surface[] = [];
  private readonly final = new Final2d();
  private readonly cover = new CoverMask();
  private frozen: Surface | null = null;
  private frozenOf: SceneRun | null = null;
  private transition: TransitionModule | null = null;
  private readonly transitionScene: TransitionScene = { palette: null as unknown as TransitionScene["palette"], artwork: null, seed: 0 };
  private seeded: SceneRun | null = null;

  constructor(readonly canvas: HTMLCanvasElement) {
    const view = canvas.getContext("2d");
    if (!view) throw new Error("This browser gives no 2D canvas.");
    this.view = view;
  }

  private take(width: number, height: number): Surface {
    const s = this.spare.pop() ?? surface();
    fresh(s, width, height);
    return s;
  }
  private give(s: Surface | null): void {
    if (s) this.spare.push(s);
  }

  resize(width: number, height: number): void {
    if (this.canvas.width === width && this.canvas.height === height) return;
    this.canvas.width = width;
    this.canvas.height = height;
  }
  reset(): void {
    this.final.reset();
  }
  prepare(module: TransitionModule): Promise<void> {
    this.transition = module;
    return Promise.resolve();
  }

  draw(drawing: Drawing, input: FrameInput): void {
    const { width, height } = this.canvas;
    const picture = this.compose(drawing, input, width, height);
    this.final.run(picture.ctx, this.view, input.safety, input.dt);
    this.give(picture);
  }

  private compose(drawing: Drawing, input: FrameInput, width: number, height: number): Surface {
    const { current, next, transition } = drawing;
    if (!next || !transition || transition.module !== this.transition) {
      this.give(this.frozen);
      this.frozen = this.frozenOf = null;
      return this.scene(current, input, width, height);
    }
    let from: Surface;
    if (transition.live) from = this.scene(current, input, width, height);
    else {
      if (this.frozen && this.frozenOf !== current) this.frozen = (this.give(this.frozen), null);
      this.frozenOf = current;
      from = this.frozen ??= this.scene(current, input, width, height);
    }
    const to = this.scene(next, input, width, height);
    const out = this.take(width, height);
    const scene = this.transitionScene;
    scene.palette = next.palette;
    scene.artwork = input.media.artwork;
    if (this.seeded !== next) scene.seed = (scene.seed + 0.618034) % 1;
    this.seeded = next;
    transition.module.draw2d(out.ctx, from.canvas, to.canvas, transition.progress, sizeOf(width, height, 1), scene);
    if (from !== this.frozen) this.give(from);
    this.give(to);
    return out;
  }

  private scene(run: SceneRun, input: FrameInput, width: number, height: number): Surface {
    let picture = this.take(width, height);
    if (!input.transparent) {
      picture.ctx.fillStyle = run.live.background.css("color");
      picture.ctx.fillRect(0, 0, width, height);
    }
    for (let i = 0; i < run.layers.length; i += 1) if (run.needed(run.layers[i])) this.content(run, run.layers[i], width, height);
    for (let i = 0; i < run.layers.length; i += 1) {
      const layer = run.layers[i];
      if (layer.surface?.drawn && visible(run, layer, input)) this.put(run, layer, input, picture, width, height);
    }
    for (let i = 0; i < run.effects.length; i += 1) picture = this.effect(run, run.effects[i], input, picture, width, height);
    return picture;
  }

  private content(run: SceneRun, layer: RunLayer, width: number, height: number): void {
    const { instance } = layer;
    if (!instance.draw2d) return;
    layer.surface ??= newSurface();
    if (!layer.surface) return;
    const scale = instance.target?.scale ?? 1;
    const w = Math.max(1, Math.round(width * scale));
    const h = Math.max(1, Math.round(height * scale));
    const resized = sizeSurface(layer.surface, w, h);
    if (!resized && layer.surface.drawn && instance.dirty === false) return;
    const { ctx } = layer.surface;
    try {
      fresh(layer.surface, w, h);
      ctx.save();
      instance.draw2d(ctx, sizeOf(w, h, layer.size.ratio * scale));
      ctx.restore();
      layer.surface.drawn = true;
    } catch (error) {
      run.fail(layer, error);
    }
  }

  private put(run: SceneRun, layer: RunLayer, input: FrameInput, picture: Surface, width: number, height: number): void {
    const { props, doc } = layer.live;
    let source = layer.surface!;
    const w = source.canvas.width;
    const h = source.canvas.height;
    const borrowed: Surface[] = [];
    for (const effect of layer.effects) {
      if (!run.effectShown(effect, input.quality) || !effect.instance.draw2d) continue;
      const out = this.take(w, h);
      borrowed.push(out);
      try {
        effect.instance.draw2d(out.ctx, source.canvas, sizeOf(w, h, 1));
        source = out;
      } catch (error) {
        run.failEffect(effect, error);
      }
    }
    if (doc.mask && doc.mask.type !== "layer") {
      const mask = this.take(w, h);
      if (this.mask(mask.ctx, doc.mask, input.media, w, h)) {
        const out = this.take(w, h);
        out.ctx.drawImage(source.canvas, 0, 0);
        out.ctx.globalCompositeOperation = doc.mask.invert ? "destination-out" : "destination-in";
        out.ctx.drawImage(mask.canvas, 0, 0);
        borrowed.push(out);
        source = out;
      }
      borrowed.push(mask);
    }
    const { ctx } = picture;
    const other = doc.mask?.type === "layer" ? run.layers.find((l) => l.live.id === doc.mask!.layer)?.surface : undefined;
    if (other?.drawn) {
      // Another layer masks where it is in the picture, however this one is turned: placed first, then cut, then blended.
      const placed = this.take(width, height);
      borrowed.push(placed);
      this.place(placed.ctx, layer, source.canvas, width, height);
      placed.ctx.globalCompositeOperation = doc.mask!.invert ? "destination-out" : "destination-in";
      placed.ctx.drawImage(other.canvas, 0, 0, width, height);
      ctx.save();
      ctx.globalAlpha = props.num("opacity");
      ctx.globalCompositeOperation = OPERATION.get(doc.blend) ?? "source-over";
      ctx.drawImage(placed.canvas, 0, 0);
      ctx.restore();
    } else {
      ctx.save();
      ctx.globalAlpha = props.num("opacity");
      ctx.globalCompositeOperation = OPERATION.get(doc.blend) ?? "source-over";
      this.place(ctx, layer, source.canvas, width, height);
      ctx.restore();
    }
    for (const s of borrowed) this.give(s);
  }

  /** Draws a layer's canvas where its transform puts it. */
  private place(ctx: CanvasRenderingContext2D, layer: RunLayer, canvas: HTMLCanvasElement, width: number, height: number): void {
    const { transform } = layer.live;
    ctx.save();
    ctx.translate((width / 2) * (1 + transform.num("x")), (height / 2) * (1 - transform.num("y")));
    ctx.rotate((transform.num("rotation") * Math.PI) / 180);
    ctx.scale(transform.num("scale") * transform.num("stretch"), transform.num("scale"));
    // Small pictures are enlarged with soft curves instead of straight lines.
    ctx.imageSmoothingQuality = canvas.width * 2 < width ? "high" : "medium";
    ctx.drawImage(canvas, -width / 2, -height / 2, width, height);
    ctx.restore();
  }

  /** Draws the mask's opacity. False: there's nothing to mask with. */
  private mask(ctx: CanvasRenderingContext2D, mask: Mask, media: StageMedia, w: number, h: number): boolean {
    const shorter = Math.min(w, h) / 2;
    const soft = Math.max(mask.feather * shorter, 0.75);
    const cx = w / 2;
    const cy = h / 2;
    ctx.fillStyle = "#000";
    if (mask.type === "circle") {
      const r = mask.size * shorter;
      const fade = ctx.createRadialGradient(cx, cy, Math.max(0, r - soft), cx, cy, r + soft);
      fade.addColorStop(0, "rgba(0,0,0,1)");
      fade.addColorStop(0.5, "rgba(0,0,0,0.5)");
      fade.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = fade;
      ctx.fillRect(0, 0, w, h);
    } else if (mask.type === "rounded") {
      const bw = mask.size * w;
      const bh = mask.size * h;
      // Only the shadow falls into the canvas: a soft edge without filters, which Safari doesn't have.
      ctx.shadowColor = "#000";
      ctx.shadowBlur = soft;
      ctx.shadowOffsetX = w * 3;
      ctx.beginPath();
      ctx.roundRect(cx - bw / 2 - w * 3, cy - bh / 2, bw, bh, 0.12 * shorter * Math.min(1, mask.size) * 2);
      ctx.fill();
      ctx.shadowColor = "transparent";
      ctx.shadowBlur = ctx.shadowOffsetX = 0;
    } else if (mask.type === "gradient") {
      const reach = Math.max(0.02, mask.feather * 2) * shorter;
      const sides = (from: number, to: number, line: CanvasGradient) => {
        const part = Math.min(0.5, reach / Math.max(1, to - from));
        line.addColorStop(0, "rgba(0,0,0,0)");
        line.addColorStop(part, "rgba(0,0,0,1)");
        line.addColorStop(1 - part, "rgba(0,0,0,1)");
        line.addColorStop(1, "rgba(0,0,0,0)");
        return line;
      };
      const x0 = cx - (mask.size * w) / 2;
      const y0 = cy - (mask.size * h) / 2;
      ctx.fillStyle = sides(x0, w - x0, ctx.createLinearGradient(x0, 0, w - x0, 0));
      ctx.fillRect(0, 0, w, h);
      ctx.globalCompositeOperation = "destination-in";
      ctx.fillStyle = sides(y0, h - y0, ctx.createLinearGradient(0, y0, 0, h - y0));
      ctx.fillRect(0, 0, w, h);
      ctx.globalCompositeOperation = "source-over";
    } else {
      const cover = this.cover.of(media);
      if (!cover) return false;
      const k = (mask.size * shorter * 2) / Math.max(cover.width, cover.height);
      ctx.drawImage(cover, cx - (cover.width * k) / 2, cy - (cover.height * k) / 2, cover.width * k, cover.height * k);
    }
    return true;
  }

  private effect(run: SceneRun, effect: RunEffect, input: FrameInput, picture: Surface, width: number, height: number): Surface {
    if (!run.effectShown(effect, input.quality) || !effect.instance.draw2d) return picture;
    const out = this.take(width, height);
    try {
      effect.instance.draw2d(out.ctx, picture.canvas, sizeOf(width, height, 1));
      this.give(picture);
      return out;
    } catch (error) {
      this.give(out);
      run.failEffect(effect, error);
      return picture;
    }
  }

  read(drawing: Drawing, input: FrameInput, width: number, height: number): Uint8ClampedArray<ArrayBuffer> {
    const picture = this.compose({ ...drawing, next: null, transition: null }, input, width, height);
    adjust(picture.ctx, input.safety, width, height);
    const { data } = picture.ctx.getImageData(0, 0, width, height);
    // Large ones aren't kept for the next frame.
    picture.canvas.width = picture.canvas.height = 0;
    return data;
  }

  dispose(): void {
    for (const s of [...this.spare, ...(this.frozen ? [this.frozen] : [])]) s.canvas.width = s.canvas.height = 0;
    this.spare.length = 0;
    this.frozen = this.frozenOf = null;
    this.final.dispose();
    this.cover.dispose();
  }
}

const sizeOf = (width: number, height: number, ratio: number): Size => ({ width, height, aspect: width / height, ratio });

/** Brightness and contrast without `ctx.filter`, which Safari doesn't have. Transparent parts stay transparent. */
function adjust(ctx: CanvasRenderingContext2D, safety: SafetySettings, width: number, height: number): void {
  ctx.save();
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  if (safety.contrast < 1) {
    ctx.globalCompositeOperation = "source-atop";
    ctx.fillStyle = `rgba(128,128,128,${1 - safety.contrast})`;
    ctx.fillRect(0, 0, width, height);
  } else if (safety.contrast > 1) {
    ctx.globalCompositeOperation = "soft-light";
    ctx.globalAlpha = Math.min(1, (safety.contrast - 1) * 1.6);
    ctx.drawImage(ctx.canvas, 0, 0);
    ctx.globalAlpha = 1;
  }
  if (safety.brightness < 1) {
    ctx.globalCompositeOperation = "source-atop";
    ctx.fillStyle = `rgba(0,0,0,${1 - safety.brightness})`;
    ctx.fillRect(0, 0, width, height);
  }
  ctx.restore();
}

/** Brightness, contrast and the flash limiter, then onto the visible canvas. */
class Final2d {
  private readonly limiter = new FlashLimiter(true);
  private readonly parts = new Float32Array(SUB_W * SUB_H * 3);
  private probe: Surface | null = null;
  /** Halving steps on the way down to the probe: one drawImage straight down to 128 × 72 skips pixels. */
  private readonly steps: Surface[] = [];
  private keep: Surface | null = null;
  private last: Surface | null = null;
  private held: Surface | null = null;
  private hasLast = false;

  reset(): void {
    this.limiter.reset();
    this.hasLast = false;
  }

  run(picture: CanvasRenderingContext2D, view: CanvasRenderingContext2D, safety: SafetySettings, dt: number): void {
    const { width, height } = view.canvas;
    adjust(picture, safety, width, height);
    view.setTransform(1, 0, 0, 1, 0, 0);
    view.globalCompositeOperation = "copy";
    view.drawImage(picture.canvas, 0, 0);
    view.globalCompositeOperation = "source-over";
    if (safety.flashing === "full") {
      this.reset();
      return;
    }
    const { limiter } = this;
    limiter.step(cellsOf(this.shrink(picture.canvas).getImageData(0, 0, SUB_W, SUB_H).data, this.parts, true), dt, safety.flashing);
    if (limiter.active && this.hasLast) this.hold(view, width, height);
    if (limiter.warm || limiter.active || safety.flashing === "reduced") {
      const w = Math.max(1, width >> 1);
      const h = Math.max(1, height >> 1);
      this.last ??= surface();
      fresh(this.last, w, h).drawImage(view.canvas, 0, 0, w, h);
      this.hasLast = true;
    } else this.hasLast = false;
  }

  /** The picture at SUB_W × SUB_H, every pixel in it: halved while it is more than twice as large, then scaled once. */
  private shrink(source: HTMLCanvasElement): CanvasRenderingContext2D {
    let from = source;
    let width = source.width;
    let height = source.height;
    let n = 0;
    while (width > SUB_W * 2 || height > SUB_H * 2) {
      width = Math.max(SUB_W, Math.ceil(width / 2));
      height = Math.max(SUB_H, Math.ceil(height / 2));
      this.steps[n] ??= surface();
      const step = fresh(this.steps[n], width, height);
      step.drawImage(from, 0, 0, width, height);
      from = step.canvas;
      n += 1;
    }
    this.probe ??= surface({ willReadFrequently: true });
    const small = fresh(this.probe, SUB_W, SUB_H);
    small.imageSmoothingQuality = "medium";
    small.drawImage(from, 0, 0, SUB_W, SUB_H);
    return small;
  }

  /** Lays the last picture over this one, as strongly as each cell needs. */
  private hold(view: CanvasRenderingContext2D, width: number, height: number): void {
    this.keep ??= surface();
    const keep = fresh(this.keep, GRID_W, GRID_H);
    const mask = keep.createImageData(GRID_W, GRID_H);
    // Scaled up smoothly: the widened values, so that no part of a cell keeps less than it needs.
    for (let i = 0; i < GRID_W * GRID_H; i += 1) mask.data[i * 4 + 3] = Math.ceil(this.limiter.wide[i] * 255);
    keep.putImageData(mask, 0, 0);
    this.held ??= surface();
    const w = this.last!.canvas.width;
    const h = this.last!.canvas.height;
    const held = fresh(this.held, w, h);
    held.drawImage(this.last!.canvas, 0, 0);
    held.globalCompositeOperation = "destination-in";
    held.drawImage(this.keep.canvas, 0, 0, w, h);
    view.drawImage(this.held.canvas, 0, 0, width, height);
  }

  dispose(): void {
    for (const s of [this.probe, this.keep, this.last, this.held, ...this.steps]) if (s) s.canvas.width = s.canvas.height = 0;
    this.probe = this.keep = this.last = this.held = null;
    this.steps.length = 0;
  }
}

/** The cover's brightness as opacity, small: made once per cover. */
class CoverMask {
  private source: StageMedia["artwork"] = null;
  private made: Surface | null = null;

  of(media: StageMedia): HTMLCanvasElement | null {
    if (media.artwork === this.source) return this.made?.canvas ?? null;
    this.source = media.artwork;
    this.made = null;
    if (!media.artwork) return null;
    try {
      const { width, height } = media.artwork;
      const k = 256 / Math.max(width, height, 1);
      const made = surface({ willReadFrequently: true });
      const w = Math.max(1, Math.round(width * k));
      const h = Math.max(1, Math.round(height * k));
      const ctx = fresh(made, w, h);
      ctx.drawImage(media.artwork, 0, 0, w, h);
      const image = ctx.getImageData(0, 0, w, h);
      const { data } = image;
      for (let i = 0; i < data.length; i += 4) {
        const l = Math.min(1, ((0.2126 * data[i] + 0.7152 * data[i + 1] + 0.0722 * data[i + 2]) / 255) * 1.25);
        data[i + 3] = l * l * (3 - 2 * l) * data[i + 3];
      }
      ctx.putImageData(image, 0, 0);
      this.made = made;
      return made.canvas;
    } catch {
      return null;
    }
  }

  dispose(): void {
    if (this.made) this.made.canvas.width = this.made.canvas.height = 0;
    this.made = this.source = null;
  }
}
