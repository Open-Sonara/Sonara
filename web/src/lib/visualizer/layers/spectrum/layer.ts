import type { LayerEnv, LayerInstance, LayerModule, Size, UpdateContext } from "../../render/types";
import type { RenderTarget } from "../../render/gl/targets";
import type { GradientTable } from "../../scene/palette";
import type { ParamReader } from "../../scene/params";
import { Boxes, Path, smoothAt, type BoxLook, type Floor, type Ground, type LineLook } from "../shared/shapes";
import { alongStyle, cutBlocks, drawArea, drawBoxes, drawLine, fadeToFoot, heightStyle, reflect } from "../shared/shapes-2d";
import { GlShapes } from "../shared/shapes-gl";
import { arrange, groundOf, place, type Base, type LayoutKind, type Mirror, type Order, type Spot, type Stereo } from "./layout";
import { SpectrumModel, type ModelSettings, type Range } from "./model";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

const RANGES = [
  ["r1", "r1_color", "r1_gain"],
  ["r2", "r2_color", "r2_gain"],
  ["r3", "r3_color", "r3_gain"],
  ["r4", "r4_color", "r4_gain"],
] as const;
const TEXELS = 256;

/** The colors of single ranges laid over the gradient, from low to high notes. */
class RangeColors {
  readonly data = new Uint8Array(TEXELS * 4);
  /** Counts down: never a number the gradient's own versions have. */
  version = -1;
  private readonly texts: (string | undefined)[] = [];

  refresh(base: GradientTable, params: ParamReader<P>, centers: Float32Array, bars: number): this {
    let changed = false;
    for (let i = 0; i < TEXELS; i += 1) {
      const hz = centers[Math.round((i / (TEXELS - 1)) * (bars - 1))];
      let color: Float32Array | null = null;
      for (const [key, name] of RANGES) {
        const range = params.band(key);
        if (hz < range.from || hz >= range.to) continue;
        color = params.color(name);
        break;
      }
      for (let k = 0; k < 4; k += 1) {
        const at = i * 4 + k;
        const value = color ? Math.round(color[k] * 255) : base.data[at];
        if (this.data[at] === value) continue;
        this.data[at] = value;
        changed = true;
      }
    }
    if (changed) {
      this.version -= 1;
      this.texts.length = 0;
    }
    return this;
  }

  css(t: number): string {
    const i = Math.max(0, Math.min(TEXELS - 1, Math.round(t * (TEXELS - 1))));
    const p = i * 4;
    return (this.texts[i] ??= `rgba(${this.data[p]},${this.data[p + 1]},${this.data[p + 2]},${(this.data[p + 3] / 255).toFixed(3)})`);
  }
}

/** A side of the picture as a line: the curve, and the surface between it and what it stands on. */
interface Curve {
  line: Path;
  surface: Path;
  peaks: Path;
  trail: Path;
}
const curve = (): Curve => ({ line: new Path(520), surface: new Path(1040), peaks: new Path(520), trail: new Path(1040) });

class Spectrum implements LayerInstance {
  dirty = true;
  readonly target = { samples: 0 };
  private readonly model = new SpectrumModel();
  private readonly settings: ModelSettings;
  private readonly ranges: Range[] = RANGES.map(() => ({ from: 0, to: 0, gain: 1 }));
  private readonly own = new RangeColors();
  private order: Order = arrange(8, "none", "mix");
  /** What the order was made for: compared one by one, as a joined text would be new in every frame. */
  private orderFor: [number, string, string] = [-1, "", ""];
  /** Of the quality: without effects there is no glow, and a 2D canvas draws no reflection. */
  private effects = 1;
  private readonly ground: Ground = { kind: "x", foot: 0, way: -1, cx: 0, cy: 0, radius: 0, full: 1 };
  private readonly spot: Spot = { x: 0, y: 0, dx: 0, dy: 0, step: 0 };
  private readonly floor: Floor = { y: 0, strength: 0, depth: 1 };
  private readonly look: BoxLook = { full: 1, byHeight: false, fade: 0, block: 0, gap: 0 };
  private readonly stroke: LineLook = { width: 1, glow: 0, reach: 0, byHeight: false, alpha: 1, accent: false };
  private readonly bodies = new Boxes();
  private readonly caps = new Boxes();
  private readonly curves: [Curve, Curve] = [curve(), curve()];
  private row = new Float32Array(0);
  private rowTop = new Float32Array(0);
  private rowTrail = new Float32Array(0);
  private turned = 0;
  private rest = -1;
  private still = 0;

  constructor(
    private readonly env: LayerEnv<P>,
    private readonly shapes: GlShapes | null,
  ) {
    this.settings = { bars: 8, stereo: false, range: { from: 30, to: 16_000 }, scale: "log", tilt: 3, sensitivity: 0, floor: 0, fall: 1, smoothing: 0, peakHold: 0, peakFall: 1, blend: 0, ranges: null, rest: 0, time: 0 };
  }

  update(ctx: UpdateContext): void {
    const { params } = this.env;
    const { settings: s, ranges } = this;
    const stereo = params.str("stereo") as Stereo;
    const goal = ctx.frame.basis === "none" ? 1 : 0;
    this.rest = this.rest < 0 ? goal : this.rest + (goal - this.rest) * (1 - Math.exp(-ctx.dt / (goal ? 1.2 : 0.35)));
    s.bars = params.num("bars");
    s.stereo = stereo !== "mix";
    s.range = params.band("range");
    s.scale = params.str("scale") as ModelSettings["scale"];
    s.tilt = params.num("tilt");
    s.sensitivity = params.num("sensitivity");
    s.floor = params.num("floor");
    s.fall = params.num("fall");
    s.smoothing = params.num("smoothing");
    s.peakHold = params.num("peak_hold");
    s.peakFall = params.num("peak_fall");
    s.blend = params.num("blend");
    s.rest = this.rest < 0.003 ? 0 : this.rest;
    s.time = ctx.time;
    s.ranges = null;
    if (params.bool("ranges")) {
      for (let i = 0; i < RANGES.length; i += 1) {
        const { from, to } = params.band(RANGES[i][0]);
        ranges[i].from = from;
        ranges[i].to = to;
        ranges[i].gain = params.num(RANGES[i][2]);
      }
      s.ranges = ranges;
    }
    this.model.step(ctx.frame, ctx.dt, s);
    this.effects = ctx.quality.effects;
    const spin = params.str("layout") === "circle" ? params.num("spin") : 0;
    this.turned = (this.turned + (spin / 60) * Math.PI * 2 * ctx.dt) % (Math.PI * 2);

    const mirror = params.str("mirror") as Mirror;
    const made = this.orderFor;
    if (made[0] !== s.bars || made[1] !== mirror || made[2] !== stereo) {
      made[0] = s.bars;
      made[1] = mirror;
      made[2] = stereo;
      this.order = arrange(s.bars, mirror, stereo);
      this.bodies.reserve(this.order.count * 6);
      this.caps.reserve(this.order.count * 2);
      this.row = new Float32Array(this.order.count);
      this.rowTop = new Float32Array(this.order.count);
      this.rowTrail = new Float32Array(this.order.count);
    }
    this.target.samples = params.str("style") === "area" && params.num("thickness") < 1 ? 4 : 0;
    this.still = this.model.moved > 0.0005 ? 0 : this.still + 1;
    // Two frames more than needed, for colors that glide and edits.
    this.dirty = this.still < 3 || ctx.dt > 0;
  }

  /** Works out every bar or line for a picture of this size. */
  private compose(size: Size): void {
    const { params } = this.env;
    const { ground, floor, look, order, bodies, caps } = this;
    const layout = params.str("layout") as LayoutKind;
    const base = params.str("base") as Base;
    const style = params.str("style");
    const both = order.other !== null;
    // The mirror image needs a floor to lie in.
    const stands = layout === "vertical" && base === "bottom" && !both;
    floor.strength = stands ? params.num("reflection") : 0;
    const below = size.height * 0.24 * Math.min(1, floor.strength * 6);
    groundOf(layout, base, both, size, params.num("height"), params.num("radius"), below, ground);
    floor.y = ground.foot;
    floor.depth = Math.max(1, below);
    const byHeight = params.str("color_by") === "height" && !params.bool("ranges");
    look.full = ground.full;
    look.byHeight = byHeight;
    look.fade = params.num("fade");
    look.block = look.gap = 0;
    this.stroke.byHeight = byHeight || (params.str("color_by") === "level" && !params.bool("ranges"));
    if (style === "line" || style === "area") return this.composeLines(size);

    const { model, spot } = this;
    const { bars, level, peak, trail } = model;
    const { full } = ground;
    const arc = (params.num("arc") / 180) * Math.PI;
    const share = 1 - params.num("gap");
    // On a 2D canvas the gaps between blocks are cut out in rows, so blocks have square corners there.
    const rounding = style === "blocks" && !this.shapes ? 0 : params.num("rounding");
    const byLevel = params.str("color_by") === "level" && !params.bool("ranges");
    const trails = params.num("trails");
    const peaks = params.bool("peaks");
    const inBlocks = style === "blocks";
    const blocks = params.num("blocks");
    const unlit = inBlocks ? params.num("unlit") : 0;
    const line = Math.max(1, size.height / 300);
    const centered = ground.way === 0 && !both;
    if (inBlocks) {
      look.block = full / blocks;
      look.gap = Math.min(look.block - 1, Math.max(1, look.block * 0.28));
      if (look.gap < 1) look.gap = 0;
    }
    bodies.clear();
    caps.clear();
    for (let half = 0; half < (both ? 2 : 1); half += 1) {
      const index = half ? order.other! : order.index;
      for (let i = 0; i < order.count; i += 1) {
        const j = index[i];
        place(ground, (i + 0.5) / order.count, half ? -1 : 1, size, arc, this.turned, spot);
        const wide = Math.max(0.5, ((spot.step / order.count) * share) / 2);
        const color = byLevel ? level[j] : bars > 1 ? (j % bars) / (bars - 1) : 0;
        const radius = (centered ? 1 : -1) * rounding * wide;
        const { x, y, dx, dy } = spot;
        if (inBlocks) {
          const pitch = look.block;
          const lit = Math.round(level[j] * blocks) * pitch;
          const glow = Math.round(trail[j] * blocks) * pitch;
          if (unlit > 0) bodies.add(x, y, dx, dy, wide, centered ? -full : 0, full, rounding * wide, color, unlit);
          if (trails > 0 && glow > lit) bodies.add(x, y, dx, dy, wide, centered ? -glow : 0, glow, rounding * wide, color, trails * 0.4);
          if (lit > 0) bodies.add(x, y, dx, dy, wide, centered ? -lit : 0, lit, rounding * wide, color, 1);
          const top = Math.round(peak[j] * blocks) * pitch;
          if (!peaks || top <= 0) continue;
          caps.add(x, y, dx, dy, wide, top - pitch, top - look.gap, rounding * wide, -1, 1);
          if (centered) caps.add(x, y, -dx, -dy, wide, top - pitch, top - look.gap, rounding * wide, -1, 1);
          continue;
        }
        const h = Math.max(centered ? line / 2 : line, level[j] * full);
        const t = trail[j] * full;
        if (trails > 0 && t > h + 0.5) bodies.add(x, y, dx, dy, wide, centered ? -t : 0, t, radius, color, trails * 0.45);
        bodies.add(x, y, dx, dy, wide, centered ? -h : 0, h, radius, color, 1);
        if (!peaks) continue;
        const thick = Math.max(1.5, size.height / 260);
        const top = Math.max(h, peak[j] * full) + thick * 1.6;
        caps.add(x, y, dx, dy, wide, top - thick / 2, top + thick / 2, thick, -1, 1);
        if (centered) caps.add(x, y, -dx, -dy, wide, top - thick / 2, top + thick / 2, thick, -1, 1);
      }
    }
  }

  private composeLines(size: Size): void {
    const { params } = this.env;
    const { ground, order, model, spot, row, rowTop, rowTrail, stroke } = this;
    const { full } = ground;
    const { bars } = model;
    const arc = (params.num("arc") / 180) * Math.PI;
    const closed = ground.kind === "ring" && params.num("arc") > 359.5;
    const both = order.other !== null;
    const centered = ground.way === 0 && !both;
    const n = ground.kind === "ring" ? 512 : Math.min(512, Math.max(160, order.count * 4));
    const peaks = params.bool("peaks");
    const trails = params.num("trails") > 0;
    stroke.width = (params.num("thickness") * size.height) / 1000;
    // Without effects (Minimal) no glow: its wide strokes cost most where the processor draws.
    stroke.glow = this.effects > 0 ? params.num("glow") : 0;
    stroke.reach = size.height * 0.028;
    for (let half = 0; half < 2; half += 1) {
      const { line, surface, peaks: top, trail } = this.curves[half];
      line.clear();
      surface.clear();
      top.clear();
      trail.clear();
      if (half && !both && !centered) continue;
      const index = half && both ? order.other! : order.index;
      const { count } = order;
      for (let i = 0; i < count; i += 1) {
        row[i] = model.level[index[i]];
        rowTop[i] = model.peak[index[i]];
        rowTrail[i] = model.trail[index[i]];
      }
      if (closed) {
        // Around a ring the highest notes meet the lowest: no step there.
        const seam = Math.max(2, Math.round(count * 0.06));
        for (let i = 1; i <= seam; i += 1) {
          const w = (1 - i / (seam + 1)) * 0.5;
          for (const list of [row, rowTop, rowTrail]) {
            const a = list[count - i];
            const b = list[i - 1];
            list[count - i] = a + (b - a) * w;
            list[i - 1] = b + (a - b) * w;
          }
        }
      }
      for (let k = 0; k < n + (closed ? 1 : 0); k += 1) {
        const at = closed ? k / n : k / (n - 1);
        const from = at * count - 0.5;
        const value = smoothAt(row, count, from, closed);
        const j = index[Math.max(0, Math.min(count - 1, Math.round(from)))];
        const color = bars > 1 ? (j % bars) / (bars - 1) : 0;
        place(ground, at, half ? -1 : 1, size, arc, this.turned, spot);
        const { x, y, dx, dy } = spot;
        line.add(x + dx * value * full, y + dy * value * full, color, value);
        surface.add(x, y, color, 0);
        surface.add(x + dx * value * full, y + dy * value * full, color, value);
        if (peaks) {
          const p = smoothAt(rowTop, count, from, closed) * full;
          top.add(x + dx * p, y + dy * p, color, p / full);
        }
        if (trails) {
          const t = smoothAt(rowTrail, count, from, closed) * full;
          trail.add(x, y, color, 0);
          trail.add(x + dx * t, y + dy * t, color, t / full);
        }
      }
    }
  }

  private colors(): GradientTable | RangeColors {
    const { params } = this.env;
    const table = params.gradient("colors");
    return params.bool("ranges") ? this.own.refresh(table, params, this.model.centers, this.model.bars) : table;
  }

  private get drawsLines(): boolean {
    const style = this.env.params.str("style");
    return style === "line" || style === "area";
  }

  drawGl(target: RenderTarget): void {
    const { shapes, floor, stroke, look } = this;
    if (!shapes) return;
    const { params } = this.env;
    this.compose({ width: target.width, height: target.height, aspect: target.width / target.height, ratio: 1 });
    const colors = this.colors();
    shapes.setColors(colors.data, colors.version, params.color("peak_color"));
    for (let pass = 0; pass < (floor.strength > 0 ? 2 : 1); pass += 1) {
      shapes.begin(target, pass ? floor : null);
      if (this.drawsLines) {
        const fill = params.num("fill");
        const trails = params.num("trails");
        for (const c of this.curves) {
          if (trails > 0) shapes.area(c.trail, trails * 0.35, look.fade, stroke.byHeight);
          if (fill > 0) shapes.area(c.surface, fill, params.str("style") === "area" ? look.fade : Math.max(0.6, look.fade), stroke.byHeight);
        }
        for (const c of this.curves) this.strokes(c, (path, accent) => {
          stroke.accent = accent;
          shapes.line(path, stroke);
        });
      } else {
        shapes.boxes(this.bodies, look);
        shapes.boxes(this.caps, look);
      }
      shapes.end();
    }
  }

  /** The curve itself, and the thinner line of its peaks. */
  private strokes(c: Curve, draw: (path: Path, accent: boolean) => void): void {
    const { stroke } = this;
    const { width, glow } = stroke;
    if (c.peaks.count) {
      stroke.width = Math.max(1, width * 0.4);
      stroke.glow = 0;
      stroke.alpha = 0.6;
      draw(c.peaks, true);
      stroke.width = width;
      stroke.glow = glow;
    }
    stroke.alpha = 1;
    if (width >= 0.3) draw(c.line, false);
  }

  draw2d(ctx: CanvasRenderingContext2D, size: Size): void {
    const { params } = this.env;
    this.compose(size);
    const { ground, floor, look, stroke } = this;
    const colors = this.colors();
    const accent = params.css("peak_color");
    if (this.drawsLines) {
      const byHeight = stroke.byHeight ? heightStyle(ctx, ground, colors) : null;
      const fill = params.num("fill");
      const trails = params.num("trails");
      for (const c of this.curves) {
        if (!c.line.count) continue;
        const style = byHeight ?? alongStyle(ctx, ground, c.line, colors, size);
        if (trails > 0) drawArea(ctx, c.trail, trails * 0.35, style);
        if (fill > 0) drawArea(ctx, c.surface, fill, style);
      }
      fadeToFoot(ctx, ground, params.str("style") === "area" ? look.fade : Math.max(0.6, look.fade), size);
      for (const c of this.curves) {
        if (!c.line.count) continue;
        const style = byHeight ?? alongStyle(ctx, ground, c.line, colors, size);
        this.strokes(c, (path, peak) => drawLine(ctx, path, stroke, peak ? accent : style));
      }
    } else {
      const byHeight = look.byHeight ? heightStyle(ctx, ground, colors) : null;
      drawBoxes(ctx, this.bodies, colors, accent, byHeight);
      cutBlocks(ctx, ground, look, size);
      fadeToFoot(ctx, ground, look.fade, size);
      drawBoxes(ctx, this.caps, colors, accent, null);
    }
    if (this.effects > 0) reflect(ctx, floor, size);
  }

  dispose(): void {
    // The scope frees what is on the graphics card.
  }
}

export const create: LayerModule["create"] = async (env) => new Spectrum(env as unknown as LayerEnv<P>, env.gl ? await GlShapes.create(env.gl, ["boxes", "lines", "fills"]) : null);
