import type { RenderTarget } from "../../render/gl/targets";
import type { LayerEnv, LayerInstance, LayerModule, Size, UpdateContext } from "../../render/types";
import { Afterglow, Afterglow2d, keepFor } from "../shared/afterglow";
import { Boxes, Path, type BoxLook, type Ground, type LineLook } from "../shared/shapes";
import { alongStyle, drawArea, drawBoxes, drawLine, heightStyle } from "../shared/shapes-2d";
import { GlShapes } from "../shared/shapes-gl";
import { MAX_POINTS, Trace, type TraceSettings } from "./model";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

/** One line of the picture and the surface that belongs to it. */
interface Lane {
  line: Path;
  /** The lower edge of a mirrored shape. */
  under: Path;
  surface: Path;
  dots: Boxes;
  ground: Ground;
}
const lane = (): Lane => ({ line: new Path(MAX_POINTS + 2), under: new Path(MAX_POINTS + 2), surface: new Path(MAX_POINTS * 2 + 4), dots: new Boxes(256), ground: { kind: "x", foot: 0, way: 0, cx: 0, cy: 0, radius: 0, full: 1 } });

class Waveform implements LayerInstance {
  dirty = true;
  private readonly trace = new Trace();
  private readonly settings: TraceSettings = { span: 20, trigger: true, auto: true, smooth: 0, stereo: false, time: 0 };
  private readonly lanes: [Lane, Lane] = [lane(), lane()];
  private used = 1;
  private readonly stroke: LineLook = { width: 1, glow: 0, reach: 0, byHeight: false, alpha: 1, accent: false };
  private readonly look: BoxLook = { full: 1, byHeight: false, fade: 0, block: 0, gap: 0 };
  private readonly flat = new Afterglow2d();
  private readonly grid = new Boxes(200);
  private readonly gridFor = new Float64Array(4).fill(-1);
  private readonly plain: BoxLook = { full: 1, byHeight: false, fade: 0, block: 0, gap: 0 };
  private readonly envelope = new Float32Array(MAX_POINTS);
  /** The outlines of both channels, followed softly: a surface that jumps with every wave would flicker. */
  private readonly outlines = [new Float32Array(MAX_POINTS), new Float32Array(MAX_POINTS)] as const;
  private dt = 0;
  private turned = 0;
  private keep = 0;
  /** Of the quality: without effects there is no glow. */
  private effects = 1;

  constructor(
    private readonly env: LayerEnv<P>,
    private readonly shapes: GlShapes | null,
    private readonly glow: Afterglow | null,
  ) {}

  update(ctx: UpdateContext): void {
    const { params } = this.env;
    const s = this.settings;
    const xy = params.str("layout") === "xy";
    s.span = params.num("span");
    s.trigger = params.bool("trigger") && !xy;
    s.auto = params.bool("auto");
    s.smooth = params.num("smooth");
    s.stereo = xy || params.str("stereo") !== "mix";
    s.time = ctx.time;
    this.trace.step(ctx.frame, ctx.dt, s);
    this.keep = keepFor(params.num("afterglow"), ctx.dt);
    this.turned = (this.turned + (params.num("spin") / 60) * Math.PI * 2 * ctx.dt) % (Math.PI * 2);
    this.dt = ctx.dt;
    this.effects = ctx.quality.effects;
    this.dirty = true;
  }

  private compose(size: Size): void {
    const { params } = this.env;
    const { stroke } = this;
    stroke.width = Math.max(1, (params.num("thickness") * size.height) / 1000);
    // Without effects (Minimal) no glow: its wide strokes cost most where the processor draws.
    stroke.glow = this.effects > 0 ? params.num("glow") : 0;
    stroke.reach = size.height * 0.03;
    stroke.byHeight = params.str("color_by") === "height";
    stroke.alpha = 1;
    this.look.byHeight = stroke.byHeight;
    for (const l of this.lanes) {
      l.line.clear();
      l.under.clear();
      l.surface.clear();
      l.dots.clear();
    }
    this.composeGrid(size);
    if (params.str("layout") === "xy") return this.composeXy(size);
    const stereo = params.str("stereo");
    const circle = params.str("layout") === "circle";
    this.used = stereo === "mix" ? 1 : 2;
    for (let k = 0; k < this.used; k += 1) {
      const { ground } = this.lanes[k];
      const values = k ? this.trace.right : this.trace.left;
      if (circle) {
        const half = Math.min(size.width, size.height) / 2;
        ground.kind = "ring";
        ground.cx = size.width / 2;
        ground.cy = size.height / 2;
        // One above the other: the right channel runs outside.
        ground.radius = ground.foot = half * params.num("radius") * (stereo === "lanes" ? (k ? 1.15 : 0.75) : 1);
        ground.full = Math.max(1, half * params.num("height") * (stereo === "lanes" ? 0.4 : 0.7));
      } else {
        ground.kind = "x";
        ground.foot = size.height * (stereo === "lanes" ? (k ? 0.75 : 0.25) : 0.5);
        ground.full = Math.max(1, size.height * params.num("height") * (stereo === "lanes" ? 0.24 : 0.48));
      }
      this.look.full = ground.full;
      this.row(this.lanes[k], values, size, k);
    }
  }

  /** `at` 0–1 along the line, `value` −1…1 → a point. */
  private point(to: Path, ground: Ground, at: number, value: number, size: Size, color: number, height: number): void {
    if (ground.kind === "ring") {
      const angle = this.turned - Math.PI / 2 + at * Math.PI * 2;
      const r = Math.max(0, ground.radius + value * ground.full);
      to.add(ground.cx + Math.cos(angle) * r, ground.cy + Math.sin(angle) * r, color, height);
    } else to.add(at * size.width, ground.foot - value * ground.full, color, height);
  }

  private row(l: Lane, values: Float32Array, size: Size, channel: number): void {
    const { params } = this.env;
    const { count } = this.trace;
    const { ground } = l;
    const ring = ground.kind === "ring";
    const style = params.str("style");
    // Two lines on top of each other: each in its own half of the colors.
    const over = params.str("stereo") === "overlay";
    const hue = (at: number) => (over ? (channel ? 0.6 + 0.4 * at : 0.4 * at) : ring ? 1 - Math.abs(2 * at - 1) : at);
    if (style === "dots") {
      const n = params.num("dots");
      const wide = Math.max(this.stroke.width, 1.5);
      const r = Math.min(wide, ((ring ? Math.PI * 2 * ground.radius : size.width) / n) * 0.48);
      for (let i = 0; i < n; i += 1) {
        const at = ring ? i / n : (i + 0.5) / n;
        const value = clamp(this.around(values, at, ring));
        const angle = this.turned - Math.PI / 2 + at * Math.PI * 2;
        const dx = ring ? Math.cos(angle) : 0;
        const dy = ring ? Math.sin(angle) : -1;
        const x = ring ? ground.cx + dx * ground.radius : at * size.width;
        const y = ring ? ground.cy + dy * ground.radius : ground.foot;
        const to = value * ground.full;
        l.dots.add(x, y, dx, dy, r, to - r, to + r, r, hue(at), 0.45 + 0.55 * Math.min(1, Math.abs(value) * 2.5));
      }
      return;
    }
    if (style === "mirrored") this.rectify(values, count, this.outlines[channel]);
    const source = style === "mirrored" ? this.outlines[channel] : values;
    const n = Math.min(count, Math.max(200, Math.round(size.width / 1.5)));
    for (let i = 0; i < n + (ring ? 1 : 0); i += 1) {
      const at = ring ? i / n : i / (n - 1);
      const value = clamp(this.around(source, at, ring));
      const h = Math.abs(value);
      const color = hue(at);
      this.point(l.line, ground, at, value, size, color, h);
      if (style === "line") continue;
      this.point(l.surface, ground, at, style === "mirrored" ? -value : 0, size, color, style === "mirrored" ? h : 0);
      this.point(l.surface, ground, at, value, size, color, h);
      if (style === "mirrored") this.point(l.under, ground, at, -value, size, color, h);
    }
  }

  /** A sample at 0–1; around a ring the end flows into the beginning. */
  private around(values: Float32Array, at: number, ring: boolean): number {
    const { count } = this.trace;
    const p = at * (count - 1);
    const k = Math.min(count - 2, Math.floor(p));
    const value = values[k] + (values[k + 1] - values[k]) * (p - k);
    if (!ring || at < 0.86) return value;
    const w = (at - 0.86) / 0.14;
    const smooth = w * w * (3 - 2 * w);
    return value + (values[0] - value) * smooth;
  }

  /** The outline of the wave: how far it swings around each moment. */
  private rectify(values: Float32Array, count: number, held: Float32Array): void {
    const { envelope, dt } = this;
    const reach = Math.max(2, Math.round(count / 90));
    let high = 0;
    const fall = 1 / reach;
    for (let i = 0; i < count; i += 1) envelope[i] = high = Math.max(Math.abs(values[i]), high - high * fall);
    high = 0;
    for (let i = count - 1; i >= 0; i -= 1) envelope[i] = high = Math.max(envelope[i], high - high * fall);
    for (let round = 0; round < 3; round += 1) {
      let sum = envelope[0];
      for (let i = 0; i < count; i += 1) envelope[i] = sum += (envelope[i] - sum) * (2 / reach);
      for (let i = count - 1; i >= 0; i -= 1) envelope[i] = sum += (envelope[i] - sum) * (2 / reach);
    }
    const up = dt === 0 ? 1 : 1 - Math.exp(-dt / 0.045);
    const down = dt === 0 ? 1 : 1 - Math.exp(-dt / 0.2);
    for (let i = 0; i < count; i += 1) held[i] += (envelope[i] - held[i]) * (envelope[i] > held[i] ? up : down);
  }

  /** Ten divisions across and eight up (a square of eight for X/Y), with fine steps on the middle lines. */
  private composeGrid(size: Size): void {
    const { grid } = this;
    const strength = this.env.params.num("grid");
    const layout = this.env.params.str("layout");
    // The same lines until something about them changes.
    if (strength === this.gridFor[0] && size.width === this.gridFor[1] && size.height === this.gridFor[2] && (layout === "xy" ? 1 : layout === "circle" ? 2 : 0) === this.gridFor[3]) return;
    this.gridFor[0] = strength;
    this.gridFor[1] = size.width;
    this.gridFor[2] = size.height;
    this.gridFor[3] = layout === "xy" ? 1 : layout === "circle" ? 2 : 0;
    grid.clear();
    if (strength <= 0 || layout === "circle") return;
    const xy = layout === "xy";
    const side = Math.min(size.width, size.height) * 0.96;
    const width = xy ? side : size.width;
    const height = xy ? side : size.height;
    const left = (size.width - width) / 2;
    const top = (size.height - height) / 2;
    const across = xy ? 8 : 10;
    const thin = Math.max(0.5, size.height / 1440);
    const alpha = 0.32 * strength;
    for (let k = 0; k <= across; k += 1) {
      const x = left + (width * k) / across;
      grid.add(x, top + height, 0, -1, thin * (k === across / 2 ? 1.4 : 1), 0, height, 0, 0.5, alpha);
    }
    for (let k = 0; k <= 8; k += 1) {
      const y = top + (height * k) / 8;
      grid.add(left, y, 1, 0, thin * (k === 4 ? 1.4 : 1), 0, width, 0, 0.5, alpha);
    }
    const tick = Math.min(width / across, height / 8) * 0.07;
    for (let k = 1; k < across * 5; k += 1) if (k % 5) grid.add(left + (width * k) / (across * 5), size.height / 2 + tick, 0, -1, thin, 0, tick * 2, 0, 0.5, alpha);
    for (let k = 1; k < 40; k += 1) if (k % 5) grid.add(size.width / 2 - tick, top + (height * k) / 40, 1, 0, thin, 0, tick * 2, 0, 0.5, alpha);
  }

  private composeXy(size: Size): void {
    const { params } = this.env;
    const { left, right, count } = this.trace;
    const { line, ground } = this.lanes[0];
    this.used = 1;
    ground.kind = "ring";
    ground.cx = size.width / 2;
    ground.cy = size.height / 2;
    ground.radius = ground.foot = 0;
    ground.way = 1;
    const half = (Math.min(size.width, size.height) / 2) * 0.96;
    ground.full = Math.max(1, half);
    const scale = half * params.num("height") * 1.4;
    const upright = params.bool("upright");
    const limit = half / Math.max(1, scale);
    for (let i = 0; i < count; i += 1) {
      const l = left[i];
      const r = right[i];
      // Turned by 45°, what both sides share points up and what differs goes to the sides.
      let x = upright ? (r - l) * Math.SQRT1_2 : l;
      let y = upright ? (l + r) * Math.SQRT1_2 : r;
      const far = Math.hypot(x, y);
      if (far > limit) {
        x *= limit / far;
        y *= limit / far;
      }
      line.add(ground.cx + x * scale, ground.cy - y * scale, i / (count - 1), Math.min(1, (far * scale) / half));
    }
  }

  drawGl(target: RenderTarget): void {
    const { shapes, glow, stroke, look } = this;
    if (!shapes || !glow) return;
    const { params } = this.env;
    this.compose({ width: target.width, height: target.height, aspect: target.width / target.height, ratio: 1 });
    const colors = params.gradient("colors");
    shapes.setColors(colors.data, colors.version);
    const beam = params.bool("beam");
    const kept = beam || this.keep > 0;
    let onto = target;
    if (kept) onto = glow.begin(target.width, target.height, this.keep);
    else glow.rest();
    shapes.begin(onto);
    const style = params.str("style");
    const xy = params.str("layout") === "xy";
    // A beam spreads the same light over the whole line: brightness doesn't depend on how many pieces it has.
    if (beam) stroke.alpha = this.lightOf(target.height) * (this.keep > 0 ? Math.max(0.25, 1.6 * (1 - this.keep)) : 1);
    for (let k = 0; k < this.used; k += 1) {
      const l = this.lanes[k];
      if (l.surface.count) shapes.area(l.surface, style === "mirrored" ? 0.6 : 0.3, 0, stroke.byHeight);
      if (l.dots.count) shapes.boxes(l.dots, look);
      if (beam && (xy || style === "line")) shapes.beam(l.line, stroke);
      else shapes.line(l.line, stroke);
      if (l.under.count) shapes.line(l.under, stroke);
    }
    shapes.end();
    if (kept) glow.finish(target, beam ? 1.5 : 1);
    // The grid is on the glass, in front of the light.
    if (this.grid.count) {
      shapes.begin(target);
      shapes.boxes(this.grid, this.plain);
      shapes.end();
    }
  }

  private lightOf(height: number): number {
    const { count } = this.trace;
    return ((height / 720) * 1.35 * 1024) / Math.max(64, count);
  }

  draw2d(ctx: CanvasRenderingContext2D, size: Size): void {
    const { params } = this.env;
    this.compose(size);
    const { stroke, keep } = this;
    const onto = keep > 0 ? this.flat.begin(size, keep) : ctx;
    if (keep <= 0) this.flat.rest();
    if (!onto) return;
    const beam = params.bool("beam");
    // Where strokes stay, wide faint ones would pile up to a veil that eight bits can't fade: the glow is drawn
    // over what stays, for this frame only, and a line drawn again on itself is fainter.
    const glow = stroke.glow;
    if (keep > 0) {
      stroke.glow = 0;
      stroke.alpha = Math.max(0.3, Math.min(1, 2.5 * (1 - keep)));
    }
    this.strokes(onto, size, beam, true);
    if (onto === ctx) return this.drawGrid(ctx);
    this.flat.finish(ctx);
    if (glow > 0.02) {
      stroke.glow = glow;
      stroke.alpha = 0.35;
      this.strokes(ctx, size, beam, false);
    }
    this.drawGrid(ctx);
  }

  private strokes(onto: CanvasRenderingContext2D, size: Size, beam: boolean, all: boolean): void {
    const { params } = this.env;
    const { stroke } = this;
    const colors = params.gradient("colors");
    const style = params.str("style");
    for (let k = 0; k < this.used; k += 1) {
      const l = this.lanes[k];
      const byHeight = stroke.byHeight ? heightStyle(onto, l.ground, colors) : null;
      const paint = byHeight ?? alongStyle(onto, l.ground, l.line, colors, size);
      if (all && l.surface.count) drawArea(onto, l.surface, style === "mirrored" ? 0.6 : 0.3, paint);
      if (all && l.dots.count) drawBoxes(onto, l.dots, colors, "#fff", byHeight);
      if (!l.line.count) continue;
      if (beam) onto.globalCompositeOperation = "lighter";
      drawLine(onto, l.line, stroke, paint);
      if (l.under.count) drawLine(onto, l.under, stroke, paint);
      onto.globalCompositeOperation = "source-over";
    }
  }

  private drawGrid(ctx: CanvasRenderingContext2D): void {
    if (this.grid.count) drawBoxes(ctx, this.grid, this.env.params.gradient("colors"), "#fff", null);
  }

  dispose(): void {
    this.flat.rest();
  }
}

const clamp = (x: number) => (x > 1 ? 1 : x < -1 ? -1 : x);

export const create: LayerModule["create"] = async (env) => {
  const scope = env.gl;
  const [shapes, glow] = scope ? await Promise.all([GlShapes.create(scope, ["lines", "beam", "fills", "boxes"]), Afterglow.create(scope)]) : [null, null];
  return new Waveform(env as unknown as LayerEnv<P>, shapes, glow);
};
