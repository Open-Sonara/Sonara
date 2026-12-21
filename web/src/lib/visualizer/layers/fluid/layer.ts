/**
 * Ink in water: stable fluids (Stam) on the graphics card, smaller than the picture. Each frame: forces where the
 * streams are, a push outward on beats, whirls kept alive (vorticity confinement), the flow made free of sources
 * (divergence, pressure by Jacobi steps, its gradient taken away), then the flow and the ink carried along it
 * (semi-Lagrangian advection), both fading. Where the graphics card can't draw into half floats, velocity and pressure
 * are stored as two 8-bit numbers each (PACKED) and read without the card's filtering.
 *
 * Units: places in picture heights, speeds in picture heights per second. Pressure and divergence are kept "per cell",
 * so every stored number is about 0–1 whatever the resolution.
 */
import type { QualitySettings } from "../../render/quality";
import type { Program } from "../../render/gl/program";
import type { GlScope } from "../../render/gl/scope";
import { ParamUniforms, uniformLines } from "../../render/gl/shader-layer";
import type { PingPong, RenderTarget } from "../../render/gl/targets";
import type { LayerEnv, LayerInstance, LayerModule, UpdateContext } from "../../render/types";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

/** Splats at most per frame: the streams, a beat, the pointer. */
const SPLATS = 8;

export interface FluidSize {
  /** Cells of the simulation along the longer side. */
  sim: number;
  /** Texels of the ink along the longer side. */
  dye: number;
  /** Jacobi steps for the pressure. */
  iterations: number;
}

/** How fine the simulation is, by quality; on processor-drawn WebGL as small as it gets. */
export function fluidSize(quality: QualitySettings, software: boolean): FluidSize {
  if (software) return { sim: 64, dye: 192, iterations: 8 };
  const steps = Math.max(0.25, Math.min(2, quality.shaderSteps));
  const sim = Math.round(Math.max(96, Math.min(384, 256 * steps)) / 8) * 8;
  return { sim, dye: Math.min(quality.textureSize, sim * 3), iterations: Math.round(10 + 14 * Math.min(1.5, steps)) };
}

/** Width and height for a longer side and the picture's shape. */
export function gridOf(long: number, aspect: number): [number, number] {
  const a = Number.isFinite(aspect) ? Math.max(0.1, Math.min(10, aspect)) : 1;
  return a >= 1 ? [long, Math.max(8, Math.round(long / a))] : [Math.max(8, Math.round(long * a)), long];
}

/** Where stream `i` of `n` sits (picture heights from the middle, y up) and which way it pushes, at a time. */
export function stream(i: number, n: number, time: number, aspect: number, out: Float32Array): void {
  const around = (2 * Math.PI * i) / n + time * 0.05 + (n === 1 ? 0.6 : 0);
  const reach = n === 1 ? 0.35 : 0.5;
  out[0] = Math.sin(around) * reach * Math.min(aspect, 1.6);
  out[1] = Math.cos(around) * reach * 0.85;
  // Mostly along the circle, swinging slowly in and out, so the streams meet and curl.
  const heading = around + Math.PI / 2 + 0.7 * Math.sin(time * 0.23 + i * 1.7);
  out[2] = Math.sin(heading);
  out[3] = Math.cos(heading);
}

const COMMON = `
uniform vec2 uCells;
#ifdef PACKED
vec2 pack16(float v) { v = clamp(v * 0.5 + 0.5, 0.0, 1.0) * 65535.0; float hi = floor(v / 256.0); return vec2(hi, v - hi * 256.0) / 255.0; }
float unpack16(vec2 p) { return (floor(p.x * 255.0 + 0.5) * 256.0 + floor(p.y * 255.0 + 0.5)) / 65535.0 * 2.0 - 1.0; }
const float RANGE = 8.0;
vec4 putVector(vec2 v) { return vec4(pack16(v.x / RANGE), pack16(v.y / RANGE)); }
vec2 vectorIn(sampler2D s, ivec2 p) { vec4 t = texelFetch(s, p, 0); return vec2(unpack16(t.xy), unpack16(t.zw)) * RANGE; }
vec4 putNumber(float x) { return vec4(pack16(x / RANGE), 0.0, 1.0); }
float numberIn(sampler2D s, ivec2 p) { return unpack16(texelFetch(s, p, 0).xy) * RANGE; }
// Ink at half strength (so up to 2 fits), rounded up or down at random: small amounts still add up and fade.
vec4 inkIn(sampler2D s, vec2 uv) { return texture(s, uv) * 2.0; }
vec4 putInk(vec4 ink) { return floor(clamp(ink * 0.5, 0.0, 1.0) * 255.0 + jitter()) / 255.0; }
#else
vec4 putVector(vec2 v) { return vec4(v, 0.0, 1.0); }
vec2 vectorIn(sampler2D s, ivec2 p) { return texelFetch(s, p, 0).xy; }
vec4 putNumber(float x) { return vec4(x, 0.0, 0.0, 1.0); }
float numberIn(sampler2D s, ivec2 p) { return texelFetch(s, p, 0).x; }
vec4 inkIn(sampler2D s, vec2 uv) { return texture(s, uv); }
vec4 putInk(vec4 ink) { return ink; }
#endif
ivec2 cellAt(vec2 uv) { return clamp(ivec2(uv * uCells), ivec2(0), ivec2(uCells) - 1); }
ivec2 near(ivec2 c, int dx, int dy) { return clamp(c + ivec2(dx, dy), ivec2(0), ivec2(uCells) - 1); }
/** The flow between cells (the card's own filtering can't read packed numbers). */
vec2 flowAt(sampler2D s, vec2 uv) {
  vec2 p = uv * uCells - 0.5;
  ivec2 i = ivec2(floor(p));
  vec2 f = fract(p);
  vec2 a = vectorIn(s, near(i, 0, 0)), b = vectorIn(s, near(i, 1, 0)), c = vectorIn(s, near(i, 0, 1)), d = vectorIn(s, near(i, 1, 1));
  return mix(mix(a, b, f.x), mix(c, d, f.x), f.y);
}
`;

const SPLAT_FLOW = `
uniform sampler2D uFlow;
uniform vec4 uSplat[${SPLATS}];
uniform vec4 uPush[${SPLATS}];
uniform int uSplats;
vec4 draw(vec2 uv) {
  vec2 v = vectorIn(uFlow, cellAt(uv));
  float aspect = uCells.x / uCells.y;
  for (int k = 0; k < ${SPLATS}; k++) {
    if (k >= uSplats) break;
    vec2 d = (uv - uSplat[k].xy) * vec2(aspect, 1.0);
    float g = exp(-dot(d, d) / uSplat[k].z);
    v += g * (uPush[k].xy + uSplat[k].w * d / (length(d) + 0.02));
  }
  return putVector(v);
}
`;

const SPLAT_INK = `
uniform sampler2D uDye;
uniform vec4 uSplat[${SPLATS}];
uniform vec4 uPush[${SPLATS}];
uniform int uSplats;
vec4 draw(vec2 uv) {
  vec4 ink = inkIn(uDye, uv);
  float aspect = uResolution.x / uResolution.y;
  for (int k = 0; k < ${SPLATS}; k++) {
    if (k >= uSplats) break;
    if (uPush[k].w <= 0.0) continue;
    vec2 d = (uv - uSplat[k].xy) * vec2(aspect, 1.0);
    ink += pick(u_colors, uPush[k].z) * (uPush[k].w * exp(-dot(d, d) / (uSplat[k].z * 0.6)));
  }
  return putInk(min(ink, vec4(4.0)));
}
`;

const CURL = `
uniform sampler2D uFlow;
vec4 draw(vec2 uv) {
  ivec2 c = cellAt(uv);
  float curl = 0.5 * (vectorIn(uFlow, near(c, 1, 0)).y - vectorIn(uFlow, near(c, -1, 0)).y - vectorIn(uFlow, near(c, 0, 1)).x + vectorIn(uFlow, near(c, 0, -1)).x);
  return putNumber(curl);
}
`;

/** Pushes along the edges of whirls, so that small ones aren't smoothed away (vorticity confinement). */
const WHIRLS = `
uniform sampler2D uFlow, uCurl;
uniform float uStrength, uStep;
vec4 draw(vec2 uv) {
  ivec2 c = cellAt(uv);
  vec2 n = 0.5 * vec2(abs(numberIn(uCurl, near(c, 1, 0))) - abs(numberIn(uCurl, near(c, -1, 0))), abs(numberIn(uCurl, near(c, 0, 1))) - abs(numberIn(uCurl, near(c, 0, -1))));
  n /= length(n) + 1e-5;
  float w = numberIn(uCurl, c);
  vec2 v = vectorIn(uFlow, c) + vec2(n.y, -n.x) * w * uStrength * uStep * uCells.y;
  return putVector(clamp(v, -7.5, 7.5));
}
`;

const DIVERGENCE = `
uniform sampler2D uFlow;
vec4 draw(vec2 uv) {
  ivec2 c = cellAt(uv);
  // Walls: what flows out at an edge is turned back.
  vec2 l = vectorIn(uFlow, near(c, -1, 0)), r = vectorIn(uFlow, near(c, 1, 0)), b = vectorIn(uFlow, near(c, 0, -1)), t = vectorIn(uFlow, near(c, 0, 1));
  vec2 v = vectorIn(uFlow, c);
  if (c.x == 0) l.x = -v.x;
  if (c.x == int(uCells.x) - 1) r.x = -v.x;
  if (c.y == 0) b.y = -v.y;
  if (c.y == int(uCells.y) - 1) t.y = -v.y;
  return putNumber(0.5 * (r.x - l.x + t.y - b.y));
}
`;

const JACOBI = `
uniform sampler2D uPressure, uDivergence;
uniform float uKeep;
vec4 draw(vec2 uv) {
  ivec2 c = cellAt(uv);
  float sum = numberIn(uPressure, near(c, -1, 0)) + numberIn(uPressure, near(c, 1, 0)) + numberIn(uPressure, near(c, 0, -1)) + numberIn(uPressure, near(c, 0, 1));
  return putNumber((sum * uKeep - numberIn(uDivergence, c)) * 0.25);
}
`;

const GRADIENT = `
uniform sampler2D uFlow, uPressure;
vec4 draw(vec2 uv) {
  ivec2 c = cellAt(uv);
  vec2 g = 0.5 * vec2(numberIn(uPressure, near(c, 1, 0)) - numberIn(uPressure, near(c, -1, 0)), numberIn(uPressure, near(c, 0, 1)) - numberIn(uPressure, near(c, 0, -1)));
  return putVector(vectorIn(uFlow, c) - g);
}
`;

/** Each cell takes what was upstream a moment ago. */
const CARRY_FLOW = `
uniform sampler2D uFlow;
uniform float uStep, uKeep;
vec4 draw(vec2 uv) {
  float aspect = uCells.x / uCells.y;
  vec2 v = flowAt(uFlow, uv);
  vec2 from = uv - uStep * v / vec2(aspect, 1.0) * 0.5;
  return putVector(flowAt(uFlow, from) * uKeep);
}
`;

const CARRY_INK = `
uniform sampler2D uFlow, uDye;
uniform float uStep, uKeep;
vec4 draw(vec2 uv) {
  float aspect = uCells.x / uCells.y;
  vec2 from = uv - uStep * flowAt(uFlow, uv) / vec2(aspect, 1.0) * 0.5;
  return putInk(inkIn(uDye, from) * uKeep);
}
`;

const SHOW = `
uniform sampler2D uDye;
vec4 draw(vec2 uv) {
  vec4 ink = inkIn(uDye, uv);
  // Strong ink comes closer to full brightness without turning pale: its color stays, only the amount is bent.
  float most = max(ink.r, max(ink.g, ink.b));
  vec3 c = most > 1e-4 ? ink.rgb / most * (1.0 - exp(-most * 2.2 * u_brightness)) : vec3(0.0);
  if (u_shading > 0.0) {
    vec2 px = 1.5 / uResolution;
    float l = luma(inkIn(uDye, uv - vec2(px.x, 0.0)).rgb), r = luma(inkIn(uDye, uv + vec2(px.x, 0.0)).rgb);
    float b = luma(inkIn(uDye, uv - vec2(0.0, px.y)).rgb), t = luma(inkIn(uDye, uv + vec2(0.0, px.y)).rgb);
    // Light from above and a little to the left.
    float lit = clamp(dot(vec2(r - l, t - b), vec2(-0.5, 1.0)) * 3.0, -1.0, 1.0);
    c *= 1.0 + u_shading * lit * 0.6;
  }
  c = clamp(c, 0.0, 1.0);
  float alpha = max(c.r, max(c.g, c.b));
  return vec4(c, alpha) + grain() / 255.0 * alpha;
}
`;

const PROGRAMS = { splatFlow: SPLAT_FLOW, splatInk: SPLAT_INK, curl: CURL, whirls: WHIRLS, divergence: DIVERGENCE, jacobi: JACOBI, gradient: GRADIENT, carryFlow: CARRY_FLOW, carryInk: CARRY_INK, show: SHOW };
type Programs = Record<keyof typeof PROGRAMS, Program>;

class FluidLayer implements LayerInstance {
  private readonly uniforms: ParamUniforms;
  private readonly splat = new Float32Array(SPLATS * 4);
  private readonly push = new Float32Array(SPLATS * 4);
  private readonly place = new Float32Array(4);
  private count = 0;
  private flow: PingPong | null = null;
  private ink: PingPong | null = null;
  private pressure: PingPong | null = null;
  private curl: RenderTarget | null = null;
  private divergence: RenderTarget | null = null;
  private size: FluidSize;
  private ctx: UpdateContext | null = null;
  private time = 0;
  private warm = false;
  private pointerX = 0;
  private pointerY = 0;
  private pointerWas = false;

  constructor(
    private readonly env: LayerEnv<P>,
    private readonly scope: GlScope,
    private readonly programs: Programs,
  ) {
    this.uniforms = new ParamUniforms(scope, env.params, env.media, env.quality.textureSize);
    this.size = fluidSize(env.quality, scope.caps.software);
  }

  update(ctx: UpdateContext): void {
    this.ctx = ctx;
    this.uniforms.update(ctx.media);
    this.size = fluidSize(ctx.quality, this.scope.caps.software);
  }

  /** The splats of this frame: streams by their part of the sound, a push on a beat, the pointer (not while warming up). */
  private gather(ctx: UpdateContext, dt: number, warming: boolean): void {
    const p = this.env.params;
    const { splat, push, place } = this;
    const aspect = ctx.size.aspect;
    const n = Math.round(p.num("jets"));
    const force = p.num("force");
    const calm = p.num("calm");
    const ink = p.num("ink");
    const radius = p.num("radius");
    const bands = ctx.frame.bands;
    let k = 0;
    for (let i = 0; i < n; i += 1) {
      // The bands this stream listens to: an equal share of the 32, from low to high.
      const from = Math.floor((i * bands.length) / n);
      const to = Math.max(from + 1, Math.floor(((i + 1) * bands.length) / n));
      let level = 0;
      for (let b = from; b < to; b += 1) level += bands[b];
      level /= to - from;
      const strength = force * (calm * 0.3 + 1.6 * level * level);
      stream(i, n, this.time, aspect, place);
      splat[k * 4] = place[0] / aspect / 2 + 0.5;
      splat[k * 4 + 1] = place[1] / 2 + 0.5;
      splat[k * 4 + 2] = radius * radius;
      splat[k * 4 + 3] = 0;
      push[k * 4] = place[2] * strength * 9 * dt;
      push[k * 4 + 1] = place[3] * strength * 9 * dt;
      push[k * 4 + 2] = n > 1 ? i / (n - 1) : 0.5;
      push[k * 4 + 3] = ink * (calm * 0.25 + 1.3 * level) * dt * 2.2;
      k += 1;
    }
    if (ctx.beat && !warming && p.num("kick") > 0) {
      splat[k * 4] = 0.5;
      splat[k * 4 + 1] = 0.5;
      splat[k * 4 + 2] = 0.12;
      splat[k * 4 + 3] = p.num("kick") * force * 0.9 * ctx.motion;
      push[k * 4] = push[k * 4 + 1] = push[k * 4 + 2] = push[k * 4 + 3] = 0;
      k += 1;
    }
    const { pointer } = ctx;
    if (p.bool("pointer") && pointer.active && !warming) {
      const x = pointer.x * 0.5 + 0.5;
      const y = pointer.y * 0.5 + 0.5;
      if (this.pointerWas && dt > 0) {
        splat[k * 4] = x;
        splat[k * 4 + 1] = y;
        splat[k * 4 + 2] = 0.004;
        splat[k * 4 + 3] = 0;
        // As fast as the pointer went, in picture heights per second, at most a few.
        push[k * 4] = Math.max(-6, Math.min(6, ((x - this.pointerX) * 2 * aspect) / dt)) * 0.6;
        push[k * 4 + 1] = Math.max(-6, Math.min(6, ((y - this.pointerY) * 2) / dt)) * 0.6;
        push[k * 4 + 2] = (this.time * 0.05) % 1;
        push[k * 4 + 3] = pointer.pressed ? ink * 0.3 : 0;
        k += 1;
      }
      this.pointerX = x;
      this.pointerY = y;
    }
    this.pointerWas = p.bool("pointer") && pointer.active;
    this.count = k;
  }

  private targets(width: number, height: number): void {
    const { scope } = this;
    const aspect = width / Math.max(1, height);
    const [sw, sh] = gridOf(this.size.sim, aspect);
    const [dw, dh] = gridOf(this.size.dye, aspect);
    // Numbers that may be below 0: half floats where the card draws into them, otherwise packed into rgba8.
    this.flow ??= scope.pingPong({ width: sw, height: sh, format: "rg16f", filter: "nearest" });
    this.pressure ??= scope.pingPong({ width: sw, height: sh, format: "r16f", filter: "nearest" });
    this.curl ??= scope.target({ width: sw, height: sh, format: "r16f", filter: "nearest" });
    this.divergence ??= scope.target({ width: sw, height: sh, format: "r16f", filter: "nearest" });
    this.ink ??= scope.pingPong({ width: dw, height: dh, format: "rgba16f" });
    // A new shape or quality: the flow and the ink are scaled to it and go on (pressure starts again).
    scope.rescale(this.flow, sw, sh);
    scope.rescale(this.ink, dw, dh);
    scope.resize(this.pressure.read, sw, sh);
    scope.resize(this.pressure.write, sw, sh);
    scope.resize(this.curl, sw, sh);
    scope.resize(this.divergence, sw, sh);
  }

  private run(program: Program, target: RenderTarget): void {
    const cells = this.flow!.read;
    program.f("uCells", cells.width, cells.height).f("uResolution", target.width, target.height);
    this.scope.draw(program, target);
  }

  /** One step of `dt` seconds. */
  private step(ctx: UpdateContext, dt: number, warming = false): void {
    const { programs: g } = this;
    const flow = this.flow!;
    const ink = this.ink!;
    const pressure = this.pressure!;
    const p = this.env.params;
    this.time += dt;
    this.gather(ctx, dt, warming);
    if (this.count > 0) {
      g.splatFlow.use().t("uFlow", flow.read.texture).v("uSplat", this.splat, 4).v("uPush", this.push, 4).i("uSplats", this.count);
      this.run(g.splatFlow, flow.write);
      flow.swap();
      g.splatInk.use();
      this.uniforms.apply(g.splatInk, ctx, 0);
      g.splatInk.t("uDye", ink.read.texture).v("uSplat", this.splat, 4).v("uPush", this.push, 4).i("uSplats", this.count);
      this.run(g.splatInk, ink.write);
      ink.swap();
    }
    const curls = p.num("curls");
    if (curls > 0.001) {
      g.curl.use().t("uFlow", flow.read.texture);
      this.run(g.curl, this.curl!);
      g.whirls.use().t("uFlow", flow.read.texture).t("uCurl", this.curl!.texture).f("uStrength", curls * 0.35).f("uStep", dt);
      this.run(g.whirls, flow.write);
      flow.swap();
    }
    g.divergence.use().t("uFlow", flow.read.texture);
    this.run(g.divergence, this.divergence!);
    for (let i = 0; i < this.size.iterations; i += 1) {
      // The last frame's pressure, a little less, is where the steps begin: fewer are needed.
      g.jacobi.use().t("uPressure", pressure.read.texture).t("uDivergence", this.divergence!.texture).f("uKeep", i === 0 ? 0.8 : 1);
      this.run(g.jacobi, pressure.write);
      pressure.swap();
    }
    g.gradient.use().t("uFlow", flow.read.texture).t("uPressure", pressure.read.texture);
    this.run(g.gradient, flow.write);
    flow.swap();
    const thick = p.num("thickness");
    g.carryFlow.use().t("uFlow", flow.read.texture).f("uStep", dt).f("uKeep", Math.exp(-dt * (0.15 + thick * 2.5)));
    this.run(g.carryFlow, flow.write);
    flow.swap();
    const fade = p.num("fade");
    g.carryInk.use().t("uFlow", flow.read.texture).t("uDye", ink.read.texture).f("uStep", dt).f("uKeep", Math.exp(-dt * (0.05 + fade * fade * 1.6)));
    this.run(g.carryInk, ink.write);
    ink.swap();
  }

  drawGl(target: RenderTarget): void {
    const { ctx, scope } = this;
    if (!ctx) return;
    this.targets(target.width, target.height);
    if (!this.warm) {
      // Begin as if it had been running for a while: water that already moves, ink that is already there.
      this.warm = true;
      const steps = scope.caps.software ? 8 : 40;
      for (let i = 0; i < steps; i += 1) this.step(ctx, 1 / 30, true);
    }
    if (ctx.dt > 0) this.step(ctx, Math.min(ctx.dt, 1 / 20));
    const show = this.programs.show;
    show.use();
    this.uniforms.apply(show, ctx, 0);
    show.t("uDye", this.ink!.read.texture).f("uResolution", target.width, target.height);
    scope.draw(show, target);
  }

  dispose(): void {
    // The scope frees the targets and programs.
    this.flow = this.ink = this.pressure = null;
    this.curl = this.divergence = null;
  }
}

export const create: LayerModule["create"] = async (plain) => {
  const env = plain as unknown as LayerEnv<P>;
  const scope = env.gl;
  if (!scope) throw new Error("This layer needs WebGL 2.");
  const packed = !scope.caps.halfFloat;
  const before = `${uniformLines(env.params.list)}${COMMON}`;
  const names = Object.keys(PROGRAMS) as (keyof typeof PROGRAMS)[];
  const built = await Promise.all(names.map((name) => scope.program(PROGRAMS[name], { before, label: `fluid ${name}`, ...(packed ? { defines: { PACKED: 1 } } : {}) })));
  const programs = Object.fromEntries(names.map((name, i) => [name, built[i]])) as Programs;
  return new FluidLayer(env, scope, programs);
};
