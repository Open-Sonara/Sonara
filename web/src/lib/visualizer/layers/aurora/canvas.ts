/**
 * The northern lights without WebGL: each curtain is a winding line seen from the side, drawn as many narrow strips of
 * one prepared picture (bright at the foot, fading upwards) that add up. Where the line turns back on itself the strips
 * lie closer together, which makes the folds.
 */
import type { LayerEnv, LayerInstance, Size, UpdateContext } from "../../render/types";
import type { QualitySettings } from "../../render/quality";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

const CURTAINS = 3;
const STAR_COUNT = 110;
const STRIP = 128;

const part = (x: number) => x - Math.floor(x);
const random = (n: number) => part(Math.sin(n * 127.1 + 11.7) * 43758.5453);
/** Smooth, 0–1, never quite repeating. */
const waves = (x: number) => 0.5 + 0.25 * Math.sin(x) + 0.15 * Math.sin(x * 2.17 + 1.3) + 0.1 * Math.sin(x * 4.71 + 4.1);

export class Curtains2d implements LayerInstance {
  dirty = true;
  target: { scale: number };
  private phase: number;
  private version = -1;
  private readonly strip = document.createElement("canvas");
  /** Hills and shore, drawn once per size. */
  private readonly land = document.createElement("canvas");
  private landFor = "";

  constructor(private readonly env: LayerEnv<P>) {
    this.phase = env.seed * 100;
    this.target = { scale: scaleOf(env.quality) };
  }

  update(ctx: UpdateContext): void {
    this.phase += ctx.dt * this.env.params.num("speed");
    this.target.scale = scaleOf(ctx.quality);
  }

  private paintStrip(): void {
    const table = this.env.params.gradient("colors");
    if (this.version === table.version) return;
    this.version = table.version;
    const { strip } = this;
    strip.width = 1;
    strip.height = STRIP;
    const c = strip.getContext("2d");
    if (!c) return;
    for (let y = 0; y < STRIP; y += 1) {
      const h = 1 - (y + 0.5) / STRIP;
      const foot = Math.min(1, h / 0.05);
      c.globalAlpha = foot * Math.min(1, 0.75 * Math.exp(-h * 6) + 0.32 * Math.pow(1 - h, 1.6));
      c.fillStyle = table.css(Math.pow(h, 0.62));
      c.fillRect(0, y, 1, 1);
    }
  }

  private paintLand(width: number, height: number, line: number): void {
    const { palette } = this.env;
    const key = `${width} ${height} ${line} ${palette.version}`;
    if (key === this.landFor) return;
    this.landFor = key;
    const { land } = this;
    land.width = width;
    land.height = height;
    const c = land.getContext("2d");
    if (!c) return;
    const [r, g, b] = palette.background;
    const tint = (k: number) => `rgb(${Math.round(r * 255 * k)},${Math.round(g * 255 * k)},${Math.round(b * 255 * k)})`;
    const aspect = width / height;
    for (const far of [true, false]) {
      c.fillStyle = tint(far ? 0.95 : 0.18);
      c.beginPath();
      c.moveTo(0, line);
      for (let i = 0; i <= width; i += 1) {
        const x = (i / width) * aspect;
        const hill = far ? 0.02 + 0.07 * waves(x * 3.1 + 2) ** 2 : 0.004 + 0.04 * waves(x * 2.2 + 5) ** 3 + 0.012 * random(Math.floor(i / 2)) * waves(x * 9);
        c.lineTo(i, line - hill * height);
      }
      c.lineTo(width, line);
      c.fill();
    }
  }

  draw2d(ctx: CanvasRenderingContext2D, { width, height }: Size): void {
    const { params, palette } = this.env;
    this.paintStrip();
    const line = Math.round(height * (1 - params.num("horizon")));
    this.paintLand(width, height, line);
    const [r, g, b] = palette.background;
    ctx.fillStyle = `rgb(${Math.round(r * 255)},${Math.round(g * 255)},${Math.round(b * 255)})`;
    ctx.fillRect(0, 0, width, height);

    const t = this.phase * 0.22;
    const stars = params.num("stars");
    if (stars > 0) {
      ctx.fillStyle = "#fff";
      for (let i = 0; i < STAR_COUNT; i += 1) {
        const bright = random(i + 300) ** 3;
        ctx.globalAlpha = stars * (0.12 + 0.75 * bright) * (0.8 + 0.2 * Math.sin(this.phase * (1 + random(i)) + i));
        const size = Math.max(0.6, height / 640) * (0.8 + bright);
        ctx.fillRect(random(i) * width, random(i + 700) * line * 0.96, size, size);
      }
    }

    ctx.globalCompositeOperation = "lighter";
    const folds = params.num("folds");
    const rays = params.num("rays");
    const density = params.num("density");
    const brightness = params.num("brightness");
    const count = Math.round(Math.min(420, width * 0.55));
    const usual = (width * 1.3) / count;
    for (let k = 0; k < CURTAINS; k += 1) {
      // The first is far away: low, short and faint.
      const near = k / (CURTAINS - 1);
      const foot = line * (0.97 - 0.42 * near);
      const tall = line * (0.32 + 0.5 * near) * (0.55 + 0.9 * params.num("height"));
      const across = (at: number, s: number) => (s * 1.3 - 0.15 + (waves(at * 1.9 + t * 0.9) - 0.5) * folds * (0.24 + 0.2 * near)) * width;
      const every = 7 - 3 * near;
      let next = across(k * 9.1, 0);
      for (let i = 0; i < count; i += 1) {
        const s = i / count;
        const at = s * every + k * 9.1;
        // From here to the next one: exactly side by side, so there are neither gaps nor seams.
        const x = next;
        next = across(at + every / count, s + 1 / count);
        const wide = Math.max(0.4, Math.abs(next - x));
        const lit = Math.max(0, waves(at * 1.25 - t * 1.1 + k * 2) - (0.62 - 0.45 * density)) * 2.4;
        if (lit <= 0.01) continue;
        const y = foot - (waves(at * 1.1 - t * 0.7 + 4) - 0.5) * line * (0.1 + 0.22 * near);
        const streak = 1 - rays * 0.75 * waves(at * 23 + t * 5 + 3 * Math.sin(at * 7));
        const h = tall * (0.7 + 0.5 * streak);
        ctx.globalAlpha = Math.min(1, lit * streak * brightness * (0.8 + 0.5 * near) * Math.min(1.6, Math.sqrt(usual / wide)));
        ctx.drawImage(this.strip, Math.min(x, next), y - h, wide, h);
      }
    }
    ctx.globalCompositeOperation = "source-over";
    ctx.globalAlpha = 1;
    ctx.drawImage(this.land, 0, 0);
    const below = height - line;
    if (below <= 0) return;
    ctx.fillStyle = `rgb(${Math.round(r * 90)},${Math.round(g * 90)},${Math.round(b * 90)})`;
    ctx.fillRect(0, line, width, below);
    if (!params.bool("water")) return;
    // The part of the picture above the water, upside down and darker.
    const shown = Math.min(line, below * 1.4);
    ctx.save();
    ctx.globalAlpha = 0.42;
    ctx.beginPath();
    ctx.rect(0, line, width, below);
    ctx.clip();
    ctx.translate(0, line);
    ctx.scale(1, -1);
    ctx.drawImage(ctx.canvas, 0, line - shown, width, shown, 0, -below, width, below);
    ctx.restore();
    ctx.globalAlpha = 1;
  }

  dispose(): void {
    this.strip.width = this.strip.height = this.land.width = this.land.height = 0;
  }
}

function scaleOf(quality: QualitySettings): number {
  return quality.shaderSteps < 0.7 ? 0.4 : 0.55;
}
