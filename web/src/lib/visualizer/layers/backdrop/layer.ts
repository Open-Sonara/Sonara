/**
 * The cover as a background: a small, blurred copy, enlarged, bent slowly, and brought to a brightness that text can
 * stand on, whatever the cover looks like.
 */
import { glide } from "../../analysis/features";
import type { Program } from "../../render/gl/program";
import type { LayerEnv, LayerInstance, LayerModule, Size, UpdateContext } from "../../render/types";
import { luminance, toCss } from "../../scene/color";
import { Covers, CoverTurn, exposure, softCover, type CoverSource, type Exposure, type Soft } from "../shared/cover";
import { ease } from "../shared/ink";
import { FAR_SHIFT, Viewpoint } from "../shared/parallax";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

const HEAD = `
uniform sampler2D uSoftA, uSoftB;
uniform float uMix, uSizeA, uSizeB, uPhase, uFlow, uZoom, uSaturation, uTint, uVignette, uSwell, uLight, uLimit;
uniform vec2 uDrift, uGradeA, uGradeB;
/** Smooth between the few pixels of a small picture (cubic, from four samples). */
vec3 cubic(sampler2D s, vec2 uv, float size) {
  vec2 at = uv * size - 0.5, i = floor(at), f = at - i;
  vec2 f2 = f * f, f3 = f2 * f;
  vec2 w0 = (1.0 - 3.0 * f + 3.0 * f2 - f3) / 6.0, w1 = (4.0 - 6.0 * f2 + 3.0 * f3) / 6.0, w3 = f3 / 6.0, w2 = 1.0 - w0 - w1 - w3;
  vec2 g0 = w0 + w1, g1 = w2 + w3;
  vec2 a = (i - 0.5 + w1 / g0) / size, b = (i + 1.5 + w3 / g1) / size;
  return (texture(s, a).rgb * g0.x + texture(s, vec2(b.x, a.y)).rgb * g1.x) * g0.y + (texture(s, vec2(a.x, b.y)).rgb * g0.x + texture(s, b).rgb * g1.x) * g1.y;
}
vec3 cover(vec2 p) {
  vec2 uv = vec2(p.x, -p.y) * 0.5 + 0.5;
  vec3 to = pow(cubic(uSoftB, uv, uSizeB), vec3(uGradeB.x)) * uGradeB.y;
  return uMix >= 1.0 ? to : mix(pow(cubic(uSoftA, uv, uSizeA), vec3(uGradeA.x)) * uGradeA.y, to, uMix);
}
`;
const BODY = `
vec4 draw(vec2 uv) {
  float aspect = uResolution.x / uResolution.y;
  vec2 p = (uv * 2.0 - 1.0) * vec2(min(1.0, aspect), min(1.0, 1.0 / aspect)) / uZoom + uDrift;
  vec3 c;
  if (uFlow > 0.01) {
    float t = uPhase;
    // Two copies that turn against each other, bent like slow water, and a mask that lets either through.
    vec2 bend = vec2(sin(p.y * 2.3 + t * 0.31) + 0.6 * sin(p.y * 4.1 - t * 0.23 + p.x * 1.3), cos(p.x * 2.1 - t * 0.27) + 0.6 * sin(p.x * 3.7 + t * 0.19 + p.y * 1.7));
    vec2 a = turned(uFlow * 0.9 * sin(t * 0.061)) * p + bend * 0.17 * uFlow;
    vec2 b = turned(-uFlow * (1.1 + 0.8 * sin(t * 0.047 + 1.0))) * p * 1.35 - bend.yx * 0.22 * uFlow + 0.2;
    float mask = smoothstep(0.3, 0.7, noise(p * 1.5 + vec2(t * 0.09, -t * 0.07)));
    c = mix(cover(a), cover(b), mask * 0.75 * uFlow);
  } else c = cover(p);
  float grey = luma(c);
  // What still sticks out (a lamp, white letters) is held down, softly.
  float much = grey / uLimit;
  float strong = max(c.r, max(c.g, c.b)), pale = 1.0 - (strong - min(c.r, min(c.g, c.b))) / max(strong, 0.001);
  if (much > 1.0) c *= (1.0 + 0.4 * log(much)) / much;
  grey = luma(c);
  // Pale colors get more of it than strong ones: darkened, they would only be mud.
  c = max(mix(vec3(grey), c, uSaturation * (1.0 + 1.1 * pale * pale + 0.35 * log(max(1.0, much)))), 0.0);
  c = mix(c, ramp(clamp(grey * 1.6 + 0.15 * (uv.x + uv.y - 1.0), 0.0, 1.0)) * (0.35 + grey * 1.3), uTint);
  vec2 q = uv * 2.0 - 1.0;
  c *= uSwell * (1.0 - uVignette * 0.62 * smoothstep(0.35, 1.75, dot(q, q)));
  // Light grounds stay light: the cover is only a breath of color on them.
  c = mix(c, uBackground.rgb * (1.0 - uVignette * 0.05 * dot(q, q)) + (c - grey) * 0.35, uLight);
  return vec4(clamp(c, 0.0, 1.0) + grain() / 160.0, 1.0);
}`;

/** What the shader does to a color, for a whole small picture at once (0–255). Changes `data`. */
export function gradePixels(data: Uint8ClampedArray, { power, factor }: Exposure, limit: number, saturation: number): void {
  const curve = new Float32Array(256);
  for (let i = 0; i < 256; i += 1) curve[i] = (i / 255) ** power * factor;
  for (let i = 0; i < data.length; i += 4) {
    let r = curve[data[i]];
    let g = curve[data[i + 1]];
    let b = curve[data[i + 2]];
    const strong = Math.max(r, g, b);
    const pale = 1 - (strong - Math.min(r, g, b)) / Math.max(strong, 0.001);
    const much = (0.2126 * r + 0.7152 * g + 0.0722 * b) / limit;
    if (much > 1) {
      const k = (1 + 0.4 * Math.log(much)) / much;
      r *= k;
      g *= k;
      b *= k;
    }
    const grey = 0.2126 * r + 0.7152 * g + 0.0722 * b;
    const more = saturation * (1 + 1.1 * pale * pale + 0.35 * Math.log(Math.max(1, much)));
    data[i] = (grey + (r - grey) * more) * 255;
    data[i + 1] = (grey + (g - grey) * more) * 255;
    data[i + 2] = (grey + (b - grey) * more) * 255;
  }
}

/** The brightness its light parts end at (relative luminance), for the parameter's 0–1. */
export const goalOf = (brightness: number) => 0.004 + 0.3 * brightness ** 1.6;

class Backdrop implements LayerInstance {
  dirty = true;
  target = { scale: 1 };
  drawGl?: LayerInstance["drawGl"];
  draw2d?: LayerInstance["draw2d"];
  private readonly cover = new CoverTurn();
  private readonly covers: Covers | null;
  private readonly grade: Exposure = { power: 1, factor: 1 };
  private phase: number;
  private readonly view = new Viewpoint();
  private swell = 0;
  /** For Canvas 2D: the last few graded copies. */
  private readonly graded: { of: HTMLCanvasElement; key: number; canvas: HTMLCanvasElement }[] = [];

  constructor(
    private readonly env: LayerEnv<P>,
    private readonly program: Program | null,
  ) {
    this.phase = env.seed * 100;
    this.covers = env.gl ? new Covers(env.gl.context, env.quality.textureSize) : null;
    if (program) this.drawGl = (target) => this.withGl(target);
    else this.draw2d = (ctx, size) => this.flat(ctx, size);
  }

  update(ctx: UpdateContext): void {
    const { params } = this.env;
    this.cover.update(ctx, 1.6, true);
    this.phase += ctx.dt;
    this.view.update(ctx);
    this.swell += (ctx.frame.bass * ctx.motion - this.swell) * glide(ctx.dt, ctx.frame.bass > this.swell ? 0.12 : 0.5);
    // Nothing in it is sharp: half the pixels each way look the same.
    this.target.scale = params.num("blur") < 0.15 ? 1 : ctx.quality.shaderSteps >= 0.8 ? 0.5 : 0.34;
  }

  private soft(source: CoverSource): Soft | null {
    return softCover(source, Math.max(0.03, this.env.params.num("blur")));
  }

  private withGl(target: Parameters<NonNullable<LayerInstance["drawGl"]>>[0]): void {
    const { env, covers, program, cover } = this;
    const { params, palette } = env;
    const { now, before } = cover;
    if (!env.gl || !covers || !program || !now) return;
    const sharp = params.num("blur") < 0.03;
    const soft = this.soft(now);
    const old = before ? this.soft(before) : soft;
    if (!soft || !old) return;
    const b = sharp ? now : soft.canvas;
    const a = before && sharp ? before : old.canvas;
    covers.keep(a, b);
    const to = covers.texture(b);
    const from = covers.texture(a) ?? to;
    if (!to) return;
    const goal = goalOf(params.num("brightness"));
    const drift = params.num("drift") * 0.16;
    const p = program.use().t("uSoftA", from).t("uSoftB", to);
    p.f("uMix", before ? ease(cover.way) : 1).f("uSizeA", from!.width).f("uSizeB", to.width);
    exposure(old, goal, this.grade);
    p.f("uGradeA", this.grade.power, this.grade.factor);
    exposure(soft, goal, this.grade);
    p.f("uGradeB", this.grade.power, this.grade.factor);
    p.f("uPhase", this.phase).f("uFlow", params.num("flow")).f("uZoom", params.num("zoom")).f("uSaturation", params.num("saturation")).f("uTint", params.num("tint")).f("uVignette", params.num("vignette"));
    // Far away: the picture moves with the viewpoint by a fifth of the cover's way (sampled the other way round).
    const depth = params.num("parallax") * FAR_SHIFT;
    p.f("uDrift", drift * Math.sin(this.phase * 0.071) + this.view.x * depth, drift * Math.cos(this.phase * 0.053) + this.view.y * depth);
    p.f("uSwell", this.level()).f("uLimit", 1.1 * goal ** (1 / 2.2)).f("uLight", luminance(palette.background) > 0.4 ? 1 : 0);
    env.gl.draw(program, target);
  }

  private level(): number {
    return 0.94 + 0.22 * this.env.params.num("react") * this.swell;
  }

  private flat(ctx: CanvasRenderingContext2D, { width, height }: Size): void {
    const { params, palette } = this.env;
    const { now, before, way } = this.cover;
    if (!now) return;
    ctx.imageSmoothingQuality = "high";
    if (before) this.lay(ctx, before, 1, width, height);
    this.lay(ctx, now, before ? ease(way) : 1, width, height);
    if (luminance(palette.background) > 0.4) {
      ctx.fillStyle = toCss(palette.background, 0.86);
      ctx.fillRect(0, 0, width, height);
      return;
    }
    const dark = ctx.createRadialGradient(width / 2, height / 2, 0, width / 2, height / 2, Math.hypot(width, height) / 2);
    dark.addColorStop(0.3, "rgba(0,0,0,0)");
    dark.addColorStop(1, `rgba(0,0,0,${0.55 * params.num("vignette")})`);
    ctx.fillStyle = dark;
    ctx.fillRect(0, 0, width, height);
  }

  /** Twice, turned against each other, for the flow. Darkening and lightening with plain rectangles. */
  private lay(ctx: CanvasRenderingContext2D, source: CoverSource, alpha: number, width: number, height: number): void {
    const { params } = this.env;
    const soft = this.soft(source);
    if (!soft) return;
    const picture = this.gradedCopy(soft);
    const flow = params.num("flow");
    const side = Math.max(width, height) * params.num("zoom") * (1 + 0.45 * flow);
    const drift = params.num("drift") * 0.08 * side;
    const depth = params.num("parallax") * FAR_SHIFT * (height / 2);
    const x = width / 2 + drift * Math.sin(this.phase * 0.071) - this.view.x * depth;
    const y = height / 2 + drift * Math.cos(this.phase * 0.053) + this.view.y * depth;
    const put = (angle: number, scale: number, a: number) => {
      ctx.save();
      ctx.globalAlpha = a;
      ctx.translate(x, y);
      ctx.rotate(angle);
      ctx.drawImage(picture, (-side * scale) / 2, (-side * scale) / 2, side * scale, side * scale);
      ctx.restore();
    };
    put(flow * 0.5 * Math.sin(this.phase * 0.061), 1, alpha);
    if (flow > 0.01) put(-flow * (1.1 + 0.8 * Math.sin(this.phase * 0.047 + 1)), 1.4, alpha * 0.45 * flow);
    const swell = this.level() - 0.94;
    if (swell > 0.004) {
      ctx.globalCompositeOperation = "lighter";
      put(flow * 0.5 * Math.sin(this.phase * 0.061), 1, alpha * swell);
      ctx.globalCompositeOperation = "source-over";
    }
    ctx.globalAlpha = 1;
  }

  /** The soft copy with brightness and color as wanted: worked out once, not per frame. */
  private gradedCopy(soft: Soft): HTMLCanvasElement {
    const { params } = this.env;
    const goal = goalOf(Math.round(params.num("brightness") * 40) / 40);
    const saturation = Math.round(params.num("saturation") * 20) / 20;
    const key = goal * 1000 + saturation;
    const { graded } = this;
    for (let i = 0; i < graded.length; i += 1) if (graded[i].of === soft.canvas && graded[i].key === key) return graded[i].canvas;
    const { width, height } = soft.canvas;
    const canvas = graded.length < 4 ? document.createElement("canvas") : graded.shift()!.canvas;
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext("2d");
    const from = soft.canvas.getContext("2d");
    if (!ctx || !from) return soft.canvas;
    const picture = from.getImageData(0, 0, width, height);
    gradePixels(picture.data, exposure(soft, goal, this.grade), 1.1 * goal ** (1 / 2.2), saturation);
    ctx.putImageData(picture, 0, 0);
    graded.push({ of: soft.canvas, key, canvas });
    return canvas;
  }

  dispose(): void {
    for (const { canvas } of this.graded.splice(0)) canvas.width = canvas.height = 0;
    this.covers?.dispose();
  }
}

export const create: LayerModule["create"] = async (anyEnv) => {
  const env = anyEnv as unknown as LayerEnv<P>;
  return new Backdrop(env, env.gl ? await env.gl.program(BODY, { before: HEAD, label: "blurred cover" }) : null);
};
