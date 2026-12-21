/**
 * Shapes: the copies are laid out on the processor (layout.ts). WebGL draws each copy as a square in which every pixel
 * works out its distance to the outline: sharp lines at any size, a soft glow, and outlines that follow the waveform.
 * Canvas 2D draws the same outlines as paths, the glow as wider, fainter lines.
 */
import { findTrigger } from "../../analysis/features";
import type { Program } from "../../render/gl/program";
import type { GlScope } from "../../render/gl/scope";
import { ParamUniforms, uniformLines } from "../../render/gl/shader-layer";
import { vertexSource } from "../../render/gl/glsl";
import type { RenderTarget } from "../../render/gl/targets";
import type { LayerEnv, LayerInstance, LayerModule, Size, UpdateContext } from "../../render/types";
import type { ParamReader } from "../../scene/params";
import { closed, COPY, Copies, defaultArrangement, JITTER, KINDS, MOST, OUTLINE_GLSL, outlineRadii, REPEATS, type Arrangement } from "./layout";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;
const DEG = Math.PI / 180;
const MORPHS = ["none", "circle", "polygon", "star", "flower"];

/** The glow's reach in picture units: about how far it is still seen. */
export const glowRadius = (glow: number) => 0.015 + 0.05 * glow;

/** What both renderers share: the layout and this frame's numbers. */
class Frame {
  readonly copies = new Copies();
  readonly arrangement = defaultArrangement();
  kind = 1;
  morphKind = -1;

  constructor(private readonly params: ParamReader<P>) {}

  step(ctx: UpdateContext): void {
    const p = this.params;
    const a = this.arrangement;
    this.kind = Math.max(0, KINDS.indexOf(p.str("shape") as (typeof KINDS)[number]));
    const morph = MORPHS.indexOf(p.str("morph_to")) - 1;
    this.morphKind = morph >= 0 && closed(this.kind) ? morph : -1;
    read(p, ctx, a);
    // Reduced motion: slower turning, a smaller wave.
    this.copies.step(ctx.dt, a, p.num("turn") * DEG * ctx.motion, p.num("spin") * DEG * ctx.motion, p.num("wave_speed") * ctx.motion, ctx.beat);
    a.wave *= ctx.motion;
    this.copies.layout(a);
  }
}

function read(p: ParamReader<P>, ctx: UpdateContext, a: Arrangement): void {
  a.repeat = Math.max(0, REPEATS.indexOf(p.str("repeat") as (typeof REPEATS)[number]));
  a.copies = p.num("copies");
  a.aspect = ctx.size.aspect;
  a.x = p.num("x") * ctx.size.aspect;
  a.y = p.num("y");
  a.size = p.num("size");
  a.radius = p.num("radius");
  a.twist = p.num("twist") * DEG;
  a.wave = p.num("wave");
  a.every = p.num("every");
  a.onBeat = p.bool("on_beat");
  a.life = p.num("life");
}

// WebGL ---------------------------------------------------------------------------------------------------------------

/** No closed outline comes nearer its middle than this (shape units); −1 for arcs and lines. */
export function innerBound(kind: number, morphKind: number, p: ParamReader<P>): number {
  if (!closed(kind)) return -1;
  const polygon = Math.cos(Math.PI / Math.max(3, Math.round(p.num("sides"))));
  const inner = p.num("inner");
  const a = kind === 0 ? 1 : kind === 1 ? polygon : inner;
  const b = morphKind < 0 ? a : morphKind === 0 ? 1 : morphKind === 1 ? polygon : inner;
  return Math.min(a, b) - p.num("jitter") * JITTER;
}

/** Segments of the band drawn around a closed outline. */
const SEGMENTS = 48;

const VERTEX = `
layout(location = 0) in vec2 aCorner;
layout(location = 1) in vec4 aPlace;
layout(location = 2) in vec3 aLook;
uniform float uOuter, uPad, uInside, uBand, uFilled;
out vec2 vUv;
out vec2 vLocal;
out vec4 vInfo;
void main() {
  float aspect = uResolution.x / uResolution.y;
  float size = max(aPlace.z, 1e-4);
  float pad = uPad / size;
  if (uBand > 0.5) {
    // A closed outline: only the band its line and glow can reach (and what's inside, when it is filled), so that
    // large rings don't cover the whole picture. Corners of the polygon reach beyond the circle they stand for.
    float a = aCorner.x * TAU;
    float inner = uFilled > 0.5 ? 0.0 : max(uInside - pad, 0.0);
    float r = aCorner.y > 0.5 ? (uOuter + pad) / cos(PI / ${SEGMENTS}.0) : inner;
    vLocal = vec2(sin(a), cos(a)) * r;
  } else vLocal = aCorner * (uOuter + pad);
  float c = cos(aPlace.w), s = sin(aPlace.w);
  // Turned clockwise, as directions are measured.
  vec2 p = aPlace.xy + vec2(vLocal.x * c + vLocal.y * s, -vLocal.x * s + vLocal.y * c) * size;
  gl_Position = vec4(p.x / aspect, p.y, 0.0, 1.0);
  vInfo = vec4(size, aLook);
  vUv = aCorner * 0.5 + 0.5;
}
`;

const FRAGMENT = `
${OUTLINE_GLSL}
uniform float uLineHalf, uGlowRadius, uMorphKind, uOuter, uPad, uInside;

/** The waveform around the outline, the same at both ends of it. */
float shake(float t) { return wave(abs(fract(t) * 2.0 - 1.0)) * u_jitter * ${JITTER.toFixed(2)}; }

float radiusAt(float angle, float start) {
  float n = u_sides;
  float r = outlineRadius(u_shape, n, u_inner, angle);
  if (uMorphKind >= 0.0) r = mix(r, outlineRadius(int(uMorphKind), n, u_inner, angle), u_morph);
  return r + shake(angle / TAU + start);
}

/** Distance to the outline in shape units: below 0 inside. */
float distanceAt(vec2 p, float start) {
  float angle = atan(p.x, p.y);
  float d = length(p);
  if (u_shape == 5) {
    // A line from −1 to 1 across, moved up and down by the waveform.
    float x = clamp(p.x, -1.0, 1.0);
    return length(vec2(p.x - x, p.y - shake((x + 1.0) * 0.5 + start)));
  }
  if (u_shape == 4) {
    float sector = u_sweep * PI / 360.0;
    float r = 1.0 + shake(angle / TAU + start);
    if (abs(angle) <= sector) return abs(d - r);
    vec2 end = vec2(sin(sector * sign(angle)), cos(sector)) * (1.0 + shake(sign(angle) * sector / TAU + start));
    return length(p - end);
  }
  float e = 0.004;
  float r = radiusAt(angle, start);
  float slope = (radiusAt(angle + e, start) - radiusAt(angle - e, start)) / (2.0 * e);
  // How steeply the outline runs, measured at the outline itself: well-behaved near the middle too.
  return (d - r) / sqrt(1.0 + slope * slope / max(r * r, 1e-4));
}

vec4 draw(vec2 uv) {
  float size = vInfo.x;
  vec4 c = pick(u_colors, vInfo.y) * vInfo.z * u_brightness;
  // Far inside, away from the outline, its line and its glow, or beyond all of them: nothing to work out. Large
  // outlines (rings) are mostly that.
  float from = length(vLocal);
  float pad = uPad / size;
  if (from < uInside - pad) return c * u_fill;
  if (from > uOuter + pad) return vec4(0.0);
  float d = distanceAt(vLocal, vInfo.w) * size;
  float aa = 1.5 / uResolution.y;
  float line = uLineHalf > 0.0 ? clamp(0.5 - (abs(d) - uLineHalf) / aa, 0.0, 1.0) : 0.0;
  float fill = u_shape < 4 ? clamp(0.5 - d / aa, 0.0, 1.0) * u_fill : 0.0;
  float glow = u_glow * 0.55 * exp(-max(abs(d) - uLineHalf, 0.0) / uGlowRadius) * (1.0 - line);
  return c * clamp(max(line, fill) + glow, 0.0, 1.5);
}
`;

class ShapesGl implements LayerInstance {
  private readonly shapes: Frame;
  private readonly uniforms: ParamUniforms;
  private readonly instances: WebGLBuffer;
  /** Squares (arcs, lines) and bands (closed outlines). */
  private readonly squares: WebGLVertexArrayObject;
  private readonly bands: WebGLVertexArrayObject;
  private ctx: UpdateContext | null = null;

  constructor(
    private readonly env: LayerEnv<P>,
    private readonly scope: GlScope,
    private readonly program: Program,
  ) {
    this.shapes = new Frame(env.params);
    this.uniforms = new ParamUniforms(scope, env.params, env.media, env.quality.textureSize);
    this.instances = scope.buffer(MOST * COPY * 4, { dynamic: true });
    const ring = new Float32Array((SEGMENTS + 1) * 4);
    for (let i = 0; i <= SEGMENTS; i += 1) ring.set([i / SEGMENTS, 0, i / SEGMENTS, 1], i * 4);
    const stride = COPY * 4;
    const vao = (corners: WebGLBuffer) =>
      scope.vao([
        { location: 0, buffer: corners, size: 2 },
        { location: 1, buffer: this.instances, size: 4, stride, offset: 0, divisor: 1 },
        { location: 2, buffer: this.instances, size: 3, stride, offset: 16, divisor: 1 },
      ]);
    this.squares = vao(scope.buffer(new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1])));
    this.bands = vao(scope.buffer(ring));
  }

  update(ctx: UpdateContext): void {
    this.ctx = ctx;
    this.shapes.step(ctx);
    this.uniforms.update(ctx.media);
    const { copies } = this.shapes;
    if (copies.count === 0) return;
    const { gl } = this.scope;
    gl.bindBuffer(gl.ARRAY_BUFFER, this.instances);
    gl.bufferSubData(gl.ARRAY_BUFFER, 0, copies.data, 0, copies.count * COPY);
    gl.bindBuffer(gl.ARRAY_BUFFER, null);
  }

  drawGl(target: RenderTarget): void {
    const { ctx, scope, program, shapes } = this;
    const n = shapes.copies.count;
    if (!ctx || n === 0) return;
    const { gl } = scope;
    const { params } = this.env;
    const lineHalf = params.num("line") / 200;
    const glowR = glowRadius(params.num("glow"));
    const outer = (shapes.kind === 5 ? 1.05 : 1.02) + params.num("jitter") * JITTER;
    scope.bind(target);
    program.use();
    this.uniforms.apply(program, ctx, 0);
    program.f("uResolution", target.width, target.height).f("uOuter", outer).f("uPad", lineHalf + glowR * (params.num("glow") > 0 ? 4 : 0) + 3 / target.height);
    program.f("uLineHalf", lineHalf).f("uGlowRadius", glowR).f("uMorphKind", shapes.morphKind).f("uInside", innerBound(shapes.kind, shapes.morphKind, params));
    gl.enable(gl.BLEND);
    if (params.str("mix") === "light") gl.blendFuncSeparate(gl.ONE, gl.ONE, gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    else gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    const band = closed(shapes.kind);
    program.f("uBand", band ? 1 : 0).f("uFilled", params.num("fill") > 0 ? 1 : 0);
    gl.bindVertexArray(band ? this.bands : this.squares);
    gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, band ? (SEGMENTS + 1) * 2 : 4, n);
    gl.bindVertexArray(null);
    gl.disable(gl.BLEND);
  }

  dispose(): void {
    // The scope frees the buffers and the vertex array.
  }
}

// Canvas 2D -----------------------------------------------------------------------------------------------------------

/** Colors are looked up in this many steps, made into text once per change of the gradient. */
const STEPS = 32;
const GLOW_WIDTH = [6.4, 3.6, 1.6];
const GLOW_ALPHA = [0.045, 0.1, 0.22];
/** As many samples of the waveform as WebGL's row holds, and the steps they are looked up in. */
const WAVE_SAMPLES = 1024;
const WAVE_TABLE = 256;
/** Points of an outline that has to be worked out point by point. */
const POINTS = 120;

class Shapes2d implements LayerInstance {
  dirty = true;
  private readonly shapes: Frame;
  private readonly styles: string[] = new Array<string>(STEPS).fill("#fff");
  private readonly alphas = new Float32Array(STEPS);
  private readonly rgba = new Float32Array(4);
  /** The outline without the sound, and another for changing into. */
  private readonly base = new Float32Array(POINTS);
  private readonly other = new Float32Array(POINTS);
  /** How far the sound moves each point of the copy being drawn. */
  private readonly bump = new Float32Array(POINTS + 1);
  /** The waveform as WebGL shows it (WAVE_SAMPLES from a rising edge), mirrored so that an outline closes. */
  private readonly wave = new Float32Array(WAVE_TABLE);
  private hasWave = false;
  private version = -1;

  constructor(private readonly env: LayerEnv<P>) {
    this.shapes = new Frame(env.params);
  }

  update(ctx: UpdateContext): void {
    this.shapes.step(ctx);
    const { waveform } = ctx.frame;
    this.hasWave = ctx.frame.hasWaveform && waveform.length > 4;
    if (this.hasWave) {
      const span = Math.min(WAVE_SAMPLES, Math.floor(waveform.length / 2));
      const start = findTrigger(waveform, span);
      for (let i = 0; i < WAVE_TABLE; i += 1) {
        const f = start + Math.abs((i / WAVE_TABLE) * 2 - 1) * (span - 1);
        const at = Math.floor(f);
        const next = Math.min(waveform.length - 1, at + 1);
        this.wave[i] = (waveform[at] + (waveform[next] - waveform[at]) * (f - at)) * JITTER;
      }
    }
    const table = this.env.params.gradient("colors");
    if (table.version !== this.version) {
      this.version = table.version;
      const { rgba } = this;
      for (let i = 0; i < STEPS; i += 1) {
        table.at(i / (STEPS - 1), rgba);
        this.styles[i] = `rgb(${Math.round(rgba[0] * 255)}, ${Math.round(rgba[1] * 255)}, ${Math.round(rgba[2] * 255)})`;
        this.alphas[i] = rgba[3];
      }
    }
    this.dirty = true;
  }

  /** `jitter` × the waveform at `t0`, `t0 + dt` … (0–1 around), into `bump`; zeros without a waveform. */
  private shake(count: number, t0: number, dt: number, jitter: number): void {
    const { bump, wave } = this;
    if (!this.hasWave || jitter <= 0) {
      bump.fill(0, 0, count);
      return;
    }
    for (let i = 0; i < count; i += 1) {
      const t = t0 + i * dt;
      const f = (t - Math.floor(t)) * WAVE_TABLE;
      const at = Math.floor(f) % WAVE_TABLE;
      const next = (at + 1) % WAVE_TABLE;
      bump[i] = (wave[at] + (wave[next] - wave[at]) * (f - Math.floor(f))) * jitter;
    }
  }

  draw2d(ctx: CanvasRenderingContext2D, size: Size): void {
    this.dirty = false;
    const { shapes } = this;
    const n = shapes.copies.count;
    if (n === 0) return;
    const { params } = this.env;
    const { data } = shapes.copies;
    const k = size.height / 2;
    const cx = size.width / 2;
    const cy = size.height / 2;
    const line = params.num("line") / 100;
    const fill = params.num("fill");
    const glow = params.num("glow");
    const glowR = glowRadius(glow);
    const brightness = params.num("brightness");
    const jitter = params.num("jitter");
    const kind = shapes.kind;
    const open = kind >= 4;
    const plain = jitter <= 0 || !this.hasWave;
    ctx.globalCompositeOperation = params.str("mix") === "light" ? "lighter" : "source-over";
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    if (closed(kind)) this.outline();
    for (let c = 0; c < n; c += 1) {
      const o = c * COPY;
      const s = data[o + 2];
      if (s <= 0) continue;
      const step = Math.min(STEPS - 1, Math.round(data[o + 4] * (STEPS - 1)));
      const alpha = Math.min(1, this.alphas[step] * data[o + 5] * brightness);
      if (alpha < 0.004) continue;
      const ks = k * s;
      const cos = Math.cos(data[o + 3]);
      const sin = Math.sin(data[o + 3]);
      ctx.setTransform(ks * cos, ks * sin, ks * sin, -ks * cos, cx + data[o] * k, cy - data[o + 1] * k);
      this.path(ctx, kind, data[o + 6], plain ? 0 : jitter, plain);
      const style = this.styles[step];
      if (fill > 0 && !open) {
        ctx.fillStyle = style;
        ctx.globalAlpha = alpha * fill;
        ctx.fill();
      }
      ctx.strokeStyle = style;
      // The glow as three lines, each wider and fainter: about the falling light WebGL draws.
      if (glow > 0)
        for (let g = 0; g < 3; g += 1) {
          ctx.globalAlpha = alpha * glow * GLOW_ALPHA[g];
          ctx.lineWidth = (line + glowR * GLOW_WIDTH[g]) / s;
          ctx.stroke();
        }
      if (line > 0) {
        ctx.globalAlpha = alpha;
        ctx.lineWidth = line / s;
        ctx.stroke();
      }
    }
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = "source-over";
  }

  /** The closed outline at POINTS directions, into `base`. */
  private outline(): void {
    const { params } = this.env;
    const { kind, morphKind } = this.shapes;
    const { base, other } = this;
    outlineRadii(kind, params.num("sides"), params.num("inner"), base, POINTS);
    if (morphKind < 0) return;
    const morph = params.num("morph");
    outlineRadii(morphKind, params.num("sides"), params.num("inner"), other, POINTS);
    for (let i = 0; i < POINTS; i += 1) base[i] += (other[i] - base[i]) * morph;
  }

  private path(ctx: CanvasRenderingContext2D, kind: number, start: number, jitter: number, plain: boolean): void {
    const { params } = this.env;
    const { morphKind } = this.shapes;
    ctx.beginPath();
    const { bump } = this;
    if (kind === 5) {
      this.shake(41, start, 1 / 40, jitter);
      for (let i = 0; i <= 40; i += 1) {
        if (i === 0) ctx.moveTo(-1, bump[0]);
        else ctx.lineTo(i / 20 - 1, bump[i]);
      }
      return;
    }
    if (kind === 4) {
      const half = (params.num("sweep") * Math.PI) / 360;
      const steps = Math.max(8, Math.round((half / Math.PI) * 60));
      this.shake(steps + 1, start - half / (Math.PI * 2), half / (Math.PI * steps), jitter);
      for (let i = 0; i <= steps; i += 1) {
        const angle = -half + (2 * half * i) / steps;
        const r = 1 + bump[i];
        if (i === 0) ctx.moveTo(Math.sin(angle) * r, Math.cos(angle) * r);
        else ctx.lineTo(Math.sin(angle) * r, Math.cos(angle) * r);
      }
      return;
    }
    if (plain && morphKind < 0 && kind === 0) {
      ctx.arc(0, 0, 1, 0, Math.PI * 2);
      return;
    }
    if (plain && morphKind < 0 && (kind === 1 || kind === 2)) {
      // Corners exactly where they are.
      const corners = Math.max(3, Math.round(params.num("sides")));
      // Outer points at 1, inner corners at the depth (a polygon's lie on its sides).
      const inner = kind === 1 ? Math.cos(Math.PI / corners) : params.num("inner");
      for (let i = 0; i < corners * 2; i += 1) {
        const angle = (i * Math.PI) / corners;
        const r = i % 2 === 0 ? 1 : inner;
        if (i === 0) ctx.moveTo(Math.sin(angle) * r, Math.cos(angle) * r);
        else ctx.lineTo(Math.sin(angle) * r, Math.cos(angle) * r);
      }
      ctx.closePath();
      return;
    }
    const { base } = this;
    this.shake(POINTS, start, 1 / POINTS, jitter);
    for (let i = 0; i < POINTS; i += 1) {
      const angle = (i / POINTS) * Math.PI * 2;
      const r = base[i] + bump[i];
      if (i === 0) ctx.moveTo(Math.sin(angle) * r, Math.cos(angle) * r);
      else ctx.lineTo(Math.sin(angle) * r, Math.cos(angle) * r);
    }
    ctx.closePath();
  }

  dispose(): void {
    this.hasWave = false;
  }
}

export const create: LayerModule["create"] = async (plain) => {
  const env = plain as unknown as LayerEnv<P>;
  const scope = env.gl;
  if (!scope) return new Shapes2d(env);
  const before = `${uniformLines(env.params.list)}in vec2 vLocal;\nin vec4 vInfo;\n`;
  const program = await scope.program(FRAGMENT, { before, vertex: vertexSource(VERTEX, "").source, label: "shapes" });
  return new ShapesGl(env, scope, program);
};
