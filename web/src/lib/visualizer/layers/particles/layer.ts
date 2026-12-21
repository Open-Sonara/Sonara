/**
 * Particles: the simulation (sim.ts) runs on the processor for both backends, so it survives a lost graphics context
 * and looks the same everywhere. WebGL draws every particle as an instanced square whose look is worked out per pixel
 * (shapes.ts); Canvas 2D draws prepared sprites in 16 tints. Trails in WebGL are an afterimage that fades: a frame
 * takes the brighter of itself and the last one, a little darker. Canvas 2D draws them as streaks.
 */
import type { QualitySettings } from "../../render/quality";
import type { Program } from "../../render/gl/program";
import type { GlScope } from "../../render/gl/scope";
import { ParamUniforms, uniformLines } from "../../render/gl/shader-layer";
import { vertexSource } from "../../render/gl/glsl";
import type { PingPong, RenderTarget } from "../../render/gl/targets";
import type { LayerEnv, LayerInstance, LayerModule, Size, UpdateContext } from "../../render/types";
import type { ParamReader } from "../../scene/params";
import type { Backend } from "../../scene/types";
import { reachOf, shapeAt, SHAPES, SHAPES_GLSL } from "./shapes";
import { defaultSettings, EMITTERS, INSTANCE, ParticleSystem, SIDES, type Settings } from "./sim";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

/** The most one layer draws, whatever the quality: the processor moves every one of them. */
export const GL_CAP = 32_768;
export const CANVAS_CAP = 1000;
/** Of the quality's particles (for all layers together), one layer takes at most this share. */
export const SHARE = 0.5;
const COLORS_BY = ["life", "each", "cover"];
const EDGES = ["leave", "bounce", "wrap"];

/** How many a layer may have now. */
export function limitFor(count: number, quality: QualitySettings, backend: Backend): number {
  return Math.max(0, Math.min(Math.round(count), backend === "webgl2" ? GL_CAP : CANVAS_CAP, Math.floor(quality.particles * SHARE)));
}

/** The parameters of this frame, as the simulation reads them. */
export function readSettings(p: ParamReader<P>, ctx: Pick<UpdateContext, "size" | "pointer">, backend: Backend, out: Settings): Settings {
  const shape = SHAPES.indexOf(p.str("shape") as (typeof SHAPES)[number]);
  const glow = p.num("glow");
  out.aspect = ctx.size.aspect;
  out.emitter = Math.max(0, EMITTERS.indexOf(p.str("emitter") as (typeof EMITTERS)[number]));
  out.side = Math.max(0, SIDES.indexOf(p.str("side") as (typeof SIDES)[number]));
  out.x = p.num("x") * ctx.size.aspect;
  out.y = p.num("y");
  out.extent = p.num("extent");
  out.angle = (p.num("angle") * Math.PI) / 180;
  out.rate = p.num("rate");
  out.burst = p.num("burst");
  out.sparks = p.num("sparks");
  out.life = p.num("life");
  out.lifeVaries = p.num("life_varies");
  out.speed = p.num("speed");
  out.direction = (p.num("direction") * Math.PI) / 180;
  out.spread = (p.num("spread") * Math.PI) / 180;
  out.outward = p.bool("outward");
  out.gravity = p.num("gravity");
  out.wind = p.num("wind");
  out.drag = p.num("drag");
  out.turbulence = p.num("turbulence");
  out.eddies = p.num("eddies");
  out.attract = p.num("attract");
  out.swirl = p.num("swirl");
  out.cx = p.num("cx") * ctx.size.aspect;
  out.cy = p.num("cy");
  out.obstacle = p.num("obstacle");
  out.edges = Math.max(0, EDGES.indexOf(p.str("edges")));
  out.pointerOn = p.bool("pointer") && ctx.pointer.active;
  out.pointerX = ctx.pointer.x;
  out.pointerY = ctx.pointer.y;
  out.pointerPressed = ctx.pointer.pressed;
  out.size = p.num("size") / 100;
  out.variety = p.num("variety");
  out.sizeEnd = p.num("size_end");
  // Without WebGL, trails become streaks.
  out.streak = backend === "webgl2" ? p.num("streak") : Math.max(p.num("streak"), p.num("trails") * 0.6);
  out.tumble = p.num("tumble");
  out.colorBy = Math.max(0, COLORS_BY.indexOf(p.str("color_by")));
  out.alongPath = shape === 2;
  out.reach = reachOf(shape, glow);
  return out;
}

/** The simulation and what both renderers share. */
class Flock {
  readonly settings = defaultSettings();
  sim: ParticleSystem | null = null;
  data = new Float32Array(0);
  drawn = 0;
  boost = 1;
  private warm = false;

  constructor(
    private readonly env: LayerEnv<P>,
    private readonly backend: Backend,
  ) {}

  step(ctx: UpdateContext): void {
    const s = readSettings(this.env.params, ctx, this.backend, this.settings);
    const count = this.env.params.num("count");
    const limit = limitFor(count, ctx.quality, this.backend);
    if (limit < 1) {
      this.drawn = 0;
      return;
    }
    if (!this.sim) this.sim = new ParticleSystem(limit, this.env.seed);
    else this.sim.setLimit(limit);
    if (this.data.length < limit * INSTANCE) this.data = new Float32Array(limit * INSTANCE);
    const sim = this.sim;
    if (!this.warm) {
      // Begin as if it had been running: a field that is already full, not one that fills up.
      this.warm = true;
      const seconds = Math.min(20, s.life * 1.2);
      const steps = Math.min(Math.ceil(seconds * 15), Math.floor(250_000 / limit));
      for (let i = 0; i < steps; i += 1) sim.step(1 / 15, s);
    }
    sim.step(ctx.dt, s);
    // Fewer than wanted shine a little brighter, so the picture keeps its weight.
    this.boost = this.env.params.str("mix") === "light" ? Math.min(2.5, Math.sqrt(count / limit)) : 1;
    this.drawn = sim.write(this.data, s, this.boost);
  }
}

// WebGL ---------------------------------------------------------------------------------------------------------------

const VERTEX = `
layout(location = 0) in vec2 aCorner;
layout(location = 1) in vec4 aPlace;
layout(location = 2) in vec4 aLook;
layout(location = 3) in vec2 aPiece;
uniform float uReach, uBright;
out vec2 vUv;
out vec4 vColor;
out vec3 vInfo;
out vec2 vPiece;
void main() {
  float aspect = uResolution.x / uResolution.y;
  float pixel = 2.0 / uResolution.y;
  // Smaller than a pixel: drawn as one, fainter, instead of flickering.
  float r = max(aPlace.z, pixel * 0.7);
  float dim = aPlace.z / r;
  vec2 local = aCorner * uReach * r * vec2(aLook.z, aLook.w);
  float c = cos(aPlace.w), s = sin(aPlace.w);
  vec2 p = aPlace.xy + vec2(local.x * c - local.y * s, local.x * s + local.y * c);
  gl_Position = vec4(p.x / aspect, p.y, 0.0, 1.0);
  vUv = aCorner * 0.5 + 0.5;
  vec4 color = pick(u_colors, aLook.x);
  if (u_color_by == 2 && uHasArtwork > 0.5) color = vec4(artwork(aPiece).rgb, 1.0);
  vColor = color * clamp(aLook.y, 0.0, 4.0) * dim * dim * uBright;
  vInfo = vec3(uReach, pixel / r, aLook.z);
  vPiece = aPiece;
}
`;

const FRAGMENT = `
${SHAPES_GLSL}
vec4 draw(vec2 uv) {
  float stretch = vInfo.z;
  vec2 p = (uv * 2.0 - 1.0) * vInfo.x;
  int shape = u_shape;
  if (shape == 6 && u_image_size.x < 0.5) shape = 0;
  if (shape == 7 && uHasArtwork < 0.5) shape = 0;
  // Round things become capsules when stretched; the others just longer.
  if (shape == 0 || shape == 2 || shape == 5) p.x = max(abs(p.x * stretch) - (stretch - 1.0) * vInfo.x, 0.0);
  vec2 look = shapeAt(shape, p, u_glow, vInfo.y * 1.5);
  vec4 c = vColor;
  if (shape == 7) c = artwork(vPiece + (uv - 0.5) * uPieceSize) * vColor.a;
  else if (shape == 6) c = picture(u_image, uv) * vColor.a;
  c.rgb = mix(c.rgb, vec3(c.a), look.y);
  return c * look.x;
}
`;

const AFTERIMAGE = `
uniform sampler2D uLast;
uniform float uKeep;
vec4 draw(vec2 uv) { return texture(uLast, uv) * uKeep; }
`;

class ParticlesGl implements LayerInstance {
  private readonly flock: Flock;
  private readonly uniforms: ParamUniforms;
  private readonly corners: WebGLBuffer;
  private instances: WebGLBuffer | null = null;
  private vao: WebGLVertexArrayObject | null = null;
  private room = 0;
  private history: PingPong | null = null;
  private ctx: UpdateContext | null = null;

  constructor(
    private readonly env: LayerEnv<P>,
    private readonly scope: GlScope,
    private readonly program: Program,
    private readonly afterimage: Program,
  ) {
    this.flock = new Flock(env, "webgl2");
    this.uniforms = new ParamUniforms(scope, env.params, env.media, env.quality.textureSize);
    this.corners = scope.buffer(new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]));
  }

  update(ctx: UpdateContext): void {
    this.ctx = ctx;
    this.flock.step(ctx);
    this.uniforms.update(ctx.media);
    const { gl } = this.scope;
    const wanted = this.flock.data.length / INSTANCE;
    if (wanted > this.room) this.grow(wanted);
    if (this.flock.drawn > 0 && this.instances) {
      gl.bindBuffer(gl.ARRAY_BUFFER, this.instances);
      gl.bufferSubData(gl.ARRAY_BUFFER, 0, this.flock.data, 0, this.flock.drawn * INSTANCE);
      gl.bindBuffer(gl.ARRAY_BUFFER, null);
    }
  }

  private grow(room: number): void {
    const { scope } = this;
    scope.free(this.vao);
    scope.free(this.instances);
    this.room = room;
    const instances = (this.instances = scope.buffer(room * INSTANCE * 4, { dynamic: true }));
    const stride = INSTANCE * 4;
    this.vao = scope.vao([
      { location: 0, buffer: this.corners, size: 2 },
      { location: 1, buffer: instances, size: 4, stride, offset: 0, divisor: 1 },
      { location: 2, buffer: instances, size: 4, stride, offset: 16, divisor: 1 },
      { location: 3, buffer: instances, size: 2, stride, offset: 32, divisor: 1 },
    ]);
  }

  drawGl(target: RenderTarget): void {
    const { ctx, scope, program, flock } = this;
    if (!ctx) return;
    const { gl } = scope;
    const { params } = this.env;
    const trails = params.num("trails");
    if (flock.drawn > 0 && this.vao) {
      const s = flock.settings;
      scope.bind(target);
      program.use();
      this.uniforms.apply(program, ctx, 0);
      program.f("uResolution", target.width, target.height).f("uReach", s.reach).f("uBright", params.num("brightness"));
      program.f("uPieceSize", s.emitter === 4 ? (2 * s.size) / Math.max(0.05, s.extent) : 0.12);
      gl.enable(gl.BLEND);
      if (params.str("mix") === "light") gl.blendFuncSeparate(gl.ONE, gl.ONE, gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
      else gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
      gl.bindVertexArray(this.vao);
      gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, flock.drawn);
      gl.bindVertexArray(null);
      gl.disable(gl.BLEND);
    }
    if (trails <= 0.001) {
      if (this.history) this.dropHistory();
      return;
    }
    const { width, height } = target;
    this.history ??= scope.pingPong({ width, height, format: "rgba16f" });
    scope.rescale(this.history, width, height);
    const keep = Math.exp(-ctx.dt / (0.04 + trails * trails * 2.2));
    // The brighter of this frame and the last one, faded.
    gl.enable(gl.BLEND);
    gl.blendEquation(gl.MAX);
    this.afterimage.use().t("uLast", this.history.read.texture).f("uKeep", keep);
    scope.draw(this.afterimage, target);
    gl.blendEquation(gl.FUNC_ADD);
    gl.disable(gl.BLEND);
    gl.bindFramebuffer(gl.READ_FRAMEBUFFER, target.framebuffer);
    gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, this.history.write.framebuffer);
    gl.blitFramebuffer(0, 0, width, height, 0, 0, width, height, gl.COLOR_BUFFER_BIT, gl.NEAREST);
    gl.bindFramebuffer(gl.FRAMEBUFFER, target.drawbuffer);
    this.history.swap();
  }

  private dropHistory(): void {
    if (!this.history) return;
    this.scope.free(this.history.read);
    this.scope.free(this.history.write);
    this.history = null;
  }

  dispose(): void {
    // The scope frees the buffers, the vertex array and the targets.
    this.history = null;
  }
}

// Canvas 2D -----------------------------------------------------------------------------------------------------------

const TINTS = 16;

class Particles2d implements LayerInstance {
  dirty = true;
  private readonly flock: Flock;
  private readonly atlas = document.createElement("canvas");
  private pixels: ImageData | null = null;
  private mask = new Float32Array(0);
  private readonly look = new Float32Array(2);
  private readonly rgba = new Float32Array(4);
  private readonly tints = new Float32Array(TINTS * 4);
  private cell = 0;
  /** What the sprites were made for: shape, glow in hundredths, cell; then the colors' version and source. */
  private readonly made = new Int32Array([-1, -1, -1, -1, -1]);
  private builtAt = -1;
  private time = 0;
  private still = 0;
  private picture: CanvasImageSource | null = null;
  private pictureRef = "";

  constructor(private readonly env: LayerEnv<P>) {
    this.flock = new Flock(env, "canvas2d");
  }

  update(ctx: UpdateContext): void {
    this.time += Math.max(ctx.dt, 1 / 240);
    this.flock.step(ctx);
    const { params } = this.env;
    const ref = params.str("image");
    if (ref !== this.pictureRef || (ref === "artwork" && this.picture !== ctx.media.artwork)) {
      this.pictureRef = ref;
      this.picture = ref === "artwork" ? ctx.media.artwork : null;
      if (ref.startsWith("asset:"))
        void this.env.media.image(ref.slice(6)).then(
          (bitmap) => void (this.pictureRef === ref && (this.picture = bitmap)),
          () => undefined,
        );
    }
    this.still = ctx.dt > 0 ? 0 : this.still + 1;
    this.dirty = this.still < 3;
  }

  /** Sprites of the shape in TINTS colors, side by side. Built again when they would look different. */
  private sprites(ctx: UpdateContext["media"], size: Size, shape: number): void {
    const { params } = this.env;
    const s = this.flock.settings;
    const glow = params.num("glow");
    const reach = reachOf(shape, glow);
    const pixels = s.size * size.height * 0.5 * reach * 2 * Math.exp(s.variety * 0.6);
    const cell = Math.max(24, Math.min(128, 2 ** Math.ceil(Math.log2(Math.max(1, pixels)))));
    const table = params.gradient("colors");
    const fromCover = s.colorBy === 2 && ctx.artwork !== null ? 1 : 0;
    const { made } = this;
    const hundredths = Math.round(glow * 100);
    const sameMask = made[0] === shape && made[1] === hundredths && made[2] === cell;
    if (sameMask && made[3] === table.version && made[4] === fromCover) return;
    // Colors that glide are followed a few times a second, not every frame.
    if (sameMask && this.builtAt >= 0 && this.time - this.builtAt < 0.15) return;
    this.builtAt = this.time;
    made[3] = table.version;
    made[4] = fromCover;
    if (!sameMask) {
      made[0] = shape;
      made[1] = hundredths;
      made[2] = cell;
      this.cell = cell;
      this.mask = new Float32Array(cell * cell * 2);
      const aa = (2 * reach) / cell;
      for (let j = 0; j < cell; j += 1)
        for (let i = 0; i < cell; i += 1) {
          shapeAt(shape, ((i + 0.5) / cell) * 2 * reach - reach, reach - ((j + 0.5) / cell) * 2 * reach, glow, aa * 1.5, this.look);
          this.mask[(j * cell + i) * 2] = this.look[0];
          this.mask[(j * cell + i) * 2 + 1] = this.look[1];
        }
      this.atlas.width = cell * TINTS;
      this.atlas.height = cell;
      this.pixels = null;
    }
    const { tints, rgba } = this;
    for (let k = 0; k < TINTS; k += 1) {
      if (fromCover) coverTint(ctx.artwork!, k, rgba);
      else table.at((k + 0.5) / TINTS, rgba);
      tints.set(rgba, k * 4);
    }
    const atlas = this.atlas.getContext("2d");
    if (!atlas) return;
    this.pixels ??= atlas.createImageData(cell * TINTS, cell);
    const { data } = this.pixels;
    const { mask } = this;
    const row = cell * TINTS * 4;
    for (let k = 0; k < TINTS; k += 1) {
      const r = tints[k * 4];
      const g = tints[k * 4 + 1];
      const b = tints[k * 4 + 2];
      const a = tints[k * 4 + 3];
      for (let j = 0; j < cell; j += 1)
        for (let i = 0; i < cell; i += 1) {
          const m = (j * cell + i) * 2;
          const w = mask[m + 1];
          const p = j * row + (k * cell + i) * 4;
          data[p] = (r + (1 - r) * w) * 255;
          data[p + 1] = (g + (1 - g) * w) * 255;
          data[p + 2] = (b + (1 - b) * w) * 255;
          data[p + 3] = mask[m] * a * 255;
        }
    }
    atlas.putImageData(this.pixels, 0, 0);
  }

  draw2d(ctx: CanvasRenderingContext2D, size: Size): void {
    const { flock } = this;
    const n = flock.drawn;
    if (n === 0) return;
    const { params, media } = this.env;
    const s = flock.settings;
    let shape = SHAPES.indexOf(params.str("shape") as (typeof SHAPES)[number]);
    const cover = shape === 7 ? media.artwork : null;
    if ((shape === 7 && !cover) || (shape === 6 && !this.picture)) shape = 0;
    this.sprites(media, size, shape);
    const { data } = flock;
    const k = size.height / 2;
    const cx = size.width / 2;
    const cy = size.height / 2;
    const brightness = params.num("brightness");
    const reach = reachOf(shape, params.num("glow"));
    const { cell } = this;
    const fromCover = s.colorBy === 2 && media.artwork !== null;
    const coverW = cover ? widthOf(cover) : 0;
    const coverH = cover ? heightOf(cover) : 0;
    const piece = s.emitter === 4 ? (2 * s.size) / Math.max(0.05, s.extent) : 0.12;
    ctx.globalCompositeOperation = params.str("mix") === "light" ? "lighter" : "source-over";
    const round = shape === 0 || shape === 1;
    // Every call to the canvas costs about a microsecond: round ones that aren't stretched are drawn
    // into a rectangle without a matrix, and the opacity is only set when it changes (it keeps 8 bits).
    let plain = false;
    let lastAlpha = -1;
    ctx.globalAlpha = 1;
    for (let i = 0; i < n; i += 1) {
      const p = i * INSTANCE;
      const alpha = Math.min(1, data[p + 5] * brightness);
      if (alpha < 0.004) continue;
      const r = Math.max(data[p + 2] * k, 0.6);
      const half = r * reach;
      const sx = data[p + 6] * half;
      const sy = data[p + 7] * half;
      const x = cx + data[p] * k;
      const y = cy - data[p + 1] * k;
      const a = Math.round(alpha * Math.min(1, (data[p + 2] * k) / 0.6) * 255) / 255;
      if (a !== lastAlpha) {
        ctx.globalAlpha = a;
        lastAlpha = a;
      }
      if (round && sx === sy) {
        if (!plain) {
          ctx.setTransform(1, 0, 0, 1, 0, 0);
          plain = true;
        }
        const t = fromCover ? coverCell(data[p + 8], data[p + 9]) : Math.min(TINTS - 1, Math.floor(data[p + 4] * TINTS));
        ctx.drawImage(this.atlas, t * cell, 0, cell, cell, x - sx, y - sy, 2 * sx, 2 * sy);
        continue;
      }
      plain = false;
      // The size is in the matrix and the square is −1…1: whole numbers cost nothing to pass on.
      const angle = data[p + 3];
      const cos = Math.cos(angle);
      const sin = Math.sin(angle);
      ctx.setTransform(sx * cos, -sx * sin, sy * sin, sy * cos, x, y);
      if (cover) {
        const u = data[p + 8] - piece / 2;
        const v = 1 - data[p + 9] - piece / 2;
        ctx.drawImage(cover, Math.max(0, u) * coverW, Math.max(0, v) * coverH, piece * coverW, piece * coverH, -1, -1, 2, 2);
      } else if (shape === 6 && this.picture) ctx.drawImage(this.picture, -1, -1, 2, 2);
      else {
        const t = fromCover ? coverCell(data[p + 8], data[p + 9]) : Math.min(TINTS - 1, Math.floor(data[p + 4] * TINTS));
        ctx.drawImage(this.atlas, t * cell, 0, cell, cell, -1, -1, 2, 2);
      }
    }
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = "source-over";
  }

  dispose(): void {
    this.atlas.width = this.atlas.height = 0;
    this.pixels = null;
    this.picture = null;
  }
}

/** The cover in 4 × 4 parts: particles colored by it take the color of the part they come from. */
const COVER_GRID = 4;
const probe = { canvas: null as HTMLCanvasElement | null, of: null as unknown, colors: new Float32Array(COVER_GRID * COVER_GRID * 4) };

function coverTint(artwork: NonNullable<LayerEnv["media"]["artwork"]>, k: number, out: Float32Array): void {
  if (probe.of !== artwork) {
    probe.of = artwork;
    probe.canvas ??= document.createElement("canvas");
    probe.canvas.width = probe.canvas.height = COVER_GRID;
    const c = probe.canvas.getContext("2d", { willReadFrequently: true });
    probe.colors.fill(0.5);
    if (c) {
      try {
        c.imageSmoothingQuality = "high";
        c.drawImage(artwork, 0, 0, COVER_GRID, COVER_GRID);
        const { data } = c.getImageData(0, 0, COVER_GRID, COVER_GRID);
        for (let i = 0; i < data.length; i += 1) probe.colors[i] = data[i] / 255;
      } catch {
        // A cover from elsewhere can't be read: the middle gray stays.
      }
    }
  }
  out.set(probe.colors.subarray(k * 4, k * 4 + 4));
  out[3] = 1;
}

function coverCell(u: number, v: number): number {
  const i = Math.min(COVER_GRID - 1, Math.floor(u * COVER_GRID));
  const j = Math.min(COVER_GRID - 1, Math.floor((1 - v) * COVER_GRID));
  return j * COVER_GRID + i;
}

type Picture = NonNullable<LayerEnv["media"]["artwork"]>;
const widthOf = (p: Picture) => ("naturalWidth" in p ? p.naturalWidth : p.width) || 1;
const heightOf = (p: Picture) => ("naturalHeight" in p ? p.naturalHeight : p.height) || 1;

export const create: LayerModule["create"] = async (plain) => {
  const env = plain as unknown as LayerEnv<P>;
  const scope = env.gl;
  if (!scope) return new Particles2d(env);
  const before = `${uniformLines(env.params.list)}`;
  const [program, afterimage] = await Promise.all([
    scope.program(FRAGMENT, { before: `${before}in vec4 vColor;\nin vec3 vInfo;\nin vec2 vPiece;\nuniform float uPieceSize;\n`, vertex: vertexSource(VERTEX, before).source, label: "particles" }),
    scope.program(AFTERIMAGE, { label: "afterimage" }),
  ]);
  return new ParticlesGl(env, scope, program, afterimage);
};
